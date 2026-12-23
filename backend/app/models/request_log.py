import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.model_price import COST


class RequestLog(Base):
    """One chat request made with a valid key. Never contains prompt or reply text."""

    __tablename__ = "request_logs"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'error', 'cancelled')", name="status"),
        Index("ix_request_logs_project_id_started_at", "project_id", "started_at"),
    )

    # Made by the app, not the database, so writing the same row twice after a lost reply from
    # Postgres is harmless.
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(128))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    requested_model: Mapped[str] = mapped_column(String(200))
    # Null when no provider was called, for example for an unknown model.
    provider: Mapped[str | None] = mapped_column(String(50))
    provider_model: Mapped[str | None] = mapped_column(String(200))
    streamed: Mapped[bool]

    status: Mapped[str] = mapped_column(String(10))
    http_status: Mapped[int]
    # A code such as provider_timeout. Never the provider's text, which can quote the prompt.
    error_code: Mapped[str | None] = mapped_column(String(50))

    prompt_tokens: Mapped[int]
    # Part of prompt_tokens. Null when the provider did not say.
    cached_tokens: Mapped[int | None]
    # Everything billed as output, thinking included.
    output_tokens: Mapped[int]
    tokens_estimated: Mapped[bool]

    # What the call costs at the provider's paid rate, even if a free tier covered it.
    # Null means the price is unknown, which is not the same as free.
    cost_usd: Mapped[Decimal | None] = mapped_column(COST)
    price_id: Mapped[int | None] = mapped_column(ForeignKey("model_prices.id"))

    latency_ms: Mapped[int]
    first_token_ms: Mapped[int | None]


class RequestText(Base):
    """Prompt and reply text, only for projects that turned it on. Deleted sooner."""

    __tablename__ = "request_texts"

    request_log_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("request_logs.id", ondelete="CASCADE"), primary_key=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    prompt: Mapped[str] = mapped_column(Text)
    reply: Mapped[str] = mapped_column(Text)


class MaintenanceRun(Base):
    """When each housekeeping job last ran, so restarts and extra copies do not repeat it."""

    __tablename__ = "maintenance_runs"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    last_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
