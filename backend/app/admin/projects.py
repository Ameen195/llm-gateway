"""Projects with their limits, fallbacks and keys."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.playground import PLAYGROUND
from app.admin.shown import Shown
from app.models import ApiKey, BudgetMonth, Project, RequestLog
from app.services.budget import month_of


class KeySettings(Shown):
    """Never the key itself. Only its hash is stored, and that is not shown either."""

    prefix: str
    created_at: datetime
    revoked_at: datetime | None
    requests_per_minute: int
    evals: bool
    # In the last 24 hours.
    recent_requests: int


class FallbackChain(Shown):
    model: str
    # What to try after it, in this order.
    then: list[str]


class ProjectSettings(Shown):
    name: str
    created_at: datetime
    # For a calendar month in UTC. Null means no limit.
    monthly_budget_usd: Decimal | None
    spent_usd: Decimal
    # Set aside for requests that are still running.
    reserved_usd: Decimal
    # Null if the project does not use the cache.
    cache_ttl_seconds: int | None
    saves_text: bool
    fallbacks: list[FallbackChain]
    # Those that work first, then the revoked ones. The newest first in both.
    keys: list[KeySettings]
    # The gateway's own project for the admin's playground. No app can use it.
    playground: bool


async def load_projects(engine: AsyncEngine, now: datetime) -> list[ProjectSettings]:
    async with engine.connect() as connection:
        projects = await connection.execute(
            select(
                Project.id,
                Project.name,
                Project.created_at,
                Project.monthly_budget_usd,
                Project.fallbacks,
                Project.cache_ttl_seconds,
                Project.store_text,
                BudgetMonth.spent_usd,
                BudgetMonth.reserved_usd,
            )
            .outerjoin(
                BudgetMonth,
                and_(BudgetMonth.project_id == Project.id, BudgetMonth.month == month_of(now)),
            )
            .order_by(Project.name)
        )
        found = projects.all()
        recent = (
            select(RequestLog.api_key_id, func.count().label("requests"))
            .where(RequestLog.started_at > now - timedelta(days=1))
            .group_by(RequestLog.api_key_id)
            .subquery()
        )
        rows = await connection.execute(
            select(
                ApiKey.project_id,
                ApiKey.prefix,
                ApiKey.created_at,
                ApiKey.revoked_at,
                ApiKey.requests_per_minute,
                ApiKey.evals,
                func.coalesce(recent.c.requests, 0).label("recent_requests"),
            )
            .outerjoin(recent, recent.c.api_key_id == ApiKey.id)
            .order_by(ApiKey.revoked_at.is_not(None), ApiKey.created_at.desc(), ApiKey.id.desc())
        )
        keys: dict[int, list[KeySettings]] = defaultdict(list)
        for row in rows:
            values = dict(row._mapping)
            keys[values.pop("project_id")].append(KeySettings(**values))
    return [
        ProjectSettings(
            name=row.name,
            created_at=row.created_at,
            monthly_budget_usd=row.monthly_budget_usd,
            spent_usd=row.spent_usd or Decimal(0),
            reserved_usd=row.reserved_usd or Decimal(0),
            cache_ttl_seconds=row.cache_ttl_seconds,
            saves_text=row.store_text,
            fallbacks=[
                FallbackChain(model=model, then=chain)
                for model, chain in sorted(row.fallbacks.items())
            ],
            keys=keys[row.id],
            playground=row.name == PLAYGROUND,
        )
        for row in found
    ]
