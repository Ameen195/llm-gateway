from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fastapi.responses import StreamingResponse

from app.main import create_app
from tests.conftest import make_settings, running

ReadLogs = Callable[[], list[dict[str, Any]]]


def request_line(lines: list[dict[str, Any]]) -> dict[str, Any]:
    [line] = [line for line in lines if line["event"] == "request"]
    return line


async def test_generates_an_id_shared_by_response_and_log(read_logs: ReadLogs) -> None:
    async with running(create_app(make_settings())) as client:
        response = await client.get("/livez")

    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 32
    line = request_line(read_logs())
    assert line["request_id"] == request_id
    assert (line["method"], line["path"], line["status"]) == ("GET", "/livez", 200)
    assert line["duration_ms"] >= 0


async def test_each_request_gets_its_own_id() -> None:
    async with running(create_app(make_settings())) as client:
        ids = {(await client.get("/livez")).headers["X-Request-ID"] for _ in range(3)}
    assert len(ids) == 3


async def test_keeps_a_valid_supplied_id(read_logs: ReadLogs) -> None:
    async with running(create_app(make_settings())) as client:
        response = await client.get("/livez", headers={"X-Request-ID": "trace-42.a_B"})
    assert response.headers["X-Request-ID"] == "trace-42.a_B"
    assert request_line(read_logs())["request_id"] == "trace-42.a_B"


@pytest.mark.parametrize("supplied", ["", "has space", "a" * 129, 'x","admin":"true', "trailing\t"])
async def test_replaces_an_unsafe_supplied_id(supplied: str) -> None:
    async with running(create_app(make_settings())) as client:
        response = await client.get("/livez", headers={"X-Request-ID": supplied})
    assert response.headers["X-Request-ID"] != supplied
    assert len(response.headers["X-Request-ID"]) == 32


async def test_query_string_and_headers_are_not_logged(read_logs: ReadLogs) -> None:
    async with running(create_app(make_settings())) as client:
        await client.get(
            "/livez?api_key=query-secret", headers={"Authorization": "Bearer header-secret"}
        )
    logged = str(read_logs())
    assert "query-secret" not in logged
    assert "header-secret" not in logged


async def test_unhandled_error_returns_500_with_the_id_and_no_details(read_logs: ReadLogs) -> None:
    app = create_app(make_settings())

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail")

    async with running(app) as client:
        response = await client.get("/boom")

    request_id = response.headers["X-Request-ID"]
    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "message": "Internal server error",
            "type": "server_error",
            "param": None,
            "code": None,
            "request_id": request_id,
        }
    }
    lines = read_logs()
    assert request_line(lines)["status"] == 500
    [error] = [line for line in lines if line["event"] == "unhandled_error"]
    assert error["request_id"] == request_id
    assert "RuntimeError: internal detail" in error["exception"]


async def test_error_after_streaming_started_is_logged_and_not_hidden(read_logs: ReadLogs) -> None:
    app = create_app(make_settings())

    async def chunks() -> AsyncIterator[bytes]:
        yield b"first"
        raise RuntimeError("provider died")

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(chunks())

    async with running(app) as client:
        with pytest.raises(RuntimeError, match="provider died"):
            await client.get("/stream")

    events = [line["event"] for line in read_logs()]
    assert events.count("unhandled_error") == 1
    assert events.count("request") == 1
