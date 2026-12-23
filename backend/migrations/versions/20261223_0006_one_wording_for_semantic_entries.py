"""one wording for semantic entries

Every word now counts, in order, so one hash replaces the sorted words, their order, and whether the
order mattered. Entries saved under the old rules are deleted: they could match wrongly.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM semantic_entries")
    op.drop_column("semantic_entries", "order_matters")
    op.drop_column("semantic_entries", "words_in_order")
    op.drop_column("semantic_entries", "words")
    op.add_column("semantic_entries", sa.Column("wording", sa.String(64), nullable=False))


def downgrade() -> None:
    op.execute("DELETE FROM semantic_entries")
    op.drop_column("semantic_entries", "wording")
    op.add_column("semantic_entries", sa.Column("words", sa.String(64), nullable=False))
    op.add_column("semantic_entries", sa.Column("words_in_order", sa.String(64), nullable=False))
    op.add_column("semantic_entries", sa.Column("order_matters", sa.Boolean(), nullable=False))
