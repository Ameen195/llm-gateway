"""Redis, used so that an outage never slows a request down or makes it fail."""

import asyncio
from collections.abc import Awaitable, Callable

import structlog
from redis.asyncio import Redis

from app.core.config import RedisSettings

log = structlog.stdlib.get_logger("app.redis")

RECHECK_SECONDS = 10.0


def create_redis(settings: RedisSettings) -> Redis:
    """Build the client. Nothing connects until the first command."""
    return Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)


class RedisDownError(Exception):
    """Redis did not answer in time, or is known to be down. Carry on without it."""


class RedisLink:
    """Gives each command a short time limit, and stops trying for a while after a failure."""

    def __init__(self, redis: Redis, *, timeout_seconds: float) -> None:
        self.redis = redis
        self.works = False
        self._timeout_seconds = timeout_seconds
        self._recheck: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Connect now, so the first request does not have to do it within its short limit."""
        self.works = await self._ping()
        if not self.works:
            self._went_down("startup")

    async def stop(self) -> None:
        if self._recheck is not None:
            self._recheck.cancel()
            await asyncio.gather(self._recheck, return_exceptions=True)

    async def run[T](self, command: Callable[[], Awaitable[T]]) -> T:
        if not self.works:
            raise RedisDownError
        try:
            async with asyncio.timeout(self._timeout_seconds):
                return await command()
        except Exception as exc:
            self._went_down(type(exc).__name__)
            raise RedisDownError from exc

    def _went_down(self, reason: str) -> None:
        self.works = False
        if self._recheck is None or self._recheck.done():
            log.warning("redis_down", reason=reason)
            self._recheck = asyncio.create_task(self._wait_until_it_works())

    async def _wait_until_it_works(self) -> None:
        """Check from the background, so no request ever waits to find out that it is down."""
        while True:
            await asyncio.sleep(RECHECK_SECONDS)
            if await self._ping():
                self.works = True
                log.info("redis_works_again")
                return

    async def _ping(self) -> bool:
        try:
            async with asyncio.timeout(2):
                await self.redis.ping()  # Not billed by Upstash.
        except Exception:
            return False
        return True
