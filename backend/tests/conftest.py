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
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher
from fastapi import FastAPI
from openai import AsyncOpenAI
from pydantic import SecretStr
from sqlalchemy import Row, make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.admin.sessions import COOKIE
from app.core import auth
from app.core.config import Settings
from app.core.login_guard import LoginGuard
from app.main import create_app
from app.providers.catalog import Catalog, ProviderConfig, QuotaConfig
from app.services.pricing import PriceEntry, load_price_file, sync_prices
from tests.servers import FakeProvider, serve

POSTGRES_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
)
# Before any app is made. The defaults are for production, which wants TLS and a signing secret.
os.environ["ENVIRONMENT"] = "local"
os.environ.pop("KEY_SIGNING_SECRET", None)
UNSIGNED = auth.KeySigner(None)

ALEMBIC_INI = Path(__file__).parent.parent / "alembic.ini"
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": SecretStr(POSTGRES_URL),
        "redis_url": SecretStr(REDIS_URL),
        **overrides,
    }
    return Settings(**values)


async def create_key(engine: AsyncEngine, project: str, **options: Any) -> str:
    return await auth.create_key(engine, project, **{"signer": UNSIGNED, **options})


async def find_key(engine: AsyncEngine, key: str) -> auth.AuthenticatedKey | None:
    return await auth.find_key(engine, key, UNSIGNED)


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


TEST_PRICES = [
    PriceEntry.model_validate(
        {
            "provider": provider,
            "model": model,
            "from": date(2020, 1, 1),
            "input": Decimal("1.00"),
            "cached_input": Decimal("0.10"),
            "output": Decimal("4.00"),
            "source": "test",
            "checked": date(2020, 1, 1),
        }
    )
    for provider in ("gemini", "groq")
    for model in FakeProvider.models
    if model != "unpriced"
]


async def _add_prices(url: str) -> None:
    engine = create_async_engine(url)
    try:
        await sync_prices(engine, [*load_price_file(), *TEST_PRICES])
    finally:
        await engine.dispose()


@contextmanager
def migrated_temporary_database() -> Iterator[str]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    with temporary_database() as url, pytest.MonkeyPatch.context() as environment:
        environment.setenv("DATABASE_URL", url)
        environment.setenv("REDIS_URL", REDIS_URL)
        command.upgrade(Config(ALEMBIC_INI), "head")
        root.handlers, root.level = handlers, level  # Alembic's setup replaced them.
        asyncio.run(_add_prices(url))
        yield url


@pytest.fixture(scope="session")
def migrated_database() -> Iterator[str]:
    """One database with every table, shared by the run. Tests create their own projects."""
    with migrated_temporary_database() as url:
        yield url


@pytest.fixture
def private_database() -> Iterator[str]:
    """For tests that look at whole tables, where other tests' rows would get in the way."""
    with migrated_temporary_database() as url:
        yield url


@pytest.fixture
async def silent_port() -> AsyncIterator[int]:
    """A server that accepts connections and never replies, as when a service hangs."""

    async def ignore(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read()
        finally:
            writer.close()

    server = await asyncio.start_server(ignore, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    server.close_clients()
    await server.wait_closed()


# Obviously fake, and searched for in logs and responses to prove that keys never leak.
GEMINI_KEY = "fake-gemini-key-do-not-leak"
GROQ_KEY = "fake-groq-key-do-not-leak"

# Only for tests. The hash is a cheap one, or every test with a login would be slow.
ADMIN_PASSWORD = "throwaway password for tests"
ADMIN_HASH = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(ADMIN_PASSWORD)


# What a browser adds when a page of the dashboard itself sends something.
OWN_PAGE = {"Sec-Fetch-Site": "same-origin"}


@dataclass
class Gateway:
    url: str
    key: str
    app: FastAPI
    upstream: FakeProvider
    session: str | None = None

    def sdk(self, **options: Any) -> AsyncOpenAI:
        """The official SDK, changing only what an app would. Retries are off to see errors."""
        return AsyncOpenAI(
            **{"base_url": f"{self.url}/v1", "api_key": self.key, "max_retries": 0, **options}
        )

    async def change(self, table: str, **values: Any) -> None:
        """Change a setting of this gateway's project or key."""
        where = "id = (SELECT project_id FROM api_keys WHERE prefix = :prefix)"
        columns = ", ".join(f"{name} = :{name}" for name in values)
        query = text(f"UPDATE {table} SET {columns} WHERE ").text
        query += where if table == "projects" else "prefix = :prefix"
        async with self.app.state.engine.begin() as connection:
            await connection.execute(text(query), {"prefix": self.key[:11], **values})

    async def fall_back(self, **chains: list[str]) -> None:
        """fall_back(ok=["groq/ok"]) means: after gemini/ok, try groq/ok."""
        chains = {f"gemini/{model}": chain for model, chain in chains.items()}
        await self.change("projects", fallbacks=json.dumps(chains))

    async def budget(self, dollars: str) -> None:
        await self.change("projects", monthly_budget_usd=Decimal(dollars))

    async def cache(self, *, hours: int = 1) -> None:
        """Turn the cache on for this gateway's project."""
        await self.change(
            "projects",
            cache_ttl_seconds=hours * 3600,
            cache_secret=uuid.uuid4().hex,
        )

    async def totals(self) -> tuple[Any, Any]:
        """(spent, reserved) for this project, over all months."""
        query = text(
            "SELECT coalesce(sum(spent_usd), 0), coalesce(sum(reserved_usd), 0) FROM budget_months"
            " JOIN api_keys USING (project_id) WHERE prefix = :prefix"
        )
        async with self.app.state.engine.connect() as connection:
            row = (await connection.execute(query, {"prefix": self.key[:11]})).one()
        return row[0], row[1]

    async def attempts(self) -> list[Row[Any]]:
        """This project's provider calls, oldest first."""
        await self.logs()
        query = text(
            "SELECT request_attempts.* FROM request_attempts JOIN request_logs"
            " ON request_logs.id = request_log_id JOIN api_keys ON api_keys.id = api_key_id"
            " WHERE prefix = :prefix ORDER BY request_logs.id, number"
        )
        async with self.app.state.engine.connect() as connection:
            return list(await connection.execute(query, {"prefix": self.key[:11]}))

    async def logs(self) -> list[Row[Any]]:
        """This project's request logs, oldest first, once the writer has caught up."""
        async with asyncio.timeout(5):
            await self.app.state.log_writer.settled()
        query = text(
            "SELECT request_logs.* FROM request_logs JOIN api_keys ON api_keys.id = api_key_id"
            " WHERE prefix = :prefix ORDER BY request_logs.id"
        )
        async with self.app.state.engine.connect() as connection:
            return list(await connection.execute(query, {"prefix": self.key[:11]}))

    async def log_in(self) -> str:
        """The value of a session cookie."""
        async with httpx.AsyncClient(base_url=self.url) as client:
            response = await client.post(
                "/admin/login", json={"password": ADMIN_PASSWORD}, headers=OWN_PAGE
            )
        assert response.status_code == 200, response.text
        return response.headers["Set-Cookie"].split(";")[0].partition("=")[2]

    async def admin(
        self, method: str, path: str, body: Any = None, *, expect: int = 200, **query: Any
    ) -> Any:
        """Ask the admin API, logged in."""
        if self.session is None:
            self.session = await self.log_in()
        async with httpx.AsyncClient(base_url=self.url, timeout=10) as client:
            response = await client.request(
                method,
                f"/admin{path}",
                json=body,
                params=query,
                headers={"Cookie": f"{COOKIE}={self.session}", **OWN_PAGE},
            )
        assert response.status_code == expect, response.text
        return response.json() if response.content else None

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url, headers={"Authorization": f"Bearer {self.key}"}, timeout=10
        )


@asynccontextmanager
async def running_gateway(database_url: str, **overrides: Any) -> AsyncIterator[Gateway]:
    """The gateway on a real port. "gemini" and "groq" both point at a local fake.

    With `quota`, Groq has those limits. Everything else changes a setting.
    """
    quota: QuotaConfig | None = overrides.pop("quota", None)
    upstream = FakeProvider()
    async with serve(upstream.app) as upstream_url:
        provider = ProviderConfig(base_url=f"{upstream_url}/v1", models=upstream.models)
        settings = make_settings(
            **{
                "database_url": SecretStr(database_url),
                "gemini_api_key": SecretStr(GEMINI_KEY),
                "groq_api_key": SecretStr(GROQ_KEY),
                "admin_password_hash": SecretStr(ADMIN_HASH),
                "retry_wait_seconds": 0.01,
                **overrides,
            }
        )
        groq = provider.model_copy(update={"quota": quota})
        app = create_app(settings, Catalog(gemini=provider, groq=groq))
        async with serve(app) as url:
            key = await create_key(
                app.state.engine, f"project-{uuid.uuid4().hex}", signer=app.state.key_signer
            )
            gateway = Gateway(url, key, app, upstream)
            # Of its own, or the wrong passwords of one test would lock out another one.
            app.state.login_guard = LoginGuard(
                app.state.redis_link, prefix=f"login:{uuid.uuid4()}:"
            )
            await gateway.change("api_keys", requests_per_minute=60_000)  # Not in the way.
            yield gateway


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        yield running
