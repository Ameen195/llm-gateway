"""Saves and finds prompts, datasets and runs. Every query is limited to one project."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.evals.content import DatasetUpload, PromptUpload
from app.evals.judge import JUDGE_VERSION
from app.evals.scoring import SCORER_VERSION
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
from app.providers.base import JsonObject

# Each run adds a row with an answer for every case, so they are limited too.
MAX_OPEN_RUNS = 5

OPEN = ("pending", "calling", "answered", "judging")


class NotFoundError(Exception):
    """Not there, or it belongs to another project. The answer does not say which."""

    def __init__(self, what: str) -> None:
        super().__init__(what)
        self.what = what


class TooManyRunsError(Exception):
    pass


@dataclass(frozen=True)
class SavedVersion:
    name: str
    number: int
    is_new: bool


@dataclass(frozen=True)
class StoredPrompt:
    id: int
    name: str
    number: int
    content: JsonObject


@dataclass(frozen=True)
class StoredCase:
    id: int
    name: str
    input: str
    checks: list[JsonObject]
    answer: str | None
    label: bool | None

    @property
    def rubric(self) -> str | None:
        rubrics = [check["value"] for check in self.checks if check["type"] == "judge"]
        return rubrics[0] if rubrics else None


@dataclass(frozen=True)
class StoredDataset:
    id: int
    name: str
    number: int
    labelled: bool
    cases: Sequence[StoredCase]


async def save_prompt(engine: AsyncEngine, project_id: int, upload: PromptUpload) -> SavedVersion:
    async with engine.begin() as connection:
        prompt_id = await _lock_name(connection, Prompt, project_id, upload.name)
        sha256 = upload.sha256()
        known, highest = await _versions(
            connection, PromptVersion, PromptVersion.prompt_id == prompt_id, sha256
        )
        if known is not None:
            return SavedVersion(upload.name, known, is_new=False)
        await connection.execute(
            insert(PromptVersion).values(
                prompt_id=prompt_id, number=highest + 1, content=upload.stored(), sha256=sha256
            )
        )
        return SavedVersion(upload.name, highest + 1, is_new=True)


async def save_dataset(engine: AsyncEngine, project_id: int, upload: DatasetUpload) -> SavedVersion:
    async with engine.begin() as connection:
        dataset_id = await _lock_name(connection, Dataset, project_id, upload.name)
        sha256 = upload.sha256()
        known, highest = await _versions(
            connection, DatasetVersion, DatasetVersion.dataset_id == dataset_id, sha256
        )
        if known is not None:
            return SavedVersion(upload.name, known, is_new=False)
        version_id = await connection.scalar(
            insert(DatasetVersion)
            .values(
                dataset_id=dataset_id,
                number=highest + 1,
                case_count=len(upload.cases) + len(upload.labelled),
                labelled=bool(upload.labelled),
                sha256=sha256,
            )
            .returning(DatasetVersion.id)
        )
        rows: list[dict[str, Any]] = [
            {
                "name": case.name,
                "input": case.input,
                "checks": [check.model_dump(mode="json") for check in case.checks],
                "answer": None,
                "label": None,
            }
            for case in upload.cases
        ] + [
            {
                "name": case.name,
                "input": case.input,
                "checks": [{"type": "judge", "value": case.rubric, "ignore_case": False}],
                "answer": case.answer,
                "label": case.label,
            }
            for case in upload.labelled
        ]
        await connection.execute(
            insert(DatasetCase),
            [
                {**row, "dataset_version_id": version_id, "position": position}
                for position, row in enumerate(rows, 1)
            ],
        )
        return SavedVersion(upload.name, highest + 1, is_new=True)


async def _lock_name(
    connection: AsyncConnection, table: type[Prompt | Dataset], project_id: int, name: str
) -> int:
    """Create it if needed, and make simultaneous uploads take turns to number their versions."""
    await connection.execute(
        insert(table).values(project_id=project_id, name=name).on_conflict_do_nothing()
    )
    found = await connection.scalar(
        select(table.id).where(table.project_id == project_id, table.name == name).with_for_update()
    )
    assert found is not None  # noqa: S101
    return found


async def _versions(
    connection: AsyncConnection,
    table: type[PromptVersion | DatasetVersion],
    belongs: Any,
    sha256: str,
) -> tuple[int | None, int]:
    """The version that already has this content, and the highest version there is."""
    known = await connection.scalar(select(table.number).where(belongs, table.sha256 == sha256))
    highest = await connection.scalar(select(func.max(table.number)).where(belongs))
    return known, highest or 0


async def find_prompt(engine: AsyncEngine, project_id: int, name: str, number: int) -> StoredPrompt:
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(PromptVersion.id, Prompt.name, PromptVersion.number, PromptVersion.content)
                .join(Prompt)
                .where(
                    Prompt.project_id == project_id,
                    Prompt.name == name,
                    PromptVersion.number == number,
                )
            )
        ).first()
    if row is None:
        raise NotFoundError(f"version {number} of prompt {name!r}")
    return StoredPrompt(*row)


async def find_dataset(
    engine: AsyncEngine, project_id: int, name: str, number: int
) -> StoredDataset:
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    DatasetVersion.id, Dataset.name, DatasetVersion.number, DatasetVersion.labelled
                )
                .join(Dataset)
                .where(
                    Dataset.project_id == project_id,
                    Dataset.name == name,
                    DatasetVersion.number == number,
                )
            )
        ).first()
        if row is None:
            raise NotFoundError(f"version {number} of dataset {name!r}")
        cases = await connection.execute(
            select(
                DatasetCase.id,
                DatasetCase.name,
                DatasetCase.input,
                DatasetCase.checks,
                DatasetCase.answer,
                DatasetCase.label,
            )
            .where(DatasetCase.dataset_version_id == row.id)
            .order_by(DatasetCase.position)
        )
        return StoredDataset(*row, [StoredCase(*case) for case in cases])


async def delete_named(
    engine: AsyncEngine, table: type[Prompt | Dataset], project_id: int, name: str
) -> None:
    """Delete a prompt or dataset with all its versions, and every run that used it."""
    async with engine.begin() as connection:
        deleted = await connection.scalar(
            delete(table)
            .where(table.project_id == project_id, table.name == name)
            .returning(table.id)
        )
    if deleted is None:
        raise NotFoundError(f"{table.__tablename__[:-1]} {name!r}")


async def create_run(
    engine: AsyncEngine,
    *,
    project_id: int,
    api_key_id: int,
    prompt: StoredPrompt | None,
    dataset: StoredDataset,
    judge_model: str | None,
    use_cache: bool,
) -> uuid.UUID:
    run_id = uuid.uuid7()
    async with engine.begin() as connection:
        # Two requests at once must not both see room for one more run.
        await connection.execute(
            select(Project.id).where(Project.id == project_id).with_for_update()
        )
        running = await connection.scalar(
            select(func.count())
            .select_from(EvalRun)
            .where(EvalRun.project_id == project_id, EvalRun.status.in_(("running", "waiting")))
        )
        if (running or 0) >= MAX_OPEN_RUNS:
            raise TooManyRunsError
        await connection.execute(
            insert(EvalRun).values(
                id=run_id,
                project_id=project_id,
                api_key_id=api_key_id,
                prompt_version_id=prompt.id if prompt else None,
                dataset_version_id=dataset.id,
                judge_model=judge_model,
                scorer_version=SCORER_VERSION,
                judge_version=JUDGE_VERSION if judge_model else None,
                use_cache=use_cache,
                status="running",
            )
        )
        await connection.execute(
            insert(EvalResult),
            [
                {
                    "id": uuid.uuid7(),
                    "run_id": run_id,
                    "case_id": case.id,
                    # A labelled answer needs no model, only a judge.
                    "status": "answered" if dataset.labelled else "pending",
                }
                for case in dataset.cases
            ],
        )
    return run_id


async def stop_run(engine: AsyncEngine, project_id: int, run_id: uuid.UUID) -> None:
    """Start no more calls. Those in progress end normally, and it can be resumed."""
    async with engine.begin() as connection:
        found = await connection.scalar(
            update(EvalRun)
            .where(EvalRun.id == run_id, EvalRun.project_id == project_id)
            .where(EvalRun.status.in_(("running", "waiting")))
            .values(status="stopped", reason="stopped_by_user", wait_until=None)
            .returning(EvalRun.id)
        )
    if found is None:
        raise NotFoundError(f"unfinished run {run_id}")


async def resume_run(
    engine: AsyncEngine, project_id: int, run_id: uuid.UUID, *, api_key_id: int, retry: bool
) -> None:
    """Go on with what was never tried. With `retry`, repeat errors and interrupted calls too."""
    async with engine.begin() as connection:
        run = await connection.scalar(
            select(EvalRun.id)
            .where(EvalRun.id == run_id, EvalRun.project_id == project_id)
            .with_for_update()
        )
        if run is None:
            raise NotFoundError(f"run {run_id}")
        if retry:
            broken = EvalResult.status.in_(("error", "interrupted"))
            again = {
                "worker": None,
                "lease_until": None,
                "refusals": 0,
                "error_code": None,
                "checks": None,
            }
            has_answer = EvalResult.answered_at.is_not(None)
            await connection.execute(
                update(EvalResult)
                .where(EvalResult.run_id == run_id, broken, has_answer)
                .values(status="answered", **again)
            )
            labelled = select(DatasetCase.id).where(DatasetCase.answer.is_not(None))
            await connection.execute(
                update(EvalResult)
                .where(EvalResult.run_id == run_id, broken, EvalResult.case_id.in_(labelled))
                .values(status="answered", **again)
            )
            await connection.execute(
                update(EvalResult)
                .where(EvalResult.run_id == run_id, broken)
                .values(status="pending", **again)
            )
        await connection.execute(
            update(EvalResult)
            .where(EvalResult.run_id == run_id, EvalResult.status.in_(OPEN))
            .values(refusals=0)
        )
        await connection.execute(
            update(EvalRun)
            .where(EvalRun.id == run_id)
            .values(
                status="running",
                reason=None,
                wait_until=None,
                finished_at=None,
                api_key_id=api_key_id,
            )
        )
