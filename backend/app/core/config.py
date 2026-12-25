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

    # Optional: a provider without a key is switched off.
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None

    # Made by `python -m app.cli hash-password`. Without it nobody can log in to the dashboard.
    admin_password_hash: SecretStr | None = None

    provider_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    # Long, because thinking models can be silent for a while before they start writing.
    provider_first_chunk_timeout_seconds: float = Field(default=60.0, gt=0)
    # Short, because once a model is writing, a long silence means something broke.
    provider_chunk_gap_timeout_seconds: float = Field(default=20.0, gt=0)
    # Without streaming the whole reply arrives at once, thinking time included.
    provider_response_timeout_seconds: float = Field(default=120.0, gt=0)
    # The same, while another model is left to try. It must be well below the deadline, or a
    # model that hangs would use up all the time and the fallback would never run.
    provider_response_timeout_with_fallback_seconds: float = Field(default=60.0, gt=0)

    # For all attempts together, up to the first chunk or the complete reply.
    request_deadline_seconds: float = Field(default=120.0, gt=0)
    retry_wait_seconds: float = Field(default=0.5, gt=0)

    # Redis only holds rate limits. Rather than wait for it, count in memory.
    redis_timeout_seconds: float = Field(default=0.1, gt=0)

    # Evaluations run next to normal requests, so they get little of the server at once. They may
    # also use only this share of a provider's quota, and the rest stays free for normal requests.
    eval_concurrency: int = Field(default=2, gt=0)
    eval_quota_share: float = Field(default=0.7, gt=0, le=1)

    max_request_bytes: int = Field(default=1_000_000, gt=0)

    @field_validator("gemini_api_key", "groq_api_key", "admin_password_hash")
    @classmethod
    def _blank_means_unset(cls, value: SecretStr | None) -> SecretStr | None:
        """.env.example lists them with no value, which arrives as an empty string."""
        stripped = value.get_secret_value().strip() if value else ""
        return SecretStr(stripped) if stripped else None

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
