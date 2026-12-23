"""Every expected cost here was worked out by hand. The sums are in the comments."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.providers.catalog import load_catalog
from app.providers.embeddings import MockEmbedder
from app.providers.mock import MockProvider
from app.services.pricing import (
    Price,
    PriceConflictError,
    PriceEntry,
    cost_of,
    load_price_file,
    load_prices,
    price_on,
    sync_prices,
)
from app.services.usage import TokenUsage, read_usage


def price(
    input_price: str, output_price: str, cached: str | None = None, start: str = "2026-01-01"
) -> Price:
    return Price(
        id=1,
        provider="p",
        model="m",
        effective_from=date.fromisoformat(start),
        input_price=Decimal(input_price),
        cached_input_price=None if cached is None else Decimal(cached),
        output_price=Decimal(output_price),
    )


HELIUM = price("1.50", "7.50", cached="0.075")
GPT_OSS_20B = price("0.17", "0.36", cached="0.09")


@pytest.mark.parametrize(
    ("usage", "at", "expected"),
    [
        # A real Groq call. 77 x 0.17 = 13.09 and 284 x 0.36 = 102.24, together 115.33.
        (TokenUsage(77, 284), GPT_OSS_20B, "0.00011533"),
        # A real Helium call with thinking. 82 x 1.50 = 123 and 237 x 7.50 = 1777.50.
        (TokenUsage(82, 237), HELIUM, "0.0019005"),
        # Cached input. 4,000 x 1.50 = 6000, 6,000 x 0.075 = 450, 100 x 7.50 = 750.
        (TokenUsage(10_000, 100, cached=6_000), HELIUM, "0.0072"),
        # The same call when the provider does not report cached tokens: all 10,000 at the full
        # input price. 10,000 x 1.50 = 15000, plus 750.
        (TokenUsage(10_000, 100, cached=None), HELIUM, "0.01575"),
        # Cached tokens, but no cached price known. 10 x 2 = 20 and 1 x 3 = 3.
        (TokenUsage(10, 1, cached=5), price("2", "3"), "0.000023"),
        # The smallest amount there is: 1 token at 0.000001 per million.
        (TokenUsage(1, 0), price("0.000001", "0"), "0.000000000001"),
        # One million of each is just the two prices.
        (TokenUsage(1_000_000, 1_000_000), HELIUM, "9.00"),
        (TokenUsage(50, 50), price("0", "0"), "0"),
    ],
)
def test_cost(usage: TokenUsage, at: Price, expected: str) -> None:
    cost = cost_of(usage, at)
    assert isinstance(cost, Decimal)
    assert cost == Decimal(expected)


def test_a_missing_total_falls_back_to_completion_tokens() -> None:
    usage = read_usage({"prompt_tokens": 82, "completion_tokens": 35})
    assert usage is not None
    # 82 x 1.50 = 123 and 35 x 7.50 = 262.50.
    assert cost_of(usage, HELIUM) == Decimal("0.0003855")


def test_missing_cached_tokens_are_charged_at_the_full_input_price() -> None:
    raw: dict[str, Any] = {"prompt_tokens": 10_000, "completion_tokens": 0, "total_tokens": 10_000}
    without = read_usage(raw)
    with_details = read_usage({**raw, "prompt_tokens_details": {"cached_tokens": 10_000}})
    assert without is not None
    assert with_details is not None
    assert cost_of(without, HELIUM) == Decimal("0.015")
    assert cost_of(with_details, HELIUM) == Decimal("0.00075")


def test_each_day_uses_the_price_in_force() -> None:
    old, new = price("1", "1", start="2026-01-01"), price("2", "2", start="2026-07-01")
    for prices in ([old, new], [new, old]):
        assert price_on(prices, "p", "m", date(2025, 12, 31)) is None
        assert price_on(prices, "p", "m", date(2026, 1, 1)) is old
        assert price_on(prices, "p", "m", date(2026, 6, 30)) is old
        assert price_on(prices, "p", "m", date(2026, 7, 1)) is new
        assert price_on(prices, "p", "other", date(2026, 7, 1)) is None
        assert price_on(prices, "other", "m", date(2026, 7, 1)) is None


# --- prices.toml ---------------------------------------------------------------------------


def test_every_model_has_a_price() -> None:
    """Without this, a model added to catalog.toml would silently be logged with no cost."""
    catalog = load_catalog()
    offered = {("mock", model) for model in MockProvider.models}
    offered |= {("gemini", model) for model in catalog.gemini.models}
    offered |= {("groq", model) for model in catalog.groq.models}
    offered |= {("gemini", catalog.embedding.model), ("mock", MockEmbedder.model)}

    today = datetime.now(UTC).date()
    priced = {
        (entry.provider, entry.model)
        for entry in load_price_file()
        if entry.effective_from <= today
    }
    assert offered - priced == set()


def test_price_file_entries_are_usable() -> None:
    entries = load_price_file()
    keys = [(entry.provider, entry.model, entry.effective_from) for entry in entries]
    assert len(set(keys)) == len(keys)
    for entry in entries:
        assert isinstance(entry.input_price, Decimal)
        if entry.provider != "mock":
            assert entry.source.startswith("https://")
            assert entry.input_price > 0
            assert (entry.output_price > 0) is ("embedding" not in entry.model)
    # Written as 0.30 in the file. A float would arrive as 0.299999999999999988897769753748.
    [lite] = [entry for entry in entries if entry.model == "gemini-3.5-flash-lite"]
    assert str(lite.input_price) == "0.30"


# --- The table -----------------------------------------------------------------------------


@pytest.fixture
async def engine(private_database: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(private_database)
    yield engine
    await engine.dispose()


def entry(start: str, input_price: str, **changes: Any) -> PriceEntry:
    return PriceEntry.model_validate(
        {
            "provider": "p",
            "model": "m",
            "from": date.fromisoformat(start),
            "input": Decimal(input_price),
            "output": Decimal("1"),
            "source": "https://example.test/old",
            "checked": date(2026, 1, 1),
            **changes,
        }
    )


async def stored(engine: AsyncEngine) -> list[Price]:
    async with engine.connect() as connection:
        return [price for price in await load_prices(connection) if price.provider == "p"]


async def test_sync_adds_prices_and_can_be_repeated(engine: AsyncEngine) -> None:
    entries = [entry("2026-01-01", "1"), entry("2026-07-01", "2")]
    await sync_prices(engine, entries)
    first = await stored(engine)
    await sync_prices(engine, entries)
    assert await stored(engine) == first
    assert [price.input_price for price in first] == [Decimal(1), Decimal(2)]


@pytest.mark.parametrize(
    "changed",
    [
        {"input": Decimal("1.01")},
        {"output": Decimal("1.01")},
        {"cached_input": Decimal("0.5")},  # was not set before
    ],
)
async def test_sync_refuses_to_change_a_stored_price(
    engine: AsyncEngine, changed: dict[str, Decimal]
) -> None:
    await sync_prices(engine, [entry("2026-01-01", "1")])
    before = await stored(engine)
    with pytest.raises(PriceConflictError, match="p/m already has a different price"):
        await sync_prices(engine, [entry("2026-07-01", "2"), entry("2026-01-01", "1", **changed)])
    assert await stored(engine) == before  # The new entry was not added either.


async def test_sync_records_that_a_price_was_checked_again(engine: AsyncEngine) -> None:
    await sync_prices(engine, [entry("2026-01-01", "1")])
    again = {"checked": date(2026, 6, 1), "source": "https://example.test/new"}
    await sync_prices(engine, [entry("2026-01-01", "1", **again)])
    async with engine.connect() as connection:
        query = text("SELECT source, checked_on FROM model_prices WHERE provider = 'p'")
        assert [tuple(row) for row in await connection.execute(query)] == [
            ("https://example.test/new", date(2026, 6, 1))
        ]
