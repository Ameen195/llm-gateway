import asyncio
import random
import time
import uuid
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis

from app.services import rate_limit
from app.services.rate_limit import SCRIPT, RateLimiter
from tests.conftest import REDIS_URL


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def key() -> str:
    return f"test-{uuid.uuid4().hex}"


@pytest.fixture
async def limiter(clock: Clock) -> AsyncIterator[RateLimiter]:
    redis = Redis.from_url(REDIS_URL)
    limiter = RateLimiter(redis, timeout_seconds=2, clock=clock)
    await limiter.start()
    assert limiter._redis_works
    yield limiter
    assert limiter._redis_works  # It never fell back to memory by accident.
    await limiter.stop()
    await redis.aclose()


async def test_burst_then_a_steady_rate(limiter: RateLimiter, clock: Clock, key: str) -> None:
    # 60 a minute: 10 at once, then 1 a second.
    assert [await limiter.take(key, 60) for _ in range(10)] == [0] * 10
    assert await limiter.take(key, 60) == pytest.approx(1)
    clock.now += 0.4
    assert await limiter.take(key, 60) == pytest.approx(0.6, abs=0.001)
    clock.now += 0.601
    assert await limiter.take(key, 60) == 0
    assert await limiter.take(key, 60) > 0
    clock.now += 3600
    assert [await limiter.take(key, 60) for _ in range(11)].count(0) == 10


async def test_simultaneous_requests_cannot_exceed_the_limit(
    limiter: RateLimiter, key: str
) -> None:
    waits = await asyncio.gather(*(limiter.take(key, 60) for _ in range(100)))
    assert waits.count(0) == 10


async def test_a_minute_of_constant_requests_stays_within_the_limit(
    limiter: RateLimiter, clock: Clock, key: str
) -> None:
    allowed = 0
    for _ in range(600):
        allowed += await limiter.take(key, 60) == 0
        clock.now += 0.1
    assert 60 <= allowed <= 70  # 60 for the minute, and the burst it started with.


async def test_keys_have_separate_limits(limiter: RateLimiter, key: str) -> None:
    for _ in range(11):
        await limiter.take(key, 60)
    assert await limiter.take(key, 60) > 0
    assert await limiter.take(f"{key}-other", 60) == 0


@pytest.mark.parametrize(("per_minute", "burst"), [(1, 1), (6, 1), (60, 10), (1_000_000, 166_666)])
async def test_extreme_limits(limiter: RateLimiter, key: str, per_minute: int, burst: int) -> None:
    attempts = min(burst, 50) + 1
    waits = [await limiter.take(key, per_minute) for _ in range(attempts)]
    assert waits[:-1] == [0] * (attempts - 1)
    assert (waits[-1] > 0) is (burst < 50)


async def test_memory_gives_the_same_answers_as_redis(
    limiter: RateLimiter, clock: Clock, key: str
) -> None:
    generator = random.Random(7)  # noqa: S311
    interval, burst = 1_000_000, 10
    for _ in range(300):
        clock.now += generator.choice([0, 0, 0.3, 0.9, 2, 20])
        now = int(clock.now * 1_000_000)
        from_memory = limiter._take_from_memory(key, now, interval, burst) / 1_000_000
        assert await limiter.take(key, 60) == pytest.approx(from_memory, abs=1e-6)


def test_the_script_uses_two_commands() -> None:
    """Upstash bills each one, plus one for the script. The README's numbers rely on it."""
    assert SCRIPT.count("redis.call(") == 2


async def test_redis_down_limits_in_memory_and_goes_back(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rate_limit, "_RECHECK_SECONDS", 0.05)
    down = Redis.from_url("redis://127.0.0.1:1/0")
    limiter = RateLimiter(down, timeout_seconds=0.1)
    await limiter.start()
    waits = await asyncio.gather(*(limiter.take(key, 60) for _ in range(100)))
    assert waits.count(0) == 10  # Still limited.

    limiter._redis = Redis.from_url(REDIS_URL)
    limiter._script = limiter._redis.register_script(SCRIPT)
    async with asyncio.timeout(3):
        while not limiter._redis_works:
            await asyncio.sleep(0.02)
    assert await limiter.take(key, 60) == 0
    assert await limiter._redis.exists(f"rate:{key}")
    await limiter.stop()
    await limiter._redis.aclose()
    await down.aclose()


async def test_a_slow_redis_delays_only_one_request(silent_port: int, key: str) -> None:
    redis = Redis.from_url(f"redis://127.0.0.1:{silent_port}/0")
    limiter = RateLimiter(redis, timeout_seconds=0.1)
    limiter._redis_works = True  # It worked a moment ago.
    started = time.perf_counter()
    assert await limiter.take(key, 60) == 0
    assert 0.08 < time.perf_counter() - started < 0.4
    started = time.perf_counter()
    for _ in range(5):
        assert await limiter.take(key, 60) == 0
    assert time.perf_counter() - started < 0.05
    await limiter.stop()
    await redis.aclose()
