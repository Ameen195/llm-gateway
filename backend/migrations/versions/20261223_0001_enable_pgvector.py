"""enable pgvector

Creates no tables. It proves the migration path works end to end, and that the database has
the extension the semantic cache (Phase 5) depends on. Tables arrive with the phase that
first uses them.

Revision ID: 0001
Revises:
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS vector")
