"""evaluations: remember interrupted calls, which may have been billed

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "eval_results",
        sa.Column("interrupted_calls", sa.Integer(), server_default="0", nullable=False),
    )
    op.execute("UPDATE eval_results SET interrupted_calls = 1 WHERE status = 'interrupted'")


def downgrade() -> None:
    op.drop_column("eval_results", "interrupted_calls")
