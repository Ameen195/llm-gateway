"""Finds the provider for a model and applies the rules every provider shares."""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass

from app.core.config import Settings
from app.providers.base import ChatRequest, JsonObject, Provider, ProviderError
from app.providers.catalog import Catalog
from app.providers.mock import MockProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.services.request_log import RequestRecord


class ModelNotFoundError(Exception):
    def __init__(self, model: str) -> None:
        super().__init__(model)
        self.model = model


@dataclass(frozen=True)
class Timeouts:
    """Connecting has its own limit too, applied by the adapter."""

    first_chunk: float
    chunk_gap: float
    response: float


class ProviderRouter:
    def __init__(self, providers: Sequence[Provider], timeouts: Timeouts) -> None:
        self._providers = {provider.name: provider for provider in providers}
        self._timeouts = timeouts

    def models(self) -> list[tuple[str, str]]:
        """Every (gateway model name, provider name) that can be called right now."""
        return [
            (f"{provider.name}/{model}", provider.name)
            for provider in self._providers.values()
            for model in provider.models
        ]

    async def complete(self, request: ChatRequest, record: RequestRecord) -> JsonObject:
        provider, model = self._resolve(request.model)
        record.called(provider.name, model)
        limit = self._timeouts.response
        try:
            async with asyncio.timeout(limit):
                reply = await provider.complete(request, model)
        except TimeoutError as exc:
            raise _timed_out(provider, f"no complete reply within {limit}s") from exc
        record.received(reply)
        return {**reply, "model": request.model}

    async def stream(
        self, request: ChatRequest, record: RequestRecord
    ) -> AsyncGenerator[JsonObject]:
        """Yield the provider's chunks in OpenAI's format.

        Providers place token usage differently: on the last content chunk, on every chunk, or
        on a chunk of its own. Here it is always taken off, then sent as one final chunk, as
        OpenAI does, and only if the app asked for it.
        """
        provider, model = self._resolve(request.model)
        record.called(provider.name, model)
        limit, waiting_for = self._timeouts.first_chunk, "first chunk"
        usage: JsonObject | None = None
        last: JsonObject | None = None

        # A `for` loop does not close an async generator when it is abandoned, so close it
        # explicitly. Otherwise the provider call lives on until garbage collection.
        async with aclosing(provider.stream(request, model)) as chunks:
            while True:
                try:
                    async with asyncio.timeout(limit):
                        chunk = await anext(chunks)
                except StopAsyncIteration:
                    break
                except TimeoutError as exc:
                    raise _timed_out(provider, f"no {waiting_for} within {limit}s") from exc
                limit, waiting_for = self._timeouts.chunk_gap, "next chunk"

                record.received(chunk)
                usage = chunk.pop("usage", None) or usage
                if not chunk.get("choices"):
                    continue
                last = {**chunk, "model": request.model}
                if request.wants_usage_chunk:
                    last["usage"] = None
                yield last

        if last is None:
            raise ProviderError(
                "unavailable", provider.name, f"{provider.name} sent an empty reply."
            )
        if request.wants_usage_chunk and usage is not None:
            yield {**last, "choices": [], "usage": usage}

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()

    def _resolve(self, name: str) -> tuple[Provider, str]:
        # Split on the first slash only: Groq's own names contain one.
        provider_name, _, model = name.partition("/")
        provider = self._providers.get(provider_name)
        if provider is None or model not in provider.models:
            raise ModelNotFoundError(name)
        return provider, model


def _timed_out(provider: Provider, detail: str) -> ProviderError:
    return ProviderError(
        "timeout", provider.name, f"{provider.name} took too long to answer.", detail=detail
    )


def build_router(settings: Settings, catalog: Catalog) -> ProviderRouter:
    """The mock is always available. A real provider needs its key, or it is left out."""
    providers: list[Provider] = [MockProvider()]
    for name, config, api_key in (
        ("gemini", catalog.gemini, settings.gemini_api_key),
        ("groq", catalog.groq, settings.groq_api_key),
    ):
        if api_key is not None:
            providers.append(
                OpenAICompatibleProvider(
                    name, config, api_key, settings.provider_connect_timeout_seconds
                )
            )
    return ProviderRouter(
        providers,
        Timeouts(
            first_chunk=settings.provider_first_chunk_timeout_seconds,
            chunk_gap=settings.provider_chunk_gap_timeout_seconds,
            response=settings.provider_response_timeout_seconds,
        ),
    )
