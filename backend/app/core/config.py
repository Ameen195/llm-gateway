"""Typed settings, read only from environment variables.

There are no defaults for connection URLs: a missing or malformed one stops the app at
startup instead of failing on the first request.
"""

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Pydantic puts the offending value in its error text by default, which would print a
    # database password in the startup log if the URL were malformed.
    model_config = SettingsConfigDict(hide_input_in_errors=True, frozen=True)

    # SecretStr because both URLs contain passwords: repr() and logs show '**********'.
    database_url: SecretStr
    redis_url: SecretStr
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    health_timeout_seconds: float = Field(default=2.0, gt=0)

    @field_validator("database_url")
    @classmethod
    def _require_async_postgres(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("must start with postgresql+asyncpg://")
        return value

    @field_validator("redis_url")
    @classmethod
    def _require_redis(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("must start with redis:// or rediss://")
        return value
