"""Evaluation runs, and two of them next to each other.

The numbers come from `app.evals.report`, which the command line and CI use too, so that all of them
always agree.
"""

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.shown import Shown
from app.evals.report import compare, load_results, load_run, summarize
from app.evals.store import NotFoundError
from app.models import DatasetCase, EvalRun, Project, PromptVersion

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
    status: str
    cases: int
    # Null until every case has a result. A score without the errors would look too good.
    score: Score | None
    errors: int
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
    async with engine.connect() as connection:
        ids = list(
            await connection.scalars(
                select(EvalRun.id)
                .order_by(EvalRun.created_at.desc(), EvalRun.id.desc())
                .limit(RUNS_SHOWN)
            )
        )
    return [(await _load(engine, run_id))[0] for run_id in ids]


async def load_comparison(engine: AsyncEngine, old: uuid.UUID, new: uuid.UUID) -> Comparison:
    """Raises NotFoundError or NotComparableError."""
    before, old_messages, project = await _load(engine, old)
    after, new_messages, new_project = await _load(engine, new)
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


async def _load(engine: AsyncEngine, run_id: uuid.UUID) -> tuple[RunSummary, list[Message], int]:
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    EvalRun.project_id,
                    EvalRun.created_at,
                    Project.name.label("project"),
                    PromptVersion.content,
                )
                .join(Project, Project.id == EvalRun.project_id)
                .outerjoin(PromptVersion, PromptVersion.id == EvalRun.prompt_version_id)
                .where(EvalRun.id == run_id)
            )
        ).first()
    if row is None:
        raise NotFoundError(f"run {run_id}")
    run = await load_run(engine, row.project_id, run_id)
    summary = await summarize(engine, run)
    score = summary["score"]
    prompt = row.content or {}
    return (
        RunSummary(
            id=run_id,
            created_at=row.created_at,
            project=row.project,
            prompt=run.prompt,
            prompt_version=run.prompt_version,
            model=prompt.get("model"),
            judge_model=run.judge_model,
            dataset=run.dataset,
            dataset_version=run.dataset_version,
            status=run.status,
            cases=summary["cases"],
            score=None
            if score is None
            else Score(
                passed=score["count"], total=score["total"], low=score["low"], high=score["high"]
            ),
            errors=summary["errors"],
            cost_usd=summary["cost_usd"],
            interrupted_calls=summary["interrupted_calls"],
            median_latency_ms=summary["median_latency_ms"],
        ),
        [Message(role=m["role"], content=m["content"]) for m in prompt.get("messages", [])],
        row.project_id,
    )


def _result(result: Any) -> CaseResult:
    passed = {"passed": True, "failed": False}.get(result.status)
    return CaseResult(passed=passed, answer=result.answer)


def _worse(case: ComparedCase) -> bool:
    return case.old.passed is True and case.new.passed is False


def _better(case: ComparedCase) -> bool:
    return case.old.passed is False and case.new.passed is True


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)
