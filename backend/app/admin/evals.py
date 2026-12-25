"""Evaluation runs, and two of them next to each other.

Comparisons come from `app.evals.report`, which the command line and CI use too. The list adds the
numbers up in one query instead, because asking for each run separately would be slow. A test checks
that both say the same.
"""

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import ColumnElement, Integer, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.shown import Shown
from app.evals.report import compare, load_results, load_run
from app.evals.stats import interval
from app.evals.store import OPEN, NotFoundError
from app.models import (
    Dataset,
    DatasetCase,
    DatasetVersion,
    EvalResult,
    EvalRun,
    Project,
    Prompt,
    PromptVersion,
)

RUNS_SHOWN = 50


class Score(Shown):
    passed: int
    total: int
    # The 95% interval, as shares.
    low: float
    high: float


class RunSummary(Shown):
    id: uuid.UUID
    created_at: datetime
    project: str
    # Null for a run that checked a judge.
    prompt: str | None
    prompt_version: int | None
    model: str | None
    judge_model: str | None
    dataset: str
    dataset_version: int
    status: Literal["running", "waiting", "stopped", "finished"]
    cases: int
    # Those that have a result, or an error.
    finished_cases: int
    # Null until every case has a result. A score without the errors would look too good.
    score: Score | None
    # Only for a check of a judge: how many of its verdicts were the same as the person's.
    agreed: int | None
    errors: int
    # Null until the run is finished, or if a price is unknown.
    cost_usd: Decimal | None
    # These may have been billed, and are not in the cost.
    interrupted_calls: int | None
    median_latency_ms: int | None


class Message(Shown):
    role: str
    content: str


class CaseCheck(Shown):
    type: str
    # A JSON schema is shown as text.
    value: str


class CaseResult(Shown):
    # Null if there is no result, for example after an error.
    passed: bool | None
    # Null once it has been deleted.
    answer: str | None


class ComparedCase(Shown):
    name: str
    input: str
    checks: list[CaseCheck]
    old: CaseResult
    new: CaseResult


class Comparison(Shown):
    old: RunSummary
    new: RunSummary
    old_messages: list[Message]
    new_messages: list[Message]
    worse: int
    better: int
    # How likely a difference like this is if both prompts are equally good.
    chance: float
    could_be_chance: bool
    # Those that got worse first, then those that got better, then the rest.
    cases: list[ComparedCase]


async def load_runs(engine: AsyncEngine) -> list[RunSummary]:
    """The newest runs of every project."""
    return [summary for summary, _, _ in await _load(engine, limit=RUNS_SHOWN)]


async def load_comparison(engine: AsyncEngine, old: uuid.UUID, new: uuid.UUID) -> Comparison:
    """Raises NotFoundError or NotComparableError."""
    before, old_messages, project = await _load_one(engine, old)
    after, new_messages, new_project = await _load_one(engine, new)
    if project != new_project:
        raise NotFoundError(f"run {new}")  # Projects never see each other's data.
    old_run, new_run = (
        await load_run(engine, project, old),
        await load_run(engine, project, new),
    )
    found = await compare(engine, old_run, new_run)

    results = {result.case_id: result for result in await load_results(engine, new)}
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(DatasetCase.id, DatasetCase.input, DatasetCase.checks).where(
                DatasetCase.dataset_version_id == old_run.dataset_version_id
            )
        )
        cases = {row.id: row for row in rows}
    compared = [
        ComparedCase(
            name=result.name,
            input=cases[result.case_id].input,
            checks=[
                CaseCheck(type=check["type"], value=_as_text(check["value"]))
                for check in cases[result.case_id].checks
            ],
            old=_result(result),
            new=_result(results[result.case_id]),
        )
        for result in await load_results(engine, old)
    ]
    # Python keeps the order of the dataset within each group.
    compared.sort(key=lambda case: (not _worse(case), not _better(case)))
    return Comparison(
        old=before,
        new=after,
        old_messages=old_messages,
        new_messages=new_messages,
        worse=len(found["worse"]),
        better=len(found["better"]),
        chance=found["chance"],
        could_be_chance=found["could_be_chance"],
        cases=compared,
    )


async def _load_one(
    engine: AsyncEngine, run_id: uuid.UUID
) -> tuple[RunSummary, list[Message], int]:
    found = await _load(engine, EvalRun.id == run_id, limit=1)
    if not found:
        raise NotFoundError(f"run {run_id}")
    return found[0]


async def _load(
    engine: AsyncEngine, *conditions: ColumnElement[bool], limit: int
) -> list[tuple[RunSummary, list[Message], int]]:
    """Runs with their prompt and project."""
    runs = (
        select(EvalRun)
        .where(*conditions)
        .order_by(EvalRun.created_at.desc(), EvalRun.id.desc())
        .limit(limit)
        .subquery()
    )
    passed = EvalResult.status == "passed"

    def count(condition: ColumnElement[bool]) -> ColumnElement[int]:
        return func.count().filter(condition)

    totals = (
        select(
            EvalResult.run_id,
            func.count().label("cases"),
            count(EvalResult.status.not_in(OPEN)).label("finished_cases"),
            count(passed).label("passed"),
            count(EvalResult.status.in_(("error", "interrupted"))).label("errors"),
            count(
                or_(
                    and_(passed, DatasetCase.label.is_(True)),
                    and_(EvalResult.status == "failed", DatasetCase.label.is_(False)),
                )
            ).label("agreed"),
            # One unknown price makes the total unknown. `sum` alone would leave it out.
            case(
                (
                    func.bool_or(
                        or_(EvalResult.cost_usd.is_(None), EvalResult.judge_cost_usd.is_(None))
                    ),
                    None,
                ),
                else_=func.sum(EvalResult.cost_usd + EvalResult.judge_cost_usd),
            ).label("cost_usd"),
            func.sum(EvalResult.interrupted_calls).cast(Integer).label("interrupted_calls"),
            func.percentile_cont(0.5).within_group(EvalResult.latency_ms).label("median"),
        )
        .join(DatasetCase, DatasetCase.id == EvalResult.case_id)
        .where(EvalResult.run_id.in_(select(runs.c.id)))
        .group_by(EvalResult.run_id)
        .subquery()
    )
    async with engine.connect() as connection:
        rows = await connection.execute(
            select(
                runs,
                totals,
                Project.name.label("project"),
                Prompt.name.label("prompt"),
                PromptVersion.number.label("prompt_version"),
                PromptVersion.content,
                Dataset.name.label("dataset"),
                DatasetVersion.number.label("dataset_version"),
                DatasetVersion.labelled,
            )
            .select_from(runs)
            .join(totals, totals.c.run_id == runs.c.id)
            .join(Project, Project.id == runs.c.project_id)
            .join(DatasetVersion, DatasetVersion.id == runs.c.dataset_version_id)
            .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
            .outerjoin(PromptVersion, PromptVersion.id == runs.c.prompt_version_id)
            .outerjoin(Prompt, Prompt.id == PromptVersion.prompt_id)
            .order_by(runs.c.created_at.desc(), runs.c.id.desc())
        )
        return [_summary(row) for row in rows]


def _summary(row: Any) -> tuple[RunSummary, list[Message], int]:
    over = row.status == "finished"
    complete = over and row.errors == 0
    low, high = interval(row.passed, row.cases)
    prompt = row.content or {}
    summary = RunSummary(
        id=row.id,
        created_at=row.created_at,
        project=row.project,
        prompt=row.prompt,
        prompt_version=row.prompt_version,
        model=prompt.get("model"),
        judge_model=row.judge_model,
        dataset=row.dataset,
        dataset_version=row.dataset_version,
        status=row.status,
        cases=row.cases,
        finished_cases=row.finished_cases,
        score=Score(passed=row.passed, total=row.cases, low=low, high=high)
        if complete and not row.labelled
        else None,
        agreed=row.agreed if complete and row.labelled else None,
        errors=row.errors,
        cost_usd=row.cost_usd if over else None,
        interrupted_calls=row.interrupted_calls if over else None,
        median_latency_ms=None if row.median is None or not over else round(row.median),
    )
    messages = [Message(role=m["role"], content=m["content"]) for m in prompt.get("messages", [])]
    return summary, messages, row.project_id


def _result(result: Any) -> CaseResult:
    passed = {"passed": True, "failed": False}.get(result.status)
    return CaseResult(passed=passed, answer=result.answer)


def _worse(case: ComparedCase) -> bool:
    return case.old.passed is True and case.new.passed is False


def _better(case: ComparedCase) -> bool:
    return case.old.passed is False and case.new.passed is True


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)
