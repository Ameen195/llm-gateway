"""Server-Sent Events, and stopping work as soon as the client has gone."""

import asyncio
import json
from collections.abc import AsyncGenerator, Coroutine
from typing import Any

import structlog
from fastapi import Request
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.api.errors import record_failure, to_api_error
from app.core.errors import ClientDisconnectedError
from app.providers.base import JsonObject, ProviderError
from app.services.request_log import RequestRecord
from app.services.shared_calls import SlowReaderError

log = structlog.stdlib.get_logger("app.stream")


async def until_disconnect[T](request: Request, work: Coroutine[Any, Any, T]) -> T:
    """Run `work`, cancelling it if the client leaves first.

    Starlette only watches for this while it is sending a stream. Without this, a client that
    gives up during a long wait would still use up provider quota.
    """

    async def disconnected() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    task = asyncio.create_task(work)
    watcher = asyncio.create_task(disconnected())
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            log.info("client_disconnected", stage="before_response")
            raise ClientDisconnectedError
        return task.result()
    finally:
        task.cancel()
        watcher.cancel()
        # Wait for the cancelled work to finish closing its provider connection.
        await asyncio.gather(task, watcher, return_exceptions=True)


class EventStream(StreamingResponse):
    """Sends chunks as Server-Sent Events, and closes their source however the response ends.

    `record` is None if something else finishes the request's log entry: a shared provider call
    can go on after the client that started it has left.
    """

    def __init__(
        self,
        first: JsonObject,
        rest: AsyncGenerator[JsonObject],
        record: RequestRecord | None,
        headers: dict[str, str],
        *,
        include_usage: bool,
    ) -> None:
        self._rest = rest
        self._record = record
        self._events = _encode(first, rest, record, include_usage)
        super().__init__(
            self._events,
            media_type="text/event-stream",
            # Ask proxies, such as Render's, to pass chunks on rather than collect them.
            headers={**headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Starlette stops reading when the client leaves but does not close the generator.
            # Close both: `_events` may not have started, and then would not close `_rest`.
            await self._events.aclose()
            await self._rest.aclose()
            # Does nothing if the stream ended normally or with an error: those are recorded
            # already. What is left is a client that went away, or a shutdown.
            if self._record is not None:
                self._record.finish("cancelled", self.status_code)


async def _encode(
    first: JsonObject,
    rest: AsyncGenerator[JsonObject],
    record: RequestRecord | None,
    include_usage: bool,
) -> AsyncGenerator[bytes]:
    finished = False
    try:
        yield _event(first, include_usage)
        async for chunk in rest:
            if chunk.get("choices") or include_usage:
                yield _event(chunk, include_usage)
        finished = True
        if record is not None:
            record.finish("ok", 200)
        yield b"data: [DONE]\n\n"
    except (ProviderError, SlowReaderError) as exc:
        # The 200 has already been sent, so the error has to travel inside the stream.
        # Leaving out [DONE] tells the client that the reply is incomplete.
        finished = True
        if record is not None:
            record_failure(record, exc, already_sent=200)
        error = to_api_error(exc)
        assert error is not None  # noqa: S101
        yield _event(error.body)
    except Exception as exc:
        if record is not None:
            record_failure(record, exc, already_sent=200)
        raise
    finally:
        if not finished:
            log.info("client_disconnected", stage="streaming")


def _event(payload: JsonObject, include_usage: bool = False) -> bytes:
    if include_usage and payload.get("choices"):
        payload = {**payload, "usage": None}  # As OpenAI does on every chunk but the last.
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode()
