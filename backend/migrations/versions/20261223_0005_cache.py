"""cache settings, savings and semantic entries

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("cache_ttl_seconds", sa.Integer(), nullable=True))
    op.add_column("projects", sa.Column("cache_secret", sa.String(64), nullable=True))
    op.add_column(
        "projects",
        sa.Column("semantic_cache", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("request_logs", sa.Column("cache_status", sa.String(10), nullable=True))
    op.add_column("request_logs", sa.Column("saved_usd", sa.Numeric(24, 12), nullable=True))
    op.add_column(
        "request_attempts",
        sa.Column("kind", sa.String(10), server_default="chat", nullable=False),
    )
    op.create_table(
        "semantic_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("context", sa.String(64), nullable=False),
        sa.Column("words", sa.String(64), nullable=False),
        sa.Column("words_in_order", sa.String(64), nullable=False),
        sa.Column("order_matters", sa.Boolean(), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column("reply", postgresql.JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_semantic_entries"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_semantic_entries_project_id_projects"
        ),
    )
    op.create_index(
        "ix_semantic_entries_project_id_context", "semantic_entries", ["project_id", "context"]
    )
    op.create_index("ix_semantic_entries_expires_at", "semantic_entries", ["expires_at"])


def downgrade() -> None:
    op.drop_table("semantic_entries")
    op.drop_column("request_attempts", "kind")
    op.drop_column("request_logs", "saved_usd")
    op.drop_column("request_logs", "cache_status")
    op.drop_column("projects", "semantic_cache")
    op.drop_column("projects", "cache_secret")
    op.drop_column("projects", "cache_ttl_seconds")
