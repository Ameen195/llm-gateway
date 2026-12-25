"""What a run found, how sure that is, and how two runs differ."""

import statistics
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.evals.stats import interval, sign_test
from app.evals.store import OPEN, NotFoundError
from app.models import (
    Dataset,
    DatasetCase,
    DatasetVersion,
    EvalResult,
    EvalRun,
    Prompt,
    PromptVersion,
)
from app.providers.base import JsonObject

_CHANCE = 0.05

# Reports show the beginning of an answer. All of them in full could be 20 MB.
_SHOWN = 2_000


class NotComparableError(Exception):
    pass


@dataclass(frozen=True)
class Run:
    id: uuid.UUID
    status: str
    reason: str | None
    wait_until: datetime | None
    judge_model: str | None
    judge_version: int | None
    scorer_version: int
    dataset_version_id: int
    dataset: str
    dataset_version: int
    labelled: bool
    prompt: str | None
    prompt_version: int | None


@dataclass(frozen=True)
class Result:
    case_id: int
    name: str
    status: str
    answer: str | None
    finish_reason: str | None
    checks: list[JsonObject] | None
    judge_reason: str | None
    error_code: str | None
    latency_ms: int | None
    cost_usd: Decimal | None
    judge_cost_usd: Decimal | None
    interrupted_calls: int
    label: bool | None


async def load_run(engine: AsyncEngine, project_id: int, run_id: uuid.UUID) -> Run:
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    EvalRun.id,
                    EvalRun.status,
                    EvalRun.reason,
                    EvalRun.wait_until,
                    EvalRun.judge_model,
                    EvalRun.judge_version,
                    EvalRun.scorer_version,
                    EvalRun.dataset_version_id,
                    Dataset.name.label("dataset"),
                    DatasetVersion.number.label("dataset_version"),
                    DatasetVersion.labelled,
                    Prompt.name.label("prompt"),
                    PromptVersion.number.label("prompt_version"),
                )
                .join(DatasetVersion, DatasetVersion.id == EvalRun.dataset_version_id)
                .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
                .outerjoin(PromptVersion, PromptVersion.id == EvalRun.prompt_version_id)
                .outerjoin(Prompt, Prompt.id == PromptVersion.prompt_id)
                .where(EvalRun.id == run_id, EvalRun.project_id == project_id)
            )
        ).first()
    if row is None:
        raise NotFoundError(f"run {run_id}")
    return Run(**row._mapping)


async def load_results(engine: AsyncEngine, run_id: uuid.UUID) -> list[Result]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(
                EvalResult.case_id,
                DatasetCase.name,
                EvalResult.status,
                func.left(EvalResult.answer, _SHOWN).label("answer"),
                EvalResult.finish_reason,
                EvalResult.checks,
                EvalResult.judge_reason,
                EvalResult.error_code,
                EvalResult.latency_ms,
                EvalResult.cost_usd,
                EvalResult.judge_cost_usd,
                EvalResult.interrupted_calls,
                DatasetCase.label,
            )
            .join(DatasetCase, DatasetCase.id == EvalResult.case_id)
            .where(EvalResult.run_id == run_id)
            .order_by(DatasetCase.position)
        )
        return [Result(**row._mapping) for row in rows]


async def _count(engine: AsyncEngine, run_id: uuid.UUID) -> Counter[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(EvalResult.status, func.count())
            .where(EvalResult.run_id == run_id)
            .group_by(EvalResult.status)
        )
        return Counter({row[0]: row[1] for row in rows})


async def summarize(engine: AsyncEngine, run: Run) -> JsonObject:
    # A run in progress is asked about every second. Then only count.
    over = run.status == "finished"
    results = await load_results(engine, run.id) if over else []
    counts = await _count(engine, run.id)
    summary: JsonObject = {
        "id": str(run.id),
        "status": run.status,
        "reason": run.reason,
        "wait_until": run.wait_until.isoformat() if run.wait_until else None,
        "prompt": {"name": run.prompt, "version": run.prompt_version} if run.prompt else None,
        "dataset": {"name": run.dataset, "version": run.dataset_version},
        "judge": await _judge_status(engine, run) if over else None,
        "cases": counts.total(),
        "finished_cases": sum(n for status, n in counts.items() if status not in OPEN),
        "errors": counts["error"] + counts["interrupted"],
        "cost_usd": _total(results) if over else None,
        # May have been billed. Nobody can know, so they are not in the cost.
        "interrupted_calls": _interrupted(results) if over else None,
        "median_latency_ms": _median(results),
        # Only for a complete run. A score that left out the errors would look better than it is.
        "score": None,
        "agreement": None,
        "not_passed": [
            _details(result)
            for result in results
            if result.status in ("error", "interrupted")
            or (result.status == "failed" and not run.labelled)
        ],
    }
    if over and not summary["errors"]:
        if run.labelled:
            summary["agreement"] = _agreement(results)
        else:
            summary["score"] = _rate(counts["passed"], len(results))
    return summary


async def compare(engine: AsyncEngine, old: Run, new: Run) -> JsonObject:
    """Case by case. Only if the prompt is the one thing that can have made the difference."""
    for run in (old, new):
        if run.labelled:
            raise NotComparableError("Checks of a judge cannot be compared.")
        if run.status != "finished":
            raise NotComparableError(f"Run {run.id} is not finished.")
    if old.dataset_version_id != new.dataset_version_id:
        raise NotComparableError("The runs used different versions of the dataset.")
    if old.scorer_version != new.scorer_version:
        raise NotComparableError("The checks have changed between these runs. Run both again.")
    if (old.judge_model, old.judge_version) != (new.judge_model, new.judge_version):
        raise NotComparableError("The runs used different judges.")

    before = await load_results(engine, old.id)
    after = {result.case_id: result for result in await load_results(engine, new.id)}
    pairs = [(result, after[result.case_id]) for result in before if result.case_id in after]
    changes: dict[tuple[str, str], list[tuple[Result, Result]]] = {}
    for pair in pairs:
        changes.setdefault((pair[0].status, pair[1].status), []).append(pair)

    def described(kind: tuple[str, str]) -> list[JsonObject]:
        return [
            {**_details(new_one), "old_answer": old_one.answer}
            for old_one, new_one in changes.get(kind, [])
        ]

    worse, better = described(("passed", "failed")), described(("failed", "passed"))
    chance = sign_test(len(worse), len(better))
    return {
        "worse": worse,
        "better": better,
        "not_compared": [
            _details(new_one if new_one.status in ("error", "interrupted") else old_one)
            for old_one, new_one in pairs
            if {old_one.status, new_one.status} & {"error", "interrupted"}
        ],
        "chance": chance,
        "could_be_chance": chance >= _CHANCE,
        "old": _spent(before),
        "new": _spent(list(after.values())),
    }


async def _judge_status(engine: AsyncEngine, run: Run) -> JsonObject | None:
    """Whether this exact judge, with these exact rubrics, was checked against a person's labels."""
    if run.judge_model is None:
        return None
    status: JsonObject = {"model": run.judge_model, "checked": None}
    if run.labelled:
        return status
    project = select(EvalRun.project_id).where(EvalRun.id == run.id).scalar_subquery()
    async with engine.connect() as connection:
        needed = await _rubrics(connection, run.dataset_version_id)
        checks = await connection.execute(
            select(EvalRun.id, EvalRun.dataset_version_id)
            .join(DatasetVersion, DatasetVersion.id == EvalRun.dataset_version_id)
            .where(
                EvalRun.project_id == project,
                DatasetVersion.labelled,
                EvalRun.status == "finished",
                EvalRun.judge_model == run.judge_model,
                EvalRun.judge_version == run.judge_version,
            )
            .order_by(EvalRun.finished_at.desc())
            .limit(20)
        )
        for check_id, version_id in checks.all():
            if needed <= await _rubrics(connection, version_id):
                results = await load_results(engine, check_id)
                if all(result.status in ("passed", "failed") for result in results):
                    status["checked"] = _agreement(results)
                    break
    return status


async def _rubrics(connection: Any, dataset_version_id: int) -> set[str]:
    rows = await connection.scalars(
        select(DatasetCase.checks).where(DatasetCase.dataset_version_id == dataset_version_id)
    )
    return {check["value"] for checks in rows for check in checks if check["type"] == "judge"}


def _agreement(results: Sequence[Result]) -> JsonObject:
    good = [result for result in results if result.label]
    bad = [result for result in results if not result.label]
    wrong_passes = [result for result in bad if result.status == "passed"]
    wrong_fails = [result for result in good if result.status == "failed"]
    right = len(results) - len(wrong_passes) - len(wrong_fails)
    return {
        "agreed": _rate(right, len(results)),
        # The dangerous kind: a bad answer that the judge lets through.
        "wrong_passes": {**_rate(len(wrong_passes), len(bad)), "cases": _named(wrong_passes)},
        "wrong_fails": {**_rate(len(wrong_fails), len(good)), "cases": _named(wrong_fails)},
    }


def _named(results: Sequence[Result]) -> list[JsonObject]:
    return [{"name": result.name, "judge_reason": result.judge_reason} for result in results]


def _rate(count: int, total: int) -> JsonObject:
    low, high = interval(count, total)
    return {
        "count": count,
        "total": total,
        "rate": count / total if total else None,
        "low": low,
        "high": high,
    }


def _total(results: Sequence[Result]) -> str | None:
    """As text, because JSON numbers are floats. None if a price was unknown."""
    costs = [cost for r in results for cost in (r.cost_usd, r.judge_cost_usd)]
    known = [cost for cost in costs if cost is not None]
    return f"{sum(known, Decimal(0)):f}" if len(known) == len(costs) else None


def _interrupted(results: Sequence[Result]) -> int:
    return sum(result.interrupted_calls for result in results)


def _spent(results: Sequence[Result]) -> JsonObject:
    return {
        "cost_usd": _total(results),
        "interrupted_calls": _interrupted(results),
        "median_latency_ms": _median(results),
    }


def _median(results: Sequence[Result]) -> int | None:
    times = [result.latency_ms for result in results if result.latency_ms is not None]
    return round(statistics.median(times)) if times else None


def _details(result: Result) -> JsonObject:
    return {
        "name": result.name,
        "status": result.status,
        "answer": result.answer,
        # The model ran out of tokens. The answer still counts, but this may be why it failed.
        "cut_off": result.finish_reason == "length",
        "failed_checks": [c["type"] for c in result.checks or [] if c["passed"] is False],
        "judge_reason": result.judge_reason,
        "error": result.error_code,
    }
