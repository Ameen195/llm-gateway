"""Requests as the dashboard shows them: a page at a time, each with every provider call.

The frontend's types are generated from the models here, and CI fails if they no longer match.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, literal_column, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.admin.overview import KIND, Kind
from app.admin.shown import Shown
from app.models import ApiKey, Project, RequestAttempt, RequestLog, RequestText

PAGE_SIZE = 50


class Attempt(Shown):
    """One provider call, or a model that was skipped because it kept failing."""

    model: str
    status: Literal["ok", "error", "cancelled", "skipped"]
    error_code: str | None
    waited_ms: int
    latency_ms: int
    prompt_tokens: int
    output_tokens: int
    # Null if the price is unknown, which is not the same as free.
    cost_usd: Decimal | None


class RequestSummary(Shown):
    id: uuid.UUID
    started_at: datetime
    project: str
    requested_model: str
    # The model that answered or, if none did, the last one tried.
    model: str | None
    streamed: bool
    status: Literal["ok", "error", "cancelled"]
    http_status: int
    error_code: str | None
    # hit: from the cache. joined: shared the answer of an identical request still in progress.
    cache_status: Literal["hit", "joined", "miss"] | None
    prompt_tokens: int
    output_tokens: int
    tokens_estimated: bool
    cost_usd: Decimal | None
    saved_usd: Decimal | None
    latency_ms: int
    first_token_ms: int | None
    attempts: list[Attempt]


class SavedText(Shown):
    prompt: str
    reply: str


class RequestDetail(RequestSummary):
    request_id: str
    key_prefix: str
    # Whether this project saves text at all. If so and `text` is null, it has been deleted.
    saves_text: bool
    text: SavedText | None


class RequestPage(Shown):
    requests: list[RequestSummary]
    # Send this as `before` to get the next, older page. Null on the last one.
    next: str | None
    # How many there are of each kind, whichever kind is shown. Null except on the first page.
    kinds: dict[Kind, int] | None
    # All projects, to choose from. Null except on the first page.
    projects: list[str] | None


@dataclass(frozen=True)
class Filters:
    since: datetime | None = None
    project: str | None = None
    kind: Kind | None = None
    # Of a provider, such as "gemini": the one that the app asked for, and the last one tried.
    asked: str | None = None
    ended_at: str | None = None


async def load_page(
    engine: AsyncEngine,
    before: tuple[datetime, uuid.UUID] | None = None,
    filters: Filters | None = None,
    limit: int = PAGE_SIZE,
) -> RequestPage:
    """The newest requests, or those older than `before`.

    Going on from the last row seen stays fast however far back that is. Counting rows to skip
    would get slower with every page.
    """
    filters = filters or Filters()
    wider: list[ColumnElement[bool]] = []
    if filters.since is not None:
        wider.append(RequestLog.started_at > filters.since)
    if filters.project is not None:
        wider.append(Project.name == filters.project)
    if filters.asked is not None:
        wider.append(func.split_part(RequestLog.requested_model, "/", 1) == filters.asked)
    if filters.ended_at is not None:
        wider.append(RequestLog.provider == filters.ended_at)
    kind: ColumnElement[str] = literal_column(KIND)
    conditions = list(wider)
    if filters.kind is not None:
        conditions.append(kind == filters.kind)
    if before is not None:
        conditions.append(tuple_(RequestLog.started_at, RequestLog.id) < before)

    kinds = projects = None
    async with engine.connect() as connection:
        if before is None:
            counted = await connection.execute(
                select(kind.label("kind"), func.count().label("requests"))
                .select_from(RequestLog)
                .join(Project, Project.id == RequestLog.project_id)
                .where(*wider)
                .group_by("kind")
            )
            kinds = {row.kind: row.requests for row in counted}
            projects = list(await connection.scalars(select(Project.name).order_by(Project.name)))
        rows = await _load(connection, conditions, limit=limit + 1)
        attempts = await _load_attempts(connection, [row.id for row in rows[:limit]])
    page = [
        RequestSummary(**_fields(row, RequestSummary), attempts=attempts[row.id])
        for row in rows[:limit]
    ]
    more = len(rows) > limit
    return RequestPage(
        requests=page, next=cursor(page[-1]) if more else None, kinds=kinds, projects=projects
    )


async def load_request(engine: AsyncEngine, request_id: uuid.UUID) -> RequestDetail | None:
    async with engine.connect() as connection:
        rows = await _load(connection, [RequestLog.id == request_id], limit=1)
        if not rows:
            return None
        attempts = await _load_attempts(connection, [request_id])
        saved = (
            await connection.execute(
                select(RequestText.prompt, RequestText.reply).where(
                    RequestText.request_log_id == request_id
                )
            )
        ).first()
    return RequestDetail(
        **_fields(rows[0], RequestDetail),
        attempts=attempts[request_id],
        text=None if saved is None else SavedText(prompt=saved.prompt, reply=saved.reply),
    )


def cursor(last: RequestSummary) -> str:
    return f"{last.started_at.isoformat()}_{last.id}"


def read_cursor(text: str) -> tuple[datetime, uuid.UUID]:
    """Raises ValueError for anything `cursor` did not make."""
    time, _, request_id = text.partition("_")
    started_at = datetime.fromisoformat(time)
    if started_at.tzinfo is None:
        raise ValueError("no time zone")
    return started_at, uuid.UUID(request_id)


async def _load(
    connection: AsyncConnection, conditions: Sequence[ColumnElement[bool]], *, limit: int
) -> list[Any]:
    columns = [
        column
        for column in RequestLog.__table__.columns
        if column.name in RequestDetail.model_fields and column.name != "attempts"
    ]
    rows = await connection.execute(
        select(
            *columns,
            RequestLog.provider,
            RequestLog.provider_model,
            Project.name.label("project"),
            Project.store_text.label("saves_text"),
            ApiKey.prefix.label("key_prefix"),
        )
        .join(Project, Project.id == RequestLog.project_id)
        .join(ApiKey, ApiKey.id == RequestLog.api_key_id)
        .where(*conditions)
        .order_by(RequestLog.started_at.desc(), RequestLog.id.desc())
        .limit(limit)
    )
    return list(rows)


def _fields(row: Any, model: type[BaseModel]) -> dict[str, Any]:
    values = {**row._mapping, "model": _name(row.provider, row.provider_model)}
    # In the table, `attempts` is only their number. The caller adds the calls themselves.
    shown = model.model_fields.keys() - {"attempts"}
    return {name: value for name, value in values.items() if name in shown}


def _name(provider: str | None, model: str | None) -> str | None:
    """The name apps use, such as groq/openai/gpt-oss-20b."""
    return None if provider is None else f"{provider}/{model}"


async def _load_attempts(
    connection: AsyncConnection, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[Attempt]]:
    rows = await connection.execute(
        select(RequestAttempt)
        .where(RequestAttempt.request_log_id.in_(ids))
        .order_by(RequestAttempt.request_log_id, RequestAttempt.number)
    )
    found: dict[uuid.UUID, list[Attempt]] = defaultdict(list)
    for row in rows:
        values = {**row._mapping, "model": _name(row.provider, row.provider_model)}
        found[row.request_log_id].append(
            Attempt(**{name: values[name] for name in Attempt.model_fields})
        )
    return found
