import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import REDIS_URL

ALEMBIC_INI = Path(__file__).parent.parent / "alembic.ini"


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


def test_models_match_migrations(monkeypatch: pytest.MonkeyPatch, empty_database: str) -> None:
    """Fails when a model changes without a matching migration."""
    monkeypatch.setenv("DATABASE_URL", empty_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    config = Config(ALEMBIC_INI)
    command.upgrade(config, "head")
    command.check(config)
