from __future__ import annotations

import logging
from datetime import UTC, datetime

from arq import cron
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Channel, SyncRun
from app.services.jobs import enqueue_sync_job
from app.services.sync import SyncEngine
from app.logging_config import configure_logging

settings = get_settings()
cron_minutes = set(range(0, 60, min(settings.sync_interval_minutes, 60)))
logger = logging.getLogger(__name__)


async def startup(ctx: dict) -> None:
    """Prepare persistent paths and close runs interrupted by a worker restart."""
    configure_logging()
    settings.ensure_directories()
    async with SessionLocal() as session:
        interrupted_runs = list((await session.scalars(select(SyncRun).where(SyncRun.status == "running"))).all())
        for run in interrupted_runs:
            run.status = "interrupted"
            run.error = "Worker restarted before the previous sync completed"
            run.finished_at = datetime.now(UTC)
            channel = await session.get(Channel, run.channel_id)
            if channel and channel.status == "syncing":
                channel.status = "idle"
        if interrupted_runs:
            await session.commit()
            logger.warning("marked interrupted sync runs count=%s", len(interrupted_runs))
    ctx["settings"] = settings
    logger.info("worker started schedule_minutes=%s", sorted(cron_minutes))


async def sync_channel_job(
    ctx: dict,
    channel_id: str,
    trigger: str = "scheduled",
    retry_media_id: str | None = None,
) -> dict[str, int]:
    """ARQ entrypoint used by both manual and scheduled jobs."""
    engine = SyncEngine(settings, SessionLocal, ctx["redis"])
    return await engine.sync_channel(channel_id, trigger, retry_media_id)


async def enqueue_enabled_channels(ctx: dict) -> None:
    """Queue one job per enabled channel; the engine enforces the per-channel lock."""
    async with SessionLocal() as session:
        channel_ids = list((await session.scalars(select(Channel.id).where(Channel.enabled.is_(True)))).all())
    enqueued_count = 0
    for channel_id in channel_ids:
        enqueued_count += await enqueue_sync_job(ctx["redis"], channel_id, "scheduled")
    logger.info("scheduled sync jobs queued=%s channels=%s", enqueued_count, len(channel_ids))


class WorkerSettings:
    functions = [sync_channel_job]
    cron_jobs = [cron(enqueue_enabled_channels, minute=cron_minutes)]
    on_startup = startup
    redis_settings = settings.redis_settings
    # Channel jobs are serialized because one Telegram SQLite session is shared by the service.
    max_jobs = settings.max_active_channels
    job_timeout = settings.sync_job_timeout_seconds
    # A completed job id must be released immediately so the next scheduled run can be queued.
    keep_result = 0
