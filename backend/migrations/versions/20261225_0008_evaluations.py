"""evaluations: prompts, datasets, runs and results

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FIXED_TABLES = ("prompt_versions", "dataset_versions", "dataset_cases")


def _big_id() -> sa.Column[int]:
    return sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False)


def _time(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.add_column(
        "api_keys", sa.Column("evals", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column("request_logs", sa.Column("eval_run_id", sa.Uuid(), nullable=True))

    for table in ("prompts", "datasets"):
        op.create_table(
            table,
            _big_id(),
            sa.Column("project_id", sa.BigInteger(), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
            sa.ForeignKeyConstraint(
                ["project_id"], ["projects.id"], name=f"fk_{table}_project_id_projects"
            ),
            sa.UniqueConstraint("project_id", "name", name=f"uq_{table}_project_id"),
        )
    op.create_table(
        "prompt_versions",
        _big_id(),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_prompt_versions"),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["prompts.id"],
            name="fk_prompt_versions_prompt_id_prompts",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("prompt_id", "number", name="uq_prompt_versions_prompt_id"),
        sa.UniqueConstraint("prompt_id", "sha256", name="uq_prompt_versions_prompt_id_sha256"),
    )
    op.create_table(
        "dataset_versions",
        _big_id(),
        sa.Column("dataset_id", sa.BigInteger(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("case_count", sa.Integer(), nullable=False),
        sa.Column("labelled", sa.Boolean(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_dataset_versions"),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name="fk_dataset_versions_dataset_id_datasets",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("dataset_id", "number", name="uq_dataset_versions_dataset_id"),
        sa.UniqueConstraint("dataset_id", "sha256", name="uq_dataset_versions_dataset_id_sha256"),
    )
    op.create_table(
        "dataset_cases",
        _big_id(),
        sa.Column("dataset_version_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("input", sa.Text(), nullable=False),
        sa.Column("checks", postgresql.JSONB(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("label", sa.Boolean(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_dataset_cases"),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            name="fk_dataset_cases_dataset_version_id_dataset_versions",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "dataset_version_id", "position", name="uq_dataset_cases_dataset_version_id"
        ),
    )

    # In the database rather than only in the code, so that no bug or hand-written statement can
    # change what an old result was based on.
    op.execute(
        "CREATE FUNCTION refuse_update() RETURNS trigger LANGUAGE plpgsql AS $$"
        " BEGIN RAISE EXCEPTION '% rows cannot be changed: add a new version', TG_TABLE_NAME;"
        " END $$"
    )
    for table in _FIXED_TABLES:
        op.execute(
            f"CREATE TRIGGER fixed BEFORE UPDATE ON {table}"
            " FOR EACH ROW EXECUTE FUNCTION refuse_update()"
        )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("api_key_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_version_id", sa.BigInteger(), nullable=True),
        sa.Column("dataset_version_id", sa.BigInteger(), nullable=False),
        sa.Column("judge_model", sa.String(200), nullable=True),
        sa.Column("scorer_version", sa.Integer(), nullable=False),
        sa.Column("judge_version", sa.Integer(), nullable=True),
        sa.Column("use_cache", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("reason", sa.String(50), nullable=True),
        sa.Column("wait_until", sa.DateTime(timezone=True), nullable=True),
        _time("created_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'waiting', 'stopped', 'finished')",
            name=op.f("ck_eval_runs_status"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_runs"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_eval_runs_project_id_projects"
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"], ["api_keys.id"], name="fk_eval_runs_api_key_id_api_keys"
        ),
        sa.ForeignKeyConstraint(
            ["prompt_version_id"],
            ["prompt_versions.id"],
            name="fk_eval_runs_prompt_version_id_prompt_versions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["dataset_versions.id"],
            name="fk_eval_runs_dataset_version_id_dataset_versions",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_eval_runs_project_id_created_at", "eval_runs", ["project_id", "created_at"])
    op.create_table(
        "eval_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("worker", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refusals", sa.Integer(), server_default="0", nullable=False),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("judge_reason", sa.Text(), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finish_reason", sa.String(50), nullable=True),
        sa.Column("checks", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(24, 12), server_default="0", nullable=True),
        sa.Column("judge_cost_usd", sa.Numeric(24, 12), server_default="0", nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'calling', 'answered', 'judging', 'passed', 'failed', 'error',"
            " 'interrupted')",
            name=op.f("ck_eval_results_status"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_results"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["eval_runs.id"],
            name="fk_eval_results_run_id_eval_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["dataset_cases.id"],
            name="fk_eval_results_case_id_dataset_cases",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("run_id", "case_id", name="uq_eval_results_run_id"),
    )
    op.create_index("ix_eval_results_case_id", "eval_results", ["case_id"])
    op.create_index("ix_eval_results_answered_at", "eval_results", ["answered_at"])


def downgrade() -> None:
    for table in ("eval_results", "eval_runs", *reversed(_FIXED_TABLES), "datasets", "prompts"):
        op.drop_table(table)
    op.execute("DROP FUNCTION refuse_update()")
    op.drop_column("request_logs", "eval_run_id")
    op.drop_column("api_keys", "evals")
