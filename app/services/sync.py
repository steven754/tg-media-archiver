from __future__ import annotations

import asyncio
import logging
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telethon import utils

from app.config import Settings
from app.models import ArchivedMessage, Channel, MediaFile, SyncRun
from app.services.archive_writer import ArchivePayload, ArchiveWriter
from app.services.redis_lease import RedisLease
from app.services.telegram_client import make_client

logger = logging.getLogger(__name__)


class SyncEngine:
    def __init__(self, settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis):
        self.settings = settings
        self.session_factory = session_factory
        self.redis = redis
        self.archive_writer = ArchiveWriter(settings)

    async def sync_channel(
        self,
        channel_id: str,
        trigger: str = "scheduled",
        retry_media_id: str | None = None,
    ) -> dict[str, int]:
        """Synchronize one channel while keeping its download cursor monotonic."""
        lock_key = f"tg-media-archiver:channel:{channel_id}:lock"
        channel_lease = RedisLease(
            self.redis,
            lock_key,
            self.settings.sync_lock_ttl_seconds,
            f"channel:{channel_id}",
        )
        if not await channel_lease.acquire():
            logger.info("sync skipped because another worker owns channel=%s", channel_id)
            return {"processed": 0, "downloaded": 0, "skipped": 0, "failed": 0}

        counters = {"processed": 0, "downloaded": 0, "skipped": 0, "failed": 0}
        run_id: str | None = None
        client = None
        telegram_lease = RedisLease(
            self.redis,
            self.settings.telegram_lock_key,
            self.settings.telegram_lock_ttl_seconds,
            "telegram-session",
        )
        try:
            # The web console and worker share Telethon's SQLite session file, so use one client at a time.
            if not await telegram_lease.acquire(self.settings.telegram_lock_wait_seconds):
                logger.warning("sync deferred because Telegram session is busy channel=%s", channel_id)
                return counters
            async with self.session_factory() as session:
                channel = await session.get(Channel, channel_id)
                if not channel or not channel.enabled:
                    logger.info("sync skipped because channel is missing or disabled channel=%s", channel_id)
                    return counters
                run = SyncRun(channel_id=channel.id, trigger=trigger, status="running")
                session.add(run)
                channel.status = "syncing"
                channel.last_error = None
                await session.commit()
                run_id = run.id
                logger.info("sync started channel=%s trigger=%s run=%s", channel.id, trigger, run.id)

                client = make_client(self.settings)
                await client.connect()
                if not await client.is_user_authorized():
                    raise RuntimeError("Telegram account is not connected. Complete login in the web console first.")

                interruption = await self._interruption_state(session, channel)
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)

                entity = await client.get_entity(channel.chat_ref)
                # Store Telegram's canonical peer ID (-100... for channels) for future lookups.
                channel.telegram_chat_id = utils.get_peer_id(entity)
                channel.title = getattr(entity, "title", None) or channel.title
                # Telegram exposes a lightweight total without fetching every message body.
                total = await client.get_messages(entity, limit=0, min_id=channel.last_message_id)
                run.total_count = getattr(total, "total", 0) or 0
                await session.commit()

                if channel.last_message_id == 0 and channel.start_mode == "now":
                    # "From now" records the current cursor without downloading historical media.
                    latest = await client.get_messages(entity, limit=1)
                    channel.last_message_id = latest[0].id if latest else 0
                    run.total_count = 0
                    run.current_message_id = channel.last_message_id or None
                    interruption = await self._retry_failed_media(
                        session, client, channel, run.id, counters, only_media_id=retry_media_id
                    )
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    channel.last_synced_at = datetime.now(UTC)
                    channel.status = "idle"
                    run.status = "completed"
                    run.downloaded_count = counters["downloaded"]
                    run.skipped_count = counters["skipped"]
                    run.failed_count = counters["failed"]
                    run.finished_at = datetime.now(UTC)
                    await session.commit()
                    logger.info("sync cursor initialized channel=%s message_id=%s", channel.id, channel.last_message_id)
                    return counters

                pending_downloads: list[tuple[Any, str]] = []

                async def flush_download_batch() -> None:
                    """Download one bounded batch concurrently, then advance the shared cursor."""
                    nonlocal pending_downloads
                    if not pending_downloads:
                        return
                    batch = pending_downloads
                    pending_downloads = []
                    results = await asyncio.gather(
                        *(
                            self._archive_message_in_own_session(channel.id, run.id, client, item, media_type)
                            for item, media_type in batch
                        ),
                        return_exceptions=True,
                    )
                    for result in results:
                        if isinstance(result, Exception):
                            counters["failed"] += 1
                        else:
                            counters["downloaded" if result else "skipped"] += 1
                    channel.last_message_id = batch[-1][0].id
                    await self._persist_progress(session, channel, run, counters, channel.last_message_id)

                async for message in client.iter_messages(entity, min_id=channel.last_message_id, reverse=True):
                    # Process from old to new so an interrupted run can resume from a stable cursor.
                    interruption = await self._interruption_state(session, channel)
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    counters["processed"] += 1
                    if channel.start_date and message.date.date() < channel.start_date:
                        await flush_download_batch()
                        channel.last_message_id = message.id
                        counters["skipped"] += 1
                        await self._persist_progress(session, channel, run, counters, message.id)
                        continue

                    media_type = self._media_type(message)
                    if media_type is None:
                        await flush_download_batch()
                        channel.last_message_id = message.id
                        counters["skipped"] += 1
                        await self._persist_progress(session, channel, run, counters, message.id)
                        continue

                    pending_downloads.append((message, media_type))
                    if len(pending_downloads) >= self.settings.max_download_concurrency:
                        await flush_download_batch()

                interruption = await self._interruption_state(session, channel)
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)
                await flush_download_batch()

                # New messages always have priority. Retry failures only after the cursor is current.
                interruption = await self._retry_failed_media(
                    session, client, channel, run.id, counters, only_media_id=retry_media_id
                )
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)

                channel.status = "idle"
                channel.last_synced_at = datetime.now(UTC)
                run.status = "completed"
                run.processed_count = counters["processed"]
                run.downloaded_count = counters["downloaded"]
                run.skipped_count = counters["skipped"]
                run.failed_count = counters["failed"]
                run.finished_at = datetime.now(UTC)
                await session.commit()
                logger.info(
                    "sync completed channel=%s processed=%s downloaded=%s skipped=%s failed=%s",
                    channel.id,
                    counters["processed"],
                    counters["downloaded"],
                    counters["skipped"],
                    counters["failed"],
                )
                return counters
        except Exception as exc:
            logger.exception("sync failed channel=%s", channel_id)
            async with self.session_factory() as session:
                channel = await session.get(Channel, channel_id)
                if channel:
                    channel.status = "error"
                    channel.last_error = str(exc)[:2000]
                if run_id:
                    run = await session.get(SyncRun, run_id)
                    if run:
                        run.status = "failed"
                        run.error = str(exc)[:2000]
                        run.finished_at = datetime.now(UTC)
                        run.processed_count = counters["processed"]
                        run.downloaded_count = counters["downloaded"]
                        run.skipped_count = counters["skipped"]
                        run.failed_count = counters["failed"] + 1
                await session.commit()
            raise
        finally:
            if client:
                try:
                    await client.disconnect()
                except Exception:
                    logger.warning("Telegram client disconnect failed channel=%s", channel_id, exc_info=True)
            await telegram_lease.release()
            await channel_lease.release()

    async def _retry_failed_media(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        run_id: str,
        counters: dict[str, int],
        only_media_id: str | None = None,
    ) -> str | None:
        """Retry due failures, or exactly one user-selected failure when requested."""
        conditions = [
            ArchivedMessage.channel_id == channel.id,
            MediaFile.status == "failed",
            or_(MediaFile.next_retry_at.is_(None), MediaFile.next_retry_at <= datetime.now(UTC)),
        ]
        if only_media_id:
            conditions.append(MediaFile.id == only_media_id)
        result = await session.execute(
            select(MediaFile, ArchivedMessage)
            .join(ArchivedMessage, MediaFile.message_id == ArchivedMessage.id)
            .where(*conditions)
            .limit(self.settings.max_retries_per_run)
        )
        entity = await client.get_entity(channel.chat_ref)
        for media, stored_message in result.all():
            interruption = await self._interruption_state(session, channel)
            if interruption:
                return interruption
            remote = await client.get_messages(entity, ids=stored_message.telegram_message_id)
            if not remote:
                continue
            media_type = self._media_type(remote)
            if not media_type:
                continue
            try:
                downloaded = await self._archive_message(session, client, channel, remote, media_type, run_id)
                counters["downloaded" if downloaded else "skipped"] += 1
            except Exception:
                counters["failed"] += 1
                logger.exception("retry failed channel=%s message=%s", channel.id, stored_message.telegram_message_id)
            await session.commit()
        return None

    async def _interruption_state(self, session: AsyncSession, channel: Channel) -> str | None:
        """Read the latest pause/stop request without cancelling an in-flight file write."""
        await session.refresh(channel)
        if channel.status in {"stopping", "stopped"}:
            return "stopped"
        if not channel.enabled or channel.status in {"pausing", "paused"}:
            return "paused"
        return None

    async def _finish_interrupted(
        self,
        session: AsyncSession,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        status: str,
    ) -> dict[str, int]:
        """Finish a cooperative pause or stop while preserving the last persisted cursor."""
        channel.enabled = False
        channel.status = status
        run.status = status
        run.processed_count = counters["processed"]
        run.downloaded_count = counters["downloaded"]
        run.skipped_count = counters["skipped"]
        run.failed_count = counters["failed"]
        run.finished_at = datetime.now(UTC)
        await session.commit()
        logger.info("sync %s channel=%s run=%s", status, channel.id, run.id)
        return counters

    async def _persist_progress(
        self,
        session: AsyncSession,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        current_message_id: int,
    ) -> None:
        """Persist progress after each cursor-safe unit so the web page can report live status."""
        run.processed_count = counters["processed"]
        run.downloaded_count = counters["downloaded"]
        run.skipped_count = counters["skipped"]
        run.failed_count = counters["failed"]
        run.current_message_id = current_message_id
        run.current_file_name = None
        run.current_file_downloaded_bytes = 0
        run.current_file_total_bytes = 0
        await session.commit()

    async def _archive_message_in_own_session(
        self,
        channel_id: str,
        run_id: str,
        client: Any,
        remote: Any,
        media_type: str,
    ) -> bool:
        """Use an independent database session for each concurrent media download."""
        async with self.session_factory() as session:
            channel = await session.get(Channel, channel_id)
            if not channel:
                raise RuntimeError("Channel disappeared while its media was being archived")
            try:
                downloaded = await self._archive_message(session, client, channel, remote, media_type, run_id)
                await session.commit()
                return downloaded
            except Exception:
                # Persist failure metadata so the exponential retry loop can recover later.
                await session.commit()
                raise

    @staticmethod
    def _media_type(message: Any) -> str | None:
        if getattr(message, "photo", None):
            return "photo"
        document = getattr(message, "document", None)
        mime_type = getattr(document, "mime_type", "") or ""
        if getattr(message, "video", None) or mime_type.startswith("video/"):
            return "video"
        return None

    async def _archive_message(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        remote: Any,
        media_type: str,
        run_id: str | None = None,
    ) -> bool:
        grouped_id = str(remote.grouped_id) if getattr(remote, "grouped_id", None) else None
        payload = ArchivePayload(
            telegram_message_id=remote.id,
            sent_at=remote.date,
            grouped_id=grouped_id,
            text=getattr(remote, "message", None),
            media_type=media_type,
            original_name=getattr(getattr(remote, "file", None), "name", None),
            extension=self._extension(remote, media_type),
        )

        file_name = payload.original_name or f"message-{payload.telegram_message_id}{payload.extension}"
        last_progress_write = 0.0

        async def download(partial: Path) -> Path | None:
            nonlocal last_progress_write
            # A short jittered delay keeps multiple workers from producing bursty Telegram traffic.
            delay = random.uniform(
                self.settings.download_delay_min_seconds,
                max(self.settings.download_delay_min_seconds, self.settings.download_delay_max_seconds),
            )
            if delay:
                await asyncio.sleep(delay)

            async def report_progress(received: int, total: int) -> None:
                nonlocal last_progress_write
                if not run_id:
                    return
                now = asyncio.get_running_loop().time()
                # Telethon reports every chunk; write at most once per 0.75s plus the final update.
                if received != total and now - last_progress_write < 0.75:
                    return
                last_progress_write = now
                await self._persist_transfer_progress(run_id, file_name, received, total)

            result = await client.download_media(remote, file=str(partial), progress_callback=report_progress)
            return Path(result) if result else None

        return await self.archive_writer.archive(session, channel, payload, download)

    async def _persist_transfer_progress(
        self,
        run_id: str,
        file_name: str,
        downloaded_bytes: int,
        total_bytes: int,
    ) -> None:
        """Persist one active transfer's byte progress for the polling web console."""
        async with self.session_factory() as session:
            run = await session.get(SyncRun, run_id)
            if not run or run.status != "running":
                return
            run.current_file_name = file_name
            run.current_file_downloaded_bytes = downloaded_bytes
            run.current_file_total_bytes = total_bytes
            await session.commit()

    @staticmethod
    def _extension(remote: Any, media_type: str) -> str:
        extension = getattr(getattr(remote, "file", None), "ext", None)
        if extension:
            return extension
        return ".jpg" if media_type == "photo" else ".mp4"
