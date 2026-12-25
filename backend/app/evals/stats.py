"""How much a score, or a difference between two scores, really says."""

import math
from collections.abc import Callable


def interval(passed: int, total: int) -> tuple[float, float]:
    """The 95% Clopper-Pearson interval: which true pass rates fit this result."""
    if total == 0:
        return 0.0, 1.0

    def at_most(count: int, rate: float) -> float:
        """The chance of `count` passes or fewer. In logarithms, or 1,000 cases would overflow."""
        if rate in (0.0, 1.0):
            return 1.0 if rate == 0.0 or count >= total else 0.0
        return math.fsum(
            math.exp(
                math.lgamma(total + 1)
                - math.lgamma(k + 1)
                - math.lgamma(total - k + 1)
                + k * math.log(rate)
                + (total - k) * math.log1p(-rate)
            )
            for k in range(count + 1)
        )

    def solve(too_low: Callable[[float], bool]) -> float:
        low, high = 0.0, 1.0
        for _ in range(50):
            middle = (low + high) / 2
            low, high = (middle, high) if too_low(middle) else (low, middle)
        return low

    lower = 0.0 if passed == 0 else solve(lambda rate: 1 - at_most(passed - 1, rate) < 0.025)
    upper = 1.0 if passed == total else solve(lambda rate: at_most(passed, rate) > 0.025)
    return lower, upper


def cases_needed(limit: float) -> int | None:
    """The fewest cases with which even a perfect score shows that the true rate is above `limit`.

    None if no number is enough: nothing can show that a model is always right.
    """
    if limit <= 0:
        return 0
    if limit >= 1:
        return None
    return math.ceil(math.log(0.025) / math.log(limit))


def sign_test(worse: int, better: int) -> float:
    """The chance of a split at least this uneven if both prompts were equally good.

    Only cases that changed say anything. If the prompts are equally good, each one was as likely to
    go either way, like a coin.
    """
    changed = worse + better
    if changed == 0:
        return 1.0
    tail = sum(math.comb(changed, k) for k in range(min(worse, better) + 1))
    return min(1.0, 2 * tail / 2**changed)
