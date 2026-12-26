"""What ends up in request_logs for each way a request can go."""

import asyncio
import json
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.cli import main as cli
from app.core.auth import revoke_key, set_text_storage
from tests.conftest import REDIS_URL, Gateway, create_key, running_gateway

ReadLogs = Callable[[], list[dict[str, Any]]]

# The test price list: 1.00 input, 0.10 cached input, 4.00 output. The fake provider reports 3
# prompt and 2 output tokens: 3 x 1.00 + 2 x 4.00 = 11.
USUAL_COST = Decimal("0.000011")


def ask(model: str, content: Any = "one two three", **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": content}], **options}


async def send(gateway: Gateway, body: Any, **options: Any) -> httpx.Response:
    async with gateway.http() as client:
        return await client.post("/v1/chat/completions", json=body, **options)


async def leave_after(gateway: Gateway, body: dict[str, Any], chunks: int) -> None:
    async with (
        gateway.http() as client,
        client.stream("POST", "/v1/chat/completions", json={**body, "stream": True}) as response,
    ):
        lines = response.aiter_lines()
        while chunks:
            if (await anext(lines)).startswith("data:"):
                chunks -= 1


# --- Requests that work --------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_successful_request(gateway: Gateway, stream: bool) -> None:
    response = await send(gateway, ask("groq/ok", stream=stream))
    [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("ok", 200, None)
    assert (row.requested_model, row.provider, row.provider_model) == ("groq/ok", "groq", "ok")
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (3, 2, False)
    assert row.cached_tokens is None
    assert isinstance(row.cost_usd, Decimal)
    assert row.cost_usd == USUAL_COST
    [attempt] = await gateway.attempts()
    assert (row.attempts, attempt.number, attempt.status) == (1, 1, "ok")
    assert (attempt.provider, attempt.provider_model, attempt.waited_ms) == ("groq", "ok", 0)
    assert (attempt.prompt_tokens, attempt.output_tokens) == (3, 2)
    assert attempt.cost_usd == USUAL_COST
    assert attempt.price_id is not None
    assert row.streamed is stream
    assert row.request_id == response.headers["X-Request-ID"]
    assert (row.first_token_ms is not None) is stream
    assert 0 <= (row.first_token_ms or 0) <= row.latency_ms < 5000


async def test_thinking_tokens_are_part_of_the_cost(gateway: Gateway) -> None:
    await send(gateway, ask("gemini/thinks-out-of-sight"))
    [row] = await gateway.logs()
    assert (row.prompt_tokens, row.output_tokens) == (82, 237)
    # 82 x 1.00 + 237 x 4.00 = 1030.
    assert row.cost_usd == Decimal("0.00103")


async def test_free_mock_costs_zero_but_an_unknown_price_is_null(
    gateway: Gateway, read_logs: ReadLogs
) -> None:
    await send(gateway, ask("mock/echo"))
    await send(gateway, ask("gemini/unpriced"))
    free, unknown = await gateway.logs()
    assert free.cost_usd == 0
    assert unknown.cost_usd is None
    assert [attempt.price_id is None for attempt in await gateway.attempts()] == [False, True]
    assert unknown.prompt_tokens == 3  # Still there, to work out the cost later.
    [warning] = [line for line in read_logs() if line["event"] == "price_missing"]
    assert warning["model"] == "unpriced"


async def test_a_later_price_does_not_change_an_old_request(gateway: Gateway) -> None:
    await send(gateway, ask("groq/usage-on-last-chunk"))
    [before] = await gateway.logs()
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO model_prices (provider, model, effective_from, input_price,"
                " output_price, source, checked_on) VALUES ('groq', 'usage-on-last-chunk',"
                " (now() AT TIME ZONE 'UTC')::date, 100, 100, 'test', now())"
            )
        )
    await send(gateway, ask("groq/usage-on-last-chunk"))
    old, new = await gateway.logs()
    assert old == before
    assert old.cost_usd == USUAL_COST
    assert new.cost_usd == Decimal("0.0005")  # 3 x 100 + 2 x 100 = 500.
    first, second = await gateway.attempts()
    assert first.price_id != second.price_id


@pytest.mark.parametrize("stream", [False, True])
async def test_missing_usage_is_estimated(gateway: Gateway, stream: bool) -> None:
    await send(gateway, ask("groq/no-usage", stream=stream))
    [row] = await gateway.logs()
    # "one two three" is 13 bytes and "Hello there" is 11: 4 and 3 tokens. 4 + 3 x 4 = 16.
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (4, 3, True)
    assert row.cost_usd == Decimal("0.000016")


# --- Requests that fail --------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("model", "status", "code"),
    [
        ("gemini/429", 429, "provider_rate_limited"),
        ("gemini/500", 502, "provider_unavailable"),
        ("gemini/400", 400, "provider_bad_request"),
        ("gemini/401", 502, "provider_rejected"),
    ],
)
async def test_a_refused_request_costs_nothing(
    gateway: Gateway, model: str, status: int, code: str, stream: bool
) -> None:
    await send(gateway, ask(model, stream=stream))
    [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("error", status, code)
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (0, 0, False)
    assert row.cost_usd == 0
    assert row.provider == "gemini"


@pytest.mark.parametrize("model", ["cut-off", "drops-connection", "error-event"])
async def test_a_broken_stream_is_estimated_and_never_free(gateway: Gateway, model: str) -> None:
    await send(gateway, ask(f"gemini/{model}", stream=True))
    [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("error", 200, "provider_unavailable")
    # 13 bytes of prompt and "Hello": 4 and 2 tokens. 4 + 2 x 4 = 12.
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (4, 2, True)
    assert row.cost_usd == Decimal("0.000012")


@pytest.mark.parametrize("stream", [False, True])
async def test_our_own_timeout_is_estimated_because_the_provider_may_have_worked(
    migrated_database: str, stream: bool
) -> None:
    async with running_gateway(
        migrated_database,
        provider_first_chunk_timeout_seconds=0.3,
        provider_response_timeout_seconds=0.3,
    ) as gateway:
        await send(gateway, ask("gemini/silent", stream=stream))
        [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("error", 504, "provider_timeout")
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (4, 0, True)
    assert row.cost_usd == Decimal("0.000004")


async def test_unknown_model_is_logged_with_a_short_name(gateway: Gateway) -> None:
    await send(gateway, ask("x\x00" + "y" * 5_000))
    [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("error", 404, "model_not_found")
    assert row.requested_model == "x\ufffd" + "y" * 198
    assert (row.provider, row.cost_usd) == (None, 0)


async def test_invalid_request_with_a_valid_key_is_logged(gateway: Gateway) -> None:
    await send(gateway, {"model": "m" * 5_000, "messages": "private", "stream": True})
    await send(gateway, ["not an object"])
    first, second = await gateway.logs()
    assert (first.status, first.http_status, first.error_code) == ("error", 400, "invalid_request")
    assert first.requested_model == "m" * 200
    assert first.streamed
    assert second.requested_model == ""


async def test_half_an_emoji_does_not_break_the_request(gateway: Gateway) -> None:
    """JSON allows a lone surrogate, but it cannot be encoded as UTF-8."""
    body = b'{"model":"gemini/ok","messages":[{"role":"user","content":"\\ud83d"}]}'
    async with gateway.http() as client:
        headers = {"Content-Type": "application/json"}
        response = await client.post("/v1/chat/completions", content=body, headers=headers)
        nan = body.replace(b'"messages"', b'"temperature":NaN,"messages"')
        refused = await client.post("/v1/chat/completions", content=nan, headers=headers)
    assert response.status_code == 200
    assert gateway.upstream.requests[0]["messages"][0]["content"] == "\ud83d"
    assert refused.status_code == 400
    assert [row.http_status for row in await gateway.logs()] == [200, 400]


# --- Clients that leave --------------------------------------------------------------------


async def test_leaving_mid_stream_is_estimated_and_never_free(gateway: Gateway) -> None:
    await leave_after(gateway, ask("gemini/stalls"), chunks=1)
    [row] = await gateway.logs()
    assert (row.status, row.http_status, row.error_code) == ("cancelled", 200, None)
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (4, 2, True)
    assert row.cost_usd == Decimal("0.000012")
    assert row.first_token_ms is not None


async def test_running_counts_beat_a_guess_and_include_hidden_thinking(gateway: Gateway) -> None:
    await leave_after(gateway, ask("gemini/thinks-out-of-sight"), chunks=2)
    [row] = await gateway.logs()
    assert (row.status, row.tokens_estimated) == ("cancelled", True)
    assert (row.prompt_tokens, row.output_tokens) == (82, 237)
    assert row.cost_usd == Decimal("0.00103")


@pytest.mark.parametrize("stream", [False, True])
async def test_leaving_before_the_first_chunk_still_costs_the_prompt(
    gateway: Gateway, stream: bool
) -> None:
    with pytest.raises(httpx.ReadTimeout):
        await send(gateway, ask("gemini/silent", stream=stream), timeout=0.3)
    await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)
    [row] = await gateway.logs()
    assert (row.status, row.http_status) == ("cancelled", 499)
    assert (row.prompt_tokens, row.output_tokens, row.tokens_estimated) == (4, 0, True)
    assert row.cost_usd == Decimal("0.000004")


async def test_a_cancelled_image_request_does_not_count_the_image_as_text(
    gateway: Gateway,
) -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 400_000}}
    content = [{"type": "text", "text": "one two three"}, image]
    await leave_after(gateway, ask("gemini/stalls", content), chunks=1)
    [row] = await gateway.logs()
    assert row.prompt_tokens == 4  # The image alone would have looked like 100,000.


async def test_streams_open_at_shutdown_are_logged(migrated_database: str) -> None:
    async with running_gateway(migrated_database) as gateway:
        client = gateway.http()
        request = client.build_request(
            "POST", "/v1/chat/completions", json=ask("gemini/stalls", stream=True)
        )
        response = await client.send(request, stream=True)
        await anext(response.aiter_lines())
        key = gateway.key
    await client.aclose()
    engine = create_async_engine(migrated_database)
    async with engine.connect() as connection:
        query = text(
            "SELECT status, cost_usd FROM request_logs JOIN api_keys ON api_keys.id = api_key_id"
            " WHERE prefix = :prefix"
        )
        rows = [tuple(row) for row in await connection.execute(query, {"prefix": key[:11]})]
    await engine.dispose()
    assert rows == [("cancelled", Decimal("0.000012"))]


# --- Strangers -----------------------------------------------------------------------------


async def test_requests_without_a_valid_key_add_no_rows(private_database: str) -> None:
    async with running_gateway(private_database) as gateway:
        engine = gateway.app.state.engine
        revoked = await create_key(engine, "revoked")
        await revoke_key(engine, revoked[:11])
        async with httpx.AsyncClient(base_url=gateway.url) as client:
            for key in ("", "nonsense", "gw_" + "a" * 43, revoked):
                for body in (ask("mock/echo"), {"model": 1}, ["junk"]):
                    headers = {"Authorization": f"Bearer {key}".strip()}
                    response = await client.post("/v1/chat/completions", json=body, headers=headers)
                    assert response.status_code == 401
            await client.post("/v1/chat/completions", content=b"{not json")
            await client.post("/v1/chat/completions", content=b"x" * 1_000_001)
        await send(gateway, ask("mock/echo"))
        assert len(await gateway.logs()) == 1
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM request_logs")) == 1


# --- Logging problems never reach the client -------------------------------------------------


@pytest.mark.parametrize("problem", ["refused", "hangs", "bug", "full"])
async def test_replies_are_normal_and_fast_when_logging_is_broken(
    gateway: Gateway, problem: str, silent_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = gateway.app.state.log_writer
    port = 1 if problem == "refused" else silent_port
    broken = create_async_engine(f"postgresql+asyncpg://u:p@127.0.0.1:{port}/x")
    if problem == "bug":
        monkeypatch.setattr("app.services.request_log.read_usage", lambda _: 1 / 0)
        monkeypatch.setattr("app.services.request_log.estimate_tokens", lambda _: 1 / 0)
    elif problem == "full":
        writer._max_entries = 0
    else:
        writer._engine = broken

    started = time.perf_counter()
    for stream in (False, True, False, True):
        response = await send(gateway, ask("groq/ok", stream=stream))
        assert response.status_code == 200
        assert "Hello" in response.text
        assert "error" not in response.text
    assert time.perf_counter() - started < 1.5

    # Let the app shut down normally.
    writer._task.cancel()
    await asyncio.gather(writer._task, return_exceptions=True)
    writer._engine = gateway.app.state.engine
    writer.start()
    await broken.dispose()


# --- Prompt and reply text -----------------------------------------------------------------

PHRASE = "zebra-umbrella-7391"


async def places_containing(engine: AsyncEngine, phrase: str) -> list[str]:
    """Search every column of every table, so a new table cannot escape the check."""
    async with engine.connect() as connection:
        tables = (
            await connection.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        ).all()
        assert "request_logs" in tables
        found = []
        for table in tables:
            query = text(f'SELECT count(*) FROM "{table}" t WHERE t::text LIKE :phrase')
            if await connection.scalar(query, {"phrase": f"%{phrase}%"}):
                found.append(table)
    return found


async def exercise(gateway: Gateway) -> None:
    """Send the phrase down every path that could store or log it."""
    for stream in (False, True):
        # The mock repeats the prompt, so the phrase is in the reply too.
        assert PHRASE in (await send(gateway, ask("mock/echo", PHRASE, stream=stream))).text
        for model in ("gemini/400", "gemini/500", "gemini/cut-off", "mock/stream-error"):
            await send(gateway, ask(model, PHRASE, stream=stream))
    await send(gateway, {"model": "mock/echo", "messages": PHRASE})
    await leave_after(gateway, ask("gemini/stalls", PHRASE), chunks=1)


async def test_text_is_not_stored_by_default(private_database: str, read_logs: ReadLogs) -> None:
    async with running_gateway(private_database) as gateway:
        await exercise(gateway)
        assert len(await gateway.logs()) == 12
        assert await places_containing(gateway.app.state.engine, PHRASE) == []
        assert PHRASE not in json.dumps(read_logs())


async def test_text_is_stored_only_for_the_project_that_asked(
    private_database: str, read_logs: ReadLogs
) -> None:
    async with running_gateway(private_database) as gateway:
        engine = gateway.app.state.engine
        other_key = await create_key(engine, "opted-in")
        assert await set_text_storage(engine, "opted-in", True)
        await exercise(gateway)  # This project did not opt in.
        assert await places_containing(engine, PHRASE) == []

        gateway.key = other_key
        await send(gateway, ask("mock/echo", PHRASE, stream=True))
        await gateway.logs()
        assert await places_containing(engine, PHRASE) == ["request_texts"]
        async with engine.connect() as connection:
            query = text("SELECT prompt, reply FROM request_texts")
            assert [tuple(row) for row in await connection.execute(query)] == [
                (f"user: {PHRASE}", PHRASE)
            ]
        assert PHRASE not in json.dumps(read_logs())

        assert await set_text_storage(engine, "opted-in", False)
        await send(gateway, ask("mock/echo", "after opting out"))
        await gateway.logs()
        assert await places_containing(engine, "after opting out") == []


async def test_stored_text_is_shortened_and_leaves_out_images(private_database: str) -> None:
    async with running_gateway(private_database) as gateway:
        engine = gateway.app.state.engine
        gateway.key = await create_key(engine, "opted-in")
        await set_text_storage(engine, "opted-in", True)
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJDREVG"}}
        picture = [{"type": "text", "text": "look"}, image]
        await send(gateway, ask("groq/ok", picture))
        await send(gateway, ask("mock/echo", "x\x00" + "y" * 50_000))
        await gateway.logs()
        async with engine.connect() as connection:
            query = text("SELECT prompt, reply FROM request_texts ORDER BY request_log_id")
            first, second = [tuple(row) for row in await connection.execute(query)]
    assert first == ("user: look", "Hello there")
    assert (len(second[0]), len(second[1])) == (20_000, 20_000)
    assert second[1].startswith("x\ufffdy")


async def test_cli_turns_text_storage_on_and_off(
    gateway: Gateway, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    await create_key(gateway.app.state.engine, "cli-text")
    query = text("SELECT store_text FROM projects WHERE name = 'cli-text'")
    for state in ("on", "off"):
        assert await cli(["store-text", "--project", "cli-text", state]) == 0
        async with gateway.app.state.engine.connect() as connection:
            assert await connection.scalar(query) is (state == "on")
    assert await cli(["store-text", "--project", "nobody", "on"]) == 1
    assert await cli(["sync-prices"]) == 0
