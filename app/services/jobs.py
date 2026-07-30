from __future__ import annotations

from arq.connections import ArqRedis


def sync_job_id(channel_id: str) -> str:
    """Use one durable ARQ job identity per channel to coalesce repeated requests."""
    return f"tg-media-archiver:sync-channel:{channel_id}"


def retry_job_id(media_id: str) -> str:
    """Use one durable ARQ job identity per failed media retry request."""
    return f"tg-media-archiver:retry-media:{media_id}"


async def enqueue_sync_job(
    redis: ArqRedis,
    channel_id: str,
    trigger: str,
    retry_media_id: str | None = None,
) -> bool:
    """Queue a channel sync or a targeted failed-media retry."""
    job_id = retry_job_id(retry_media_id) if retry_media_id else sync_job_id(channel_id)
    job = await redis.enqueue_job(
        "sync_channel_job",
        channel_id,
        trigger,
        retry_media_id,
        _job_id=job_id,
    )
    return job is not None
