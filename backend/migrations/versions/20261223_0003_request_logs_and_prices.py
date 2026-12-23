"""request logs and model prices

Cache status and attempts are added in Phases 4 and 5, with the code that fills them.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("store_text", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "model_prices",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("input_price", sa.Numeric(14, 6), nullable=False),
        sa.Column("cached_input_price", sa.Numeric(14, 6), nullable=True),
        sa.Column("output_price", sa.Numeric(14, 6), nullable=False),
        sa.Column("source", sa.String(500), nullable=False),
        sa.Column("checked_on", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_model_prices"),
        sa.UniqueConstraint("provider", "model", "effective_from", name="uq_model_prices_provider"),
    )
    op.create_table(
        "request_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("api_key_id", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_model", sa.String(200), nullable=False),
        sa.Column("provider", sa.String(50), nullable=True),
        sa.Column("provider_model", sa.String(200), nullable=True),
        sa.Column("streamed", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("tokens_estimated", sa.Boolean(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(24, 12), nullable=True),
        sa.Column("price_id", sa.BigInteger(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("first_token_ms", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_request_logs"),
        sa.CheckConstraint(
            "status IN ('ok', 'error', 'cancelled')", name=op.f("ck_request_logs_status")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_request_logs_project_id_projects"
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"], ["api_keys.id"], name="fk_request_logs_api_key_id_api_keys"
        ),
        sa.ForeignKeyConstraint(
            ["price_id"], ["model_prices.id"], name="fk_request_logs_price_id_model_prices"
        ),
    )
    op.create_index("ix_request_logs_started_at", "request_logs", ["started_at"])
    op.create_index(
        "ix_request_logs_project_id_started_at", "request_logs", ["project_id", "started_at"]
    )
    op.create_table(
        "request_texts",
        sa.Column("request_log_id", sa.Uuid(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("reply", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("request_log_id", name="pk_request_texts"),
        sa.ForeignKeyConstraint(
            ["request_log_id"],
            ["request_logs.id"],
            name="fk_request_texts_request_log_id_request_logs",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_request_texts_started_at", "request_texts", ["started_at"])
    op.create_table(
        "maintenance_runs",
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("name", name="pk_maintenance_runs"),
    )


def downgrade() -> None:
    op.drop_table("maintenance_runs")
    op.drop_table("request_texts")
    op.drop_table("request_logs")
    op.drop_table("model_prices")
    op.drop_column("projects", "store_text")
