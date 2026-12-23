"""Follows one request and turns it into a log entry, however the request ends."""

import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal

import structlog

from app.core.auth import AuthenticatedKey
from app.providers.base import ChatRequest, JsonObject
from app.services.usage import (
    NO_TOKENS,
    TokenUsage,
    byte_length,
    estimate_prompt_tokens,
    estimate_tokens,
    message_texts,
    read_usage,
    thinking_texts,
)

if TYPE_CHECKING:
    from app.services.log_writer import LogWriter

log = structlog.stdlib.get_logger("app.request_log")

Status = Literal["ok", "error", "cancelled"]

MAX_NAME = 200
MAX_TEXT = 20_000


def clip(text: str, limit: int) -> str:
    """Make text that a client controls safe to store: short, and valid for Postgres."""
    return text[:limit].replace("\x00", "\ufffd").encode("utf-8", "replace").decode()


@dataclass(frozen=True)
class RequestInfo:
    request_id: str
    started_at: datetime
    started: float  # time.perf_counter(), for measuring durations


@dataclass(frozen=True)
class LogEntry:
    """Everything about a finished request except its cost, which the writer adds."""

    id: uuid.UUID
    request_id: str
    project_id: int
    api_key_id: int
    started_at: datetime
    requested_model: str
    provider: str | None
    provider_model: str | None
    streamed: bool
    status: Status
    http_status: int
    error_code: str | None
    usage: TokenUsage
    latency_ms: int
    first_token_ms: int | None
    # (prompt, reply), only for projects that turned text storage on.
    text: tuple[str, str] | None = None

    @property
    def size(self) -> int:
        """Rough memory use in bytes, for the queue limit."""
        return 1_000 + sum(byte_length(part) for part in self.text or ())


class RequestRecord:
    """Nothing here may raise or wait: a logging problem must never reach the client."""

    def __init__(
        self,
        writer: LogWriter,
        key: AuthenticatedKey,
        info: RequestInfo,
        requested_model: str,
        *,
        streamed: bool,
        request: ChatRequest | None = None,
    ) -> None:
        self._writer = writer
        self._key = key
        self._info = info
        self._requested_model = requested_model
        self._streamed = streamed
        self._request = request
        self._provider: str | None = None
        self._provider_model: str | None = None
        self._usage: TokenUsage | None = None
        self._received = False
        self._reply_bytes = 0
        self._reply_text = ""
        self._first_token_ms: int | None = None
        self._finished = False
        writer.expect_entry()

    def called(self, provider: str, model: str) -> None:
        """A provider is about to be called, so from here on the request may cost money."""
        self._provider, self._provider_model = provider, model

    def received(self, payload: JsonObject) -> None:
        """Take note of a whole reply or one streamed chunk, before its usage is removed."""
        try:
            self._usage = read_usage(payload.get("usage")) or self._usage
            for choice in payload.get("choices") or []:
                if not self._received:
                    self._received = True
                    self._first_token_ms = self._elapsed_ms() if self._streamed else None
                message = choice.get("message") or choice.get("delta") or {}
                for text in message_texts(message):
                    self._reply_bytes += byte_length(text)
                    if self._key.store_text and len(self._reply_text) < MAX_TEXT:
                        self._reply_text += text
                for text in thinking_texts(message):
                    self._reply_bytes += byte_length(text)
        except Exception:
            log.exception("request_log_failed", stage="received")

    def finish(
        self,
        status: Status,
        http_status: int,
        error_code: str | None = None,
        *,
        refused: bool = False,
    ) -> None:
        """Hand the entry to the writer. Only the first call counts.

        `refused` means the provider answered with an error, or was never reached, so it did
        no work that anyone could be billed for.
        """
        if self._finished:
            return
        self._finished = True
        entry = None
        try:
            entry = self._entry(status, http_status, error_code, refused)
        except Exception:
            log.exception("request_log_failed", stage="finish")
        self._writer.put(entry)

    def _entry(
        self, status: Status, http_status: int, error_code: str | None, refused: bool
    ) -> LogEntry:
        text = None
        if self._key.store_text and self._request is not None:
            text = (_prompt_text(self._request), clip(self._reply_text, MAX_TEXT))
        return LogEntry(
            id=uuid.uuid7(),
            request_id=self._info.request_id,
            project_id=self._key.project_id,
            api_key_id=self._key.id,
            started_at=self._info.started_at,
            requested_model=clip(self._requested_model, MAX_NAME),
            provider=self._provider,
            provider_model=self._provider_model,
            streamed=self._streamed,
            status=status,
            http_status=http_status,
            error_code=error_code,
            usage=self._tokens(status, refused),
            latency_ms=self._elapsed_ms(),
            first_token_ms=self._first_token_ms,
            text=text,
        )

    def _tokens(self, status: Status, refused: bool) -> TokenUsage:
        if self._provider is None or self._request is None or (refused and not self._received):
            return NO_TOKENS
        if status == "ok" and self._usage is not None:
            return self._usage
        # Cut short, or the provider sent no usage. The work was still done, so it must not
        # look free.
        output = estimate_tokens(self._reply_bytes)
        if self._usage is None:
            return TokenUsage(estimate_prompt_tokens(self._request), output, estimated=True)
        # Gemini sends running counts with every chunk. They beat a guess, and they include
        # thinking that we never see.
        return replace(self._usage, output=max(self._usage.output, output), estimated=True)

    def _elapsed_ms(self) -> int:
        return round((time.perf_counter() - self._info.started) * 1000)


def _prompt_text(request: ChatRequest) -> str:
    lines = [
        f"{message.get('role')}: {' '.join(message_texts(message))}" for message in request.messages
    ]
    return clip("\n\n".join(lines), MAX_TEXT)
