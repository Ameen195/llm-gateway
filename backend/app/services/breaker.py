"""Stops calling a model that keeps failing, and finds out when it works again.

One breaker per model, not per provider: providers often have one overloaded model while the
rest work. Its state is in memory, so it uses no Redis commands and works when Redis is down.
A restart forgets it, which costs a few failed calls before it opens again.
"""

import time
from collections import deque
from collections.abc import Callable
from types import TracebackType
from typing import Self


class CircuitBreaker:
    """Closed: calls go through. Open: none do. After a pause: one trial call decides."""

    def __init__(
        self,
        *,
        failures: int = 5,
        window_seconds: float = 30.0,
        open_seconds: float = 30.0,
        max_open_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failures = failures
        self._window_seconds = window_seconds
        self._first_open_seconds = open_seconds
        self._max_open_seconds = max_open_seconds
        self._clock = clock

        self._recent: deque[tuple[float, bool]] = deque()  # (when, worked)
        self._open_until: float | None = None  # None while closed
        self._open_seconds = open_seconds
        self._trial: Permit | None = None

    def enter(self) -> Permit:
        """Ask to make a call. Use as `with breaker.enter() as permit`."""
        if self._open_until is None:
            return Permit(self, allowed=True)
        if self._clock() < self._open_until or self._trial is not None:
            return Permit(self, allowed=False)
        self._trial = Permit(self, allowed=True)
        return self._trial

    @property
    def is_open(self) -> bool:
        return self._open_until is not None

    @property
    def retry_after(self) -> float:
        """Seconds until the next trial call."""
        if self._open_until is None:
            return 0.0
        return max(0.0, self._open_until - self._clock())

    def record(self, worked: bool, permit: Permit | None = None) -> None:
        if self._trial is not None and permit is self._trial:
            self._trial = None
            if worked:
                self._open_until = None
                self._open_seconds = self._first_open_seconds
                self._recent.clear()
            else:
                self._open_seconds = min(self._open_seconds * 2, self._max_open_seconds)
                self._open_until = self._clock() + self._open_seconds
            return
        if self._open_until is not None:
            return  # A call from before it opened. Only the trial decides now.

        now = self._clock()
        self._recent.append((now, worked))
        while self._recent[0][0] < now - self._window_seconds:
            self._recent.popleft()
        failed = sum(1 for _, ok in self._recent if not ok)
        if failed >= self._failures and failed * 2 >= len(self._recent):
            self._open_until = now + self._open_seconds
            self._recent.clear()

    def abandon(self, permit: Permit) -> None:
        if permit is self._trial:
            self._trial = None


class Permit:
    """Permission for one call. Leaving the `with` block always gives a trial back.

    That is what keeps the breaker from getting stuck. If the client leaves in the middle of the
    trial call, nobody reports a result, and the next request simply becomes the trial.
    """

    def __init__(self, breaker: CircuitBreaker, *, allowed: bool) -> None:
        self._breaker = breaker
        self.allowed = allowed

    def succeeded(self) -> None:
        self._breaker.record(True, self)

    def failed(self) -> None:
        self._breaker.record(False, self)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._breaker.abandon(self)
