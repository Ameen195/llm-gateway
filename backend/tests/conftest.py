"""Fixtures backed by a real Postgres and Redis (`docker compose up -d postgres redis`).

If either is down the tests fail rather than skip, so CI cannot go green without them.
"""

import asyncio
import io
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from openai import AsyncOpenAI
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.auth import create_key
from app.core.config import Settings
from app.main import create_app
from app.providers.catalog import Catalog, ProviderConfig
from tests.servers import FakeProvider, serve

POSTGRES_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
)
ALEMBIC_INI = Path(__file__).parent.parent / "alembic.ini"
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": SecretStr(POSTGRES_URL),
        "redis_url": SecretStr(REDIS_URL),
        **overrides,
    }
    return Settings(**values)


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run the app's startup and shutdown around an in-process HTTP client."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest.fixture(autouse=True)
def _no_real_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys set in the developer's shell must never make a test call a real provider."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    """create_app() replaces the root handler; undo that after each test."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers, root.level = handlers, level


@pytest.fixture(autouse=True)
def _log_output(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    """Stands in for stdout in the logging setup.

    capsys does not work for this: pytest replaces stdout between fixtures and the test, but
    an app started by a fixture keeps writing to the one it found at startup.
    """
    output = io.StringIO()
    monkeypatch.setattr("app.core.logging.sys", SimpleNamespace(stdout=output))
    return output


@pytest.fixture
def read_logs(_log_output: io.StringIO) -> Callable[[], list[dict[str, Any]]]:
    """Parse the log. A line that is not JSON raises, which is itself a check."""

    def read() -> list[dict[str, Any]]:
        return [json.loads(line) for line in _log_output.getvalue().splitlines()]

    return read


async def _admin(statement: str) -> None:
    engine = create_async_engine(POSTGRES_URL, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@contextmanager
def temporary_database() -> Iterator[str]:
    """A new database, dropped afterwards, so tests never touch development data."""
    name = f"test_{uuid.uuid4().hex}"
    asyncio.run(_admin(f"CREATE DATABASE {name}"))
    try:
        yield make_url(POSTGRES_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        asyncio.run(_admin(f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture
def empty_database() -> Iterator[str]:
    with temporary_database() as url:
        yield url


@pytest.fixture(scope="session")
def migrated_database() -> Iterator[str]:
    """One database with every table, shared by the run. Tests create their own projects."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    with temporary_database() as url, pytest.MonkeyPatch.context() as environment:
        environment.setenv("DATABASE_URL", url)
        environment.setenv("REDIS_URL", REDIS_URL)
        command.upgrade(Config(ALEMBIC_INI), "head")
        root.handlers, root.level = handlers, level  # Alembic's setup replaced them.
        yield url


# Obviously fake, and searched for in logs and responses to prove that keys never leak.
GEMINI_KEY = "fake-gemini-key-do-not-leak"
GROQ_KEY = "fake-groq-key-do-not-leak"


@dataclass
class Gateway:
    url: str
    key: str
    app: FastAPI
    upstream: FakeProvider

    def sdk(self, **options: Any) -> AsyncOpenAI:
        """The official SDK, changing only what an app would. Retries are off to see errors."""
        return AsyncOpenAI(
            **{"base_url": f"{self.url}/v1", "api_key": self.key, "max_retries": 0, **options}
        )

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url, headers={"Authorization": f"Bearer {self.key}"}, timeout=10
        )


@asynccontextmanager
async def running_gateway(database_url: str, **overrides: Any) -> AsyncIterator[Gateway]:
    """The gateway on a real port. "gemini" and "groq" both point at a local fake."""
    upstream = FakeProvider()
    async with serve(upstream.app) as upstream_url:
        provider = ProviderConfig(base_url=f"{upstream_url}/v1", models=upstream.models)
        settings = make_settings(
            **{
                "database_url": SecretStr(database_url),
                "gemini_api_key": SecretStr(GEMINI_KEY),
                "groq_api_key": SecretStr(GROQ_KEY),
                **overrides,
            }
        )
        app = create_app(settings, Catalog(gemini=provider, groq=provider))
        async with serve(app) as url:
            key = await create_key(app.state.engine, f"project-{uuid.uuid4().hex}")
            yield Gateway(url, key, app, upstream)


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        yield running
