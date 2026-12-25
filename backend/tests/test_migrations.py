import asyncio
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import ALEMBIC_INI, REDIS_URL


async def _has_pgvector(url: str) -> bool:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT count(*) FROM pg_extension WHERE extname = 'vector'")
            )
            return bool(result.scalar_one())
    finally:
        await engine.dispose()


def test_upgrade_downgrade_upgrade(monkeypatch: pytest.MonkeyPatch, empty_database: str) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    config = Config(ALEMBIC_INI)

    assert not asyncio.run(_has_pgvector(empty_database))
    command.upgrade(config, "head")
    assert asyncio.run(_has_pgvector(empty_database))
    command.downgrade(config, "base")
    assert not asyncio.run(_has_pgvector(empty_database))
    command.upgrade(config, "head")
    assert asyncio.run(_has_pgvector(empty_database))


def test_removing_the_semantic_cache_keeps_the_logs(
    monkeypatch: pytest.MonkeyPatch, empty_database: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    config = Config(ALEMBIC_INI)
    command.upgrade(config, "0006")

    async def run(statement: str) -> list[tuple[object, ...]]:
        engine = create_async_engine(empty_database)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(statement))
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await engine.dispose()

    for statement in (
        "INSERT INTO projects (name, semantic_cache, cache_ttl_seconds) VALUES ('p', true, 60)",
        "INSERT INTO api_keys (project_id, key_hash, prefix) VALUES (1, 'h', 'x')",
        "INSERT INTO request_logs (id, request_id, project_id, api_key_id, started_at,"
        " requested_model, streamed, status, http_status, prompt_tokens, output_tokens,"
        " tokens_estimated, cost_usd, latency_ms, attempts, cache_status) VALUES"
        " (gen_random_uuid(), 'r', 1, 1, now(), 'm', false, 'ok', 200, 3, 2, false, 0.5, 9, 1,"
        " 'semantic')",
        "INSERT INTO request_attempts (id, request_log_id, number, kind, provider, provider_model,"
        " status, waited_ms, latency_ms, prompt_tokens, output_tokens, tokens_estimated)"
        " SELECT gen_random_uuid(), id, n, kind, 'gemini', model, 'ok', 0, 9, 3, 2, false"
        " FROM request_logs, (VALUES (1, 'embedding', 'gemini-embedding-2'), (2, 'chat', 'm'))"
        " AS made (n, kind, model)",
        "INSERT INTO semantic_entries (id, project_id, context, wording, embedding_model,"
        " embedding, reply, expires_at) VALUES (gen_random_uuid(), 1, 'c', 'w', 'm',"
        " array_fill(1, ARRAY[768])::vector, '{}', now())",
    ):
        asyncio.run(run(statement))

    command.upgrade(config, "head")
    attempts = "SELECT provider_model FROM request_attempts ORDER BY number"
    assert asyncio.run(run(attempts)) == [("gemini-embedding-2",), ("m",)]
    assert asyncio.run(run("SELECT cost_usd FROM request_logs")) == [(Decimal("0.5"),)]
    assert asyncio.run(run("SELECT cache_ttl_seconds FROM projects")) == [(60,)]

    command.downgrade(config, "0006")
    kinds = asyncio.run(run("SELECT kind FROM request_attempts ORDER BY number"))
    assert kinds == [("embedding",), ("chat",)]


def test_models_match_migrations(monkeypatch: pytest.MonkeyPatch, empty_database: str) -> None:
    """Fails when a model changes without a matching migration."""
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    config = Config(ALEMBIC_INI)
    command.upgrade(config, "head")
    command.check(config)


def test_existing_requests_get_an_attempt_and_count_as_spent(
    monkeypatch: pytest.MonkeyPatch, empty_database: str
) -> None:
    """Phase 4 moves prices from requests to attempts. Rows from before must not lose anything."""
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    config = Config(ALEMBIC_INI)
    command.upgrade(config, "0003")

    async def run(statement: str) -> list[tuple[object, ...]]:
        engine = create_async_engine(empty_database)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(statement))
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await engine.dispose()

    asyncio.run(run("INSERT INTO projects (name) VALUES ('p')"))
    asyncio.run(run("INSERT INTO api_keys (project_id, key_hash, prefix) VALUES (1, 'h', 'x')"))
    asyncio.run(
        run(
            "INSERT INTO model_prices (provider, model, effective_from, input_price, output_price,"
            " source, checked_on) VALUES ('groq', 'm', '2026-01-01', 1, 1, 's', '2026-01-01')"
        )
    )
    for provider, model, cost, price in (
        ("'groq'", "'m'", "0.5", "1"),
        ("NULL", "NULL", "0", "NULL"),
    ):
        asyncio.run(
            run(
                "INSERT INTO request_logs (id, request_id, project_id, api_key_id, started_at,"
                " requested_model, provider, provider_model, streamed, status, http_status,"
                " prompt_tokens, output_tokens, tokens_estimated, cost_usd, price_id, latency_ms)"
                f" VALUES (gen_random_uuid(), 'r', 1, 1, '2026-12-31 23:00+00', 'm', {provider},"
                f" {model}, false, 'ok', 200, 3, 2, false, {cost}, {price}, 9)"
            )
        )

    command.upgrade(config, "head")
    attempts = asyncio.run(run("SELECT number, provider, cost_usd, price_id FROM request_attempts"))
    assert attempts == [(1, "groq", Decimal("0.5"), 1)]
    logs = asyncio.run(run("SELECT attempts FROM request_logs ORDER BY attempts"))
    assert logs == [(0,), (1,)]
    spent = asyncio.run(run("SELECT month, spent_usd, reserved_usd FROM budget_months"))
    assert spent == [(date(2026, 12, 1), Decimal("0.5"), 0)]

    command.downgrade(config, "0003")
    prices = asyncio.run(run("SELECT price_id FROM request_logs WHERE provider = 'groq'"))
    assert prices == [(1,)]
