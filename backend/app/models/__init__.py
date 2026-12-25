"""Every table is imported here, so Alembic sees it when comparing models with migrations."""

from app.models.admin_session import AdminSession
from app.models.api_key import ApiKey
from app.models.base import Base
from app.models.budget import BudgetMonth, BudgetReservation
from app.models.evals import (
    Dataset,
    DatasetCase,
    DatasetVersion,
    EvalResult,
    EvalRun,
    Prompt,
    PromptVersion,
)
from app.models.model_price import ModelPrice
from app.models.project import Project
from app.models.request_log import MaintenanceRun, RequestAttempt, RequestLog, RequestText

__all__ = [
    "AdminSession",
    "ApiKey",
    "Base",
    "BudgetMonth",
    "BudgetReservation",
    "Dataset",
    "DatasetCase",
    "DatasetVersion",
    "EvalResult",
    "EvalRun",
    "MaintenanceRun",
    "ModelPrice",
    "Project",
    "Prompt",
    "PromptVersion",
    "RequestAttempt",
    "RequestLog",
    "RequestText",
]
