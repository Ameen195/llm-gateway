"""How much of Groq's quota evaluations may use."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.providers.catalog import QuotaConfig, load_catalog
from app.services.quota import DAY, Left, Quotas, _seconds
from tests.conftest import Gateway, running_gateway
from tests.test_request_logging import ask, send

QUOTA = QuotaConfig(
    requests_per_minute=10, requests_per_day=100, tokens_per_minute=8_000, tokens_per_day=200_000
)


@pytest.fixture
async def groq(private_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(private_database, quota=QUOTA) as gateway:
        yield gateway


async def wait(quotas: Quotas, tokens: int, provider: str = "groq") -> float:
    async with quotas.reserve(provider, "ok", tokens) as seconds:
        return seconds


def headers(**changes: str) -> dict[str, str]:
    usual = {
        "limit-requests": "100",
        "remaining-requests": "90",
        "reset-requests": "2h",
        "limit-tokens": "8000",
        "remaining-tokens": "7000",
        "reset-tokens": "7.66s",
    }
    return {
        f"x-ratelimit-{name}": value
        for name, value in {**usual, **{k.replace("_", "-"): v for k, v in changes.items()}}.items()
    }


def test_the_catalog_has_groqs_limits() -> None:
    assert load_catalog().groq.quota == QUOTA


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("2m59.56s", 179.56),
        ("7.66s", 7.66),
        ("120ms", 0.12),
        ("1h2m3s", 3723),
        ("1d", DAY),
        ("", None),
        ("soon", None),
    ],
)
def test_reset_times(text: str, seconds: float | None) -> None:
    assert _seconds(text) == (None if seconds is None else pytest.approx(seconds))


async def test_a_share_stays_free_for_normal_requests(groq: Gateway) -> None:
    quotas: Quotas = groq.app.state.quotas
    left = await quotas.left("groq", "ok")
    assert left is not None
    assert (left.requests_minute, left.requests_day) == (7, 70)
    assert (left.tokens_minute, left.tokens_day) == (5_600, 140_000)
    assert await quotas.left("gemini", "ok") is None
    assert await wait(quotas, 10**9, provider="gemini") == 0


async def test_normal_requests_count_too(groq: Gateway) -> None:
    for _ in range(3):
        await send(groq, ask("groq/ok"))
    await send(groq, ask("groq/unique"))
    await send(groq, ask("gemini/ok"))
    await groq.logs()
    left = await groq.app.state.quotas.left("groq", "ok")
    assert (left.requests_minute, left.requests_day) == (4, 67)
    assert (left.tokens_minute, left.tokens_day) == (5_600 - 15, 140_000 - 15)


async def test_what_groq_says_is_left_counts(groq: Gateway) -> None:
    """Requests per day and tokens per minute. Someone else may be using the same account."""
    groq.upstream.headers = headers(remaining_requests="35", remaining_tokens="3000")
    await send(groq, ask("groq/ok"))
    await groq.logs()
    quotas: Quotas = groq.app.state.quotas
    left = await quotas.left("groq", "ok")
    assert left is not None
    assert (left.requests_day, left.tokens_minute) == (5, 600)
    # The other two are not in the headers, so they come from our own log.
    assert (left.requests_minute, left.tokens_day) == (6, 140_000 - 5)
    assert 7_100 < left.day_resets_in <= 7_200


async def test_old_and_strange_headers_are_ignored(groq: Gateway) -> None:
    quotas: Quotas = groq.app.state.quotas
    quotas.observe("groq", "ok", headers(remaining_requests="0", reset_requests="0s"))
    quotas.observe("groq", "ok", headers(remaining_requests="-1", remaining_tokens="lots"))
    quotas.observe("groq", "ok", {})
    left = await quotas.left("groq", "ok")
    assert left is not None
    assert left.requests_day == 70


@pytest.mark.parametrize(
    ("reported", "tokens", "seconds"),
    [
        ({}, 1_000, 0),
        ({}, 5_601, 5),  # a minute's tokens
        ({"remaining_tokens": "2500"}, 101, 5),
        ({"remaining_requests": "30"}, 1, 3_600),  # the day's requests, back in 2 hours
        ({"remaining_requests": "30", "reset_requests": "20m"}, 1, 1_200),
        ({"remaining_requests": "30", "reset_requests": "2s"}, 1, 60),
    ],
)
async def test_how_long_to_wait(
    groq: Gateway, reported: dict[str, str], tokens: int, seconds: float
) -> None:
    quotas: Quotas = groq.app.state.quotas
    quotas.observe("groq", "ok", headers(**reported))
    assert await wait(quotas, tokens) == pytest.approx(seconds, abs=1)


async def test_calls_in_progress_count(groq: Gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.quota._UNTIL_LOGGED", 0.1)
    quotas: Quotas = groq.app.state.quotas
    async with quotas.reserve("groq", "ok", 5_000) as allowed:
        assert allowed == 0
        assert await wait(quotas, 601) == 5
        assert await wait(quotas, 600) == 0
    assert await wait(quotas, 601) == 5  # It may not be in the log yet.
    await asyncio.sleep(0.2)
    assert await wait(quotas, 5_600) == 0


async def test_simultaneous_calls_cannot_reserve_the_same_tokens(
    groq: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    quotas: Quotas = groq.app.state.quotas
    look, everyone = quotas.left, asyncio.Barrier(5)

    async def together(provider: str, model: str) -> Left | None:
        left = await look(provider, model)
        await everyone.wait()  # All five have now seen the same numbers.
        return left

    monkeypatch.setattr(quotas, "left", together)

    async def call() -> float:
        async with quotas.reserve("groq", "ok", 3_000) as wait:
            await asyncio.sleep(0.05)
            return wait

    assert sorted(await asyncio.gather(*(call() for _ in range(5)))) == [0, 5, 5, 5, 5]


async def test_the_days_tokens_are_checked_every_hour_at_most(groq: Gateway) -> None:
    quotas: Any = groq.app.state.quotas
    quotas._limits = {"groq": QUOTA.model_copy(update={"tokens_per_day": 1_000})}
    assert await wait(quotas, 701) == 3_600
