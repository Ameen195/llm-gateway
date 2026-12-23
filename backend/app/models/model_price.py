from datetime import date
from decimal import Decimal

from sqlalchemy import BigInteger, Date, Identity, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

# Six decimals per million tokens, so a cost (tokens x price / 1,000,000) needs at most twelve
# and is stored exactly. Nothing is ever rounded.
PRICE = Numeric(14, 6)
COST = Numeric(24, 12)


class ModelPrice(Base):
    """US dollars per million tokens, from a date onwards. Rows are added, never changed."""

    __tablename__ = "model_prices"
    __table_args__ = (UniqueConstraint("provider", "model", "effective_from"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(200))
    effective_from: Mapped[date] = mapped_column(Date)
    input_price: Mapped[Decimal] = mapped_column(PRICE)
    cached_input_price: Mapped[Decimal | None] = mapped_column(PRICE)
    output_price: Mapped[Decimal] = mapped_column(PRICE)
    source: Mapped[str] = mapped_column(String(500))
    checked_on: Mapped[date] = mapped_column(Date)
