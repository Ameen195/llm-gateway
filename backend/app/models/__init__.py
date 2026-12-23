"""Every table is imported here, so Alembic sees it when comparing models with migrations."""

from app.models.api_key import ApiKey
from app.models.base import Base
from app.models.budget import BudgetMonth, BudgetReservation
from app.models.model_price import ModelPrice
from app.models.project import Project
from app.models.request_log import MaintenanceRun, RequestAttempt, RequestLog, RequestText
from app.models.semantic_entry import SemanticEntry

__all__ = [
    "ApiKey",
    "Base",
    "BudgetMonth",
    "BudgetReservation",
    "MaintenanceRun",
    "ModelPrice",
    "Project",
    "RequestAttempt",
    "RequestLog",
    "RequestText",
    "SemanticEntry",
]
