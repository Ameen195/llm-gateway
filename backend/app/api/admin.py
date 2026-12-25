"""The dashboard's API.

Not part of the running gateway yet: `create_app` leaves it out until there is an admin login.
Until then it only describes the types that the frontend is built with.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BeforeValidator

from app.admin.evals import Comparison, RunSummary, load_comparison, load_runs
from app.admin.overview import Days, Overview, load_overview
from app.admin.projects import ProjectSettings, load_projects
from app.admin.requests import RequestDetail, RequestPage, load_page, load_request, read_cursor
from app.core.database import database_errors
from app.core.errors import ApiError
from app.evals.report import NotComparableError
from app.evals.store import NotFoundError

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/overview")
async def read_overview(
    # An address holds text, and `Days` accepts only numbers.
    request: Request,
    days: Annotated[Days, BeforeValidator(int)] = 1,
) -> Overview:
    async with database_errors():
        return await load_overview(request.app.state.engine, days, datetime.now(UTC))


@router.get("/requests")
async def list_requests(
    request: Request, before: Annotated[str | None, Query(max_length=100)] = None
) -> RequestPage:
    try:
        position = None if before is None else read_cursor(before)
    except ValueError as exc:
        raise ApiError(
            400, "`before` must be the `next` of an earlier page.", "invalid_request_error"
        ) from exc
    async with database_errors():
        return await load_page(request.app.state.engine, position)


@router.get("/requests/{request_id}")
async def get_request(request: Request, request_id: uuid.UUID) -> RequestDetail:
    async with database_errors():
        found = await load_request(request.app.state.engine, request_id)
    if found is None:
        raise ApiError(404, "There is no such request.", "invalid_request_error")
    return found


@router.get("/projects")
async def list_projects(request: Request) -> list[ProjectSettings]:
    async with database_errors():
        return await load_projects(request.app.state.engine, datetime.now(UTC))


@router.get("/evals/runs")
async def list_runs(request: Request) -> list[RunSummary]:
    async with database_errors():
        return await load_runs(request.app.state.engine)


@router.get("/evals/compare")
async def compare_runs(request: Request, old: uuid.UUID, new: uuid.UUID) -> Comparison:
    try:
        async with database_errors():
            return await load_comparison(request.app.state.engine, old, new)
    except NotFoundError as exc:
        raise ApiError(404, "There is no such run.", "invalid_request_error") from exc
    except NotComparableError as exc:
        raise ApiError(400, str(exc), "invalid_request_error", code="not_comparable") from exc
