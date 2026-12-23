"""A provider with no network, used by every test, CI, load tests and the public demo.

The model name picks the behaviour, so any OpenAI client can trigger each one.
"""

import asyncio
import re
import time
import uuid
from collections.abc import AsyncGenerator

from app.providers.base import ChatRequest, JsonObject, ProviderError


class MockProvider:
    name = "mock"
    models = (
        "echo",  # repeats the last message
        "fake-price",  # the same, but with a made-up price, to demonstrate budgets and savings
        "slow",  # the same, pausing before every chunk
        "rate-limit",  # always 429
        "error",  # always unavailable
        "stream-error",  # fails after the first words
    )

    def __init__(self, delay_seconds: float = 0.5) -> None:
        self._delay_seconds = delay_seconds

    async def complete(self, request: ChatRequest, model: str) -> JsonObject:
        self._fail_if_asked(model)
        if model == "stream-error":
            raise self._unavailable()
        if model == "slow":
            await asyncio.sleep(self._delay_seconds)
        reply, finish_reason = _reply(request)
        return {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": _usage(request, reply),
        }

    async def stream(self, request: ChatRequest, model: str) -> AsyncGenerator[JsonObject]:
        self._fail_if_asked(model)
        base = {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }
        reply, finish_reason = _reply(request)
        for index, word in enumerate(re.findall(r"\s*\S+", reply)):
            if model == "slow":
                await asyncio.sleep(self._delay_seconds)
            if model == "stream-error" and index == 1:
                raise self._unavailable()
            delta = {"content": word} if index else {"role": "assistant", "content": word}
            yield {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        if model == "stream-error":
            raise self._unavailable()
        yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]}
        yield {**base, "choices": [], "usage": _usage(request, reply)}

    async def aclose(self) -> None:
        pass

    def _fail_if_asked(self, model: str) -> None:
        if model == "rate-limit":
            raise ProviderError(
                "rate_limited",
                self.name,
                "mock is rate limiting requests.",
                retry_after="1",
                refused=True,
            )
        if model == "error":
            raise self._unavailable(refused=True)

    def _unavailable(self, *, refused: bool = False) -> ProviderError:
        return ProviderError(
            "unavailable", self.name, "mock is unavailable.", detail="simulated", refused=refused
        )


def _reply(request: ChatRequest) -> tuple[str, str]:
    """The last message, cut to the token limit as a real provider would."""
    reply = _last_message(request)
    options = request.model_extra or {}
    limit = options.get("max_completion_tokens") or options.get("max_tokens")
    words = re.findall(r"\s*\S+", reply)
    if isinstance(limit, int) and 0 < limit < len(words):
        return "".join(words[:limit]), "length"
    return reply, "stop"


def _last_message(request: ChatRequest) -> str:
    content = request.messages[-1].get("content")
    return content if isinstance(content, str) and content.strip() else "(no text)"


def _usage(request: ChatRequest, reply: str) -> JsonObject:
    """One token per word: simple enough to check by hand in cost tests."""
    prompt = sum(len(str(message.get("content") or "").split()) for message in request.messages)
    completion = len(reply.split())
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }
