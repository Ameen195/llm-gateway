"""Changes that the admin makes in the dashboard.

Some of them can break an app at once. Those are refused until they are confirmed, and the refusal
says what will happen, with the numbers of this moment. The page may have been open for hours.
"""

import calendar
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Self

import structlog
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.projects import FallbackChain
from app.core.auth import (
    create_key,
    replace_fallbacks,
    revoke_key,
    set_cache,
    set_evals,
    set_rate_limit,
    set_text_storage,
)
from app.models import ApiKey, Project, RequestLog
from app.services.budget import budget_status, set_budget

log = structlog.stdlib.get_logger("app.admin")

LONGEST_CHAIN = 3


class NotFoundError(Exception):
    """Holds the sentence to show."""


class NotConfirmedError(Exception):
    """Holds what will happen, for the admin to confirm."""


class NotPossibleError(Exception):
    """Holds the reason."""


class _Change(BaseModel):
    """One change at a time, so that nothing is ever half done."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if len(self.model_fields_set - {"confirmed"}) != 1:
            raise ValueError("send exactly one change")
        return self


class ProjectChange(_Change):
    # Null removes the limit.
    monthly_budget_usd: (
        Annotated[Decimal, Field(ge=0, lt=1_000_000_000, max_digits=21, decimal_places=12)] | None
    ) = None
    # Replaces all of them.
    fallbacks: Annotated[list[FallbackChain], Field(max_length=100)] = []
    # Null turns the cache off, and forgets what is in it.
    cache_hours: Annotated[int, Field(ge=1, le=168)] | None = None
    saves_text: bool = False
    confirmed: bool = False


class KeyChange(_Change):
    requests_per_minute: Annotated[int, Field(ge=1, le=1_000_000)] = 60
    evals: bool = False


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Created if it does not exist.
    project: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00-\x1f\x7f]{1,100}$")
    ]
    requests_per_minute: Annotated[int, Field(ge=1, le=1_000_000)] = 60
    evals: bool = False


async def change_project(
    engine: AsyncEngine, name: str, change: ProjectChange, known_models: set[str]
) -> None:
    [what] = change.model_fields_set - {"confirmed"}
    match what:
        case "monthly_budget_usd":
            await _confirm_budget(engine, name, change)
            found = await set_budget(engine, name, change.monthly_budget_usd)
        case "fallbacks":
            chains = _checked(change.fallbacks, known_models)
            found = await replace_fallbacks(engine, name, chains)
        case "cache_hours":
            hours = change.cache_hours
            found = await set_cache(engine, name, None if hours is None else hours * 3600)
        case _:
            found = await set_text_storage(engine, name, change.saves_text)
    if not found:
        raise NotFoundError(f"No project is called {name[:100]!r}.")
    log.info("admin_changed_project", project=name, changed=what)


async def change_key(engine: AsyncEngine, prefix: str, change: KeyChange) -> None:
    if "evals" in change.model_fields_set:
        found = await set_evals(engine, prefix, change.evals)
    else:
        found = await set_rate_limit(engine, prefix, change.requests_per_minute)
    if not found:
        raise _no_key(prefix)
    log.info("admin_changed_key", prefix=prefix, changed=sorted(change.model_fields_set))


async def make_key(engine: AsyncEngine, new: NewKey) -> str:
    """The only time that the key can be seen."""
    key = await create_key(engine, new.project, evals=new.evals, per_minute=new.requests_per_minute)
    log.info("admin_created_key", project=new.project, prefix=key[:11])
    return key


async def revoke(engine: AsyncEngine, prefix: str, *, confirmed: bool) -> None:
    if not confirmed:
        raise await _what_revoking_does(engine, prefix)
    if not await revoke_key(engine, prefix):
        raise _no_key(prefix)
    log.info("admin_revoked_key", prefix=prefix)


def _no_key(prefix: str) -> NotFoundError:
    return NotFoundError(f"No working key starts with {prefix[:11]!r}.")


async def _what_revoking_does(engine: AsyncEngine, prefix: str) -> Exception:
    async with engine.connect() as connection:
        key = (
            await connection.execute(
                select(ApiKey.id, ApiKey.evals, Project.name.label("project"))
                .join(Project, Project.id == ApiKey.project_id)
                .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
            )
        ).first()
        if key is None:
            return _no_key(prefix)
        used = await connection.scalar(
            select(func.count())
            .select_from(RequestLog)
            .where(
                RequestLog.api_key_id == key.id,
                RequestLog.started_at > datetime.now(UTC) - timedelta(days=1),
            )
        )
    recent = (
        "It made no requests in the last 24 hours."
        if not used
        else f"It made {_requests(used)} in the last 24 hours."
    )
    runs = " Evaluations that it started stop as well." if key.evals else ""
    return NotConfirmedError(
        f"Every app that uses {prefix} is refused from its next request on. {recent}{runs}"
        f" This cannot be undone, but you can create a new key for {key.project}."
    )


async def _confirm_budget(engine: AsyncEngine, name: str, change: ProjectChange) -> None:
    budget = change.monthly_budget_usd
    if budget is None or change.confirmed:
        return
    status = await budget_status(engine, name)
    if status is None or status["spent"] < budget:
        return
    month: datetime = status["month"]
    last = calendar.monthrange(month.year, month.month)[1]
    spent = (
        f"{name} has already spent ${status['spent']:.6f} this month, and the new budget is"
        f" ${budget.normalize():f}."
        if status["spent"]
        else f"A budget of ${budget.normalize():f} leaves {name} nothing to spend."
    )
    raise NotConfirmedError(
        f"{spent} Requests that need a paid model are refused at once, until the month ends on"
        f" {last} {month:%B} (UTC) or you raise the budget. Answers from the cache still work."
    )


def _requests(count: int) -> str:
    return "1 request" if count == 1 else f"{count:,} requests"


def _checked(chains: Sequence[FallbackChain], known: set[str]) -> Mapping[str, list[str]]:
    checked: dict[str, list[str]] = {}
    for model, then in ((chain.model, chain.then) for chain in chains):
        names: list[Any] = [model, *then]
        if unknown := [name for name in names if name not in known]:
            raise NotPossibleError(f"There is no model called {unknown[0][:100]!r}.")
        if len(set(names)) != len(names):
            raise NotPossibleError(f"{model} would be asked twice.")
        if len(then) > LONGEST_CHAIN:
            raise NotPossibleError(f"At most {LONGEST_CHAIN} models can follow another one.")
        if model in checked:
            raise NotPossibleError(f"{model} is in the list twice.")
        checked[model] = then
    return checked
