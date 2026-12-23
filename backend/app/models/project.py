from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, Identity, String, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.model_price import COST


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    # Off by default: prompts and replies are private unless the project opts in.
    store_text: Mapped[bool] = mapped_column(server_default=false())
    # US dollars per calendar month (UTC). Null means no limit.
    monthly_budget_usd: Mapped[Decimal | None] = mapped_column(COST)
    # {"model": ["what to try next", ...]}. Read with every key check, so it is one column
    # rather than a table to join. Empty means never switch models.
    fallbacks: Mapped[dict[str, list[str]]] = mapped_column(JSONB, server_default="{}")
    # How long replies are cached. Null means this project does not use the cache.
    cache_ttl_seconds: Mapped[int | None]
    # Mixed into every cache key, so projects cannot share entries. Changing it makes everything
    # cached so far impossible to find.
    cache_secret: Mapped[str | None] = mapped_column(String(64))
    # Also match questions that mean the same. Sends them to Google to be embedded.
    semantic_cache: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
