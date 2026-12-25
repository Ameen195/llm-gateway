"""How much of a provider's own quota is left, so that evaluations leave some for normal requests.

Two sources are combined, and the lower one counts:

- Our own log: what every server of ours used in the last minute and the last 24 hours.
- The provider's headers: what it says is left. That also covers use outside this gateway. In Groq's
  headers "requests" are per day and "tokens" are per minute.

Evaluation calls are also counted while they run, and for a moment longer, because the log is
written shortly after a call ends.
"""

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.providers.catalog import QuotaConfig

DAY = 86_400.0
_HOUR = 3_600.0
_MINUTE = 60.0
_SOON = 5.0
_UNTIL_LOGGED = 2.0

_USED = text("""
    SELECT count(*) FILTER (WHERE recent) AS requests_minute,
           coalesce(sum(tokens) FILTER (WHERE recent), 0) AS tokens_minute,
           count(*) AS requests_day,
           coalesce(sum(tokens), 0) AS tokens_day
    FROM (
        SELECT log.started_at > now() - interval '1 minute' AS recent,
               attempt.prompt_tokens - coalesce(attempt.cached_tokens, 0) + attempt.output_tokens
                   AS tokens
        FROM request_logs AS log
        JOIN request_attempts AS attempt ON attempt.request_log_id = log.id
        WHERE log.started_at > now() - interval '1 day'
          AND attempt.provider = :provider
          AND attempt.provider_model = :model
          AND attempt.status <> 'skipped'
    ) AS used
""")


@dataclass(frozen=True)
class _Reported:
    """One number from the headers, and until when it means anything."""

    limit: int
    left: int
    until: float  # time.monotonic()


@dataclass(frozen=True)
class Left:
    """What evaluations may still use now. Can be below zero."""

    requests_minute: int
    tokens_minute: int
    requests_day: int
    tokens_day: int
    # Seconds until the daily numbers are worth looking at again.
    day_resets_in: float


class Quotas:
    def __init__(
        self,
        engine: AsyncEngine,
        limits: Mapping[str, QuotaConfig | None],
        *,
        share: float,
    ) -> None:
        self._engine = engine
        self._limits = limits
        self._share = share
        self._requests: dict[tuple[str, str], _Reported] = {}
        self._tokens: dict[tuple[str, str], _Reported] = {}
        self._in_progress: dict[tuple[str, str], list[int]] = defaultdict(list)

    def observe(self, provider: str, model: str, headers: Mapping[str, str]) -> None:
        """Called with the headers of every reply, normal requests included. Never raises."""
        for kind, found in (("requests", self._requests), ("tokens", self._tokens)):
            limit = headers.get(f"x-ratelimit-limit-{kind}", "")
            left = headers.get(f"x-ratelimit-remaining-{kind}", "")
            resets_in = _seconds(headers.get(f"x-ratelimit-reset-{kind}", ""))
            if limit.isdecimal() and left.isdecimal() and resets_in is not None:
                until = time.monotonic() + resets_in
                found[provider, model] = _Reported(int(limit), int(left), until)

    def largest_call(self, provider: str) -> int | None:
        """The most tokens one evaluation call can use without waiting forever."""
        limits = self._limits.get(provider)
        return None if limits is None else round(limits.tokens_per_minute * self._share)

    @asynccontextmanager
    async def reserve(self, provider: str, model: str, tokens: int) -> AsyncIterator[float]:
        """Gives 0 if an evaluation may make this call now, or the seconds until asking again.

        `_wait` counts the calls in progress last, and nothing else runs between that and adding
        this one. So two calls at the same time cannot both get the same tokens.
        """
        if self._limits.get(provider) is None:
            yield 0.0
            return
        calls = self._in_progress[provider, model]
        if wait := await self._wait(provider, model, tokens):
            yield wait
            return
        calls.append(tokens)
        try:
            yield 0.0
        finally:
            asyncio.get_running_loop().call_later(_UNTIL_LOGGED, calls.remove, tokens)

    async def left(self, provider: str, model: str) -> Left | None:
        """None if the provider has no known limits."""
        limits = self._limits.get(provider)
        if limits is None:
            return None
        async with self._engine.connect() as connection:
            used = (await connection.execute(_USED, {"provider": provider, "model": model})).one()

        def spare(limit: int, use: int, reported: _Reported | None) -> int:
            left = limit - use
            if reported is not None:
                limit, left = reported.limit, min(left, reported.left)
            return int(left) - (limit - round(limit * self._share))

        requests = self._valid(self._requests, provider, model)
        tokens = self._valid(self._tokens, provider, model)
        return Left(
            requests_minute=spare(limits.requests_per_minute, used.requests_minute, None),
            tokens_minute=spare(limits.tokens_per_minute, used.tokens_minute, tokens),
            requests_day=spare(limits.requests_per_day, used.requests_day, requests),
            tokens_day=spare(limits.tokens_per_day, used.tokens_day, None),
            day_resets_in=requests.until - time.monotonic() if requests else DAY,
        )

    async def _wait(self, provider: str, model: str, tokens: int) -> float:
        left = await self.left(provider, model)
        if left is None:
            return 0.0
        if left.requests_day < 1:
            # Look again after an hour at most, because each look wakes the database.
            return min(max(left.day_resets_in, _MINUTE), _HOUR)
        if left.tokens_day < tokens:
            return _HOUR  # Nothing says when these are back.
        calls = self._in_progress[provider, model]
        enough = (
            min(left.requests_minute, left.requests_day) - len(calls) >= 1
            and min(left.tokens_minute, left.tokens_day) - sum(calls) >= tokens
        )
        return 0.0 if enough else _SOON

    @staticmethod
    def _valid(
        reported: Mapping[tuple[str, str], _Reported], provider: str, model: str
    ) -> _Reported | None:
        found = reported.get((provider, model))
        return found if found is not None and found.until > time.monotonic() else None


def _seconds(duration: str) -> float | None:
    """Read Groq's "2m59.56s", "7.66s" or "120ms"."""
    match = re.fullmatch(
        r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?",
        duration.strip(),
    )
    if not duration.strip() or match is None:
        return None
    days, hours, minutes, seconds, milliseconds = (float(part or 0) for part in match.groups())
    return days * DAY + hours * 3_600 + minutes * 60 + seconds + milliseconds / 1_000
