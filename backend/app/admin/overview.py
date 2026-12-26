"""What happened in the last day, week or month, added up by Postgres."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Row, text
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

# The rows are read once and added up in three ways: by route, by hour or day, and by project.
_COUNTS = text(f"""
    SELECT CASE
               WHEN grouping(bar) = 0 THEN 'bar'
               WHEN grouping(project) = 0 THEN 'project'
               ELSE 'route'
           END AS way,
           asked, ended_at, kind, bar, project,
           count(*) AS requests,
           count(*) FILTER (WHERE kind = 'cached') AS cached,
           count(*) FILTER (WHERE kind = 'failed') AS failed,
           count(*) FILTER (WHERE cost_usd IS NULL) AS unknown_costs,
           coalesce(sum(cost_usd), 0) AS cost_usd,
           coalesce(sum(saved_usd), 0) AS saved_usd
    FROM (
        SELECT CASE WHEN provider IS NOT NULL THEN split_part(requested_model, '/', 1) END AS asked,
               provider AS ended_at,
               {KIND} AS kind,
               least(
                   floor(
                       extract(epoch FROM started_at - CAST(:since AS timestamptz))
                       / CAST(:seconds AS integer)
                   ),
                   CAST(:last AS integer)
               )::int AS bar,
               projects.name AS project,
               cost_usd,
               saved_usd
        FROM request_logs JOIN projects ON projects.id = project_id
        WHERE started_at > :since AND started_at <= :until
        OFFSET 0  -- Otherwise Postgres works out the kind again wherever it is used.
    ) AS requests
    GROUP BY GROUPING SETS ((asked, ended_at, kind), (bar), (project))
    ORDER BY asked, ended_at, kind, sum(cost_usd) DESC NULLS LAST, project
""")  # noqa: S608 - no input, only the text above.

# How long requests took: all of them, and on each line of the map. A line is the cache, or the last
# provider that was asked.
_TIMES = text("""
    SELECT grouping(cached) = 1 AS everything, cached, provider,
           percentile_disc(ARRAY[0.5, 0.95]) WITHIN GROUP (ORDER BY latency_ms) AS times,
           max(latency_ms) AS slowest_ms
    FROM (
        SELECT cached, CASE WHEN NOT cached THEN provider END AS provider, latency_ms
        FROM (
            SELECT provider, latency_ms,
                   status = 'ok' AND coalesce(cache_status IN ('hit', 'joined'), false) AS cached
            FROM request_logs
            WHERE started_at > :since AND started_at <= :until
        ) AS requests
    ) AS requests
    GROUP BY GROUPING SETS ((), (cached, provider))
    ORDER BY cached DESC, provider
""")

# The period of the same length just before, to compare with.
_BEFORE = text("""
    SELECT count(*) AS requests,
           count(*) FILTER (WHERE status = 'error') AS failed,
           coalesce(sum(cost_usd), 0) AS cost_usd,
           coalesce(sum(saved_usd), 0) AS saved_usd,
           percentile_disc(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms
    FROM request_logs
    WHERE started_at > :since AND started_at <= :until
""")


class RouteCount(Shown):
    """How many requests took the same way."""

    # The provider that the app asked for. Null if no provider was ever called.
    asked: str | None
    # The provider that answered or, if none did, the last one tried.
    ended_at: str | None
    kind: Kind
    requests: int


class Before(Shown):
    """The period before this one."""

    requests: int
    failed: int
    cost_usd: Decimal
    saved_usd: Decimal
    p95_ms: int


class LineUse(Shown):
    """Requests that ended on one line of the map. Their cost includes tries on other lines."""

    cached: bool
    # Null for the cache, and for requests that were refused before a provider was asked.
    provider: str | None
    requests: int
    cost_usd: Decimal
    p50_ms: int
    p95_ms: int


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
    # Null if there were no requests in it.
    before: Before | None
    routes: list[RouteCount]
    lines: list[LineUse]
    # Oldest first.
    bars: list[Bar]
    # The most expensive first.
    projects: list[ProjectUse]


async def load_overview(engine: AsyncEngine, days: Days, until: datetime) -> Overview:
    count = _BARS[days]
    since = until - timedelta(days=days)
    period: dict[str, Any] = {"since": since, "until": until}
    cut = {**period, "seconds": days * 86_400 // count, "last": count - 1}
    earlier = {"since": since - timedelta(days=days), "until": since}
    async with engine.connect() as connection:
        counts = (await connection.execute(_COUNTS, cut)).all()
        times = (await connection.execute(_TIMES, period)).all()
        before = (await connection.execute(_BEFORE, earlier)).one()

    routes = [row for row in counts if row.way == "route"]
    bars = [Bar(requests=0, cached=0, failed=0, cost_usd=Decimal(0)) for _ in range(count)]
    for row in counts:
        if row.way == "bar":
            bars[row.bar] = Bar(
                requests=row.requests, cached=row.cached, failed=row.failed, cost_usd=row.cost_usd
            )
    [everything] = [row for row in times if row.everything]
    lines = [_line(row, routes) for row in times if not row.everything]
    p50_ms, p95_ms = everything.times or (None, None)
    return Overview(
        days=days,
        requests=sum(route.requests for route in routes),
        cost_usd=_sum(routes, "cost_usd"),
        unknown_costs=sum(route.unknown_costs for route in routes),
        saved_usd=_sum(routes, "saved_usd"),
        p50_ms=p50_ms,
        p95_ms=p95_ms,
        cached_p50_ms=next((line.p50_ms for line in lines if line.cached), None),
        slowest_ms=everything.slowest_ms,
        before=Before(**before._mapping) if before.requests else None,
        routes=[
            RouteCount(asked=row.asked, ended_at=row.ended_at, kind=row.kind, requests=row.requests)
            for row in routes
        ],
        lines=lines,
        bars=bars,
        projects=[
            ProjectUse(
                name=row.project,
                requests=row.requests,
                cached=row.cached,
                failed=row.failed,
                cost_usd=row.cost_usd,
                saved_usd=row.saved_usd,
            )
            for row in counts
            if row.way == "project"
        ],
    )


def _line(times: Row[Any], routes: Sequence[Row[Any]]) -> LineUse:
    here = [
        route
        for route in routes
        if (route.kind == "cached") == times.cached
        and (times.cached or route.ended_at == times.provider)
    ]
    return LineUse(
        cached=times.cached,
        provider=times.provider,
        requests=sum(route.requests for route in here),
        cost_usd=_sum(here, "cost_usd"),
        p50_ms=times.times[0],
        p95_ms=times.times[1],
    )


def _sum(rows: Sequence[Row[Any]], column: str) -> Decimal:
    return sum((getattr(row, column) for row in rows), Decimal(0))
