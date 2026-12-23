"""Real local servers. Disconnects and broken streams only behave realistically over a socket."""

import asyncio
import json
import socket
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp


@asynccontextmanager
async def serve(app: ASGIApp) -> AsyncIterator[str]:
    """Run an app on a free port and yield its URL."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=1)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task


def chunk(content: str | None = None, **extra: Any) -> dict[str, Any]:
    delta = {} if content is None else {"content": content}
    finish = "stop" if content is None else None
    return {
        "id": "up-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "upstream-name",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
TOOL_CALL = {"type": "function", "function": {"name": "find", "arguments": '{"q":1}'}}
HELIUM_USAGE = {"completion_tokens": 35, "prompt_tokens": 82, "total_tokens": 319}
_USAGE_BY_MODEL = {"thinks-out-of-sight": HELIUM_USAGE, "no-usage": None}


@dataclass
class FakeProvider:
    """Stands in for Gemini and Groq. The model name picks what it does."""

    requests: list[dict[str, Any]] = field(default_factory=list)
    authorization: list[str] = field(default_factory=list)
    # What a model should do next, instead of what its name says: {"ok": ["500", "ok"]}.
    plan: dict[str, list[str]] = field(default_factory=dict)
    embedding: str = "works"
    embedded: list[dict[str, Any]] = field(default_factory=list)
    embedding_keys: list[str] = field(default_factory=list)
    received: asyncio.Event = field(default_factory=asyncio.Event)
    stream_closed: asyncio.Event = field(default_factory=asyncio.Event)

    models = (
        "ok",
        "usage-on-last-chunk",
        "usage-on-every-chunk",
        "thinks-out-of-sight",
        "no-usage",
        "unpriced",
        "unique",
        "calls-tool",
        "hits-limit",
        "filtered",
        "long",
        "paced",
        "unusual-characters",
        "slow-start",
        "silent",
        "stalls",
        "endless",
        "cut-off",
        "drops-connection",
        "error-event",
        "not-json",
        "empty",
        "429",
        "429-bare",
        "429-soon",
        "500",
        "503-html",
        "400",
        "400-bad-key",
        "401",
        "404",
    )

    async def wait_for_requests(self, requests: int) -> None:
        """Wait until this many requests have arrived."""
        while len(self.requests) < requests:
            await asyncio.sleep(0.01)

    @property
    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/v1/chat/completions", self._chat, methods=["POST"]),
                Route("/v1beta/models/{model}", self._embed, methods=["POST"]),
            ]
        )

    async def _embed(self, request: Request) -> Response:
        """Google's embedContent. `embedding` says what to do instead of answering."""
        self.embedded.append(await request.json())
        self.embedding_keys.append(request.headers["x-goog-api-key"])
        if self.embedding == "hangs":
            await asyncio.wait_for(self._disconnected(request), 10)
        if self.embedding == "fails":
            return JSONResponse({"error": {"message": "overloaded"}}, 503)
        size = 5 if self.embedding == "wrong-size" else 768
        vector = [1.0] + [0.0] * (size - 1)
        return JSONResponse(
            {"embedding": {"values": vector}, "usageMetadata": {"promptTokenCount": 12}}
        )

    async def _chat(self, request: Request) -> Response:
        body = await request.json()
        self.requests.append(body)
        self.authorization.append(request.headers["authorization"])
        self.received.set()
        model: str = body["model"]
        if self.plan.get(model):
            model = self.plan[model].pop(0)
        if model == "slow-401":
            await asyncio.sleep(0.2)
            model = "401"
        if model[:3].isdecimal():
            return self._error(model, request.headers["authorization"])
        if model == "silent":
            try:
                await asyncio.wait_for(self._disconnected(request), 10)
            finally:
                self.stream_closed.set()
        if body.get("stream"):
            return StreamingResponse(self._stream(model), media_type="text/event-stream")
        if model == "not-json":
            return Response("<html>oops</html>")
        message: dict[str, Any] = {"role": "assistant", "content": "Hello there"}
        finish = {"hits-limit": "length", "filtered": "content_filter"}.get(model, "stop")
        if model == "unique":
            message["content"] = f"Answer {len(self.requests)}"
            await asyncio.sleep(0.2)
        elif model == "long":
            message["content"] = "x" * 70_000
        elif model == "calls-tool":
            message |= {"content": None, "tool_calls": [{"id": "call_1", **TOOL_CALL}]}
            finish = "tool_calls"
        choices = [{"index": 0, "message": message, "finish_reason": finish}]
        return JSONResponse(
            {
                "id": "up-1",
                "object": "chat.completion",
                "created": 1,
                "model": "upstream-name",
                "choices": [] if model == "empty" else choices,
                "usage": _USAGE_BY_MODEL.get(model, USAGE),
                "x_groq": {"id": "req_1"},
            }
        )

    async def _disconnected(self, request: Request) -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    def _error(self, model: str, authorization: str) -> Response:
        key = authorization.removeprefix("Bearer ")
        match model:
            case "429":
                error = {"message": "Rate limit reached in organization org_123"}
                return JSONResponse({"error": error}, 429, headers={"Retry-After": "7"})
            case "429-bare":
                return JSONResponse({"error": {"message": "Slow down"}}, 429)
            case "429-soon":
                error = {"message": "Slow down"}
                return JSONResponse({"error": error}, 429, headers={"Retry-After": "0.2"})
            case "503-html":
                return Response("<html>down</html>", 503)
            case "400":
                return JSONResponse({"error": {"message": f"max_tokens too big ({key})"}}, 400)
            case "400-bad-key":  # Google's status and list wrapper for a wrong key
                return JSONResponse([{"error": {"message": "API key not valid."}}], 400)
            case _:
                return JSONResponse({"error": {"message": f"failed for {key}"}}, int(model))

    async def _stream(self, model: str) -> AsyncGenerator[bytes]:
        try:
            async for item in self._events(model):
                data = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                yield f"data: {data}\n\n".encode()
        finally:
            self.stream_closed.set()

    async def _events(self, model: str) -> AsyncGenerator[dict[str, Any] | str]:
        every = {"usage": USAGE} if model == "usage-on-every-chunk" else {}
        if model == "thinks-out-of-sight":
            # What gemini-helium really sent: running counts, with 202 thinking tokens that are
            # only in the total. Then it stalls, so a client can leave.
            yield chunk(
                "18", usage={"completion_tokens": 30, "prompt_tokens": 82, "total_tokens": 314}
            )
            yield chunk(" sheep", usage=HELIUM_USAGE)
            await asyncio.sleep(10)
        if model == "unique":
            number = len(self.requests)
            yield chunk("Answer")
            await asyncio.sleep(0.2)
            yield chunk(f" {number}")
            yield chunk(None, usage=USAGE)
            yield "[DONE]"
            return
        if model == "paced":
            for word in range(10):
                yield chunk(f"{word} ")
                await asyncio.sleep(0.05)
            yield chunk(None, usage=USAGE)
            yield "[DONE]"
            return
        if model == "long":
            for _ in range(70):
                yield chunk("x" * 1_000)
            yield chunk(None, usage=USAGE)
            yield "[DONE]"
            return
        if model == "calls-tool":
            call = {"index": 0, "id": "call_1", "type": "function"}
            start = {"function": {"name": "find", "arguments": ""}}
            for part in (
                {**call, **start},
                *({"index": 0, "function": {"arguments": a}} for a in ('{"q"', ":1}")),
            ):
                item = chunk("")
                item["choices"][0]["delta"] = {"tool_calls": [part]}
                yield item
            last = chunk(None, usage=USAGE)
            last["choices"][0]["finish_reason"] = "tool_calls"
            yield last
            yield "[DONE]"
            return
        if model in ("hits-limit", "filtered"):
            yield chunk("Hello")
            last = chunk(None, usage=USAGE)
            reasons = {"hits-limit": "length", "filtered": "content_filter"}
            last["choices"][0]["finish_reason"] = reasons[model]
            yield last
            yield "[DONE]"
            return
        if model == "no-usage":
            yield chunk("Hello there")
            yield chunk(None)
            yield "[DONE]"
            return
        if model == "empty":
            yield "[DONE]"
            return
        if model == "not-json":
            yield "{oops"
            return
        if model == "slow-start":
            await asyncio.sleep(0.6)
        yield chunk("Hello", **every)
        match model:
            case "stalls":
                await asyncio.sleep(10)
            case "endless":
                while True:
                    await asyncio.sleep(0.02)
                    yield chunk(" again")
            case "cut-off":
                return
            case "drops-connection":
                raise ConnectionAbortedError("simulated crash")
            case "error-event":
                yield {"error": {"message": "overloaded", "code": 503}}
                return
            case "unusual-characters":
                yield chunk(" a\u2028b\u0085c é 你好")
        yield chunk(" there", **every)
        if model in ("usage-on-last-chunk", "usage-on-every-chunk"):
            yield chunk(None, usage=USAGE)
        else:
            yield chunk(None, x_groq={"usage": USAGE})
            yield {**chunk(None), "choices": [], "usage": USAGE}
        yield "[DONE]"
