"""What the gateway needs from a provider, and nothing about any particular one."""

from collections.abc import AsyncGenerator
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

type JsonObject = dict[str, Any]

ErrorKind = Literal[
    "rate_limited",
    "timeout",
    "unavailable",
    "bad_request",  # the app's request is at fault
    "rejected",  # our setup is at fault: a bad provider key or a retired model
]


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="allow")

    include_usage: bool | None = None


class ChatRequest(BaseModel):
    """An OpenAI chat request.

    Only the fields the gateway acts on are declared. Everything else (temperature, tools,
    response_format and so on) is kept and passed to the provider unchanged, so new OpenAI
    options work without a gateway release.
    """

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[JsonObject] = Field(min_length=1)
    stream: bool | None = None
    stream_options: StreamOptions | None = None

    @property
    def wants_usage_chunk(self) -> bool:
        return self.stream_options is not None and bool(self.stream_options.include_usage)


class ProviderError(Exception):
    """A provider failure, reduced to what the gateway needs to react to it.

    `message` is safe to show the calling app. `detail` is for our logs only. `refused` means
    the provider answered with an error or was never reached, so it did nothing to bill for.
    """

    def __init__(
        self,
        kind: ErrorKind,
        provider: str,
        message: str,
        *,
        detail: str = "",
        retry_after: str | None = None,
        refused: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.provider = provider
        self.message = message
        self.detail = detail
        self.retry_after = retry_after
        self.refused = refused


class Provider(Protocol):
    """`model` is the provider's own model name, without the gateway's prefix."""

    @property
    def name(self) -> str: ...

    @property
    def models(self) -> tuple[str, ...]: ...

    async def complete(self, request: ChatRequest, model: str) -> JsonObject: ...

    def stream(self, request: ChatRequest, model: str) -> AsyncGenerator[JsonObject]:
        """Yield OpenAI chunks, always including token usage. Closing it stops the call."""
        ...

    async def aclose(self) -> None: ...
