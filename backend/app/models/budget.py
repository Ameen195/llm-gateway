import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.model_price import COST


class BudgetMonth(Base):
    """What a project has spent in a month, and what running requests may still spend.

    This is the only place the total is kept. It is in Postgres because it must survive
    restarts, and it does not depend on log rows, which can be dropped.
    """

    __tablename__ = "budget_months"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)  # the first day, in UTC
    spent_usd: Mapped[Decimal] = mapped_column(COST)
    # Always the sum of this month's rows in budget_reservations.
    reserved_usd: Mapped[Decimal] = mapped_column(COST)


class BudgetReservation(Base):
    """Money set aside before a provider is called. Removed when the real cost is known.

    A request adds a row for each increase. Rows are never updated, so two transactions can
    never wait for each other's reservations.
    """

    __tablename__ = "budget_reservations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    # No foreign key: the log row is only written after the request has finished.
    request_log_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    month: Mapped[date] = mapped_column(Date)
    amount_usd: Mapped[Decimal] = mapped_column(COST)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
