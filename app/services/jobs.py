from __future__ import annotations

from arq.connections import ArqRedis


def sync_job_id(channel_id: str) -> str:
    """Use one durable ARQ job identity per channel to coalesce repeated requests."""
    return f"tg-media-archiver:sync-channel:{channel_id}"


async def enqueue_sync_job(
    redis: ArqRedis,
    channel_id: str,
    trigger: str,
    retry_media_id: str | None = None,
) -> bool:
    """Queue a channel only once while an earlier job is pending or executing."""
    job = await redis.enqueue_job(
        "sync_channel_job",
        channel_id,
        trigger,
        retry_media_id,
        _job_id=sync_job_id(channel_id),
    )
    return job is not None
