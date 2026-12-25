"""Runs checks without letting a slow one hold up the gateway.

A regular expression can take years on the wrong text, and Python's `re` cannot be interrupted. In
the event loop that would freeze every request, and in a thread it could never be stopped. So those
checks run in a separate process, which is killed when the time is up. The same limit then also
covers JSON schemas, which can contain patterns.
"""

import asyncio
import multiprocessing
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from app.evals import checks as slow_checks
from app.providers.base import JsonObject

# Raise this when any check starts to judge differently. Runs with different numbers are never
# compared, because a changed ruler looks like a changed prompt.
SCORER_VERSION = 1

_START_SECONDS = 30.0


class ScorerError(Exception):
    """The check could not be done. That is not the same as an answer that fails it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class InvalidCheckError(Exception):
    """A pattern or schema that can never work, found when it is uploaded."""

    def __init__(self, position: int, problem: str) -> None:
        super().__init__(problem)
        self.position = position
        self.problem = problem


class Scorer:
    def __init__(self, limit_seconds: float = 1.0) -> None:
        self._limit_seconds = limit_seconds
        self._pool: ProcessPoolExecutor | None = None
        # One at a time: killing the process would also end somebody else's check.
        self._lock = asyncio.Lock()

    async def passes(self, check: JsonObject, answer: str) -> bool:
        """Do any check but the judge. Raises ScorerError if it cannot be done."""
        value, ignore_case = check["value"], check["ignore_case"]
        match check["type"]:
            case "exact" | "contains" as kind:
                if ignore_case:
                    value, answer = value.casefold(), answer.casefold()
                value, answer = value.strip(), answer.strip()
                return bool(value == answer if kind == "exact" else value in answer)
            case "regex":
                return await self._in_process(slow_checks.regex_matches, value, ignore_case, answer)
            case "json_schema":
                return await self._in_process(slow_checks.fits_schema, value, answer)
        raise ScorerError("scorer_unknown")

    async def validate(self, checks: Sequence[JsonObject]) -> None:
        """Raises InvalidCheckError for the first pattern or schema that can never work."""
        slow = [
            (position, (check["type"], check["value"]))
            for position, check in enumerate(checks)
            if check["type"] in ("regex", "json_schema")
        ]
        if not slow:
            return
        try:
            problem = await self._in_process(
                slow_checks.first_problem, [check for _, check in slow], limit_seconds=5.0
            )
        except ScorerError as exc:
            raise InvalidCheckError(slow[0][0], "the checks take too long to prepare") from exc
        if problem is not None:
            raise InvalidCheckError(slow[problem[0]][0], problem[1])

    async def aclose(self) -> None:
        """Safe to call at any time: the next check starts a new process."""
        async with self._lock:
            self._kill()

    async def _in_process[T](
        self, check: Callable[..., T], *arguments: Any, limit_seconds: float | None = None
    ) -> T:
        async with self._lock:
            try:
                if self._pool is None:
                    self._pool = await asyncio.to_thread(_start)
                async with asyncio.timeout(limit_seconds or self._limit_seconds):
                    return await asyncio.get_running_loop().run_in_executor(
                        self._pool, check, *arguments
                    )
            except TimeoutError as exc:
                self._kill()
                raise ScorerError("scorer_timeout") from exc
            except BrokenProcessPool as exc:  # For example because it ran out of memory.
                self._kill()
                raise ScorerError("scorer_failed") from exc
            except asyncio.CancelledError:
                self._kill()  # The check would otherwise go on, and hold up the next one.
                raise
            except Exception as exc:
                raise ScorerError("scorer_failed") from exc

    def _kill(self) -> None:
        if self._pool is not None:
            self._pool.kill_workers()
            self._pool = None


def _start() -> ProcessPoolExecutor:
    # `spawn`, because a forked copy of a running server would also copy its open connections.
    pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
    pool.submit(slow_checks.ready).result(timeout=_START_SECONDS)
    return pool
