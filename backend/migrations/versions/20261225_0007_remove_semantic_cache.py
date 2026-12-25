"""remove the semantic cache

It was measured and did not find reworded questions: see evals/semantic/REMOVAL.md. Its entries were
only cached replies. Log rows stay as they are, and `provider_model` still shows which attempts were
embeddings. The `vector` extension stays too, because migrations 0001 and 0005 need it anyway.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("semantic_entries")
    op.drop_column("projects", "semantic_cache")
    op.drop_column("request_attempts", "kind")


def downgrade() -> None:
    op.add_column(
        "request_attempts",
        sa.Column("kind", sa.String(10), server_default="chat", nullable=False),
    )
    op.execute(
        "UPDATE request_attempts SET kind = 'embedding'"
        " WHERE (provider, provider_model) IN"
        " (('gemini', 'gemini-embedding-2'), ('mock', 'embedding'))"
    )
    op.add_column(
        "projects",
        sa.Column("semantic_cache", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "semantic_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("context", sa.String(64), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column("reply", postgresql.JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("wording", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_semantic_entries"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_semantic_entries_project_id_projects"
        ),
    )
    op.create_index(
        "ix_semantic_entries_project_id_context", "semantic_entries", ["project_id", "context"]
    )
    op.create_index("ix_semantic_entries_expires_at", "semantic_entries", ["expires_at"])
