from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from arq import create_pool
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import engine, get_session
from app.models import ArchivedMessage, Channel, MediaFile, SyncRun
from app.schemas import ChannelCreate, ChannelUpdate, TelegramCodeRequest, TelegramCodeVerify
from app.services.archive_paths import slugify_folder
from app.services.jobs import enqueue_sync_job, sync_job_id
from app.services.redis_lease import RedisLease
from app.services.telegram_client import (
    list_available_channels,
    request_login_code,
    verify_login_code,
)
from app.logging_config import configure_logging

settings = get_settings()
static_root = Path(__file__).parent / "static"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize shared infrastructure once for the API process."""
    configure_logging()
    settings.ensure_directories()
    app.state.redis = await create_pool(settings.redis_settings)
    # Never probe Telegram from the polling status endpoint. A blocked network connection
    # would otherwise keep the shared session lock and prevent the user from signing in.
    app.state.telegram_connected = False
    logger.info("web service started")
    yield
    await app.state.redis.close(close_connection_pool=True)
    await engine.dispose()
    logger.info("web service stopped")


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=static_root), name="static")


@app.middleware("http")
async def require_basic_auth(request: Request, call_next):
    """Optionally protect the administrative API when it is exposed outside a trusted LAN."""
    if not settings.app_auth_enabled:
        return await call_next(request)
    if request.url.path == "/healthz":
        return await call_next(request)
    header = request.headers.get("Authorization", "")
    valid = False
    if header.startswith("Basic "):
        try:
            user, password = base64.b64decode(header[6:]).decode("utf-8").split(":", 1)
            valid = secrets.compare_digest(user, settings.app_username) and secrets.compare_digest(
                password, settings.app_password
            )
        except (ValueError, UnicodeDecodeError):
            valid = False
    if not valid:
        return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="TG Media Archiver"'})
    return await call_next(request)


def run_payload(run: SyncRun, channel_title: str | None = None) -> dict:
    total = run.total_count or 0
    return {
        "id": run.id,
        "channel_id": run.channel_id,
        "channel_title": channel_title,
        "trigger": run.trigger,
        "status": run.status,
        "total_count": total,
        "processed_count": run.processed_count,
        "downloaded_count": run.downloaded_count,
        "skipped_count": run.skipped_count,
        "failed_count": run.failed_count,
        "comment_total_count": run.comment_total_count,
        "comment_processed_count": run.comment_processed_count,
        "comment_downloaded_count": run.comment_downloaded_count,
        "comment_skipped_count": run.comment_skipped_count,
        "comment_failed_count": run.comment_failed_count,
        "current_message_id": run.current_message_id,
        "current_file_name": run.current_file_name,
        "current_file_downloaded_bytes": run.current_file_downloaded_bytes,
        "current_file_total_bytes": run.current_file_total_bytes,
        "progress_percent": 100 if run.status == "completed" and not total else round((run.processed_count / total) * 100, 1) if total else 0,
        "error": run.error,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def queued_run_payload(channel: Channel) -> dict:
    """Expose a queued ARQ job in the UI before the worker creates a real SyncRun."""
    queued_at = channel.updated_at or channel.created_at or datetime.now(UTC)
    return {
        "id": f"queued-{channel.id}",
        "channel_id": channel.id,
        "channel_title": channel.title,
        "trigger": "manual",
        "status": "queued",
        "total_count": 0,
        "processed_count": 0,
        "downloaded_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "comment_total_count": 0,
        "comment_processed_count": 0,
        "comment_downloaded_count": 0,
        "comment_skipped_count": 0,
        "comment_failed_count": 0,
        "current_message_id": None,
        "current_file_name": None,
        "current_file_downloaded_bytes": 0,
        "current_file_total_bytes": 0,
        "progress_percent": 0,
        "error": "已进入队列，等待当前同步任务完成后开始",
        "started_at": queued_at.isoformat(),
        "finished_at": None,
    }


def channel_payload(channel: Channel, run: SyncRun | None = None) -> dict:
    return {
        "id": channel.id,
        "chat_ref": channel.chat_ref,
        "telegram_chat_id": channel.telegram_chat_id,
        "title": channel.title,
        "folder_name": channel.folder_name,
        "start_mode": channel.start_mode,
        "start_date": channel.start_date.isoformat() if channel.start_date else None,
        "enabled": channel.enabled,
        "status": channel.status,
        "last_message_id": channel.last_message_id,
        "sync_comments": channel.sync_comments,
        "discussion_chat_id": channel.discussion_chat_id,
        "last_comment_message_id": channel.last_comment_message_id,
        "comments_initialized": channel.comments_initialized,
        "last_synced_at": channel.last_synced_at.isoformat() if channel.last_synced_at else None,
        "last_error": channel.last_error,
        "progress": run_payload(run) if run else None,
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/")
async def index():
    return FileResponse(static_root / "index.html")


@app.get("/api/dashboard")
async def dashboard(session: AsyncSession = Depends(get_session)):
    channel_count = await session.scalar(select(func.count()).select_from(Channel)) or 0
    enabled_count = await session.scalar(select(func.count()).select_from(Channel).where(Channel.enabled.is_(True))) or 0
    active_runs = await session.scalar(select(func.count()).select_from(SyncRun).where(SyncRun.status == "running")) or 0
    completed_media = await session.scalar(
        select(func.count()).select_from(MediaFile).where(MediaFile.status == "completed")
    ) or 0
    media_bytes = await session.scalar(
        select(func.coalesce(func.sum(MediaFile.file_size), 0)).where(MediaFile.status == "completed")
    ) or 0
    runs = (
        await session.execute(
            select(SyncRun, Channel.title)
            .join(Channel, Channel.id == SyncRun.channel_id)
            .order_by(SyncRun.started_at.desc())
            .limit(12)
        )
    ).all()
    queued_channels = list(
        (
            await session.scalars(
                select(Channel)
                .where(Channel.status == "queued")
                .order_by(Channel.updated_at.desc(), Channel.created_at.desc())
                .limit(12)
            )
        ).all()
    )
    run_items = [queued_run_payload(channel) for channel in queued_channels]
    run_items.extend(run_payload(run, title) for run, title in runs)
    return {
        "metrics": {
            "channels": channel_count,
            "enabled_channels": enabled_count,
            "active_runs": active_runs,
            "completed_media": completed_media,
            "media_bytes": int(media_bytes),
        },
        "runs": run_items[:12],
    }


@app.get("/api/channels")
async def list_channels(session: AsyncSession = Depends(get_session)):
    channels = list((await session.scalars(select(Channel).order_by(Channel.created_at.desc()))).all())
    active = list(
        (
            await session.scalars(
                select(SyncRun).where(SyncRun.status.in_(("running", "queued"))).order_by(SyncRun.started_at.desc())
            )
        ).all()
    )
    runs_by_channel = {run.channel_id: run for run in active}
    return [channel_payload(channel, runs_by_channel.get(channel.id)) for channel in channels]


@app.post("/api/channels", status_code=status.HTTP_201_CREATED)
async def create_channel(payload: ChannelCreate, session: AsyncSession = Depends(get_session)):
    existing = await session.scalar(select(Channel).where(Channel.chat_ref == payload.chat_ref))
    if existing:
        raise HTTPException(status_code=409, detail="This channel is already configured")
    folder_name = slugify_folder(payload.folder_name or payload.title)
    folder_owner = await session.scalar(select(Channel).where(Channel.folder_name == folder_name))
    if folder_owner:
        raise HTTPException(status_code=409, detail="The archive folder name is already in use")
    telegram_chat_id = int(payload.chat_ref) if payload.chat_ref.lstrip("-").isdigit() else None
    channel = Channel(
        chat_ref=payload.chat_ref,
        telegram_chat_id=telegram_chat_id,
        title=payload.title,
        folder_name=folder_name,
        start_mode=payload.start_mode,
        start_date=payload.start_date,
        sync_comments=payload.sync_comments,
        enabled=payload.enabled,
        status="idle" if payload.enabled else "paused",
    )
    session.add(channel)
    await session.commit()
    await session.refresh(channel)
    logger.info("channel created channel=%s", channel.id)
    return channel_payload(channel)


@app.patch("/api/channels/{channel_id}")
async def update_channel(channel_id: str, payload: ChannelUpdate, session: AsyncSession = Depends(get_session)):
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    values = payload.model_dump(exclude_unset=True)
    if "folder_name" in values:
        values["folder_name"] = slugify_folder(values["folder_name"])
        owner = await session.scalar(select(Channel).where(Channel.folder_name == values["folder_name"], Channel.id != channel.id))
        if owner:
            raise HTTPException(status_code=409, detail="The archive folder name is already in use")
    for key, value in values.items():
        setattr(channel, key, value)
    if channel.enabled and channel.status == "paused":
        channel.status = "idle"
    if not channel.enabled:
        channel.status = "paused"
    await session.commit()
    await session.refresh(channel)
    logger.info("channel updated channel=%s enabled=%s", channel.id, channel.enabled)
    return channel_payload(channel)


@app.delete("/api/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(channel_id: str, session: AsyncSession = Depends(get_session)):
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    await session.delete(channel)
    await session.commit()
    logger.info("channel configuration deleted channel=%s", channel_id)


@app.post("/api/channels/{channel_id}/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_channel(channel_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """Backward-compatible alias for manually starting a channel sync."""
    return await start_channel(channel_id, request, session)


@app.post("/api/channels/{channel_id}/start", status_code=status.HTTP_202_ACCEPTED)
async def start_channel(channel_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """Enable a channel and enqueue one coalesced sync job immediately."""
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    active_run = await session.scalar(
        select(SyncRun.id).where(SyncRun.channel_id == channel_id, SyncRun.status == "running").limit(1)
    )
    channel.enabled = True
    channel.status = "syncing" if active_run else "queued"
    channel.last_error = None
    await session.commit()
    queued = await enqueue_sync_job(request.app.state.redis, channel_id, "manual")
    logger.info("manual sync start requested channel=%s queued=%s", channel_id, queued)
    return {"queued": queued, "already_running": bool(active_run)}


async def change_channel_run_state(
    channel_id: str,
    action: str,
    request: Request,
    session: AsyncSession,
) -> dict[str, bool | str]:
    """Persist a cooperative pause/stop request for the active worker to observe."""
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    active_run = await session.scalar(
        select(SyncRun.id).where(SyncRun.channel_id == channel_id, SyncRun.status == "running").limit(1)
    )
    channel.enabled = False
    if action == "pause":
        channel.status = "pausing" if active_run else "paused"
    else:
        channel.status = "stopping" if active_run else "stopped"
    await session.commit()
    cleared_pending = False
    if not active_run:
        job_id = sync_job_id(channel_id)
        queue_name = getattr(request.app.state.redis, "default_queue_name", "arq:queue")
        await request.app.state.redis.delete(f"arq:job:{job_id}", f"arq:retry:{job_id}")
        await request.app.state.redis.zrem(queue_name, job_id)
        cleared_pending = True
    logger.info(
        "channel %s requested channel=%s active=%s cleared_pending=%s",
        action,
        channel_id,
        bool(active_run),
        cleared_pending,
    )
    return {"active": bool(active_run), "status": channel.status, "cleared_pending": cleared_pending}


@app.post("/api/channels/{channel_id}/pause", status_code=status.HTTP_202_ACCEPTED)
async def pause_channel(channel_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """Pause future syncs and let an active run finish its current download batch safely."""
    return await change_channel_run_state(channel_id, "pause", request, session)


@app.post("/api/channels/{channel_id}/stop", status_code=status.HTTP_202_ACCEPTED)
async def stop_channel(channel_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """Stop the current sync at the next safe checkpoint and keep its saved cursor."""
    return await change_channel_run_state(channel_id, "stop", request, session)


@app.get("/api/runs")
async def list_runs(limit: int = 50, session: AsyncSession = Depends(get_session)):
    limit = min(max(limit, 1), 200)
    rows = (
        await session.execute(
            select(SyncRun, Channel.title)
            .join(Channel, Channel.id == SyncRun.channel_id)
            .order_by(SyncRun.started_at.desc())
            .limit(limit)
        )
    ).all()
    return [run_payload(run, title) for run, title in rows]


@app.get("/api/progress")
async def active_progress(session: AsyncSession = Depends(get_session)):
    """Expose current runs separately for clients that only need live progress."""
    rows = (
        await session.execute(
            select(SyncRun, Channel.title)
            .join(Channel, Channel.id == SyncRun.channel_id)
            .where(SyncRun.status == "running")
            .order_by(SyncRun.started_at.asc())
        )
    ).all()
    return [run_payload(run, title) for run, title in rows]


@app.get("/api/failures")
async def list_failures(limit: int = 100, session: AsyncSession = Depends(get_session)):
    """List retryable media failures without exposing Telegram account credentials."""
    limit = min(max(limit, 1), 200)
    rows = (
        await session.execute(
            select(MediaFile, ArchivedMessage, Channel)
            .join(ArchivedMessage, ArchivedMessage.id == MediaFile.message_id)
            .join(Channel, Channel.id == ArchivedMessage.channel_id)
            .where(MediaFile.status == "failed")
            .order_by(MediaFile.next_retry_at.asc().nullsfirst())
            .limit(limit)
        )
    ).all()
    return [
        {
            "id": media.id,
            "channel_id": channel.id,
            "channel_title": channel.title,
            "telegram_message_id": message.telegram_message_id,
            "source_type": message.source_type,
            "media_type": media.media_type,
            "relative_path": media.relative_path,
            "retry_count": media.retry_count,
            "next_retry_at": media.next_retry_at.isoformat() if media.next_retry_at else None,
            "error": media.error,
        }
        for media, message, channel in rows
    ]


@app.post("/api/media/{media_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_media(media_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    """Make one failed Telegram download eligible immediately and queue its channel."""
    row = await session.execute(
        select(MediaFile, ArchivedMessage, Channel)
        .join(ArchivedMessage, ArchivedMessage.id == MediaFile.message_id)
        .join(Channel, Channel.id == ArchivedMessage.channel_id)
        .where(MediaFile.id == media_id)
    )
    result = row.one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail="Retryable media failure not found")
    media, message, channel = result
    if media.status != "failed":
        raise HTTPException(status_code=404, detail="Retryable media failure not found")
    media.next_retry_at = datetime.now(UTC)
    active_run = await session.scalar(
        select(SyncRun.id).where(SyncRun.channel_id == channel.id, SyncRun.status == "running").limit(1)
    )
    if not active_run:
        channel.status = "queued"
    await session.commit()
    queued = await enqueue_sync_job(request.app.state.redis, message.channel_id, "manual_retry", media_id)
    logger.info("media retry requested media=%s channel=%s queued=%s", media_id, message.channel_id, queued)
    return {"queued": queued}


@app.post("/api/media/{media_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_media_retry(media_id: str, session: AsyncSession = Depends(get_session)):
    """Cancel automatic retries while retaining the audit record and error message."""
    media = await session.get(MediaFile, media_id)
    if not media or media.status != "failed":
        raise HTTPException(status_code=404, detail="Retryable media failure not found")
    media.status = "cancelled"
    media.next_retry_at = None
    await session.commit()
    logger.info("media retry cancelled media=%s", media_id)


async def acquire_telegram_lease(request: Request, wait_timeout_seconds: float = 0) -> RedisLease:
    """Serialize all web-console access to Telethon's shared SQLite session file."""
    lease = RedisLease(
        request.app.state.redis,
        settings.telegram_lock_key,
        settings.telegram_lock_ttl_seconds,
        "telegram-session",
    )
    if not await lease.acquire(wait_timeout_seconds):
        raise HTTPException(status_code=409, detail="Telegram session is busy with another operation. Please wait and try again")
    return lease


def pending_login_key(phone: str) -> str:
    """Keep the phone number out of Redis key names while allowing one pending code per phone."""
    phone_digest = hashlib.sha256(phone.strip().encode("utf-8")).hexdigest()
    return f"tg-media-archiver:pending-login:{phone_digest}"


def delivery_message(delivery_type: str) -> str:
    """Convert Telegram's code delivery class into a useful message for the web console."""
    messages = {
        "SentCodeTypeApp": "验证码已发送到已登录的 Telegram 设备，请查看 Telegram 官方服务消息。",
        "SentCodeTypeSms": "验证码已通过短信发送，请检查手机短信。",
        "SentCodeTypeCall": "验证码将通过语音电话告知，请留意来电。",
        "SentCodeTypeMissedCall": "请查看未接来电中的号码提示。",
        "SentCodeTypeEmailCode": "验证码已发送到 Telegram 账号关联邮箱。",
        "SentCodeTypeFragmentSms": "验证码已通过短信发送，请检查手机短信。",
    }
    return messages.get(delivery_type, "验证码已发送，请查看 Telegram 已登录设备或手机短信。")


@app.get("/api/telegram/status")
async def telegram_status(request: Request):
    """Report local configuration only; Telegram network calls happen on explicit user actions."""
    session_file = settings.session_path.with_suffix(".session")
    return {
        "configured": settings.telegram_api_configured,
        "connected": bool(request.app.state.telegram_connected),
        "session_present": session_file.exists(),
        "busy": False,
        "proxy_enabled": settings.proxy_enabled,
        "proxy_scheme": settings.proxy_scheme if settings.proxy_enabled else None,
    }


@app.get("/api/telegram/channels")
async def available_telegram_channels(request: Request):
    """List visible channels so private IDs need not be found manually."""
    if not settings.telegram_api_configured:
        raise HTTPException(status_code=409, detail="请先在“连接 Telegram API”中填写 api_id 和 api_hash")
    lease = await acquire_telegram_lease(request)
    try:
        channels = await list_available_channels(settings)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Telegram channel list failed", exc_info=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await lease.release()
    request.app.state.telegram_connected = True
    return channels


@app.post("/api/telegram/request-code")
async def telegram_request_code(payload: TelegramCodeRequest, request: Request):
    settings.save_telegram_credentials(payload.api_id, payload.api_hash)
    lease = await acquire_telegram_lease(request)
    try:
        pending_login = await request_login_code(settings, payload.phone)
        timeout = pending_login.get("timeout")
        ttl_seconds = max(300, min(int(timeout) if timeout else 600, 900))
        await request.app.state.redis.set(
            pending_login_key(payload.phone),
            str(pending_login["phone_code_hash"]),
            ex=ttl_seconds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await lease.release()
    delivery_type = str(pending_login["delivery_type"])
    logger.info("telegram login code requested delivery=%s", delivery_type)
    return {
        "sent": True,
        "delivery": delivery_message(delivery_type),
        "expires_in_seconds": ttl_seconds,
    }


@app.post("/api/telegram/verify-code")
async def telegram_verify_code(payload: TelegramCodeVerify, request: Request):
    if not settings.telegram_api_configured:
        raise HTTPException(
            status_code=409,
            detail="请先填写 api_id 和 api_hash 并发送验证码",
        )
    lease = await acquire_telegram_lease(request)
    try:
        key = pending_login_key(payload.phone)
        phone_code_hash = await request.app.state.redis.get(key)
        if not phone_code_hash:
            raise HTTPException(status_code=409, detail="验证码已过期或尚未发送，请重新发送验证码")
        connected = await verify_login_code(
            settings,
            payload.phone,
            payload.code,
            payload.password,
            phone_code_hash.decode("utf-8") if isinstance(phone_code_hash, bytes) else str(phone_code_hash),
        )
        await request.app.state.redis.delete(key)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await lease.release()
    request.app.state.telegram_connected = connected
    logger.info("telegram account connection completed=%s", connected)
    return {"connected": connected}
