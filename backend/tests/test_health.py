import asyncio
import socket
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pydantic import SecretStr

from app.main import create_app
from tests.conftest import make_settings, running

ReadLogs = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def closed_port() -> int:
    """A port with nothing listening: connections are refused, as when a service is down."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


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


def postgres_at(port: int) -> SecretStr:
    return SecretStr(f"postgresql+asyncpg://someuser:hunter2@127.0.0.1:{port}/gateway")


def redis_at(port: int) -> SecretStr:
    return SecretStr(f"redis://:hunter2@127.0.0.1:{port}/0")


async def test_healthy() -> None:
    async with running(create_app(make_settings())) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


async def test_postgres_down(closed_port: int, read_logs: ReadLogs) -> None:
    app = create_app(make_settings(database_url=postgres_at(closed_port)))
    async with running(app) as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"postgres": "unavailable", "redis": "ok"},
    }
    lines = read_logs()
    [warning] = [line for line in lines if line["event"] == "health_check_failed"]
    assert warning["check"] == "postgres"
    assert "hunter2" not in str(lines)


async def test_redis_down(closed_port: int, read_logs: ReadLogs) -> None:
    app = create_app(make_settings(redis_url=redis_at(closed_port)))
    async with running(app) as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"postgres": "ok", "redis": "unavailable"},
    }
    assert "hunter2" not in str(read_logs())


async def test_hanging_dependencies_time_out_in_parallel(silent_port: int) -> None:
    app = create_app(
        make_settings(
            database_url=postgres_at(silent_port),
            redis_url=redis_at(silent_port),
            health_timeout_seconds=0.5,
        )
    )
    async with running(app) as client:
        started = time.perf_counter()
        response = await client.get("/health")
        elapsed = time.perf_counter() - started

    assert response.status_code == 503
    assert response.json()["checks"] == {"postgres": "unavailable", "redis": "unavailable"}
    # One after the other would take at least 1.0s.
    assert 0.4 < elapsed < 0.95


async def test_livez_does_not_touch_postgres_or_redis() -> None:
    connections = 0

    async def count(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        writer.close()

    server = await asyncio.start_server(count, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    app = create_app(make_settings(database_url=postgres_at(port), redis_url=redis_at(port)))
    async with server, running(app) as client:
        response = await client.get("/livez")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert connections == 0

        # Prove the counter works, so the zero above means something.
        await client.get("/health")
        assert connections > 0
