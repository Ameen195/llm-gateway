"""The API for evaluations. Every route needs a key with the evals permission."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import State

from app.core.auth import AuthenticatedKey, EvalsKey
from app.core.database import database_errors
from app.core.errors import ApiError
from app.evals.content import DatasetUpload, PromptUpload
from app.evals.preview import ModelPreview, NotPossibleError, check_models, count, describe
from app.evals.report import NotComparableError, compare, load_run, summarize
from app.evals.scoring import InvalidCheckError
from app.evals.store import (
    MAX_OPEN_RUNS,
    NotFoundError,
    StoredDataset,
    StoredPrompt,
    TooManyRunsError,
    create_run,
    delete_named,
    find_dataset,
    find_prompt,
    resume_run,
    save_dataset,
    save_prompt,
    stop_run,
)
from app.evals.worker import EvalWorker
from app.models import Dataset, Prompt
from app.providers.base import JsonObject

router = APIRouter(prefix="/v1/evals", tags=["evaluations"])


class VersionName(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(max_length=100)
    version: int = Field(gt=0, lt=2**31)


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Left out to check a judge with a labelled dataset.
    prompt: VersionName | None = None
    dataset: VersionName
    judge: str | None = Field(default=None, max_length=200)
    use_cache: bool = False


class StartRun(RunOptions):
    # Refuse to start if the run could cost more than this. In US dollars.
    max_cost_usd: Annotated[Decimal, Field(ge=0)] | None = None


class ResumeRun(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Also repeat errors and interrupted calls. An interrupted call may then be paid for twice.
    retry: bool = False


@router.post("/prompts")
async def upload_prompt(request: Request, upload: PromptUpload, key: EvalsKey) -> JsonObject:
    async with database_errors():
        saved = await save_prompt(request.app.state.engine, key.project_id, upload)
    return {"name": saved.name, "version": saved.number, "is_new": saved.is_new}


@router.post("/datasets")
async def upload_dataset(request: Request, upload: DatasetUpload, key: EvalsKey) -> JsonObject:
    worker: EvalWorker = request.app.state.evals
    checks = [(case.name, check) for case in upload.cases for check in case.checks]
    try:
        await worker.scorer.validate([check.model_dump(mode="json") for _, check in checks])
    except InvalidCheckError as exc:
        name = checks[exc.position][0]
        raise _refused(f"Case {name!r}: {exc.problem}", "invalid_check") from exc
    async with database_errors(15):
        saved = await save_dataset(request.app.state.engine, key.project_id, upload)
    return {"name": saved.name, "version": saved.number, "is_new": saved.is_new}


@router.delete("/prompts/{name}", status_code=204)
async def delete_prompt(request: Request, name: str, key: EvalsKey) -> Response:
    return await _delete(request, Prompt, name, key)


@router.delete("/datasets/{name}", status_code=204)
async def delete_dataset(request: Request, name: str, key: EvalsKey) -> Response:
    return await _delete(request, Dataset, name, key)


@router.post("/preview")
async def preview_run(request: Request, options: RunOptions, key: EvalsKey) -> JsonObject:
    """What a run would call and cost. Starts nothing."""
    return _as_json((await _prepare(request.app.state, options, key))[2])


@router.post("/runs", status_code=201)
async def start_run(request: Request, options: StartRun, key: EvalsKey) -> JsonObject:
    state = request.app.state
    prompt, dataset, models = await _prepare(state, options, key)
    if options.max_cost_usd is not None:
        highest = _sum([model.highest_cost for model in models])
        if highest is None:
            raise _refused("A price is unknown, so the cost cannot be limited.", "price_unknown")
        if highest > options.max_cost_usd:
            raise _refused(
                f"This run could cost up to ${highest:.6f}, more than the limit of"
                f" ${options.max_cost_usd:f}.",
                "max_cost_exceeded",
            )
    try:
        async with database_errors(15):
            run_id = await create_run(
                state.engine,
                project_id=key.project_id,
                api_key_id=key.id,
                prompt=prompt,
                dataset=dataset,
                judge_model=options.judge,
                use_cache=options.use_cache,
            )
    except TooManyRunsError as exc:
        raise ApiError(
            429,
            f"This project already has {MAX_OPEN_RUNS} unfinished runs.",
            "rate_limit_error",
            code="too_many_runs",
        ) from exc
    state.evals.start_run(run_id)
    return {"id": str(run_id)}


@router.get("/runs/{run_id}")
async def read_run(request: Request, run_id: uuid.UUID, key: EvalsKey) -> JsonObject:
    engine = request.app.state.engine
    async with _known(), database_errors():
        return await summarize(engine, await load_run(engine, key.project_id, run_id))


@router.post("/runs/{run_id}/stop")
async def stop(request: Request, run_id: uuid.UUID, key: EvalsKey) -> JsonObject:
    async with _known(), database_errors():
        await stop_run(request.app.state.engine, key.project_id, run_id)
    request.app.state.evals.start_run(run_id)  # If it is asleep, let it notice.
    return {"id": str(run_id)}


@router.post("/runs/{run_id}/resume")
async def resume(
    request: Request, run_id: uuid.UUID, options: ResumeRun, key: EvalsKey
) -> JsonObject:
    async with _known(), database_errors():
        await resume_run(
            request.app.state.engine,
            key.project_id,
            run_id,
            api_key_id=key.id,
            retry=options.retry,
        )
    request.app.state.evals.start_run(run_id)
    return {"id": str(run_id)}


@router.get("/compare")
async def compare_runs(
    request: Request, old: uuid.UUID, new: uuid.UUID, key: EvalsKey
) -> JsonObject:
    engine = request.app.state.engine
    async with _known(), database_errors():
        before = await load_run(engine, key.project_id, old)
        after = await load_run(engine, key.project_id, new)
        try:
            return await compare(engine, before, after)
        except NotComparableError as exc:
            raise _refused(str(exc), "not_comparable") from exc


# --- Helpers ---------------------------------------------------------------------------------


async def _prepare(
    state: State, options: RunOptions, key: AuthenticatedKey
) -> tuple[StoredPrompt | None, StoredDataset, list[ModelPreview]]:
    if options.use_cache and key.cache_ttl_seconds is None:
        raise _refused("This project does not have the cache turned on.", "cache_is_off")
    async with _known(), database_errors(10):
        prompt = None
        if options.prompt is not None:
            prompt = await find_prompt(
                state.engine, key.project_id, options.prompt.name, options.prompt.version
            )
        dataset = await find_dataset(
            state.engine, key.project_id, options.dataset.name, options.dataset.version
        )
        available = {name for name, _ in state.providers.models()}
        try:
            check_models(prompt, dataset, options.judge, available)
            # In a thread: with 1,000 long cases this would hold up other requests.
            tested, judge = await asyncio.to_thread(count, prompt, dataset.cases, options.judge)
            models = []
            if prompt is not None:
                models.append(
                    await describe(
                        prompt.content["model"], "tested", tested, state.prices, state.quotas
                    )
                )
            if options.judge is not None:
                models.append(
                    await describe(options.judge, "judge", judge, state.prices, state.quotas)
                )
        except NotPossibleError as exc:
            raise _refused(str(exc), "run_not_possible") from exc
    return prompt, dataset, models


def _as_json(models: list[ModelPreview]) -> JsonObject:
    def money(amount: Decimal | None) -> str | None:
        return None if amount is None else f"{amount:f}"

    return {
        "models": [
            {
                "model": model.model,
                "role": model.role,
                "calls": model.calls,
                "estimated_cost_usd": money(model.estimated_cost),
                "highest_cost_usd": money(model.highest_cost),
                "needed_tokens": model.needed_tokens,
                "requests_left_today": model.requests_left_today,
                "tokens_left_today": model.tokens_left_today,
                "fits_today": model.fits_today,
            }
            for model in models
        ],
        "estimated_cost_usd": money(_sum([model.estimated_cost for model in models])),
        "highest_cost_usd": money(_sum([model.highest_cost for model in models])),
    }


def _sum(costs: list[Decimal | None]) -> Decimal | None:
    known = [cost for cost in costs if cost is not None]
    return sum(known, Decimal(0)) if len(known) == len(costs) else None


async def _delete(
    request: Request, table: type[Prompt | Dataset], name: str, key: AuthenticatedKey
) -> Response:
    async with _known(), database_errors(15):
        await delete_named(request.app.state.engine, table, key.project_id, name)
    return Response(status_code=204)


@asynccontextmanager
async def _known() -> AsyncIterator[None]:
    """Turns "not found" into a 404 that does not say whether another project has it."""
    try:
        yield
    except NotFoundError as exc:
        raise ApiError(
            404, f"This project has no {exc.what}.", "invalid_request_error", code="not_found"
        ) from exc


def _refused(message: str, code: str) -> ApiError:
    return ApiError(400, message, "invalid_request_error", code=code)
