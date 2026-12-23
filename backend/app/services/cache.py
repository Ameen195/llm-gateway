"""The exact cache: the same request from the same project gets the same reply from Redis."""

import hashlib
import hmac
import json
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import structlog

from app.core.redis import RedisDownError, RedisLink
from app.providers.base import ChatRequest, JsonObject
from app.services.budget import has_provider_run_tools
from app.services.replies import worth_keeping
from app.services.usage import TokenUsage

log = structlog.stdlib.get_logger("app.cache")

# Part of every key. Raise it whenever the stored format, or what goes into the key, changes. Old
# entries are then never found again, and expire by themselves.
KEY_VERSION = 1

MAX_ENTRY_BYTES = 64_000
CACHE_HEADER = "X-Gateway-Cache"

# How the reply is delivered, not what it says.
_DELIVERY_OPTIONS = {"stream", "stream_options"}


@dataclass(frozen=True)
class CachedReply:
    model: str
    reply: JsonObject
    tokens: TokenUsage

    def encode(self) -> JsonObject:
        tokens = self.tokens
        return {
            "model": self.model,
            "reply": self.reply,
            "tokens": [tokens.prompt, tokens.output, tokens.cached],
        }

    @classmethod
    def decode(cls, stored: Any) -> CachedReply:
        """Raises ValueError, KeyError or TypeError if this is not what `encode` wrote."""
        prompt, output, cached = stored["tokens"]
        if not worth_keeping(stored["reply"]) or not isinstance(stored["model"], str):
            raise ValueError
        return cls(stored["model"], stored["reply"], TokenUsage(int(prompt), int(output), cached))


def may_use_cache(request: ChatRequest, header: str | None) -> bool:
    """Whether the app asked for repeatable answers. Its project must have the cache on as well.

    We follow what the app asked for, not what the model does. Temperature 0 means "always the
    same answer", and some models ignore it. Without it, an app may count on getting a different
    answer each time, so it has to ask for the cache with the header.
    """
    choice = (header or "").strip().lower()
    options = request.model_extra or {}
    temperature = options.get("temperature")
    if choice == "off" or options.get("n") not in (None, 1) or has_provider_run_tools(request):
        return False
    return choice == "on" or (
        isinstance(temperature, int | float)
        and not isinstance(temperature, bool)
        and temperature == 0
    )


def keyed_hash(secret: str, purpose: str, project_id: int, content: str) -> str:
    """A hash that is useless without the project's secret, and different for each project."""
    message = f"v{KEY_VERSION}\n{purpose}\n{project_id}\n{content}"
    return hmac.new(secret.encode(), message.encode("utf-8", "replace"), hashlib.sha256).hexdigest()


def canonical(request: ChatRequest) -> str:
    """The request as text, the same for the same request.

    Every option is included unless we know it does not matter. An option we have never heard of
    can then cause a miss, but never a wrong answer.
    """
    body = request.model_dump(exclude_unset=True)
    content = {name: value for name, value in body.items() if name not in _DELIVERY_OPTIONS}
    return json.dumps(content, sort_keys=True, separators=(",", ":"))


class ExactCache:
    """Two Redis commands at most: one to look, and one to save after a miss."""

    def __init__(self, link: RedisLink) -> None:
        self._link = link

    async def get(self, digest: str) -> CachedReply | None:
        try:
            stored = await self._link.run(lambda: self._link.redis.get(_name(digest)))
        except RedisDownError:
            return None
        if stored is None:
            return None
        try:
            return CachedReply.decode(json.loads(stored))
        except ValueError, KeyError, TypeError, AttributeError:
            log.warning("cache_entry_damaged")
            return None

    async def put(self, digest: str, cached: CachedReply, ttl_seconds: int) -> None:
        stored = json.dumps(cached.encode(), separators=(",", ":"))
        if len(stored) > MAX_ENTRY_BYTES:
            return
        with suppress(RedisDownError):  # The next request will simply be a miss.
            await self._link.run(
                lambda: self._link.redis.set(_name(digest), stored, ex=ttl_seconds)
            )


def _name(digest: str) -> str:
    return f"cache:v{KEY_VERSION}:{digest}"
