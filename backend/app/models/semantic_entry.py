import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

DIMENSIONS = 768


class SemanticEntry(Base):
    """A cached reply that can be found by a question with the same meaning.

    The question itself is not stored. Every hash is made with the project's secret: plain hashes
    of short words can be undone by hashing a dictionary.

    There is no vector index. The other conditions leave only a few rows to compare, and an exact
    search over those cannot miss the best match, as an approximate index can.
    """

    __tablename__ = "semantic_entries"
    __table_args__ = (Index("ix_semantic_entries_project_id_context", "project_id", "context"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    # The model, system prompt, earlier messages and options. They must be identical.
    context: Mapped[str] = mapped_column(String(64))
    # The meaningful words, which must be the same, and their order, which sometimes must.
    words: Mapped[str] = mapped_column(String(64))
    words_in_order: Mapped[str] = mapped_column(String(64))
    order_matters: Mapped[bool]
    # Embeddings from different models cannot be compared, even if they have the same size.
    embedding_model: Mapped[str] = mapped_column(String(100))
    embedding: Mapped[Any] = mapped_column(Vector(DIMENSIONS))
    reply: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
