"""Every table is imported here, so Alembic sees it when comparing models with migrations."""

from app.models.api_key import ApiKey
from app.models.base import Base
from app.models.model_price import ModelPrice
from app.models.project import Project
from app.models.request_log import MaintenanceRun, RequestLog, RequestText

__all__ = [
    "ApiKey",
    "Base",
    "MaintenanceRun",
    "ModelPrice",
    "Project",
    "RequestLog",
    "RequestText",
]
