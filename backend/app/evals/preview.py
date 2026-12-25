"""What a run would do and cost, worked out before anything is called."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from app.evals.content import MAX_ANSWER, build_request
from app.evals.judge import judge_request
from app.evals.store import StoredCase, StoredDataset, StoredPrompt
from app.providers.base import ChatRequest
from app.services.budget import DEFAULT_OUTPUT_LIMIT, highest_cost_tokens, output_limit
from app.services.pricing import PriceCache, cost_of
from app.services.quota import Quotas
from app.services.usage import NO_TOKENS, TokenUsage, estimate_prompt_tokens

# An assumption, and shown as one: nobody knows the length of an answer beforehand.
TYPICAL_ANSWER = 200
# Providers add instructions of their own to a prompt.
_HIDDEN_TOKENS = 100


class NotPossibleError(Exception):
    """This run could never work. Better to say so now than after half of the calls."""


@dataclass(frozen=True)
class ModelPreview:
    model: str
    role: str  # "tested" or "judge"
    calls: int
    # None if a price is unknown.
    estimated_cost: Decimal | None
    highest_cost: Decimal | None
    # For providers with a known quota: what evaluations may still use today.
    needed_tokens: int
    requests_left_today: int | None
    tokens_left_today: int | None

    @property
    def fits_today(self) -> bool:
        return (
            self.requests_left_today is None
            or self.tokens_left_today is None
            or (
                self.calls <= self.requests_left_today
                and self.needed_tokens <= self.tokens_left_today
            )
        )


def tokens_for_quota(request: ChatRequest) -> int:
    """What a call can use of a provider's quota, thinking included."""
    limit = output_limit(request) or DEFAULT_OUTPUT_LIMIT
    return estimate_prompt_tokens(request) + _HIDDEN_TOKENS + limit


@dataclass
class _Totals:
    calls: int = 0
    likely: TokenUsage = NO_TOKENS
    highest: TokenUsage = NO_TOKENS
    largest_call: int = 0

    def add(self, request: ChatRequest, unknown_answer: int = 0) -> None:
        """`unknown_answer` is the longest answer, in tokens, that is not in the prompt yet."""
        limit = output_limit(request) or DEFAULT_OUTPUT_LIMIT
        prompt = estimate_prompt_tokens(request) + _HIDDEN_TOKENS
        most = highest_cost_tokens(request)
        self.calls += 1
        self.likely = TokenUsage(
            self.likely.prompt + prompt + min(unknown_answer, TYPICAL_ANSWER),
            self.likely.output + min(limit, TYPICAL_ANSWER),
        )
        self.highest = TokenUsage(
            self.highest.prompt + most.prompt + 2 * unknown_answer,
            self.highest.output + most.output,
        )
        self.largest_call = max(self.largest_call, tokens_for_quota(request) + unknown_answer)


def count(
    prompt: StoredPrompt | None, cases: Sequence[StoredCase], judge_model: str | None
) -> tuple[_Totals, _Totals]:
    """Slow for a large dataset, so call it from a thread."""
    tested, judge = _Totals(), _Totals()
    for case in cases:
        longest = 0
        if prompt is not None:
            request = build_request(prompt.content, case.input)
            tested.add(request)
            limit = output_limit(request) or DEFAULT_OUTPUT_LIMIT
            longest = min(limit, MAX_ANSWER // 4)
        if case.rubric is not None and judge_model is not None:
            judge.add(
                judge_request(judge_model, case.rubric, case.input, case.answer or ""), longest
            )
    return tested, judge


def check_models(
    prompt: StoredPrompt | None,
    dataset: StoredDataset,
    judge_model: str | None,
    available: set[str],
) -> None:
    needs_judge = any(case.rubric is not None for case in dataset.cases)
    if dataset.labelled and prompt is not None:
        raise NotPossibleError("This dataset holds labelled answers. It can only check a judge.")
    if not dataset.labelled and prompt is None:
        raise NotPossibleError("This dataset needs a prompt to test.")
    if needs_judge and judge_model is None:
        raise NotPossibleError("This dataset has judge checks, so choose a judge model.")
    if not needs_judge and judge_model is not None:
        raise NotPossibleError("This dataset has no judge checks, so it needs no judge model.")
    if prompt is not None and judge_model == prompt.content["model"]:
        raise NotPossibleError(
            "The judge must be a different model from the one being tested, or it would mark its"
            " own work."
        )
    for model in (prompt.content["model"] if prompt else None, judge_model):
        if model is not None and model not in available:
            raise NotPossibleError(f"Model {model[:100]!r} does not exist. See GET /v1/models.")


async def describe(
    model: str, role: str, totals: _Totals, prices: PriceCache, quotas: Quotas
) -> ModelPreview:
    provider, _, name = model.partition("/")
    largest = quotas.largest_call(provider)
    if largest is not None and totals.largest_call > largest:
        raise NotPossibleError(
            f"One call to {model} could use {totals.largest_call:,} tokens, and evaluations may use"
            f" {largest:,} a minute there. Set a lower max_tokens in the prompt's settings, or use"
            " shorter inputs."
        )
    price = await prices.find(provider, name, datetime.now(UTC).date())
    left = await quotas.left(provider, name)
    return ModelPreview(
        model=model,
        role=role,
        calls=totals.calls,
        estimated_cost=cost_of(totals.likely, price) if price else None,
        highest_cost=cost_of(totals.highest, price) if price else None,
        needed_tokens=totals.likely.prompt + totals.likely.output,
        requests_left_today=None if left is None else max(0, left.requests_day),
        tokens_left_today=None if left is None else max(0, left.tokens_day),
    )
