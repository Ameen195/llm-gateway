"""What a request cost. Money is always Decimal: floats cannot represent 0.1 exactly."""

import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app import providers
from app.models import ModelPrice
from app.services.usage import TokenUsage

_MILLION = Decimal(1_000_000)


class PriceEntry(BaseModel):
    """One [[price]] in prices.toml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    model: str
    effective_from: date = Field(alias="from")
    # Six decimals is what the database column holds. More would be rounded silently.
    input_price: Decimal = Field(alias="input", ge=0, decimal_places=6)
    cached_input_price: Decimal | None = Field(
        default=None, alias="cached_input", ge=0, decimal_places=6
    )
    output_price: Decimal = Field(alias="output", ge=0, decimal_places=6)
    source: str = Field(min_length=1)
    checked_on: date = Field(alias="checked")


class PriceConflictError(Exception):
    pass


@dataclass(frozen=True)
class Price:
    id: int
    provider: str
    model: str
    effective_from: date
    input_price: Decimal
    cached_input_price: Decimal | None
    output_price: Decimal


def load_price_file() -> list[PriceEntry]:
    path = Path(providers.__path__[0]) / "prices.toml"
    # parse_float: otherwise 0.30 would pass through a float on its way to Decimal.
    data = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    return [PriceEntry.model_validate(entry) for entry in data["price"]]


async def sync_prices(engine: AsyncEngine, entries: Sequence[PriceEntry]) -> None:
    """Add new prices. Refuses, changing nothing, if a price already stored would change."""
    async with engine.begin() as connection:
        for entry in entries:
            statement = insert(ModelPrice).values(entry.model_dump())
            same_price = (
                ModelPrice.input_price.is_not_distinct_from(statement.excluded.input_price)
                & ModelPrice.cached_input_price.is_not_distinct_from(
                    statement.excluded.cached_input_price
                )
                & ModelPrice.output_price.is_not_distinct_from(statement.excluded.output_price)
            )
            saved = await connection.scalar(
                statement.on_conflict_do_update(
                    index_elements=["provider", "model", "effective_from"],
                    # Re-reading the source and finding the same price is fine to record.
                    set_={
                        "source": statement.excluded.source,
                        "checked_on": statement.excluded.checked_on,
                    },
                    where=same_price,
                ).returning(ModelPrice.id)
            )
            if saved is None:
                raise PriceConflictError(
                    f"{entry.provider}/{entry.model} already has a different price from "
                    f"{entry.effective_from}. Add a new entry with a later date instead."
                )


async def load_prices(connection: AsyncConnection) -> list[Price]:
    result = await connection.execute(
        select(
            ModelPrice.id,
            ModelPrice.provider,
            ModelPrice.model,
            ModelPrice.effective_from,
            ModelPrice.input_price,
            ModelPrice.cached_input_price,
            ModelPrice.output_price,
        )
    )
    return [Price(*row) for row in result]


def price_on(prices: Sequence[Price], provider: str, model: str, day: date) -> Price | None:
    """The price in force on that day: the latest one that had already started."""
    started = [
        price
        for price in prices
        if (price.provider, price.model) == (provider, model) and price.effective_from <= day
    ]
    return max(started, key=lambda price: price.effective_from, default=None)


class PriceCache:
    """Prices for estimates before a call. They change rarely, so do not ask each time."""

    def __init__(self, engine: AsyncEngine, max_age_seconds: float = 600.0) -> None:
        self._engine = engine
        self._max_age_seconds = max_age_seconds
        self._prices: list[Price] = []
        self._loaded_at = float("-inf")

    async def find(self, provider: str, model: str, day: date) -> Price | None:
        if time.monotonic() - self._loaded_at > self._max_age_seconds:
            async with self._engine.connect() as connection:
                self._prices = await load_prices(connection)
            self._loaded_at = time.monotonic()
        return price_on(self._prices, provider, model, day)


def cost_of(usage: TokenUsage, price: Price) -> Decimal:
    cached = usage.cached or 0
    cached_price = price.cached_input_price
    if cached_price is None:
        cached_price = price.input_price
    return (
        (usage.prompt - cached) * price.input_price
        + cached * cached_price
        + usage.output * price.output_price
    ) / _MILLION
