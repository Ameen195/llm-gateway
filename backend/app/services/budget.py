"""Monthly budgets. Cost is known only after a reply, so money is set aside before each call.

1. Reserve: add a high estimate, but only if spent + reserved stays within the budget. This is one
   atomic update of one row, so requests that arrive together cannot all see the same free money.
   It is committed before the provider is called: holding the row's lock during a slow reply would
   block every other request of the project.
2. Correct: once the request is logged, replace the reservation with the real cost.

If step 2 never happens, because of a crash or a dropped log row, the reservation stays counted.
The total can then be too high but never too low.
"""

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import CursorResult, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.database import database_errors
from app.models import BudgetMonth, BudgetReservation, Project
from app.providers.base import ChatRequest
from app.services.pricing import PriceCache, cost_of
from app.services.usage import TokenUsage, count_media, prompt_bytes

# Sent to the provider if a project has a budget and the app set no limit. Without one, a reply
# could be 65,536 tokens long, and there would be no sensible amount to reserve.
DEFAULT_OUTPUT_LIMIT = 8_192

# Providers add their own instructions: Groq counted 77 tokens for a 24-byte prompt.
_PROMPT_ALLOWANCE = 200
_MEDIA_ALLOWANCE = 2_000

_ZERO = Decimal(0)


class BudgetExceededError(Exception):
    def __init__(self, needed: Decimal, budget: Decimal) -> None:
        super().__init__("budget exceeded")
        self.needed = needed
        self.budget = budget


class PriceUnknownError(Exception):
    def __init__(self, model: str) -> None:
        super().__init__(model)
        self.model = model


class InvalidLimitError(Exception):
    def __init__(self, param: str) -> None:
        super().__init__(param)
        self.param = param


class UnpricedOptionError(Exception):
    """An option that costs more than our prices say, so a budget could not be kept."""

    def __init__(self, param: str, message: str) -> None:
        super().__init__(message)
        self.param = param
        self.message = message


def month_of(when: datetime) -> date:
    return when.astimezone(UTC).date().replace(day=1)


def seconds_until_next_month(now: datetime) -> int:
    start = datetime.combine(month_of(now), datetime.min.time(), UTC)
    following = (start + timedelta(days=32)).replace(day=1)
    return max(1, int((following - now).total_seconds()))


def output_limit(request: ChatRequest) -> int | None:
    """The app's own limit. If it set both names, the larger, since either might apply."""
    limits = [_positive(request, name) for name in ("max_tokens", "max_completion_tokens")]
    return max((limit for limit in limits if limit is not None), default=None)


def highest_cost_tokens(request: ChatRequest) -> TokenUsage:
    """A deliberately high guess at what a request can use.

    One token per 2 bytes instead of 4, plus an allowance for hidden instructions and for each
    image or file. All output, thinking included, for each of the `n` replies.
    """
    prompt = (
        prompt_bytes(request) // 2 + _PROMPT_ALLOWANCE + count_media(request) * _MEDIA_ALLOWANCE
    )
    replies = _positive(request, "n") or 1
    return TokenUsage(prompt, (output_limit(request) or DEFAULT_OUTPUT_LIMIT) * replies)


def _positive(request: ChatRequest, name: str) -> int | None:
    value = (request.model_extra or {}).get(name)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 2**31:
        raise InvalidLimitError(name)
    return value


# At the standard price or below. Anything else is refused, unknown names included. That covers
# Gemini's "priority", which costs up to twice as much, and Groq's "auto", which picks the highest
# tier available.
_AFFORDABLE_TIERS = {"default", "standard", "on_demand", "flex"}


def has_provider_run_tools(request: ChatRequest) -> bool:
    """Tools the provider runs itself, such as web search, rather than asking the app to."""
    options = request.model_extra or {}
    extra = options.get("extra_body")
    google = extra.get("google") if isinstance(extra, dict) else None
    tools = options.get("tools") or []
    return (
        not isinstance(tools, list)
        or any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in tools)
        or bool(isinstance(google, dict) and google.get("tools"))
    )


def refuse_unpriced_options(request: ChatRequest) -> None:
    options = request.model_extra or {}
    tier = options.get("service_tier")
    if tier is not None and not (isinstance(tier, str) and tier in _AFFORDABLE_TIERS):
        raise UnpricedOptionError(
            "service_tier",
            "This project has a budget, so service_tier must be left out or be one of: "
            f"{', '.join(sorted(_AFFORDABLE_TIERS))}. Other tiers can cost more.",
        )
    if has_provider_run_tools(request):
        raise UnpricedOptionError(
            "tools",
            "This project has a budget, so only tools of type 'function' are allowed. Tools that "
            "the provider runs itself, such as web search, can cost extra.",
        )


class BudgetGuard:
    """One request's reservations."""

    def __init__(
        self,
        engine: AsyncEngine,
        prices: PriceCache,
        *,
        project_id: int,
        budget: Decimal | None,
        request_log_id: uuid.UUID,
        started_at: datetime,
    ) -> None:
        self._engine = engine
        self._prices = prices
        self._project_id = project_id
        self._budget = budget
        self._request_log_id = request_log_id
        self._started_at = started_at
        self._reserved = _ZERO
        self._already_risked = _ZERO  # by earlier attempts that may have been billed
        self._this_attempt = _ZERO

    def prepare(self, request: ChatRequest) -> ChatRequest:
        """Refuse what cannot be priced, and add an output limit if the app set neither."""
        if self._budget is None:
            return request
        refuse_unpriced_options(request)
        if output_limit(request) is not None:
            return request
        return request.model_copy(update={"max_tokens": DEFAULT_OUTPUT_LIMIT})

    async def reserve(self, request: ChatRequest, provider: str, model: str) -> None:
        """Make sure enough is set aside for one more attempt with this model."""
        if self._budget is None:
            return
        usage = highest_cost_tokens(request)
        async with database_errors():
            price = await self._prices.find(
                provider, model, self._started_at.astimezone(UTC).date()
            )
            if price is None:
                raise PriceUnknownError(f"{provider}/{model}")
            await self._reserve_cost(cost_of(usage, price))

    async def reserve_embedding(self, provider: str, model: str, tokens: int) -> bool:
        """Set aside the small cost of an embedding. False if not even that fits."""
        if self._budget is None:
            return True
        try:
            async with database_errors():
                day = self._started_at.astimezone(UTC).date()
                price = await self._prices.find(provider, model, day)
                if price is None:
                    return False
                await self._reserve_cost(cost_of(TokenUsage(tokens, 0), price))
        except BudgetExceededError:
            return False
        self.attempt_failed(refused=False)  # Whatever happens next, it may be billed.
        return True

    async def _reserve_cost(self, cost: Decimal) -> None:
        budget = self._budget
        assert budget is not None  # noqa: S101
        self._this_attempt = cost
        missing = self._already_risked + cost - self._reserved
        if missing <= 0:
            return
        if not await self._add_reservation(missing):
            raise BudgetExceededError(missing, budget)
        self._reserved += missing

    def attempt_failed(self, *, refused: bool) -> None:
        """Keep the money aside, unless the provider certainly did no work."""
        if not refused:
            self._already_risked += self._this_attempt

    async def _add_reservation(self, amount: Decimal) -> bool:
        budget = self._budget
        assert budget is not None  # noqa: S101
        if amount > budget:
            return False  # The statement below cannot check this if the month has no row yet.
        # One statement on an autocommit connection: atomic, one round trip, and no lock is left
        # behind while the provider works.
        async with self._engine.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            added = await connection.scalar(
                _RESERVE,
                {
                    "id": uuid.uuid7(),
                    "request_log_id": self._request_log_id,
                    "project_id": self._project_id,
                    "month": month_of(self._started_at),
                    "amount": amount,
                    "budget": budget,
                },
            )
        return added is not None


_RESERVE = text(
    """
    WITH held AS (
        INSERT INTO budget_months AS m (project_id, month, spent_usd, reserved_usd)
        VALUES (:project_id, :month, 0, :amount)
        ON CONFLICT (project_id, month) DO UPDATE
            SET reserved_usd = m.reserved_usd + excluded.reserved_usd
            WHERE m.spent_usd + m.reserved_usd + excluded.reserved_usd <= :budget
        RETURNING m.project_id, m.month
    )
    INSERT INTO budget_reservations (id, request_log_id, project_id, month, amount_usd)
    SELECT CAST(:id AS uuid), CAST(:request_log_id AS uuid), project_id, month,
           CAST(:amount AS numeric)
    FROM held
    RETURNING 1
    """
)


async def correct_budgets(
    connection: AsyncConnection,
    costs: Mapping[uuid.UUID, tuple[int, date, Decimal | None]],
) -> None:
    """Replace reservations with real costs, as part of the transaction that saves the log rows.

    `costs` maps each request that was really inserted to its project, the month it started in and
    its cost. Requests that were already saved must not be in it, or they would count twice.
    """
    if not costs:
        return
    spent: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    released: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
    reservations = await connection.execute(
        delete(BudgetReservation)
        .where(BudgetReservation.request_log_id.in_(costs))
        .returning(
            BudgetReservation.request_log_id,
            BudgetReservation.project_id,
            BudgetReservation.month,
            BudgetReservation.amount_usd,
        )
    )
    for request_log_id, project_id, month, amount in reservations:
        released[project_id, month] += amount
        if costs[request_log_id][2] is None:
            spent[project_id, month] += amount  # Unknown cost: the estimate is all there is.
    for project_id, month, cost in costs.values():
        if cost:
            spent[project_id, month] += cost
    await _change_months(connection, spent, released)


async def _change_months(
    connection: AsyncConnection,
    spent: Mapping[tuple[int, date], Decimal],
    released: Mapping[tuple[int, date], Decimal],
) -> None:
    # Always in the same order. If one batch locked project 1 then 2 and another 2 then 1, each
    # would wait for the other forever.
    for key in sorted({*spent, *released}):
        statement = insert(BudgetMonth).values(
            project_id=key[0], month=key[1], spent_usd=spent.get(key, _ZERO), reserved_usd=_ZERO
        )
        await connection.execute(
            statement.on_conflict_do_update(
                index_elements=["project_id", "month"],
                set_={
                    "spent_usd": BudgetMonth.spent_usd + statement.excluded.spent_usd,
                    "reserved_usd": BudgetMonth.reserved_usd - released.get(key, _ZERO),
                },
            )
        )


# --- Commands ------------------------------------------------------------------------------


async def set_budget(engine: AsyncEngine, project_name: str, budget: Decimal | None) -> bool:
    """False if the project does not exist."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(Project)
            .where(Project.name == project_name)
            .values(monthly_budget_usd=budget)
            .returning(Project.id)
        )
        return result.first() is not None


async def budget_status(engine: AsyncEngine, project_name: str) -> dict[str, Any] | None:
    """This month's budget, spent and reserved amounts. None if the project does not exist."""
    month = month_of(datetime.now(UTC))
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    Project.monthly_budget_usd.label("budget"),
                    func.coalesce(BudgetMonth.spent_usd, 0).label("spent"),
                    func.coalesce(BudgetMonth.reserved_usd, 0).label("reserved"),
                )
                .outerjoin(
                    BudgetMonth,
                    (BudgetMonth.project_id == Project.id) & (BudgetMonth.month == month),
                )
                .where(Project.name == project_name)
            )
        ).first()
    return None if row is None else {"month": month, **row._mapping}


async def old_reservations(
    engine: AsyncEngine, project_name: str, older_than: timedelta, *, release: bool
) -> Sequence[Any]:
    """Reservations whose request probably died. With `release`, stop counting them."""
    chosen = (
        select(BudgetReservation.id)
        .join(Project, Project.id == BudgetReservation.project_id)
        .where(
            Project.name == project_name,
            BudgetReservation.created_at < func.now() - older_than,
        )
    )
    columns = (
        BudgetReservation.request_log_id,
        BudgetReservation.project_id,
        BudgetReservation.month,
        BudgetReservation.amount_usd,
        BudgetReservation.created_at,
    )
    async with engine.begin() as connection:
        if not release:
            query = select(*columns).where(BudgetReservation.id.in_(chosen))
            return (await connection.execute(query.order_by(BudgetReservation.created_at))).all()
        # The same order as correct_budgets: reservations first, then months.
        rows: CursorResult[Any] = await connection.execute(
            delete(BudgetReservation).where(BudgetReservation.id.in_(chosen)).returning(*columns)
        )
        gone = rows.all()
        released: dict[tuple[int, date], Decimal] = defaultdict(Decimal)
        for row in gone:
            released[row.project_id, row.month] += row.amount_usd
        await _change_months(connection, {}, released)
        return gone
