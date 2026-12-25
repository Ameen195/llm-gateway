"""What happened in the last day, week or month, added up by Postgres."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.shown import Shown

type Days = Literal[1, 7, 30]
type Kind = Literal["direct", "fallback", "retry", "cached", "failed", "cancelled"]

# How many bars the period is cut into: hours for a day, days for the others.
_BARS: dict[int, int] = {1: 24, 7: 7, 30: 30}

# Every request is exactly one of these. The frontend's `kindOf` says the same about one request.
KIND = """
    CASE
        WHEN request_logs.status = 'error' THEN 'failed'
        WHEN request_logs.status = 'cancelled' THEN 'cancelled'
        WHEN cache_status IN ('hit', 'joined') THEN 'cached'
        WHEN requested_model <> provider || '/' || provider_model THEN 'fallback'
        WHEN attempts > 1 THEN 'retry'
        ELSE 'direct'
    END
"""

_TOTALS = text("""
    SELECT count(*) AS requests,
           coalesce(sum(cost_usd), 0) AS cost_usd,
           count(*) FILTER (WHERE cost_usd IS NULL) AS unknown_costs,
           coalesce(sum(saved_usd), 0) AS saved_usd,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_ms,
           percentile_disc(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY latency_ms)
               FILTER (WHERE cache_status IN ('hit', 'joined')) AS cached_p50_ms,
           max(latency_ms) AS slowest_ms
    FROM request_logs
    WHERE started_at > :since AND started_at <= :until
""")

_ROUTES = text(f"""
    SELECT CASE WHEN provider IS NOT NULL THEN split_part(requested_model, '/', 1) END AS asked,
           provider AS ended_at,
           {KIND} AS kind,
           count(*) AS requests
    FROM request_logs
    WHERE started_at > :since AND started_at <= :until
    GROUP BY 1, 2, 3
    ORDER BY 1, 2, 3
""")  # noqa: S608 - no input, only the text above.

_BUCKETS = text(f"""
    SELECT least(
               floor(
                   extract(epoch FROM started_at - CAST(:since AS timestamptz))
                   / CAST(:seconds AS integer)
               ),
               CAST(:last AS integer)
           )::int AS bar,
           count(*) AS requests,
           count(*) FILTER (WHERE {KIND} = 'cached') AS cached,
           count(*) FILTER (WHERE {KIND} = 'failed') AS failed,
           coalesce(sum(cost_usd), 0) AS cost_usd
    FROM request_logs
    WHERE started_at > :since AND started_at <= :until
    GROUP BY 1
""")  # noqa: S608

_PROJECTS = text(f"""
    SELECT projects.name,
           count(*) AS requests,
           count(*) FILTER (WHERE {KIND} = 'cached') AS cached,
           count(*) FILTER (WHERE {KIND} = 'failed') AS failed,
           coalesce(sum(cost_usd), 0) AS cost_usd,
           coalesce(sum(saved_usd), 0) AS saved_usd
    FROM request_logs JOIN projects ON projects.id = project_id
    WHERE started_at > :since AND started_at <= :until
    GROUP BY projects.name
    ORDER BY sum(cost_usd) DESC NULLS LAST, projects.name
""")  # noqa: S608


class RouteCount(Shown):
    """How many requests took the same way."""

    # The provider that the app asked for. Null if no provider was ever called.
    asked: str | None
    # The provider that answered or, if none did, the last one tried.
    ended_at: str | None
    kind: Kind
    requests: int


class Bar(Shown):
    """One hour or day of the period."""

    requests: int
    cached: int
    failed: int
    cost_usd: Decimal


class ProjectUse(Shown):
    name: str
    requests: int
    cached: int
    failed: int
    cost_usd: Decimal
    saved_usd: Decimal


class Overview(Shown):
    days: Days
    requests: int
    # Without the requests whose price is unknown, which are counted next to it.
    cost_usd: Decimal
    unknown_costs: int
    saved_usd: Decimal
    # Null if there were no requests.
    p50_ms: int | None
    p95_ms: int | None
    cached_p50_ms: int | None
    slowest_ms: int | None
    routes: list[RouteCount]
    # Oldest first.
    bars: list[Bar]
    # The most expensive first.
    projects: list[ProjectUse]


async def load_overview(engine: AsyncEngine, days: Days, until: datetime) -> Overview:
    count = _BARS[days]
    period: dict[str, Any] = {"since": until - timedelta(days=days), "until": until}
    async with engine.connect() as connection:
        totals = (await connection.execute(_TOTALS, period)).one()
        routes = (await connection.execute(_ROUTES, period)).all()
        filled = await connection.execute(
            _BUCKETS, {**period, "seconds": days * 86_400 // count, "last": count - 1}
        )
        projects = (await connection.execute(_PROJECTS, period)).all()
    bars = [Bar(requests=0, cached=0, failed=0, cost_usd=Decimal(0)) for _ in range(count)]
    for row in filled:
        bars[row.bar] = Bar(
            requests=row.requests, cached=row.cached, failed=row.failed, cost_usd=row.cost_usd
        )
    return Overview(
        days=days,
        **totals._mapping,
        routes=[RouteCount(**row._mapping) for row in routes],
        bars=bars,
        projects=[ProjectUse(**row._mapping) for row in projects],
    )
