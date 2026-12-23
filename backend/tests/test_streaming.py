"""What happens when streams go wrong, and what they hold on to while they are open."""

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import openai
import pytest

from tests.conftest import Gateway, running_gateway
from tests.servers import USAGE

ReadLogs = Callable[[], list[dict[str, Any]]]


def ask(model: str, content: str = "one two three", **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": content}], **options}


async def sse(gateway: Gateway, body: dict[str, Any]) -> list[Any]:
    """The raw events of a stream, without the SDK tidying anything up."""
    async with gateway.http() as client:
        response = await client.post("/v1/chat/completions", json={**body, "stream": True})
    assert response.status_code == 200, response.text
    assert response.headers["Content-Type"].startswith("text/event-stream")
    lines = [line for line in response.text.split("\n") if line]
    assert all(line.startswith("data: ") for line in lines)
    payloads = [line.removeprefix("data: ") for line in lines]
    return [item if item == "[DONE]" else json.loads(item) for item in payloads]


# --- Token usage ---------------------------------------------------------------------------

PROVIDER_STYLES = ["groq/ok", "gemini/usage-on-last-chunk", "gemini/usage-on-every-chunk"]


@pytest.mark.parametrize("model", PROVIDER_STYLES)
@pytest.mark.parametrize("options", [{}, {"stream_options": {"include_usage": False}}])
async def test_usage_is_requested_but_not_forwarded_unless_asked_for(
    gateway: Gateway, model: str, options: dict[str, Any]
) -> None:
    events = await sse(gateway, ask(model, **options))
    assert gateway.upstream.requests[0]["stream_options"] == {"include_usage": True}
    assert events[-1] == "[DONE]"
    assert all(event["choices"] for event in events[:-1])
    assert '"usage"' not in json.dumps(events)  # Also catches Groq's copy inside x_groq.


@pytest.mark.parametrize("model", PROVIDER_STYLES)
async def test_usage_is_one_final_chunk_when_asked_for(gateway: Gateway, model: str) -> None:
    events = await sse(gateway, ask(model, stream_options={"include_usage": True}))
    assert gateway.upstream.requests[0]["stream_options"] == {"include_usage": True}
    *content, usage, done = events
    assert done == "[DONE]"
    assert usage["choices"] == []
    assert usage["usage"] == USAGE
    assert usage["model"] == model
    assert all(event["choices"] and event["usage"] is None for event in content)


async def test_usage_through_the_sdk(gateway: Gateway) -> None:
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="mock/echo",
            messages=[{"role": "user", "content": "one two three"}],
            stream=True,
            stream_options={"include_usage": True},
        )
        chunks = [chunk async for chunk in stream]
    assert [chunk.usage.total_tokens for chunk in chunks if chunk.usage] == [6]


# --- Errors after the stream has started ---------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "mock/stream-error",
        "gemini/cut-off",
        "gemini/drops-connection",
        "gemini/error-event",
    ],
)
async def test_mid_stream_failure_is_an_error_event_without_done(
    gateway: Gateway, model: str, read_logs: ReadLogs
) -> None:
    events = await sse(gateway, ask(model))
    assert events[0]["choices"][0]["delta"]["content"]
    assert events[-1]["error"]["code"] == "provider_unavailable"
    assert "[DONE]" not in events
    [logged] = [line for line in read_logs() if line["event"] == "provider_error"]
    assert logged["kind"] == "unavailable"


async def test_mid_stream_failure_raises_in_the_sdk(gateway: Gateway) -> None:
    received = []
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="mock/stream-error",
            messages=[{"role": "user", "content": "one two three"}],
            stream=True,
        )

        async def read() -> None:
            async for chunk in stream:
                received.append(chunk.choices[0].delta.content)

        with pytest.raises(openai.APIError, match="mock is unavailable"):
            await read()
    assert received == ["one"]


# --- Client disconnects --------------------------------------------------------------------


def disconnects(lines: list[dict[str, Any]]) -> list[str]:
    return [line["stage"] for line in lines if line["event"] == "client_disconnected"]


async def test_leaving_mid_stream_stops_the_provider_call(
    gateway: Gateway, read_logs: ReadLogs
) -> None:
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="gemini/endless", messages=[{"role": "user", "content": "hi"}], stream=True
        )
        assert (await anext(aiter(stream))).choices[0].delta.content == "Hello"
        assert not gateway.upstream.stream_closed.is_set()
        await stream.close()
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)
    await asyncio.sleep(0.1)
    assert disconnects(read_logs()) == ["streaming"]


async def test_leaving_while_the_provider_is_quiet_stops_the_call(gateway: Gateway) -> None:
    """There is no chunk to send here, so waiting for a failed write would notice nothing."""
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="gemini/stalls", messages=[{"role": "user", "content": "hi"}], stream=True
        )
        await anext(aiter(stream))
        await stream.close()
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)


@pytest.mark.parametrize("stream", [False, True])
async def test_leaving_before_the_reply_starts_stops_the_call(
    gateway: Gateway, stream: bool, read_logs: ReadLogs
) -> None:
    async with gateway.http() as client:
        with pytest.raises(httpx.ReadTimeout):
            await client.post(
                "/v1/chat/completions", json=ask("gemini/silent", stream=stream), timeout=0.3
            )
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)
    await asyncio.sleep(0.1)
    lines = read_logs()
    assert disconnects(lines) == ["before_response"]
    assert [line["status"] for line in lines if line["event"] == "request"] == [499]


async def test_a_complete_stream_is_not_logged_as_a_disconnect(
    gateway: Gateway, read_logs: ReadLogs
) -> None:
    await sse(gateway, ask("mock/echo"))
    assert disconnects(read_logs()) == []


# --- Timeouts ------------------------------------------------------------------------------


async def test_first_chunk_may_take_longer_than_the_gap_limit(migrated_database: str) -> None:
    """A thinking model: 0.6s of silence first, although later gaps may only be 0.3s."""
    async with running_gateway(
        migrated_database,
        provider_first_chunk_timeout_seconds=5,
        provider_chunk_gap_timeout_seconds=0.3,
    ) as gateway:
        events = await sse(gateway, ask("gemini/slow-start"))
    assert events[-1] == "[DONE]"


async def test_first_chunk_timeout_is_a_504(migrated_database: str) -> None:
    async with (
        running_gateway(migrated_database, provider_first_chunk_timeout_seconds=0.3) as gateway,
        gateway.http() as client,
    ):
        started = time.perf_counter()
        response = await client.post("/v1/chat/completions", json=ask("gemini/silent", stream=True))
        assert time.perf_counter() - started < 2
        assert response.status_code == 504
        assert response.json()["error"]["code"] == "provider_timeout"
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)


async def test_gap_timeout_ends_the_stream_with_an_error(migrated_database: str) -> None:
    async with running_gateway(
        migrated_database,
        provider_first_chunk_timeout_seconds=5,
        provider_chunk_gap_timeout_seconds=0.3,
    ) as gateway:
        started = time.perf_counter()
        events = await sse(gateway, ask("gemini/stalls"))
        assert time.perf_counter() - started < 2
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)
    assert events[0]["choices"][0]["delta"]["content"] == "Hello"
    assert events[-1]["error"]["code"] == "provider_timeout"


async def test_response_timeout_without_streaming(migrated_database: str) -> None:
    async with (
        running_gateway(migrated_database, provider_response_timeout_seconds=0.3) as gateway,
        gateway.http() as client,
    ):
        response = await client.post("/v1/chat/completions", json=ask("gemini/silent"))
        assert response.status_code == 504
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)


# --- Database connections ------------------------------------------------------------------


async def test_open_streams_do_not_hold_database_connections(gateway: Gateway) -> None:
    pool = gateway.app.state.engine.pool
    streams = 20
    assert pool.size() + pool._max_overflow < streams  # More streams than connections.

    async with gateway.sdk() as client, asyncio.timeout(10):

        async def open_stream() -> Any:
            stream = await client.chat.completions.create(
                model="gemini/endless",
                messages=[{"role": "user", "content": "hi"}],
                stream=True,
            )
            await anext(aiter(stream))
            return stream

        opened = await asyncio.gather(*(open_stream() for _ in range(streams)))
        assert pool.checkedout() == 0
        assert (await client.models.list()).data  # Another caller still gets through.
        await asyncio.gather(*(stream.close() for stream in opened))


async def test_waiting_for_a_provider_does_not_hold_a_database_connection(
    gateway: Gateway,
) -> None:
    async with gateway.http() as client:
        waiting = asyncio.create_task(
            client.post("/v1/chat/completions", json=ask("gemini/silent"))
        )
        await asyncio.wait_for(gateway.upstream.received.wait(), 5)
        assert gateway.app.state.engine.pool.checkedout() == 0
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
