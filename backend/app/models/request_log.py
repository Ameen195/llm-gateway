import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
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
    # The model that answered or, if none did, the last one tried. For a cached reply, the model
    # that wrote it. Null if there was none.
    provider: Mapped[str | None] = mapped_column(String(50))
    provider_model: Mapped[str | None] = mapped_column(String(200))
    streamed: Mapped[bool]
    # Provider calls made, retries and fallbacks included. Details are in request_attempts.
    attempts: Mapped[int]

    status: Mapped[str] = mapped_column(String(10))
    http_status: Mapped[int]
    # A code such as provider_timeout. Never the provider's text, which can quote the prompt.
    error_code: Mapped[str | None] = mapped_column(String(50))

    # Sums over all attempts. A reply from the cache used none.
    prompt_tokens: Mapped[int]
    # Part of prompt_tokens. Null when the provider did not say.
    cached_tokens: Mapped[int | None]
    # Everything billed as output, thinking included.
    output_tokens: Mapped[int]
    tokens_estimated: Mapped[bool]

    # What the calls cost at the provider's paid rate, even if a free tier covered them.
    # Null means a price is unknown, which is not the same as free.
    cost_usd: Mapped[Decimal | None] = mapped_column(COST)

    # hit, joined (it shared the answer of an identical request that was still running) or miss.
    # Null if the request could not use the cache.
    cache_status: Mapped[str | None] = mapped_column(String(10))
    # What the provider call that was avoided would have cost, at the price of that day.
    saved_usd: Mapped[Decimal | None] = mapped_column(COST)

    # Set for calls made by an evaluation. Not a foreign key: if a run is deleted while its last
    # rows are waiting to be written, they must not fail, or its budget would never be corrected.
    eval_run_id: Mapped[uuid.UUID | None]

    latency_ms: Mapped[int]
    first_token_ms: Mapped[int | None]


class RequestAttempt(Base):
    """One provider call within a request, the first included, or a model that was skipped."""

    __tablename__ = "request_attempts"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'error', 'cancelled', 'skipped')", name="status"),
        UniqueConstraint("request_log_id", "number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    request_log_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("request_logs.id", ondelete="CASCADE")
    )
    number: Mapped[int]
    provider: Mapped[str] = mapped_column(String(50))
    provider_model: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10))
    error_code: Mapped[str | None] = mapped_column(String(50))
    waited_ms: Mapped[int]  # before this call, so as not to hit a struggling provider at once
    latency_ms: Mapped[int]
    prompt_tokens: Mapped[int]
    cached_tokens: Mapped[int | None]
    output_tokens: Mapped[int]
    tokens_estimated: Mapped[bool]
    cost_usd: Mapped[Decimal | None] = mapped_column(COST)
    price_id: Mapped[int | None] = mapped_column(ForeignKey("model_prices.id"))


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
