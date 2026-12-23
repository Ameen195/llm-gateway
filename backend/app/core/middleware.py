"""Request IDs and the one-line-per-request log.

This is a plain ASGI middleware rather than Starlette's BaseHTTPMiddleware (what
`@app.middleware("http")` uses). BaseHTTPMiddleware runs the endpoint in a separate task and
relays the body through a queue, which gets in the way of streaming and of noticing that the
client disconnected. Wrapping `send` adds nothing between the endpoint and the client.
"""

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"
# Callers may supply their own ID to correlate logs, but it ends up in our logs and response
# headers, so anything long or unusual is replaced instead of trusted.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")

log = structlog.stdlib.get_logger("app.request")


def _resolve_request_id(supplied: str | None) -> str:
    if supplied is not None and _VALID_REQUEST_ID.fullmatch(supplied):
        return supplied
    return uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        status: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            started = time.perf_counter()
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception:
                log.exception("unhandled_error")
                if status is not None:
                    # Part of the response is already out. Re-raise so the server drops the
                    # connection and the client can tell the response is incomplete.
                    raise
                response = JSONResponse(
                    {"error": {"message": "Internal server error", "request_id": request_id}},
                    status_code=500,
                )
                await response(scope, receive, send_with_request_id)
            finally:
                # Path only: headers, query strings and bodies can hold keys or prompts.
                # status is null if the client left before a response started.
                log.info(
                    "request",
                    method=scope["method"],
                    path=scope["path"],
                    status=status,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
