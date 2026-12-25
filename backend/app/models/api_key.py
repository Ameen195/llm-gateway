from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, String, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ApiKey(Base):
    """A gateway key. The key itself is never stored, only its SHA-256 hash."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # The first characters of the key, so people can tell keys apart.
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    requests_per_minute: Mapped[int] = mapped_column(server_default="60")
    # May upload prompts and datasets, start evaluations and read their results. Off for app keys,
    # so that a leaked one does not expose test data.
    evals: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
