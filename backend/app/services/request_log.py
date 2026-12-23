"""Follows one request, and each provider call within it, and turns them into a log entry."""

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
CacheStatus = Literal["hit", "semantic", "joined", "miss"]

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
class AttemptEntry:
    """One provider call, or a model that was skipped. The writer adds the cost."""

    id: uuid.UUID
    number: int
    provider: str
    provider_model: str
    status: Status | Literal["skipped"]
    error_code: str | None
    waited_ms: int
    latency_ms: int
    usage: TokenUsage
    kind: Literal["chat", "embedding"] = "chat"


@dataclass(frozen=True)
class FromCache:
    """Which model wrote a cached answer, and what it used at the time."""

    provider: str
    provider_model: str
    tokens: TokenUsage


@dataclass(frozen=True)
class LogEntry:
    """Everything about a finished request except its cost, which the writer adds."""

    id: uuid.UUID
    request_id: str
    project_id: int
    api_key_id: int
    started_at: datetime
    requested_model: str
    streamed: bool
    status: Status
    http_status: int
    error_code: str | None
    latency_ms: int
    first_token_ms: int | None
    attempts: tuple[AttemptEntry, ...] = ()
    cache_status: CacheStatus | None = None
    from_cache: FromCache | None = None
    # (prompt, reply), only for projects that turned text storage on.
    text: tuple[str, str] | None = None

    @property
    def size(self) -> int:
        """Rough memory use in bytes, for the queue limit."""
        text = sum(byte_length(part) for part in self.text or ())
        return 1_000 + 500 * len(self.attempts) + text

    @property
    def calls(self) -> list[AttemptEntry]:
        """The attempts that reached a provider. Embeddings are not attempts to answer."""
        return [a for a in self.attempts if a.status != "skipped" and a.kind == "chat"]


class _Attempt:
    """A provider call in progress."""

    def __init__(self, provider: str, model: str, waited_seconds: float) -> None:
        self.provider = provider
        self.model = model
        self.waited_seconds = waited_seconds
        self.started = time.perf_counter()
        self.usage: TokenUsage | None = None
        self.received = False
        self.reply_bytes = 0
        self.reply_text = ""

    def tokens(self, status: Status, refused: bool, request: ChatRequest) -> TokenUsage:
        if refused and not self.received:
            return NO_TOKENS
        if status == "ok" and self.usage is not None:
            return self.usage
        # Cut short, or the provider sent no usage. The work was still done, so it must not
        # look free.
        output = estimate_tokens(self.reply_bytes)
        if self.usage is None:
            return TokenUsage(estimate_prompt_tokens(request), output, estimated=True)
        # Gemini sends running counts with every chunk. They beat a guess, and they include
        # thinking that we never see.
        return replace(self.usage, output=max(self.usage.output, output), estimated=True)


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
        self.id = uuid.uuid7()
        self._writer = writer
        self._key = key
        self._info = info
        self._requested_model = requested_model
        self._streamed = streamed
        self._request = request
        self._attempts: list[AttemptEntry] = []
        self._current: _Attempt | None = None
        self._last: _Attempt | None = None
        self._first_token_ms: int | None = None
        self._cache_status: CacheStatus | None = None
        self._from_cache: FromCache | None = None
        self._cached_text = ""
        self._finished = False
        writer.expect_entry()

    @property
    def calls(self) -> int:
        """Provider calls so far."""
        done = sum(1 for a in self._attempts if a.status != "skipped" and a.kind == "chat")
        return done + (self._current is not None)

    @property
    def answer_tokens(self) -> TokenUsage:
        """What the last finished call used."""
        chats = [attempt for attempt in self._attempts if attempt.kind == "chat"]
        return chats[-1].usage if chats else NO_TOKENS

    def missed_cache(self) -> None:
        self._cache_status = "miss"

    def answered_from_cache(
        self,
        status: CacheStatus,
        model: str,
        tokens: TokenUsage = NO_TOKENS,
        reply: JsonObject | None = None,
    ) -> None:
        """The answer came without a provider call of this request's own."""
        provider, _, name = model.partition("/")
        self._cache_status = status
        self._from_cache = FromCache(provider, name, tokens)
        if self._streamed and self._first_token_ms is None:
            self._first_token_ms = _ms_since(self._info.started)
        if self._key.store_text and reply is not None:
            message = reply["choices"][0].get("message") or {}
            self._cached_text = "".join(message_texts(message))

    def embedded(
        self, provider: str, model: str, started: float, tokens: TokenUsage, error: str | None
    ) -> None:
        """The semantic cache made a call of its own. It costs money, so it is logged."""
        self._attempts.append(
            AttemptEntry(
                id=uuid.uuid7(),
                number=len(self._attempts) + 1,
                provider=provider,
                provider_model=model,
                status="error" if error else "ok",
                error_code=error,
                waited_ms=0,
                latency_ms=_ms_since(started),
                usage=tokens,
                kind="embedding",
            )
        )

    def begin_attempt(self, provider: str, model: str, waited_seconds: float = 0.0) -> None:
        """A provider is about to be called, so from here on the request may cost money."""
        self._current = self._last = _Attempt(provider, model, waited_seconds)
        self._first_token_ms = None

    def skip(self, provider: str, model: str, reason: str) -> None:
        """A model was not called at all, for example because its circuit breaker is open."""
        self._attempts.append(
            AttemptEntry(
                id=uuid.uuid7(),
                number=len(self._attempts) + 1,
                provider=provider,
                provider_model=model,
                status="skipped",
                error_code=reason,
                waited_ms=0,
                latency_ms=0,
                usage=NO_TOKENS,
            )
        )

    def received(self, payload: JsonObject) -> None:
        """Take note of a whole reply or one streamed chunk, before its usage is removed."""
        attempt = self._current
        if attempt is None:
            return
        try:
            attempt.usage = read_usage(payload.get("usage")) or attempt.usage
            for choice in payload.get("choices") or []:
                attempt.received = True
                if self._streamed and self._first_token_ms is None:
                    self._first_token_ms = _ms_since(self._info.started)
                message = choice.get("message") or choice.get("delta") or {}
                for text in message_texts(message):
                    attempt.reply_bytes += byte_length(text)
                    if self._key.store_text and len(attempt.reply_text) < MAX_TEXT:
                        attempt.reply_text += text
                for text in thinking_texts(message):
                    attempt.reply_bytes += byte_length(text)
        except Exception:
            log.exception("request_log_failed", stage="received")

    def end_attempt(
        self, status: Status, error_code: str | None = None, *, refused: bool = False
    ) -> None:
        """Close the call in progress, if there is one.

        `refused` means the provider answered with an error, or was never reached, so it did
        no work that anyone could be billed for.
        """
        attempt, self._current = self._current, None
        if attempt is None or self._request is None:
            return
        try:
            usage = attempt.tokens(status, refused, self._request)
        except Exception:
            log.exception("request_log_failed", stage="end_attempt")
            usage = NO_TOKENS
        self._attempts.append(
            AttemptEntry(
                id=uuid.uuid7(),
                number=len(self._attempts) + 1,
                provider=attempt.provider,
                provider_model=attempt.model,
                status=status,
                error_code=error_code,
                waited_ms=round(attempt.waited_seconds * 1000),
                latency_ms=_ms_since(attempt.started),
                usage=usage,
            )
        )

    def finish(
        self,
        status: Status,
        http_status: int,
        error_code: str | None = None,
        *,
        refused: bool = False,
        repetitive: bool = False,
    ) -> None:
        """Hand the entry to the writer. Only the first call counts.

        `repetitive` endings are stored at most once a minute for each key.
        """
        if self._finished:
            return
        self._finished = True
        if repetitive and self._writer.is_repeat(self._key.id):
            self._writer.expect_none()
            return
        entry = None
        try:
            self.end_attempt(status, error_code, refused=refused)
            entry = self._entry(status, http_status, error_code)
        except Exception:
            log.exception("request_log_failed", stage="finish")
        self._writer.put(entry)

    def _entry(self, status: Status, http_status: int, error_code: str | None) -> LogEntry:
        text = None
        if self._key.store_text and self._request is not None:
            reply = self._last.reply_text if self._last else self._cached_text
            text = (_prompt_text(self._request), clip(reply, MAX_TEXT))
        return LogEntry(
            id=self.id,
            request_id=self._info.request_id,
            project_id=self._key.project_id,
            api_key_id=self._key.id,
            started_at=self._info.started_at,
            requested_model=clip(self._requested_model, MAX_NAME),
            streamed=self._streamed,
            status=status,
            http_status=http_status,
            error_code=error_code,
            latency_ms=_ms_since(self._info.started),
            first_token_ms=self._first_token_ms,
            attempts=tuple(self._attempts),
            cache_status=self._cache_status,
            from_cache=self._from_cache,
            text=text,
        )


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _prompt_text(request: ChatRequest) -> str:
    lines = [
        f"{message.get('role')}: {' '.join(message_texts(message))}" for message in request.messages
    ]
    return clip("\n\n".join(lines), MAX_TEXT)
