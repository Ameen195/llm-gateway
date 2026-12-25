import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.model_price import COST

# A trigger in migration 0008 refuses every update of a version or a case. Changed content is a new
# version. Deleting is allowed, and takes the runs with it.


class Prompt(Base):
    __tablename__ = "prompts"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(100))


class PromptVersion(Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("prompt_id", "number"),
        UniqueConstraint("prompt_id", "sha256", name="uq_prompt_versions_prompt_id_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    prompt_id: Mapped[int] = mapped_column(ForeignKey("prompts.id", ondelete="CASCADE"))
    number: Mapped[int]
    # The model, messages and settings.
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Of the content, so that uploading the same thing again finds this version.
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(100))


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "number"),
        UniqueConstraint("dataset_id", "sha256", name="uq_dataset_versions_dataset_id_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"))
    number: Mapped[int]
    case_count: Mapped[int]
    # The cases are answers that a person labelled, to check a judge with.
    labelled: Mapped[bool]
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DatasetCase(Base):
    __tablename__ = "dataset_cases"
    __table_args__ = (UniqueConstraint("dataset_version_id", "position"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    dataset_version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    name: Mapped[str] = mapped_column(String(100))
    input: Mapped[str] = mapped_column(Text)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # Only in a labelled dataset: the answer to judge, and what a person thought of it.
    answer: Mapped[str | None] = mapped_column(Text)
    label: Mapped[bool | None]


class EvalRun(Base):
    """One prompt version on one dataset version. Or, without a prompt, a check of a judge."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'waiting', 'stopped', 'finished')", name="status"),
        Index("ix_eval_runs_project_id_created_at", "project_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"))
    prompt_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("prompt_versions.id", ondelete="CASCADE")
    )
    dataset_version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    judge_model: Mapped[str | None] = mapped_column(String(200))
    # Raised in the code when checks or the judge's instructions change. Runs with different
    # numbers are never compared.
    scorer_version: Mapped[int]
    judge_version: Mapped[int | None]
    use_cache: Mapped[bool] = mapped_column(server_default=false())
    status: Mapped[str] = mapped_column(String(10))
    # Why it is waiting or has stopped.
    reason: Mapped[str | None] = mapped_column(String(50))
    wait_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvalResult(Base):
    """One case of a run, and at the same time one job in the queue.

    pending -> calling -> answered -> judging -> passed, failed or error

    `calling` and `judging` mean that a provider call may be in progress. If a server disappears
    then, nobody can know whether the call was billed, so the case becomes `interrupted` and is not
    repeated unless someone asks for it.
    """

    __tablename__ = "eval_results"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'calling', 'answered', 'judging', 'passed', 'failed', 'error',"
            " 'interrupted')",
            name="status",
        ),
        UniqueConstraint("run_id", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"))
    case_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_cases.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(12))
    # Whoever works on this case, and until when nobody else may touch it.
    worker: Mapped[uuid.UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How often the provider refused it and it was put back.
    refusals: Mapped[int] = mapped_column(server_default="0")

    # The text is deleted after 30 days. Scores and costs stay.
    answer: Mapped[str | None] = mapped_column(Text)
    judge_reason: Mapped[str | None] = mapped_column(Text)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    finish_reason: Mapped[str | None] = mapped_column(String(50))
    # [{"type": "contains", "passed": true}, ...], in the order of the case's checks.
    checks: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(50))
    latency_ms: Mapped[int | None]
    # Of every call for this case, repeated ones included. Null if a price is unknown.
    cost_usd: Mapped[Decimal | None] = mapped_column(COST, server_default="0")
    judge_cost_usd: Mapped[Decimal | None] = mapped_column(COST, server_default="0")
    # Calls that may have been billed without us knowing. They are not in the costs above, so
    # reports mention them. Repeating the case does not change that, so this is never set back.
    interrupted_calls: Mapped[int] = mapped_column(server_default="0")
