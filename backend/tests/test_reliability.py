"""Retries, fallbacks, deadlines and circuit breakers, over real connections."""

import asyncio
import json
import time
from decimal import Decimal
from typing import Any

import httpx
import openai
import pytest

from app.core.config import Settings
from app.services.breaker import CircuitBreaker
from tests.conftest import GROQ_KEY, Gateway, make_settings, running_gateway

BOTH = pytest.mark.parametrize("stream", [False, True])


def ask(model: str, **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": "one two three"}], **options}


async def send(gateway: Gateway, model: str, **options: Any) -> httpx.Response:
    async with gateway.http() as client:
        return await client.post("/v1/chat/completions", json=ask(model, **options))


def called(gateway: Gateway) -> list[str]:
    """The models that were really called, in order, as provider/model."""
    providers = [
        "groq" if key.endswith(GROQ_KEY) else "gemini" for key in gateway.upstream.authorization
    ]
    models = [request["model"] for request in gateway.upstream.requests]
    return [f"{provider}/{model}" for provider, model in zip(providers, models, strict=True)]


def events(response: httpx.Response) -> list[dict[str, Any]]:
    lines = [line for line in response.text.splitlines() if line.startswith("data: {")]
    return [json.loads(line.removeprefix("data: ")) for line in lines]


# --- Retries -------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("problem", ["500", "503-html", "429-bare", "429-soon", "empty"])
async def test_a_temporary_error_is_retried_once(
    gateway: Gateway, problem: str, stream: bool
) -> None:
    gateway.upstream.plan["ok"] = [problem]
    response = await send(gateway, "gemini/ok", stream=stream)
    assert response.status_code == 200
    assert response.headers["X-Gateway-Attempts"] == "2"
    assert called(gateway) == ["gemini/ok", "gemini/ok"]
    first, second = await gateway.attempts()
    assert (first.status, second.status) == ("error", "ok")
    assert (first.number, second.number) == (1, 2)
    assert (first.waited_ms, second.waited_ms > 0) == (0, True)
    if problem == "429-soon":
        assert second.waited_ms == 200  # The provider asked for this.
    [row] = await gateway.logs()
    assert (row.status, row.attempts) == ("ok", 2)


@BOTH
@pytest.mark.parametrize(
    ("model", "calls"),
    [("500", 2), ("429-bare", 2), ("429", 1), ("400", 1), ("401", 1), ("404", 1)],
)
async def test_what_is_retried_when_there_is_no_fallback(
    gateway: Gateway, model: str, calls: int, stream: bool
) -> None:
    """The plain 429 asks us to wait 7 seconds, which is longer than we are willing to."""
    response = await send(gateway, f"gemini/{model}", stream=stream)
    assert response.status_code >= 400
    assert len(called(gateway)) == calls
    assert response.headers["x-should-retry"] == "false"
    if model == "429":
        assert response.headers["Retry-After"] == "7"  # The app can decide for itself.


async def test_a_timeout_is_not_retried(migrated_database: str) -> None:
    async with running_gateway(migrated_database, provider_response_timeout_seconds=0.3) as gateway:
        assert (await send(gateway, "gemini/silent")).status_code == 504
        assert len(called(gateway)) == 1


# --- Fallback ------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize(
    ("model", "calls"), [("500", 2), ("429", 1), ("401", 1), ("404", 1), ("not-json", 2)]
)
async def test_fallback_answers_and_the_app_can_see_it(
    gateway: Gateway, model: str, calls: int, stream: bool
) -> None:
    await gateway.fall_back(**{model: ["groq/ok"]})
    response = await send(gateway, f"gemini/{model}", stream=stream)
    assert response.status_code == 200
    assert called(gateway) == [f"gemini/{model}"] * calls + ["groq/ok"]
    assert response.headers["X-Gateway-Model"] == "groq/ok"
    assert response.headers["X-Gateway-Attempts"] == str(calls + 1)
    bodies = events(response) if stream else [response.json()]
    assert {body["model"] for body in bodies} == {"groq/ok"}

    [row] = await gateway.logs()
    assert (row.status, row.attempts) == ("ok", calls + 1)
    assert row.requested_model == f"gemini/{model}"
    assert (row.provider, row.provider_model) == ("groq", "ok")


async def test_the_sdk_shows_which_model_answered(gateway: Gateway) -> None:
    await gateway.fall_back(**{"500": ["groq/ok"]})
    async with gateway.sdk() as client:
        reply = await client.chat.completions.create(
            model="gemini/500", messages=[{"role": "user", "content": "hi"}]
        )
    assert reply.model == "groq/ok"


async def test_no_fallback_unless_the_project_asked(gateway: Gateway) -> None:
    response = await send(gateway, "gemini/500")
    assert response.status_code == 502
    assert set(called(gateway)) == {"gemini/500"}


async def test_a_bad_request_is_not_sent_to_another_model(gateway: Gateway) -> None:
    await gateway.fall_back(**{"400": ["groq/ok"]})
    assert (await send(gateway, "gemini/400")).status_code == 400
    assert called(gateway) == ["gemini/400"]


async def test_the_first_error_is_reported_if_nothing_works(gateway: Gateway) -> None:
    await gateway.fall_back(**{"429": ["groq/400", "groq/401"]})
    response = await send(gateway, "gemini/429")
    assert (response.status_code, response.headers["Retry-After"]) == (429, "7")
    assert called(gateway) == ["gemini/429", "groq/400", "groq/401"]


@BOTH
async def test_never_more_than_four_calls(gateway: Gateway, stream: bool) -> None:
    await gateway.fall_back(**{"500": ["groq/500", "groq/ok"]})
    assert (await send(gateway, "gemini/500", stream=stream)).status_code == 502
    assert called(gateway) == ["gemini/500", "gemini/500", "groq/500", "groq/500"]


@pytest.mark.parametrize("model", ["cut-off", "drops-connection", "error-event"])
async def test_no_retry_or_fallback_after_the_first_chunk(gateway: Gateway, model: str) -> None:
    await gateway.fall_back(**{model: ["groq/ok"]})
    response = await send(gateway, f"gemini/{model}", stream=True)
    received = events(response)
    assert received[0]["choices"][0]["delta"]["content"] == "Hello"
    assert received[-1]["error"]["code"] == "provider_unavailable"
    assert response.headers["X-Gateway-Model"] == f"gemini/{model}"
    assert called(gateway) == [f"gemini/{model}"]


async def test_a_fallback_that_no_longer_exists_is_ignored(gateway: Gateway) -> None:
    await gateway.fall_back(**{"500": ["groq/retired", "gemini/500", "groq/ok"]})
    assert (await send(gateway, "gemini/500")).headers["X-Gateway-Model"] == "groq/ok"


# --- The SDK's own retries -----------------------------------------------------------------


async def test_sdk_retries_do_not_multiply_provider_calls(gateway: Gateway) -> None:
    """With its default settings the SDK would try 3 times, making 12 calls out of our 4."""
    await gateway.fall_back(**{"500": ["groq/500"]})
    async with openai.AsyncOpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.key) as client:
        assert client.max_retries == 2
        with pytest.raises(openai.InternalServerError):
            await client.chat.completions.create(
                model="gemini/500", messages=[{"role": "user", "content": "hi"}]
            )
    assert len(called(gateway)) == 4


async def test_the_sdk_may_retry_our_own_rate_limit(gateway: Gateway) -> None:
    await gateway.change("api_keys", requests_per_minute=60)
    async with gateway.http() as client:
        # At once: one after the other, a busy machine can take so long that the limit refills.
        burst = await asyncio.gather(*(client.get("/v1/models") for _ in range(11)))
    [refused] = [response for response in burst if response.status_code != 200]
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limit_exceeded"
    assert refused.headers["Retry-After"] == "1"
    assert "x-should-retry" not in refused.headers

    async with openai.AsyncOpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.key) as sdk:
        await sdk.chat.completions.create(
            model="mock/echo", messages=[{"role": "user", "content": "hi"}]
        )
    # Refusals are not stored. An app in a loop could fill the database with them.
    assert len(await gateway.logs()) == 1


# --- Time ----------------------------------------------------------------------------------


def scaled(factor: float) -> dict[str, float]:
    """The real default limits, all shorter by the same factor, so that their ratio is tested."""
    defaults: Settings = make_settings()
    names = [
        "provider_response_timeout_seconds",
        "provider_response_timeout_with_fallback_seconds",
        "provider_first_chunk_timeout_seconds",
        "provider_chunk_gap_timeout_seconds",
        "request_deadline_seconds",
    ]
    return {name: getattr(defaults, name) * factor for name in names}


@BOTH
async def test_a_model_that_hangs_leaves_time_for_the_fallback(
    migrated_database: str, stream: bool
) -> None:
    async with running_gateway(migrated_database, **scaled(1 / 150)) as gateway:
        await gateway.fall_back(silent=["groq/ok"])
        started = time.perf_counter()
        response = await send(gateway, "gemini/silent", stream=stream)
        elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert response.headers["X-Gateway-Model"] == "groq/ok"
        assert 0.35 < elapsed < 0.8  # 60 seconds out of 120, scaled down.
        first, second = await gateway.attempts()
        assert (first.error_code, second.status) == ("provider_timeout", "ok")


async def test_without_a_fallback_a_reply_gets_all_the_time(migrated_database: str) -> None:
    async with running_gateway(migrated_database, **scaled(1 / 150)) as gateway:
        started = time.perf_counter()
        assert (await send(gateway, "gemini/silent")).status_code == 504
        assert 0.75 < time.perf_counter() - started < 1.3


async def test_the_deadline_covers_all_attempts(migrated_database: str) -> None:
    async with running_gateway(migrated_database, **scaled(1 / 150)) as gateway:
        await gateway.fall_back(silent=["groq/silent", "groq/ok"])
        started = time.perf_counter()
        assert (await send(gateway, "gemini/silent")).status_code == 504
        assert time.perf_counter() - started < 1.3
        assert called(gateway) == ["gemini/silent", "groq/silent"]


# --- What failed attempts cost ---------------------------------------------------------------


async def test_a_timeout_before_a_fallback_costs_the_sum_of_both(migrated_database: str) -> None:
    async with running_gateway(migrated_database, **scaled(1 / 300)) as gateway:
        await gateway.fall_back(silent=["groq/ok"])
        await send(gateway, "gemini/silent")
        timed_out, answered = await gateway.attempts()
        [row] = await gateway.logs()
    # "one two three" is 13 bytes, so 4 tokens at 1.00. The answer is the usual 3 x 1 + 2 x 4.
    assert (timed_out.cost_usd, answered.cost_usd) == (Decimal("0.000004"), Decimal("0.000011"))
    assert row.cost_usd == Decimal("0.000015")
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (7, 2, True)


async def test_refused_attempts_add_nothing(gateway: Gateway) -> None:
    await gateway.fall_back(**{"500": ["groq/ok"]})
    await send(gateway, "gemini/500")
    [row] = await gateway.logs()
    assert (row.attempts, row.cost_usd, row.tokens_estimated) == (3, Decimal("0.000011"), False)


async def test_one_unknown_price_makes_the_total_unknown(migrated_database: str) -> None:
    async with running_gateway(migrated_database, **scaled(1 / 300)) as gateway:
        gateway.upstream.plan["unpriced"] = ["silent"]
        await gateway.fall_back(unpriced=["groq/ok"])
        await send(gateway, "gemini/unpriced")
        [row] = await gateway.logs()
        costs = [attempt.cost_usd for attempt in await gateway.attempts()]
    assert costs == [None, Decimal("0.000011")]
    assert row.cost_usd is None


# --- Circuit breaker -----------------------------------------------------------------------


@pytest.fixture
async def quick(gateway: Gateway) -> Gateway:
    """A gateway whose breaker for gemini/ok tries again after 0.3 seconds instead of 30."""
    gateway.app.state.providers._breakers["gemini/ok"] = CircuitBreaker(open_seconds=0.3)
    return gateway


def breaker_of(gateway: Gateway) -> CircuitBreaker:
    breaker: CircuitBreaker = gateway.app.state.providers._breakers["gemini/ok"]
    return breaker


async def open_the_breaker(gateway: Gateway) -> None:
    gateway.upstream.plan["ok"] = ["500"] * 5
    for _ in range(3):
        await send(gateway, "gemini/ok")
    assert breaker_of(gateway).is_open
    gateway.upstream.plan.clear()
    gateway.upstream.requests.clear()
    gateway.upstream.authorization.clear()


@BOTH
async def test_an_open_breaker_goes_straight_to_the_fallback(quick: Gateway, stream: bool) -> None:
    await open_the_breaker(quick)
    await quick.fall_back(ok=["groq/ok"])
    response = await send(quick, "gemini/ok", stream=stream)
    assert response.headers["X-Gateway-Model"] == "groq/ok"
    assert response.headers["X-Gateway-Attempts"] == "1"
    assert called(quick) == ["groq/ok"]
    skipped, answered = (await quick.attempts())[-2:]
    assert (skipped.status, skipped.error_code, skipped.cost_usd) == ("skipped", "circuit_open", 0)
    assert (answered.status, answered.number) == ("ok", 2)


async def test_an_open_breaker_without_a_fallback_is_a_503(gateway: Gateway) -> None:
    await open_the_breaker(gateway)
    response = await send(gateway, "gemini/ok")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "circuit_open"
    assert 1 <= int(response.headers["Retry-After"]) <= 30
    assert called(gateway) == []
    assert (await send(gateway, "gemini/usage-on-last-chunk")).status_code == 200  # Per model.


@BOTH
async def test_the_breaker_closes_when_the_model_recovers(quick: Gateway, stream: bool) -> None:
    await open_the_breaker(quick)
    await asyncio.sleep(0.35)
    assert (await send(quick, "gemini/ok", stream=stream)).status_code == 200
    assert not breaker_of(quick).is_open


@BOTH
async def test_a_client_leaving_during_the_trial_does_not_block_recovery(
    quick: Gateway, stream: bool
) -> None:
    await open_the_breaker(quick)
    await asyncio.sleep(0.35)
    quick.upstream.plan["ok"] = ["silent"]
    async with quick.http() as client:
        trial = asyncio.create_task(
            client.post("/v1/chat/completions", json=ask("gemini/ok", stream=stream))
        )
        await asyncio.wait_for(quick.upstream.wait_for_requests(1), 2)
        assert (await send(quick, "gemini/ok")).status_code == 503  # One trial at a time.
        trial.cancel()
        await asyncio.gather(trial, return_exceptions=True)
    await asyncio.wait_for(quick.upstream.stream_closed.wait(), 2)
    await asyncio.sleep(0.05)
    assert breaker_of(quick).is_open
    assert (await send(quick, "gemini/ok", stream=stream)).status_code == 200
    assert not breaker_of(quick).is_open


async def test_streams_that_break_halfway_count_as_failures(gateway: Gateway) -> None:
    for _ in range(5):
        await send(gateway, "gemini/cut-off", stream=True)
    assert (await send(gateway, "gemini/cut-off", stream=True)).status_code == 503


@pytest.mark.parametrize("model", ["429", "400", "401"])
async def test_a_model_that_says_no_is_not_broken(gateway: Gateway, model: str) -> None:
    statuses = {(await send(gateway, f"gemini/{model}")).status_code for _ in range(8)}
    assert 503 not in statuses
