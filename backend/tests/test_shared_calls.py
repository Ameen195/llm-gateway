"""Identical requests at the same time: who may share, and what happens when one is slow."""

import asyncio
import socket
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.providers.base import JsonObject, ProviderError
from app.services.shared_calls import Reader, SharedCall, SharedCalls, SlowReaderError
from app.services.usage import TokenUsage
from tests.conftest import Gateway
from tests.servers import chunk
from tests.test_cache import ask, send, text_of

BOTH = pytest.mark.parametrize("stream", [False, True])


async def together(gateway: Gateway, *bodies: dict[str, Any]) -> list[httpx.Response]:
    async with gateway.http() as client:
        return await asyncio.gather(
            *(client.post("/v1/chat/completions", json=body) for body in bodies)
        )


# --- Through the gateway -------------------------------------------------------------------


@BOTH
async def test_identical_requests_make_one_provider_call(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    responses = await together(gateway, *[ask("gemini/unique", stream=stream)] * 10)
    assert len(gateway.upstream.requests) == 1
    assert {text_of(response) for response in responses} == {"Answer 1"}
    assert sorted(response.headers["X-Cache"] for response in responses) == ["HIT"] * 9 + ["MISS"]

    rows = await gateway.logs()
    assert sorted(row.cache_status for row in rows) == ["joined"] * 9 + ["miss"]
    for row in rows:
        joined = row.cache_status == "joined"
        assert row.cost_usd == (0 if joined else Decimal("0.000011"))
        assert row.saved_usd == (Decimal("0.000011") if joined else None)
        assert row.attempts == (0 if joined else 1)
    if stream:
        ids = {response.text.split('"id":"')[1].split('"')[0] for response in responses}
        assert len(ids) == 10


@BOTH
async def test_ordinary_requests_each_get_their_own_answer(gateway: Gateway, stream: bool) -> None:
    """The same creative prompt twice is meant to give two results, cache or no cache."""
    await gateway.cache()
    creative = ask("gemini/unique", temperature=0.9, stream=stream)
    unset = {name: value for name, value in creative.items() if name != "temperature"}
    responses = await together(gateway, creative, creative, unset, unset)
    assert len(gateway.upstream.requests) == 4
    assert len({text_of(response) for response in responses}) == 4
    assert all("X-Cache" not in response.headers for response in responses)


async def test_a_request_that_opted_out_does_not_join(gateway: Gateway) -> None:
    await gateway.cache()
    first = asyncio.create_task(send(gateway, ask("gemini/unique")))
    await gateway.upstream.wait_for_requests(1)
    second = await send(gateway, ask("gemini/unique"), "off")
    assert text_of(second) == "Answer 2"
    assert text_of(await first) == "Answer 1"


async def test_streamed_and_whole_replies_share_a_call(gateway: Gateway) -> None:
    await gateway.cache()
    for first in (False, True):
        gateway.upstream.requests.clear()
        content = f"started with stream={first}"
        body = ask("gemini/unique", content)
        responses = await together(
            gateway, {**body, "stream": first}, {**body, "stream": not first}
        )
        assert len(gateway.upstream.requests) == 1
        assert {text_of(response) for response in responses} == {"Answer 1"}


async def test_joining_late_gives_the_whole_reply(gateway: Gateway) -> None:
    await gateway.cache()
    body = ask("gemini/paced", stream=True)
    first = asyncio.create_task(send(gateway, body))
    await gateway.upstream.wait_for_requests(1)
    await asyncio.sleep(0.25)
    late = await send(gateway, body)
    assert late.headers["X-Cache"] == "HIT"
    assert text_of(late) == text_of(await first) == "0 1 2 3 4 5 6 7 8 9 "
    assert len(gateway.upstream.requests) == 1


@BOTH
async def test_the_first_client_leaving_does_not_stop_the_others(
    gateway: Gateway, stream: bool
) -> None:
    await gateway.cache()
    body = ask("gemini/paced" if stream else "gemini/unique", stream=stream)
    async with gateway.http() as client:
        first = asyncio.create_task(client.post("/v1/chat/completions", json=body))
        await gateway.upstream.wait_for_requests(1)
        second = asyncio.create_task(send(gateway, body))
        await asyncio.sleep(0.1)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
    response = await second
    assert response.headers["X-Cache"] == "HIT"
    assert text_of(response) == ("0 1 2 3 4 5 6 7 8 9 " if stream else "Answer 1")
    assert len(gateway.upstream.requests) == 1

    left, stayed = sorted(await gateway.logs(), key=lambda row: row.cache_status != "miss")
    # The call was made for the client that left, so its row has the real and full cost.
    assert (left.status, left.cache_status, left.tokens_estimated) == ("cancelled", "miss", False)
    assert left.cost_usd == Decimal("0.000011")
    assert (stayed.status, stayed.cache_status, stayed.cost_usd) == ("ok", "joined", 0)
    assert (await send(gateway, body)).headers["X-Cache"] == "HIT"  # And it was saved.


@BOTH
async def test_when_everyone_leaves_the_provider_call_stops(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    body = ask("gemini/silent", stream=stream)
    async with gateway.http() as client:
        both = [asyncio.create_task(client.post("/v1/chat/completions", json=body)) for _ in "ab"]
        await gateway.upstream.wait_for_requests(1)
        await asyncio.sleep(0.1)
        both[0].cancel()
        await asyncio.sleep(0.2)
        assert not gateway.upstream.stream_closed.is_set()
        both[1].cancel()
        await asyncio.wait_for(gateway.upstream.stream_closed.wait(), 2)
        await asyncio.gather(*both, return_exceptions=True)
    rows = await gateway.logs()
    assert [row.status for row in rows] == ["cancelled", "cancelled"]
    assert sorted(row.cost_usd > 0 for row in rows) == [False, True]
    assert gateway.app.state.shared_calls._calls == {}


@BOTH
async def test_a_failure_is_shared_and_not_kept(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    gateway.upstream.plan["unique"] = ["slow-401"]
    responses = await together(gateway, *[ask("gemini/unique", stream=stream)] * 5)
    failed = [response for response in responses if response.status_code == 502]
    assert len(failed) == 5
    assert len(gateway.upstream.requests) == 1
    assert {response.headers["x-should-retry"] for response in failed} == {"false"}
    again = await send(gateway, ask("gemini/unique", stream=stream))
    assert (again.status_code, again.headers["X-Cache"]) == (200, "MISS")


@BOTH
async def test_everyone_shares_a_fallback_and_can_see_it(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    await gateway.fall_back(silent=["groq/unique"])
    gateway.upstream.plan["silent"] = ["slow-401"]
    responses = await together(gateway, *[ask("gemini/silent", stream=stream)] * 4)
    assert {response.headers["X-Gateway-Model"] for response in responses} == {"groq/unique"}
    assert sorted(r.headers["X-Cache"] for r in responses) == ["HIT", "HIT", "HIT", "MISS"]
    for row in await gateway.logs():
        assert (row.provider, row.provider_model) == ("groq", "unique")
        if row.cache_status == "joined":
            # What this request would have cost: it would have used the same fallback.
            assert row.saved_usd == Decimal("0.000011")
    gateway.upstream.plan["silent"] = ["401"]
    assert (await send(gateway, ask("gemini/silent"))).headers["X-Cache"] == "MISS"


async def test_a_client_that_stops_reading_does_not_hold_up_the_others(gateway: Gateway) -> None:
    await gateway.cache()
    gateway.app.state.shared_calls._max_window_bytes = 20_000
    body = ask("gemini/long", stream=True)
    host, port = gateway.url.removeprefix("http://").split(":")
    payload = httpx.Request("POST", gateway.url, json=body).content
    with socket.socket() as stuck:
        stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1_024)
        stuck.setblocking(False)
        loop = asyncio.get_running_loop()
        await loop.sock_connect(stuck, (host, int(port)))
        head = (
            f"POST /v1/chat/completions HTTP/1.1\r\nHost: {host}\r\nAuthorization: Bearer"
            f" {gateway.key}\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}"
            "\r\n\r\n"
        )
        await loop.sock_sendall(stuck, head.encode() + payload)
        async with asyncio.timeout(5):
            await gateway.upstream.wait_for_requests(1)
            response = await send(gateway, body)
    assert text_of(response) == "x" * 70_000


# --- The window, without a network -----------------------------------------------------------


def big(number: int) -> JsonObject:
    return chunk(f"{number:04}" + "x" * 900)  # about 1 KB each


async def collect(reader: Reader, delay: float = 0.0) -> list[str]:
    received = []
    async for item in reader.chunks():
        received.append(item["choices"][0]["delta"].get("content", "")[:4])
        await asyncio.sleep(delay)
    return received


def shared(limit: int, chunks: int, largest: list[int]) -> tuple[SharedCalls, SharedCall]:
    calls = SharedCalls(max_window_bytes=limit)

    async def work(call: SharedCall) -> None:
        call.started("m")
        for number in range(chunks):
            await call.add(big(number))
            largest.append(call._window_bytes)
            await asyncio.sleep(0)
        call.finish(call.built_reply(), TokenUsage(1, 1))

    return calls, calls.start("key", live=True, work=work)


async def test_a_slow_reader_is_cut_off_and_memory_stays_limited() -> None:
    largest: list[int] = []
    _, call = shared(limit=10_000, chunks=200, largest=largest)
    fast = call.open_reader(live=True, leads=True)
    slow = call.open_reader(live=True, leads=False)
    results = await asyncio.wait_for(
        asyncio.gather(collect(fast), collect(slow, delay=0.05), return_exceptions=True), 5
    )
    assert results[0] == [f"{number:04}" for number in range(200)]
    assert isinstance(results[1], SlowReaderError)
    assert max(largest) <= 11_500  # 200 KB passed through.


async def test_the_first_client_can_be_the_slow_one() -> None:
    _, call = shared(limit=10_000, chunks=100, largest=[])
    slow = call.open_reader(live=True, leads=True)
    fast = call.open_reader(live=True, leads=False)
    results = await asyncio.wait_for(
        asyncio.gather(collect(slow, delay=0.05), collect(fast), return_exceptions=True), 5
    )
    assert isinstance(results[0], SlowReaderError)
    assert len(results[1]) == 100  # type: ignore[arg-type]


async def test_a_slow_reader_on_its_own_makes_the_provider_wait() -> None:
    largest: list[int] = []
    _, call = shared(limit=10_000, chunks=40, largest=largest)
    reader = call.open_reader(live=True, leads=True)
    received = await asyncio.wait_for(collect(reader, delay=0.005), 5)
    assert received == [f"{number:04}" for number in range(40)]
    assert max(largest) <= 11_500


async def test_nobody_joins_once_the_beginning_is_gone() -> None:
    calls, call = shared(limit=10_000, chunks=30, largest=[])
    reader = call.open_reader(live=True, leads=True)
    assert calls.find("key") is call
    chunks = reader.chunks()
    for _ in range(15):
        await anext(chunks)
    assert calls.find("key") is None
    await chunks.aclose()


async def test_someone_waiting_for_the_whole_reply_does_not_count_as_slow() -> None:
    _, call = shared(limit=10_000, chunks=100, largest=[])
    waiting = call.open_reader(live=False, leads=True)
    fast = call.open_reader(live=True, leads=False)

    async def whole() -> JsonObject:
        with waiting:
            return await waiting.reply()

    reply, chunks = await asyncio.wait_for(asyncio.gather(whole(), collect(fast)), 5)
    assert len(chunks) == 100
    assert len(reply["choices"][0]["message"]["content"]) == 100 * 904


async def test_an_abandoned_call_is_cancelled() -> None:
    stopped = asyncio.Event()

    async def forever(call: SharedCall) -> None:
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()

    calls = SharedCalls()
    call = calls.start("key", live=False, work=forever)
    first, second = (call.open_reader(live=False, leads=leads) for leads in (True, False))
    await asyncio.sleep(0)
    call.close_reader(first)
    call.close_reader(first)  # Closing twice must not count twice.
    await asyncio.sleep(0.01)
    assert not stopped.is_set()
    call.close_reader(second)
    await asyncio.wait_for(stopped.wait(), 1)
    assert call.leader_left
    assert calls.find("key") is None


@pytest.mark.parametrize("live", [False, True])
async def test_errors_reach_every_reader(live: bool) -> None:
    async def fails(call: SharedCall) -> None:
        call.fail(ProviderError("unavailable", "p", "down"))

    work: Callable[[SharedCall], Awaitable[None]] = fails
    call = SharedCalls().start("key", live=live, work=work)
    readers = [call.open_reader(live=live, leads=index == 0) for index in range(3)]
    waiting = [collect(r) if live else r.reply() for r in readers]
    results = await asyncio.gather(*waiting, return_exceptions=True)
    assert [type(result) for result in results] == [ProviderError] * 3
