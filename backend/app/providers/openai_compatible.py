"""Adapter for providers with an OpenAI-compatible API. Gemini and Groq both have one."""

import json
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping
from typing import Any

import httpx
from pydantic import SecretStr

from app.providers.base import ChatRequest, ErrorKind, JsonObject, ProviderError
from app.providers.catalog import ProviderConfig

_KIND_BY_STATUS: dict[int, ErrorKind] = {
    400: "bad_request",
    401: "rejected",
    403: "rejected",
    404: "rejected",
    408: "timeout",
    413: "bad_request",
    422: "bad_request",
    429: "rate_limited",
    504: "timeout",
}
_MAX_DETAIL = 500


class OpenAICompatibleProvider:
    def __init__(
        self,
        name: str,
        config: ProviderConfig,
        api_key: SecretStr,
        connect_timeout_seconds: float,
        on_headers: Callable[[str, Mapping[str, str]], None] = lambda model, headers: None,
    ) -> None:
        self.name = name
        self.models = config.models
        self._api_key = api_key
        self._on_headers = on_headers  # They say how much of the quota is left.
        self._client = httpx.AsyncClient(
            base_url=config.base_url,
            headers={
                "Authorization": f"Bearer {api_key.get_secret_value()}",
                "Content-Type": "application/json",
            },
            # Only connecting is limited here. httpx has a single read timeout, but the first
            # chunk needs a longer limit than later ones, so the router times both.
            timeout=httpx.Timeout(
                None, connect=connect_timeout_seconds, pool=connect_timeout_seconds
            ),
        )

    async def complete(self, request: ChatRequest, model: str) -> JsonObject:
        try:
            response = await self._client.post(
                "/chat/completions", content=self._encode(_body(request, model))
            )
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        self._on_headers(model, response.headers)
        if not response.is_success:
            raise self._status_error(response)
        reply = self._parse(response.content)
        if not reply.get("choices"):
            raise self._unavailable("reply has no choices")
        return reply

    async def stream(self, request: ChatRequest, model: str) -> AsyncGenerator[JsonObject]:
        body = _body(request, model)
        # Always ask for token counts: the gateway needs them even if the app does not.
        body["stream"] = True
        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
        decoder = SSEDecoder()
        try:
            # Leaving this block for any reason, cancellation included, closes the connection,
            # which is what tells the provider to stop generating.
            async with self._client.stream(
                "POST", "/chat/completions", content=self._encode(body)
            ) as response:
                self._on_headers(model, response.headers)
                if not response.is_success:
                    await response.aread()
                    raise self._status_error(response)
                async for data in response.aiter_bytes():
                    for event in decoder.feed(data):
                        if event == b"[DONE]":
                            return
                        yield self._parse(event)
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from exc
        # Without [DONE] the reply was cut short. Say so, rather than pass it off as complete.
        raise self._unavailable("stream ended without [DONE]")

    async def aclose(self) -> None:
        await self._client.aclose()

    def _encode(self, body: JsonObject) -> bytes:
        """Escape everything outside ASCII, so half an emoji (a lone surrogate) is passed on.

        httpx's json= fails on that, and on NaN, with an error that would become a 500.
        """
        try:
            return json.dumps(body, allow_nan=False).encode()
        except ValueError as exc:
            message = "The request contains NaN or Infinity, which JSON does not allow."
            raise ProviderError("bad_request", self.name, message, refused=True) from exc

    def _parse(self, data: bytes) -> JsonObject:
        try:
            parsed = json.loads(data)
        except ValueError as exc:
            raise self._unavailable("reply is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise self._unavailable("reply is not a JSON object")
        if parsed.get("error"):
            raise self._unavailable(self._redact(_error_message(parsed)))
        # Groq's own extra field. It repeats the token counts an app may not have asked for.
        parsed.pop("x_groq", None)
        return parsed

    def _status_error(self, response: httpx.Response) -> ProviderError:
        try:
            upstream_message = _error_message(response.json())
        except ValueError:
            upstream_message = ""
        upstream_message = self._redact(upstream_message)
        kind = _KIND_BY_STATUS.get(response.status_code, "unavailable")
        # Google answers 400, not 401, when the key itself is wrong.
        if kind == "bad_request" and "api key" in upstream_message.lower():
            kind = "rejected"

        messages: dict[ErrorKind, str] = {
            "rate_limited": f"{self.name} is rate limiting requests.",
            "timeout": f"{self.name} took too long to answer.",
            "unavailable": f"{self.name} is unavailable.",
            "bad_request": upstream_message or f"{self.name} rejected the request.",
            "rejected": f"The gateway's access to this {self.name} model is not working.",
        }
        return ProviderError(
            kind,
            self.name,
            messages[kind],
            detail=f"HTTP {response.status_code}: {upstream_message}",
            retry_after=response.headers.get("retry-after"),
            refused=True,
        )

    def _transport_error(self, exc: httpx.HTTPError) -> ProviderError:
        detail = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, httpx.TimeoutException):
            # The only timeouts httpx applies here are for connecting, so nothing was sent.
            message = f"Could not connect to {self.name} in time."
            return ProviderError("timeout", self.name, message, detail=detail, refused=True)
        return self._unavailable(detail, refused=isinstance(exc, httpx.ConnectError))

    def _unavailable(self, detail: str, *, refused: bool = False) -> ProviderError:
        message = f"{self.name} is unavailable."
        return ProviderError("unavailable", self.name, message, detail=detail, refused=refused)

    def _redact(self, text: str) -> str:
        """Providers sometimes quote the key back in an error. Never pass that on."""
        return text.replace(self._api_key.get_secret_value(), "[redacted]")[:_MAX_DETAIL]


class SSEDecoder:
    """Turns bytes from a Server-Sent Events stream into the payload of each `data:` line.

    httpx's aiter_lines() is not safe here: it also splits on characters such as U+2028, which
    JSON allows inside a string, so one unusual reply would arrive as broken JSON.
    """

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, data: bytes) -> Iterator[bytes]:
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        for line in lines:
            # Skips blank separators and ": keep-alive" comments.
            if line.startswith(b"data:"):
                yield line.removeprefix(b"data:").strip()


def _body(request: ChatRequest, model: str) -> JsonObject:
    return {**request.model_dump(exclude_unset=True), "model": model}


def _error_message(payload: Any) -> str:
    """Read OpenAI's {"error": {"message": ...}}, which Google wraps in a list."""
    if isinstance(payload, list) and payload:
        payload = payload[0]
    error = payload.get("error") if isinstance(payload, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    return message if isinstance(message, str) else ""
