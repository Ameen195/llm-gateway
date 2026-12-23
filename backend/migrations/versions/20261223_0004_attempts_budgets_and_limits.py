"""attempts, budgets, rate limits and fallbacks

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("monthly_budget_usd", sa.Numeric(24, 12), nullable=True))
    op.add_column(
        "projects",
        sa.Column("fallbacks", postgresql.JSONB(), server_default="{}", nullable=False),
    )
    op.add_column(
        "api_keys",
        sa.Column("requests_per_minute", sa.Integer(), server_default="60", nullable=False),
    )

    op.create_table(
        "request_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_log_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("provider_model", sa.String(200), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("waited_ms", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("tokens_estimated", sa.Boolean(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(24, 12), nullable=True),
        sa.Column("price_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_request_attempts"),
        sa.UniqueConstraint("request_log_id", "number", name="uq_request_attempts_request_log_id"),
        sa.CheckConstraint(
            "status IN ('ok', 'error', 'cancelled', 'skipped')",
            name=op.f("ck_request_attempts_status"),
        ),
        sa.ForeignKeyConstraint(
            ["request_log_id"],
            ["request_logs.id"],
            name="fk_request_attempts_request_log_id_request_logs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["price_id"], ["model_prices.id"], name="fk_request_attempts_price_id_model_prices"
        ),
    )
    # Requests logged so far made one call each, or none. Give those calls a row as well.
    op.execute(
        """
        INSERT INTO request_attempts
        SELECT gen_random_uuid(), id, 1, provider, provider_model, status, error_code, 0,
               latency_ms, prompt_tokens, cached_tokens, output_tokens, tokens_estimated,
               cost_usd, price_id
        FROM request_logs WHERE provider IS NOT NULL
        """
    )
    op.add_column("request_logs", sa.Column("attempts", sa.Integer(), nullable=True))
    op.execute("UPDATE request_logs SET attempts = CASE WHEN provider IS NULL THEN 0 ELSE 1 END")
    op.alter_column("request_logs", "attempts", nullable=False)
    op.drop_constraint("fk_request_logs_price_id_model_prices", "request_logs")
    op.drop_column("request_logs", "price_id")

    op.create_table(
        "budget_months",
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("spent_usd", sa.Numeric(24, 12), nullable=False),
        sa.Column("reserved_usd", sa.Numeric(24, 12), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "month", name="pk_budget_months"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_budget_months_project_id_projects"
        ),
    )
    # A budget set later this month should count what was already spent.
    op.execute(
        """
        INSERT INTO budget_months
        SELECT project_id, date_trunc('month', started_at AT TIME ZONE 'UTC')::date,
               sum(cost_usd), 0
        FROM request_logs WHERE cost_usd > 0 GROUP BY 1, 2
        """
    )
    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_log_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("amount_usd", sa.Numeric(24, 12), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_budget_reservations"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_budget_reservations_project_id_projects"
        ),
    )
    op.create_index(
        "ix_budget_reservations_request_log_id", "budget_reservations", ["request_log_id"]
    )
    op.create_index("ix_budget_reservations_project_id", "budget_reservations", ["project_id"])


def downgrade() -> None:
    op.drop_table("budget_reservations")
    op.drop_table("budget_months")
    op.add_column("request_logs", sa.Column("price_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_request_logs_price_id_model_prices",
        "request_logs",
        "model_prices",
        ["price_id"],
        ["id"],
    )
    op.execute(
        """
        UPDATE request_logs SET price_id = request_attempts.price_id
        FROM request_attempts
        WHERE request_log_id = request_logs.id AND number = 1 AND request_logs.attempts = 1
        """
    )
    op.drop_column("request_logs", "attempts")
    op.drop_table("request_attempts")
    op.drop_column("api_keys", "requests_per_minute")
    op.drop_column("projects", "fallbacks")
    op.drop_column("projects", "monthly_budget_usd")
