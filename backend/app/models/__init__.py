"""Every table is imported here, so Alembic sees it when comparing models with migrations."""

from app.models.api_key import ApiKey
from app.models.base import Base
from app.models.project import Project

__all__ = ["ApiKey", "Base", "Project"]
