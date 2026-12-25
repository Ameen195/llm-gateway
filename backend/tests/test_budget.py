"""Budgets against a real Postgres: reserving, correcting, and everything that can go wrong."""

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import openai
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.cli import main as cli
from app.core.auth import create_key, find_key
from app.providers.base import ChatRequest
from app.services.budget import (
    BudgetExceededError,
    BudgetGuard,
    InvalidLimitError,
    _change_months,
    highest_cost_tokens,
    month_of,
    seconds_until_next_month,
    set_budget,
)
from app.services.log_writer import LogWriter
from app.services.pricing import PriceCache
from app.services.usage import TokenUsage
from tests.conftest import REDIS_URL, Gateway, running_gateway
from tests.test_log_writer import Database, add, attempt, connect

# The test price list: 1.00 input and 4.00 output per million tokens.


def request(**options: Any) -> ChatRequest:
    body = {"model": "gemini/ok", "messages": [{"role": "user", "content": "x" * 600}], **options}
    return ChatRequest.model_validate(body)


def ask(model: str, content: str = "one two three", **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": content}], **options}


async def send(gateway: Gateway, model: str, **options: Any) -> httpx.Response:
    async with gateway.http() as client:
        return await client.post("/v1/chat/completions", json=ask(model, **options))


# --- The estimate --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "output"),
    [
        ({}, 8_192),
        ({"max_tokens": 100}, 100),
        ({"max_completion_tokens": 100}, 100),
        ({"max_tokens": 100, "max_completion_tokens": 300}, 300),
        ({"max_tokens": 300, "max_completion_tokens": 100}, 300),
        ({"max_tokens": None, "max_completion_tokens": 100}, 100),
        ({"max_tokens": 100, "n": 3}, 300),
        ({"n": 2}, 16_384),
        ({"n": None}, 8_192),
    ],
)
def test_highest_output(options: dict[str, Any], output: int) -> None:
    # 600 bytes at one token per 2 bytes, plus 200.
    assert highest_cost_tokens(request(**options)) == TokenUsage(prompt=500, output=output)


def test_images_get_an_allowance_instead_of_their_size() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 500_000}}
    content = [{"type": "text", "text": "x" * 600}, image, image]
    body = {"model": "m", "messages": [{"role": "user", "content": content}]}
    usage = highest_cost_tokens(ChatRequest.model_validate(body))
    assert usage.prompt == 500 + 2 * 2_000


def test_a_long_schema_is_reserved_for() -> None:
    schema = {"type": "json_schema", "json_schema": {"name": "x" * 10_000}}
    without, with_schema = (
        highest_cost_tokens(request()),
        highest_cost_tokens(request(response_format=schema)),
    )
    assert with_schema.prompt - without.prompt > 5_000


@pytest.mark.parametrize("name", ["max_tokens", "max_completion_tokens", "n"])
@pytest.mark.parametrize("value", [0, -5, "100", 1.5, True, 2**40, []])
def test_a_limit_that_makes_no_sense_cannot_dodge_the_budget(name: str, value: Any) -> None:
    with pytest.raises(InvalidLimitError):
        highest_cost_tokens(request(**{name: value}))


@pytest.mark.parametrize(
    ("options", "sent"),
    [
        ({}, {"max_tokens": 8_192}),
        ({"max_tokens": None}, {"max_tokens": 8_192}),
        ({"max_tokens": 50}, {"max_tokens": 50}),
        ({"max_completion_tokens": 9_000}, {"max_completion_tokens": 9_000}),
    ],
)
async def test_the_cap_is_added_only_if_the_app_set_neither_limit(
    gateway: Gateway, options: dict[str, Any], sent: dict[str, int]
) -> None:
    await gateway.budget("5")
    await send(gateway, "gemini/ok", **options)
    received = gateway.upstream.requests[0]
    names = ("max_tokens", "max_completion_tokens")
    assert {name: received[name] for name in names if name in received} == sent


async def test_no_cap_without_a_budget(gateway: Gateway) -> None:
    await send(gateway, "gemini/ok")
    assert "max_tokens" not in gateway.upstream.requests[0]


async def test_invalid_limit_is_a_400_only_where_it_matters(gateway: Gateway) -> None:
    assert (await send(gateway, "gemini/ok", max_tokens="lots")).status_code == 200
    await gateway.budget("5")
    response = await send(gateway, "gemini/ok", max_tokens="lots")
    assert response.status_code == 400
    assert response.json()["error"]["param"] == "max_tokens"


FUNCTION = {"type": "function", "function": {"name": "f", "parameters": {}}}


@pytest.mark.parametrize(
    ("options", "param"),
    [
        ({"service_tier": "priority"}, "service_tier"),
        ({"service_tier": "performance"}, "service_tier"),
        ({"service_tier": "auto"}, "service_tier"),  # On Groq: the highest one available.
        ({"service_tier": "PRIORITY"}, "service_tier"),
        ({"service_tier": ["priority"]}, "service_tier"),
        ({"tools": [{"type": "browser_search"}]}, "tools"),
        ({"tools": [FUNCTION, {"type": "code_interpreter"}]}, "tools"),
        ({"tools": [{"google_search": {}}]}, "tools"),
        ({"tools": {"type": "browser_search"}}, "tools"),
        ({"extra_body": {"google": {"tools": [{"google_search": {}}]}}}, "tools"),
    ],
)
async def test_options_that_cost_extra_are_refused_only_with_a_budget(
    gateway: Gateway, options: dict[str, Any], param: str
) -> None:
    assert (await send(gateway, "gemini/ok", **options)).status_code == 200
    await gateway.budget("5")
    response = await send(gateway, "gemini/ok", **options)
    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["code"], error["param"]) == ("unpriced_option", param)
    assert "budget" in error["message"]
    assert len(gateway.upstream.requests) == 1
    await gateway.logs()  # The cost is saved in the background.
    assert await gateway.totals() == (Decimal("0.000011"), 0)


@pytest.mark.parametrize(
    "options",
    [
        {"service_tier": None, "tools": None},
        {"service_tier": "flex", "tools": []},
        {"service_tier": "default", "tools": [FUNCTION, FUNCTION]},
        {"service_tier": "on_demand", "extra_body": {"google": {"thinking_config": {}}}},
    ],
)
async def test_ordinary_options_are_allowed_with_a_budget(
    gateway: Gateway, options: dict[str, Any]
) -> None:
    await gateway.budget("5")
    assert (await send(gateway, "gemini/ok", **options)).status_code == 200


# --- Reserving -----------------------------------------------------------------------------


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[Database]:
    database = await connect(migrated_database)
    yield database
    await database.engine.dispose()


NOW = datetime.now(UTC)


def guard(db: Database, budget: str, started_at: datetime = NOW, **ids: Any) -> BudgetGuard:
    return BudgetGuard(
        db.engine,
        PriceCache(db.engine),
        project_id=db.project_id,
        budget=Decimal(budget),
        request_log_id=ids.get("request_log_id", uuid.uuid7()),
        started_at=started_at,
    )


async def months(db: Database) -> dict[date, Any]:
    """{month: (spent, reserved)}"""
    async with db.engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT month, spent_usd, reserved_usd FROM budget_months WHERE project_id = :id"),
            {"id": db.project_id},
        )
        return {row.month: (row.spent_usd, row.reserved_usd) for row in rows}


async def reservations(db: Database) -> list[Decimal]:
    async with db.engine.connect() as connection:
        rows = await connection.scalars(
            text("SELECT amount_usd FROM budget_reservations WHERE project_id = :id"),
            {"id": db.project_id},
        )
        return list(rows)


# 500 x 1.00 + 100 x 4.00 = 900, so each of these reserves $0.0009.
SMALL = request(max_tokens=100)
EACH = Decimal("0.0009")


async def test_simultaneous_requests_cannot_overspend(db: Database) -> None:
    async def reserve() -> bool:
        try:
            await guard(db, "0.0070").reserve(SMALL, "gemini", "ok")
        except BudgetExceededError:
            return False
        return True

    results = await asyncio.gather(*(reserve() for _ in range(100)))
    assert results.count(True) == 7  # 7 x 0.0009 = 0.0063. An eighth would make 0.0072.
    assert await months(db) == {month_of(NOW): (0, EACH * 7)}
    assert await reservations(db) == [EACH] * 7


async def test_a_budget_can_be_used_to_the_last_cent(db: Database) -> None:
    for _ in range(2):
        await guard(db, "0.0018").reserve(SMALL, "gemini", "ok")
    with pytest.raises(BudgetExceededError):
        await guard(db, "0.0018").reserve(SMALL, "gemini", "ok")


async def test_the_first_request_of_a_month_is_checked_too(db: Database) -> None:
    with pytest.raises(BudgetExceededError):
        await guard(db, "0.0008").reserve(SMALL, "gemini", "ok")
    assert await months(db) == {}


async def test_a_retry_after_a_refusal_reserves_nothing_more(db: Database) -> None:
    budget = guard(db, "1")
    await budget.reserve(SMALL, "gemini", "ok")
    budget.attempt_failed(refused=True)
    await budget.reserve(SMALL, "gemini", "ok")
    assert await reservations(db) == [EACH]


async def test_a_retry_after_a_timeout_reserves_again(db: Database) -> None:
    budget = guard(db, "1")
    await budget.reserve(SMALL, "gemini", "ok")
    budget.attempt_failed(refused=False)  # The provider may bill for it.
    await budget.reserve(SMALL, "groq", "ok")
    assert await reservations(db) == [EACH, EACH]


async def test_free_models_reserve_nothing(db: Database) -> None:
    await guard(db, "0").reserve(SMALL, "mock", "echo")
    assert await reservations(db) == []


async def test_nothing_is_locked_while_the_provider_works(gateway: Gateway) -> None:
    await gateway.budget("5")
    engine: AsyncEngine = gateway.app.state.engine
    async with gateway.http() as client:
        waiting = asyncio.create_task(
            client.post("/v1/chat/completions", json=ask("gemini/silent", max_tokens=100))
        )
        await asyncio.wait_for(gateway.upstream.received.wait(), 5)
        # Already visible to others, and free to lock, so it has been committed.
        assert (await gateway.totals())[1] > 0
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "SELECT 1 FROM budget_months WHERE project_id = (SELECT project_id FROM"
                    " api_keys WHERE prefix = :prefix) FOR UPDATE NOWAIT"
                ),
                {"prefix": gateway.key[:11]},
            )
        assert engine.pool.checkedout() == 0  # type: ignore[attr-defined]
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


# --- Correcting ----------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_the_real_cost_replaces_the_reservation(gateway: Gateway, stream: bool) -> None:
    await gateway.budget("5")
    await send(gateway, "gemini/ok", stream=stream)
    [row] = await gateway.logs()
    assert row.cost_usd == Decimal("0.000011")
    assert await gateway.totals() == (Decimal("0.000011"), 0)


async def test_every_ending_gives_the_reservation_back(gateway: Gateway) -> None:
    await gateway.budget("5")
    await gateway.fall_back(**{"500": ["groq/ok"]})
    for model in ("400", "401", "429", "500", "cut-off", "drops-connection"):
        await send(gateway, f"gemini/{model}", stream=True)
    async with gateway.http() as client:
        for stream in (False, True):
            body = ask("gemini/silent", stream=stream)
            with pytest.raises(httpx.ReadTimeout):
                await client.post("/v1/chat/completions", json=body, timeout=0.3)
    await asyncio.sleep(0.2)
    rows = await gateway.logs()
    assert len(rows) == 8
    spent, reserved = await gateway.totals()
    assert reserved == 0
    assert spent == sum(row.cost_usd for row in rows) > 0


async def test_saving_the_same_batch_twice_corrects_the_budget_once(db: Database) -> None:
    """As when Postgres saved a batch but the connection broke before it could say so."""
    ids = [uuid.uuid7() for _ in range(3)]
    for request_log_id in ids:
        await guard(db, "1", request_log_id=request_log_id).reserve(SMALL, "gemini", "ok")
    # 1,000,000 output tokens at 4.00 per million.
    usage = TokenUsage(0, 1_000_000)
    batch = [db.entry(id=id_, attempts=(attempt(usage=usage),)) for id_ in ids]
    writer = LogWriter(db.engine)

    await writer._insert(batch[:2])
    assert await months(db) == {month_of(NOW): (8, EACH)}
    await writer._insert(batch[:2])
    assert await months(db) == {month_of(NOW): (8, EACH)}
    await writer._insert(batch)  # Two old ones and a new one.
    assert await months(db) == {month_of(NOW): (12, 0)}
    assert await reservations(db) == []


async def test_a_request_that_ends_next_month_corrects_the_month_it_started_in(
    db: Database,
) -> None:
    new_years_eve = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    request_log_id = uuid.uuid7()
    budget = guard(db, "1", new_years_eve, request_log_id=request_log_id)
    await budget.reserve(SMALL, "gemini", "ok")
    december, january = date(2026, 12, 1), date(2027, 1, 1)
    assert await months(db) == {december: (0, EACH)}

    # A request of the new month is saved in the same batch.
    first = db.entry(id=request_log_id, started_at=new_years_eve)
    second = db.entry(started_at=new_years_eve + timedelta(seconds=2))
    await LogWriter(db.engine)._insert([first, second])
    one_token_each = Decimal("0.000005")
    assert await months(db) == {december: (one_token_each, 0), january: (one_token_each, 0)}


@pytest.mark.parametrize(
    ("when", "month"),
    [
        ("2026-12-31T23:59:59+00:00", date(2026, 12, 1)),
        ("2027-01-01T00:00:00+00:00", date(2027, 1, 1)),
        ("2027-01-01T03:00:00+05:30", date(2026, 12, 1)),  # still December in UTC
    ],
)
def test_months_are_in_utc(when: str, month: date) -> None:
    assert month_of(datetime.fromisoformat(when)) == month


def test_time_until_next_month() -> None:
    assert seconds_until_next_month(datetime(2026, 12, 31, 23, 59, 0, tzinfo=UTC)) == 60
    assert seconds_until_next_month(datetime(2028, 2, 1, tzinfo=UTC)) == 29 * 86_400


async def test_an_unknown_cost_keeps_the_estimate(db: Database) -> None:
    request_log_id = uuid.uuid7()
    await guard(db, "1", request_log_id=request_log_id).reserve(SMALL, "gemini", "ok")
    unpriced = (attempt(provider_model="unpriced"),)
    await LogWriter(db.engine)._insert([db.entry(id=request_log_id, attempts=unpriced)])
    assert await months(db) == {month_of(NOW): (EACH, 0)}


async def test_spending_counts_before_there_is_a_budget(gateway: Gateway) -> None:
    await send(gateway, "gemini/ok")
    await gateway.logs()
    assert await gateway.totals() == (Decimal("0.000011"), 0)


async def test_batches_in_opposite_order_do_not_deadlock(migrated_database: str) -> None:
    databases = [await connect(migrated_database) for _ in range(4)]
    month = month_of(NOW)
    forwards = {(db.project_id, month): Decimal(1) for db in databases}
    backwards = dict(reversed(forwards.items()))
    engine = databases[0].engine

    async def change(amounts: dict[tuple[int, date], Decimal]) -> None:
        for _ in range(40):
            async with engine.begin() as connection:
                await _change_months(connection, amounts, {})

    async with asyncio.timeout(20):
        await asyncio.gather(*(change(amounts) for amounts in [forwards, backwards] * 4))
    for db in databases:
        assert await months(db) == {month: (320, 0)}
        await db.engine.dispose()


# --- Running out ---------------------------------------------------------------------------


async def test_over_budget_is_a_clear_429_that_the_sdk_does_not_retry(gateway: Gateway) -> None:
    await gateway.budget("0.01")
    async with openai.AsyncOpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.key) as client:
        with pytest.raises(openai.RateLimitError) as raised:
            await client.chat.completions.create(
                model="gemini/ok", messages=[{"role": "user", "content": "hi"}]
            )
    error = raised.value
    assert error.code == "budget_exceeded"
    # 2 // 2 + 200 = 201 prompt and 8,192 output tokens: 201 + 32,768 = 32,969.
    assert "$0.032969" in error.message
    assert "$0.01" in error.message
    assert error.response.headers["x-should-retry"] == "false"
    assert int(error.response.headers["Retry-After"]) <= 31 * 86_400
    assert gateway.upstream.requests == []
    [row] = await gateway.logs()
    assert (row.error_code, row.attempts, row.cost_usd) == ("budget_exceeded", 0, 0)
    assert (await send(gateway, "gemini/ok", max_tokens=100)).status_code == 200


async def test_repeated_refusals_do_not_fill_the_log(
    gateway: Gateway, read_logs: Callable[[], list[dict[str, Any]]]
) -> None:
    await gateway.budget("0.01")
    for number in range(20):
        assert (await send(gateway, "gemini/ok", stream=number % 2 == 0)).status_code == 429
    assert [row.error_code for row in await gateway.logs()] == ["budget_exceeded"]
    refused = [line for line in read_logs() if line.get("status") == 429]
    assert len(refused) == 20  # The normal log still has every one.

    # Other requests are not affected, and nor are other keys of the same project.
    assert (await send(gateway, "gemini/ok", max_tokens=100)).status_code == 200
    assert (await send(gateway, "gemini/500", max_tokens=100)).status_code == 502
    assert len(await gateway.logs()) == 3
    first_key, engine = gateway.key, gateway.app.state.engine
    async with engine.connect() as connection:
        query = (
            "SELECT name FROM projects JOIN api_keys ON projects.id = project_id WHERE prefix = :p"
        )
        name = await connection.scalar(text(query), {"p": first_key[:11]})
    gateway.key = await create_key(engine, name)
    await send(gateway, "gemini/ok")
    assert len(await gateway.logs()) == 1

    # A minute later the first key gets another row.
    gateway.key = first_key
    gateway.app.state.log_writer._repeat_seconds = 0
    await send(gateway, "gemini/ok")
    assert len(await gateway.logs()) == 4


async def test_a_fallback_that_does_not_fit_is_skipped(gateway: Gateway) -> None:
    await gateway.budget("0.0007")  # One attempt reserves 206 + 100 x 4 = $0.000606.
    await gateway.fall_back(**{"cut-off": ["groq/ok"], "empty": ["groq/unpriced", "groq/ok"]})
    # An empty reply may have been billed, so its reservation stays and nothing else fits.
    response = await send(gateway, "gemini/empty", max_tokens=100)
    assert response.status_code == 502
    attempts = await gateway.attempts()
    assert [(row.status, row.error_code) for row in attempts] == [
        ("error", "provider_unavailable"),
        ("skipped", "budget_exceeded"),
        ("skipped", "price_unknown"),
        ("skipped", "budget_exceeded"),
    ]


async def test_a_model_without_a_price_is_refused_if_there_is_a_budget(gateway: Gateway) -> None:
    assert (await send(gateway, "gemini/unpriced")).status_code == 200
    await gateway.budget("5")
    response = await send(gateway, "gemini/unpriced")
    assert (response.status_code, response.json()["error"]["code"]) == (400, "price_unknown")


async def test_many_requests_at_once_stay_within_the_budget(gateway: Gateway) -> None:
    """The fake-price mock at 100 and 200 dollars: 206 x 100 + 10 x 200 = $0.0226 reserved."""
    await gateway.budget("0.1")
    async with gateway.http() as client:
        body = ask("mock/fake-price", max_tokens=10)
        responses = await asyncio.gather(
            *(client.post("/v1/chat/completions", json=body) for _ in range(100))
        )
    codes = {response.status_code for response in responses}
    assert codes <= {200, 429}
    rows = await gateway.logs()
    spent, reserved = await gateway.totals()
    answered = sum(response.status_code == 200 for response in responses)
    # Each really costs 3 x 100 + 3 x 200 = $0.0009.
    assert spent == answered * Decimal("0.0009") <= Decimal("0.1")
    assert reserved == 0
    assert len(rows) == answered + (answered < 100)  # All refusals share one row.
    assert answered >= 4


# --- When something is down ----------------------------------------------------------------


async def test_budgets_do_not_depend_on_redis(migrated_database: str) -> None:
    async with running_gateway(
        migrated_database, redis_url=SecretStr("redis://127.0.0.1:1/0")
    ) as gateway:
        await gateway.budget("0.001")
        assert (await send(gateway, "gemini/ok", max_tokens=100)).status_code == 200
        assert (await send(gateway, "gemini/ok", max_tokens=1_000)).status_code == 429
        await gateway.logs()
        assert await gateway.totals() == (Decimal("0.000011"), 0)

        await gateway.change("api_keys", requests_per_minute=60)
        async with gateway.http() as client:
            statuses = [(await client.get("/v1/models")).status_code for _ in range(12)]
        assert statuses.count(200) == 10  # Rate limits still hold, from memory.


@pytest.mark.parametrize("problem", ["refused", "hangs"])
async def test_postgres_down_is_a_quick_503(
    gateway: Gateway, problem: str, silent_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = 1 if problem == "refused" else silent_port
    down = create_async_engine(f"postgresql+asyncpg://u:p@127.0.0.1:{port}/x")
    working = gateway.app.state.engine
    if problem == "hangs":
        monkeypatch.setattr("app.core.database.database_errors.__wrapped__.__defaults__", (0.3,))
    gateway.app.state.engine = down
    response = await send(gateway, "mock/echo")
    gateway.app.state.engine = working
    await down.dispose()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert response.headers["Retry-After"] == "5"
    assert (await send(gateway, "mock/echo")).status_code == 200


# --- Reservations left behind --------------------------------------------------------------


@pytest.fixture
def run_cli(
    migrated_database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[..., Any]:
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)

    async def run(*arguments: str) -> tuple[int, str]:
        capsys.readouterr()
        code = await cli(list(arguments))
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


async def test_a_crash_can_be_cleaned_up(
    migrated_database: str, run_cli: Callable[..., Any]
) -> None:
    engine = create_async_engine(migrated_database)
    name = f"crashed-{uuid.uuid4().hex}"
    key = await find_key(engine, await create_key(engine, name))
    assert key is not None
    db = Database(engine, key.project_id, key.id)
    await set_budget(engine, name, Decimal("0.0018"))
    crashed, running = uuid.uuid7(), uuid.uuid7()
    for request_log_id in (crashed, running):
        await guard(db, "0.0018", request_log_id=request_log_id).reserve(SMALL, "gemini", "ok")
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE budget_reservations SET created_at = now() - interval '2 hours'"
                " WHERE request_log_id = :id"
            ),
            {"id": crashed},
        )
    with pytest.raises(BudgetExceededError):  # Dead reservations use up the budget.
        await guard(db, "0.0018").reserve(SMALL, "gemini", "ok")

    code, output = await run_cli("reservations", "--project", name)
    assert code == 0
    assert str(crashed) in output
    assert str(running) not in output  # Only an hour or older by default.
    assert "1 older than 60 minutes, $0.000900: found" in output
    assert len(await reservations(db)) == 2  # Looking changes nothing.

    code, output = await run_cli("reservations", "--project", name, "--release")
    assert "$0.000900: released" in output
    assert await months(db) == {month_of(NOW): (0, EACH)}
    await guard(db, "0.0018").reserve(SMALL, "gemini", "ok")  # There is room again.
    assert "No reservations" in (await run_cli("reservations", "--project", name, "--release"))[1]

    # It was not dead after all. Its cost still counts, once, and the released amount is not
    # subtracted a second time.
    await LogWriter(engine)._insert([db.entry(id=crashed)])
    assert await months(db) == {month_of(NOW): (Decimal("0.000005"), EACH * 2)}
    await engine.dispose()


async def test_a_dropped_log_row_leaves_its_reservation(db: Database) -> None:
    request_log_id = uuid.uuid7()
    await guard(db, "1", request_log_id=request_log_id).reserve(SMALL, "gemini", "ok")
    writer = LogWriter(db.engine, max_entries=0)
    add(writer, db.entry(id=request_log_id))
    assert writer.dropped == 1
    await writer.stop()
    assert await months(db) == {month_of(NOW): (0, EACH)}  # Too high, never too low.


async def test_the_help_text_explains_the_risk(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        await cli(["reservations", "--help"])
    help_text = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert "RISK: releasing assumes these requests cost nothing" in help_text
    assert "older than your longest request" in help_text


async def test_commands_change_the_settings(gateway: Gateway, run_cli: Callable[..., Any]) -> None:
    name = f"settings-{uuid.uuid4().hex}"
    engine = gateway.app.state.engine
    secret = await create_key(engine, name)

    async def settings() -> tuple[Any, ...]:
        key = await find_key(engine, secret)
        assert key is not None
        return key.requests_per_minute, key.monthly_budget, key.fallbacks

    assert await settings() == (60, None, {})
    helium, big, small = "gemini/gemini-helium", "groq/openai/gpt-oss-120b", "mock/echo"
    assert (await run_cli("set-rate-limit", secret[:11], "120"))[0] == 0
    assert "budget $2.50" in (await run_cli("set-budget", "--project", name, "2.50"))[1]
    assert (await run_cli("set-fallback", "--project", name, helium, big, small))[0] == 0
    assert (await run_cli("set-fallback", "--project", name, "mock/error", small))[0] == 0
    chains = {helium: [big, small], "mock/error": [small]}
    assert await settings() == (120, Decimal("2.5"), chains)

    assert (await run_cli("set-budget", "--project", name, "none"))[0] == 0
    assert (await run_cli("set-fallback", "--project", name, helium))[0] == 0
    assert await settings() == (120, None, {"mock/error": [small]})
    assert "no budget" in (await run_cli("show-budget", "--project", name))[1]

    code, output = await run_cli("set-fallback", "--project", name, helium, "groq/typo")
    assert (code, "Unknown model: groq/typo" in output) == (1, True)
    for command in (
        ["set-rate-limit", "gw_nobody", "5"],
        ["set-budget", "--project", "nobody", "5"],
        ["show-budget", "--project", "nobody"],
        ["set-fallback", "--project", "nobody", small],
        ["reservations", "--project", "nobody"],
    ):
        assert (await run_cli(*command))[0] == 1
    for bad in (["set-budget", "--project", name, "-1"], ["set-rate-limit", secret[:11], "0"]):
        with pytest.raises(SystemExit):
            await run_cli(*bad)
