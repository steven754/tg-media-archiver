from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import suppress

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

_RENEW_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return 0
"""

_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class RedisLease:
    """A renewable Redis lease that never deletes a lease acquired by another worker."""

    def __init__(self, redis: Redis, key: str, ttl_seconds: int, description: str):
        self.redis = redis
        self.key = key
        self.ttl_seconds = ttl_seconds
        self.description = description
        self.token = secrets.token_urlsafe(24)
        self._renew_task: asyncio.Task[None] | None = None

    async def acquire(self, wait_timeout_seconds: float = 0) -> bool:
        """Acquire once or wait briefly for a busy lease to be released."""
        deadline = asyncio.get_running_loop().time() + wait_timeout_seconds
        while True:
            if await self.redis.set(self.key, self.token, nx=True, ex=self.ttl_seconds):
                self._renew_task = asyncio.create_task(self._renew(), name=f"redis-lease:{self.description}")
                return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(min(0.25, max(0.01, deadline - asyncio.get_running_loop().time())))

    async def release(self) -> None:
        """Stop renewal and release only when this instance still owns the lease."""
        if self._renew_task:
            self._renew_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._renew_task
            self._renew_task = None
        try:
            await self.redis.eval(_RELEASE_SCRIPT, 1, self.key, self.token)
        except Exception:
            logger.exception("failed to release redis lease description=%s", self.description)

    async def _renew(self) -> None:
        interval = max(1, min(300, self.ttl_seconds // 3))
        while True:
            await asyncio.sleep(interval)
            try:
                renewed = await self.redis.eval(_RENEW_SCRIPT, 1, self.key, self.token, self.ttl_seconds)
            except Exception:
                logger.warning("failed to renew redis lease description=%s", self.description, exc_info=True)
                continue
            if not renewed:
                logger.error("redis lease ownership lost description=%s", self.description)
                return
