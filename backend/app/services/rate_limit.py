"""Requests per minute for each key: a token bucket in Redis, or in memory while Redis is down.

The bucket is stored as one number, the time at which it will be full again. That holds the same
information as a token count and a timestamp, and needs only one read and one write.

The script runs atomically, so simultaneous requests cannot both take the last token. Upstash
bills it as one command plus one per redis.call: 3 for an allowed request, 2 for a refused one.
"""

import asyncio
import math
import time
from collections.abc import Callable

import structlog
from redis.asyncio import Redis

log = structlog.stdlib.get_logger("app.rate_limit")

# Microseconds, because whole milliseconds are too coarse above 1,000 requests a second. The
# time comes from the caller: asking Redis for it would be another billed command.
SCRIPT = """
local now, interval, burst = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local full_at = math.max(tonumber(redis.call('GET', KEYS[1]) or now), now)
local wait = full_at + interval - burst * interval - now
if wait > 0 then
  return wait
end
full_at = full_at + interval
redis.call('SET', KEYS[1], string.format('%.0f', full_at),
           'PX', math.ceil((full_at - now) / 1000))
return 0
"""

_RECHECK_SECONDS = 10.0


class RateLimiter:
    def __init__(
        self, redis: Redis, *, timeout_seconds: float, clock: Callable[[], float] = time.time
    ) -> None:
        self._redis = redis
        self._script = redis.register_script(SCRIPT)
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._memory: dict[str, int] = {}
        self._redis_works = False
        self._recheck: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Connect now, so the first request does not have to do it within its short limit."""
        self._redis_works = await self._ping()
        if not self._redis_works:
            self._use_memory("startup")

    async def stop(self) -> None:
        if self._recheck is not None:
            self._recheck.cancel()
            await asyncio.gather(self._recheck, return_exceptions=True)

    async def take(self, key: str, per_minute: int) -> float:
        """Use one request. Returns 0 if allowed, or the seconds to wait before trying again."""
        now = int(self._clock() * 1_000_000)
        interval = math.ceil(60_000_000 / per_minute)
        burst = max(1, per_minute // 6)  # ten seconds' worth: 10 for the default of 60
        if self._redis_works:
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    wait = await self._script(keys=[f"rate:{key}"], args=[now, interval, burst])
                return int(wait) / 1_000_000
            except Exception as exc:
                # Allow or refuse from memory. An outage of the cache should not stop every
                # app, and with one server the limit still holds.
                self._use_memory(type(exc).__name__)
        return self._take_from_memory(key, now, interval, burst) / 1_000_000

    def _take_from_memory(self, key: str, now: int, interval: int, burst: int) -> int:
        """The same calculation as the script."""
        full_at = max(self._memory.get(key, now), now)
        wait = full_at + interval - burst * interval - now
        if wait > 0:
            return wait
        self._memory[key] = full_at + interval
        return 0

    def _use_memory(self, reason: str) -> None:
        self._redis_works = False
        if self._recheck is None or self._recheck.done():
            log.warning("rate_limits_in_memory", reason=reason)
            self._recheck = asyncio.create_task(self._wait_for_redis())

    async def _wait_for_redis(self) -> None:
        """Check from the background, so no request ever waits to find out that it is down."""
        while True:
            await asyncio.sleep(_RECHECK_SECONDS)
            if await self._ping():
                self._redis_works = True
                self._memory.clear()
                log.info("rate_limits_in_redis")
                return

    async def _ping(self) -> bool:
        try:
            async with asyncio.timeout(2):
                await self._redis.ping()  # Not billed by Upstash.
        except Exception:
            return False
        return True
