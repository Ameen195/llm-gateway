"""The dashboard's API. Everything except the login itself needs an admin session.

A gateway key opens nothing here, and a session opens nothing in the API for apps.
"""

import math
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, StringConstraints

from app.admin.changes import (
    KeyChange,
    NewKey,
    NotConfirmedError,
    NotFoundError,
    NotPossibleError,
    ProjectChange,
    change_key,
    change_project,
    make_key,
    revoke,
)
from app.admin.evals import Comparison, RunSummary, load_comparison, load_runs
from app.admin.overview import Days, Kind, Overview, load_overview
from app.admin.playground import (
    PlaygroundReply,
    PlaygroundState,
    Question,
    load_playground,
    playground_key,
)
from app.admin.projects import ProjectSettings, load_projects
from app.admin.requests import (
    PAGE_SIZE,
    Filters,
    RequestDetail,
    RequestPage,
    load_page,
    load_request,
    read_cursor,
)
from app.admin.sessions import COOKIE, LASTS, end_session, find_session, start_session
from app.admin.shown import Shown
from app.api.health import Health, health
from app.api.playground import answer
from app.api.streaming import until_disconnect
from app.core.auth import take_request
from app.core.database import database_errors
from app.core.errors import ApiError
from app.core.login_guard import LoginGuard
from app.core.passwords import LONGEST, AdminPassword
from app.evals.report import NotComparableError
from app.evals.store import NotFoundError as NoSuchRunError
from app.providers.catalog import known_models

log = structlog.stdlib.get_logger("app.admin")


async def require_own_page(request: Request) -> None:
    """Refuse a change that another site made the browser send.

    The cookie is `SameSite=Strict`, so it does not come along in the first place. This is a second
    lock, for old browsers and for the login itself.
    """
    if request.method in ("GET", "HEAD"):
        return
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        own = site == "same-origin"
    else:
        # The address that the browser sees. Between it and us there may be a proxy.
        hosts = {request.headers.get("X-Forwarded-Host"), request.headers.get("Host")}
        own = urlsplit(request.headers.get("Origin", "")).netloc in hosts - {None, ""}
    if not own:
        raise ApiError(
            403,
            "This must be sent from the dashboard itself.",
            "permission_error",
            code="other_site",
        )


async def require_admin(request: Request) -> datetime:
    """Returns when the session ends."""
    token = request.cookies.get(COOKIE, "")
    ends_at = None
    if token:
        async with database_errors():
            ends_at = await find_session(
                request.app.state.engine, request.app.state.admin_password, token
            )
    if ends_at is None:
        # The same for a missing, unknown and expired session. It does not say which.
        raise ApiError(401, "Log in first.", "authentication_error", code="login_required")
    return ends_at


public = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_own_page)])
router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_own_page), Depends(require_admin)],
)


# --- Login ---------------------------------------------------------------------------------------


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    password: Annotated[str, StringConstraints(max_length=LONGEST)]


class Session(Shown):
    ends_at: datetime


@public.post("/login")
async def log_in(request: Request, response: Response, login: Login) -> Session:
    state = request.app.state
    password: AdminPassword = state.admin_password
    guard: LoginGuard = state.login_guard
    if not password.is_set:
        raise ApiError(
            503,
            "No admin password is set, or it was not entered correctly. See docs/dashboard.md.",
            "server_error",
            code="no_admin_password",
        )
    address = _address(request)
    if wait := await guard.take(address):
        log.warning("login_refused", reason="too_many")
        raise ApiError(
            429,
            f"Too many wrong passwords. Try again in {math.ceil(wait / 60)} minutes.",
            "rate_limit_error",
            code="too_many_logins",
            headers={"Retry-After": str(wait)},
        )
    if not await password.is_right(login.password):
        log.warning("login_refused", reason="wrong_password")
        raise ApiError(
            401, "That is not the password.", "authentication_error", code="wrong_password"
        )
    await guard.forgive(address)
    async with database_errors():
        token, ends_at = await start_session(state.engine, password)
    log.info("login")
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(LASTS.total_seconds()),
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return Session(ends_at=ends_at)


@router.post("/logout", status_code=204)
async def log_out(request: Request, response: Response) -> None:
    async with database_errors():
        await end_session(request.app.state.engine, request.cookies[COOKIE])
    log.info("logout")
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")


@router.get("/session")
async def read_session(ends_at: Annotated[datetime, Depends(require_admin)]) -> Session:
    return Session(ends_at=ends_at)


# /health does not exist in production, because each call wakes Neon.
router.add_api_route("/health", health, response_model=Health, responses={503: {"model": Health}})


def _address(request: Request) -> str:
    """Whose attempts to count together. Behind proxies, the first address is the visitor's.

    Anyone can write whatever they like into this header. That is why there is a limit for all
    addresses together.
    """
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded[:100] or (request.client.host if request.client else "unknown")


# --- Reading -------------------------------------------------------------------------------------

# An address holds text, and `Days` accepts only numbers.
Period = Annotated[Days, BeforeValidator(int)]


@router.get("/overview")
async def read_overview(request: Request, days: Period = 1) -> Overview:
    async with database_errors():
        return await load_overview(request.app.state.engine, days, datetime.now(UTC))


@router.get("/requests")
async def list_requests(
    request: Request,
    days: Period = 30,
    kind: Kind | None = None,
    project: Annotated[str | None, Query(max_length=100)] = None,
    asked: Annotated[str | None, Query(max_length=100)] = None,
    ended_at: Annotated[str | None, Query(max_length=100)] = None,
    before: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_SIZE)] = PAGE_SIZE,
) -> RequestPage:
    try:
        position = None if before is None else read_cursor(before)
    except ValueError as exc:
        raise ApiError(
            400, "`before` must be the `next` of an earlier page.", "invalid_request_error"
        ) from exc
    filters = Filters(
        since=datetime.now(UTC) - timedelta(days=days),
        project=project,
        kind=kind,
        asked=asked,
        ended_at=ended_at,
    )
    async with database_errors():
        return await load_page(request.app.state.engine, position, filters, limit)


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


@router.get("/models")
async def list_models(request: Request) -> list[str]:
    """What fallbacks can be made of."""
    return sorted(known_models(request.app.state.catalog))


@router.get("/evals/runs")
async def list_runs(request: Request) -> list[RunSummary]:
    async with database_errors():
        return await load_runs(request.app.state.engine)


@router.get("/evals/compare")
async def compare_runs(request: Request, old: uuid.UUID, new: uuid.UUID) -> Comparison:
    try:
        async with database_errors():
            return await load_comparison(request.app.state.engine, old, new)
    except NoSuchRunError as exc:
        raise ApiError(404, "There is no such run.", "invalid_request_error") from exc
    except NotComparableError as exc:
        raise ApiError(400, str(exc), "invalid_request_error", code="not_comparable") from exc


# --- Changing ------------------------------------------------------------------------------------


class CreatedKey(Shown):
    # Shown this once. Only its hash is stored.
    key: str


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    confirmed: bool = False


@router.patch("/projects/{name}", status_code=204)
async def update_project(request: Request, name: str, change: ProjectChange) -> None:
    async with _changes():
        models = known_models(request.app.state.catalog)
        await change_project(request.app.state.engine, name, change, models)


@router.post("/keys", status_code=201)
async def add_key(request: Request, new: NewKey) -> CreatedKey:
    async with _changes():
        state = request.app.state
        return CreatedKey(key=await make_key(state.engine, new, state.key_signer))


@router.patch("/keys/{prefix}", status_code=204)
async def update_key(request: Request, prefix: str, change: KeyChange) -> None:
    async with _changes():
        await change_key(request.app.state.engine, prefix, change)


@router.post("/keys/{prefix}/revoke", status_code=204)
async def revoke_one_key(request: Request, prefix: str, body: Confirmation) -> None:
    async with _changes():
        await revoke(request.app.state.engine, prefix, confirmed=body.confirmed)


# --- Playground ----------------------------------------------------------------------------------


@router.get("/playground")
async def read_playground(request: Request) -> PlaygroundState:
    """What can be asked, who would receive the text, and what is left to spend."""
    state = request.app.state
    async with database_errors():
        return await load_playground(state.engine, state.providers.models())


@router.post("/playground")
async def ask_playground(request: Request, question: Question) -> PlaygroundReply:
    """Real models can be asked here without a gateway key, so the session is what protects them.

    `require_admin` has run before this. It is on the router, so no route here can be without it.
    """
    async with database_errors():
        key = await playground_key(request.app.state.engine)
    await take_request(request, key, key.prefix)
    return await until_disconnect(request, answer(request, key, question))


type _Code = Literal["needs_confirmation", "not_possible"]


@asynccontextmanager
async def _changes() -> AsyncIterator[None]:
    try:
        async with database_errors():
            yield
    except NotFoundError as exc:
        raise ApiError(404, str(exc), "invalid_request_error") from exc
    except NotPossibleError as exc:
        raise _refused(400, exc, "not_possible") from exc
    except NotConfirmedError as exc:
        raise _refused(409, exc, "needs_confirmation") from exc


def _refused(status: int, exc: Exception, code: _Code) -> ApiError:
    return ApiError(status, str(exc), "invalid_request_error", code=code)
