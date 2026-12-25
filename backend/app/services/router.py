"""Finds a model that answers: retries, fallbacks, the overall deadline and circuit breakers."""

import asyncio
import math
import random
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial

import structlog

from app.core.config import Settings
from app.providers.base import ChatRequest, JsonObject, Provider, ProviderError
from app.providers.catalog import Catalog
from app.providers.mock import MockProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.services.breaker import CircuitBreaker
from app.services.budget import BudgetExceededError, BudgetGuard, PriceUnknownError
from app.services.quota import Quotas
from app.services.request_log import RequestRecord

log = structlog.stdlib.get_logger("app.provider")

# The kinds of error that say a model is in trouble. A 429 does not: it is healthy, just busy with
# us. Nor does a request or a key that it rightly rejects.
_UNHEALTHY = {"unavailable", "timeout"}


class ModelNotFoundError(Exception):
    def __init__(self, model: str) -> None:
        super().__init__(model)
        self.model = model


class CircuitOpenError(Exception):
    """The model has been failing, and there is no other one to try."""

    def __init__(self, model: str, retry_after: float) -> None:
        super().__init__(model)
        self.model = model
        self.retry_after = retry_after


@dataclass(frozen=True)
class Limits:
    """Seconds. Connecting has its own limit too, applied by the adapter."""

    first_chunk: float
    chunk_gap: float
    response: float
    response_with_fallback: float
    deadline: float
    retry_wait: float
    longest_retry_after: float = 5.0
    max_calls: int = 4


@dataclass(frozen=True)
class Target:
    provider: Provider
    model: str

    @property
    def name(self) -> str:
        """The name apps use, such as groq/openai/gpt-oss-20b."""
        return f"{self.provider.name}/{self.model}"


@dataclass(frozen=True)
class Reply:
    model: str
    body: JsonObject


@dataclass(frozen=True)
class Stream:
    model: str
    first: JsonObject
    rest: AsyncGenerator[JsonObject]


class ProviderRouter:
    def __init__(
        self,
        providers: Sequence[Provider],
        limits: Limits,
        new_breaker: Callable[[], CircuitBreaker] = CircuitBreaker,
    ) -> None:
        self._providers = {provider.name: provider for provider in providers}
        self._limits = limits
        self._breakers = {name: new_breaker() for name, _ in self.models()}

    def models(self) -> list[tuple[str, str]]:
        """Every (gateway model name, provider name) that can be called right now."""
        return [
            (f"{provider.name}/{model}", provider.name)
            for provider in self._providers.values()
            for model in provider.models
        ]

    async def complete(
        self,
        request: ChatRequest,
        fallbacks: Mapping[str, Sequence[str]],
        record: RequestRecord,
        budget: BudgetGuard,
    ) -> Reply:
        async def call(target: Target, seconds_left: float, another_model: bool) -> JsonObject:
            limit = min(
                seconds_left,
                # Leave time for the next model. Without this, one that hangs would use up the
                # whole deadline by itself.
                self._limits.response_with_fallback if another_model else self._limits.response,
            )
            try:
                async with asyncio.timeout(limit):
                    return await target.provider.complete(request, target.model)
            except TimeoutError as exc:
                raise _timed_out(target, f"no complete reply within {limit:.3g}s") from exc

        target, reply = await self._first_to_answer(request, fallbacks, record, budget, call)
        record.received(reply)
        return Reply(target.name, {**reply, "model": target.name})

    async def stream(
        self,
        request: ChatRequest,
        fallbacks: Mapping[str, Sequence[str]],
        record: RequestRecord,
        budget: BudgetGuard,
    ) -> Stream:
        """Wait for a first chunk from any model. After that there is no going back.

        The retry loop is over once this returns, so by construction no other model can be called
        after a chunk has been sent.
        """

        async def call(
            target: Target, seconds_left: float, _: bool
        ) -> tuple[JsonObject, AsyncGenerator[JsonObject]]:
            limit = min(seconds_left, self._limits.first_chunk)
            chunks = self._chunks(target, request, record, limit)
            try:
                return await anext(chunks), chunks
            except BaseException:
                await chunks.aclose()
                raise

        target, (first, rest) = await self._first_to_answer(
            request, fallbacks, record, budget, call
        )
        return Stream(target.name, first, rest)

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()

    # --- Choosing a model ------------------------------------------------------------------

    async def _first_to_answer[T](
        self,
        request: ChatRequest,
        fallbacks: Mapping[str, Sequence[str]],
        record: RequestRecord,
        budget: BudgetGuard,
        call: Callable[[Target, float, bool], Awaitable[T]],
    ) -> tuple[Target, T]:
        """Call models in turn until one answers. If none does, raise the first one's error."""
        targets = self._targets(request.model, fallbacks)
        clock = asyncio.get_running_loop().time
        deadline = clock() + self._limits.deadline
        first_error: Exception | None = None

        for position, target in enumerate(targets):
            wait: float | None = 0.0
            for is_retry in (False, True):
                if wait is None or record.calls >= self._limits.max_calls:
                    break
                if clock() + wait >= deadline:
                    break
                await asyncio.sleep(wait)
                breaker = self._breakers[target.name]
                with breaker.enter() as permit:
                    if not permit.allowed:
                        if not is_retry:
                            record.skip(target.provider.name, target.model, "circuit_open")
                            error = CircuitOpenError(target.name, breaker.retry_after)
                            first_error = first_error or error
                        break
                    try:
                        # Committed before the call, so no lock is held while the model works.
                        await budget.reserve(request, target.provider.name, target.model)
                    except (BudgetExceededError, PriceUnknownError) as exc:
                        if first_error is None:
                            raise
                        reason = (
                            "budget_exceeded"
                            if isinstance(exc, BudgetExceededError)
                            else "price_unknown"
                        )
                        record.skip(target.provider.name, target.model, reason)
                        break

                    record.begin_attempt(target.provider.name, target.model, wait)
                    another_model = (
                        position + 1 < len(targets) and record.calls < self._limits.max_calls
                    )
                    try:
                        answer = await call(target, deadline - clock(), another_model)
                    except ProviderError as exc:
                        _log_failure(exc, target)
                        record.end_attempt("error", f"provider_{exc.kind}", refused=exc.refused)
                        budget.attempt_failed(refused=exc.refused)
                        if exc.kind in _UNHEALTHY:
                            permit.failed()
                        if exc.kind == "bad_request" and position == 0:
                            raise  # The request is at fault. Another model would not help.
                        first_error = first_error or exc
                        wait = self._wait_before_retry(exc)
                    else:
                        permit.succeeded()
                        return target, answer

        assert first_error is not None  # noqa: S101
        raise first_error

    def _targets(self, name: str, fallbacks: Mapping[str, Sequence[str]]) -> list[Target]:
        targets = [self._resolve(name)]
        for fallback in fallbacks.get(name, ()):
            try:
                target = self._resolve(fallback)
            except ModelNotFoundError:
                # Removed from the catalog, or its provider has no key. The main model may work.
                log.warning("fallback_not_available", model=name, fallback=fallback)
                continue
            if target not in targets:
                targets.append(target)
        return targets

    def _resolve(self, name: str) -> Target:
        # Split on the first slash only: Groq's own names contain one.
        provider_name, _, model = name.partition("/")
        provider = self._providers.get(provider_name)
        if provider is None or model not in provider.models:
            raise ModelNotFoundError(name)
        return Target(provider, model)

    def _wait_before_retry(self, exc: ProviderError) -> float | None:
        """Seconds to wait before calling the same model again, or None for not at all.

        A timeout is not retried: it has taken long enough, and the provider may bill for it. Nor
        is a rejected key or a retired model, which would only be rejected again.
        """
        if exc.kind not in ("rate_limited", "unavailable"):
            return None
        asked = _seconds(exc.retry_after)
        if asked is not None:
            return asked if asked <= self._limits.longest_retry_after else None
        # Random, so that requests which failed together do not all come back together.
        return self._limits.retry_wait * random.uniform(1, 2)  # noqa: S311

    # --- Streaming -------------------------------------------------------------------------

    async def _chunks(
        self,
        target: Target,
        request: ChatRequest,
        record: RequestRecord,
        first_chunk_limit: float,
    ) -> AsyncGenerator[JsonObject]:
        """Yield one model's chunks in OpenAI's format.

        Providers place token usage differently: on the last content chunk, on every chunk, or
        on a chunk of its own. Here it is always taken off, then added as one final chunk, as
        OpenAI does. `for_client` leaves it out again if the app did not ask for it.
        """
        limit, waiting_for = first_chunk_limit, "first chunk"
        usage: JsonObject | None = None
        last: JsonObject | None = None
        try:
            # A `for` loop does not close an async generator when it is abandoned, so close it
            # explicitly. Otherwise the provider call lives on until garbage collection.
            async with aclosing(target.provider.stream(request, target.model)) as chunks:
                while True:
                    try:
                        async with asyncio.timeout(limit):
                            chunk = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    except TimeoutError as exc:
                        raise _timed_out(target, f"no {waiting_for} within {limit:.3g}s") from exc
                    limit, waiting_for = self._limits.chunk_gap, "next chunk"

                    record.received(chunk)
                    usage = chunk.pop("usage", None) or usage
                    if not chunk.get("choices"):
                        continue
                    last = {**chunk, "model": target.name}
                    yield last

            if last is None:
                name = target.provider.name
                raise ProviderError("unavailable", name, f"{name} sent an empty reply.")
        except ProviderError as exc:
            if last is not None:
                # Too late for another model, but the breaker should know. Failures before the
                # first chunk are handled by the retry loop.
                _log_failure(exc, target)
                if exc.kind in _UNHEALTHY:
                    self._breakers[target.name].record(False)
            raise
        if usage is not None:
            yield {**last, "choices": [], "usage": usage}


def _timed_out(target: Target, detail: str) -> ProviderError:
    name = target.provider.name
    return ProviderError("timeout", name, f"{name} took too long to answer.", detail=detail)


def _log_failure(exc: ProviderError, target: Target) -> None:
    # A provider's "bad request" text can quote the prompt, which must not be logged.
    detail = "(sent to the client)" if exc.kind == "bad_request" else exc.detail
    log.warning("provider_error", model=target.name, kind=exc.kind, detail=detail)


def _seconds(retry_after: str | None) -> float | None:
    """Read a Retry-After header given in seconds. The date form is rare, so it is ignored."""
    try:
        seconds = float(retry_after or "")
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def build_router(settings: Settings, catalog: Catalog, quotas: Quotas) -> ProviderRouter:
    """The mock is always available. A real provider needs its key, or it is left out."""
    providers: list[Provider] = [MockProvider()]
    for name, config, api_key in (
        ("gemini", catalog.gemini, settings.gemini_api_key),
        ("groq", catalog.groq, settings.groq_api_key),
    ):
        if api_key is not None:
            providers.append(
                OpenAICompatibleProvider(
                    name,
                    config,
                    api_key,
                    settings.provider_connect_timeout_seconds,
                    partial(quotas.observe, name),
                )
            )
    return ProviderRouter(
        providers,
        Limits(
            first_chunk=settings.provider_first_chunk_timeout_seconds,
            chunk_gap=settings.provider_chunk_gap_timeout_seconds,
            response=settings.provider_response_timeout_seconds,
            response_with_fallback=settings.provider_response_timeout_with_fallback_seconds,
            deadline=settings.request_deadline_seconds,
            retry_wait=settings.retry_wait_seconds,
        ),
    )
