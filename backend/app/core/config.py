"""Typed settings, read only from environment variables.

There are no defaults for connection URLs: a missing or malformed one stops the app at
startup instead of failing on the first request.
"""

from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.database_url import DatabaseAddress, read_database_url

SHORTEST_SECRET = 32


class CommonSettings(BaseSettings):
    # Pydantic puts the offending value in its error text by default, which would print a
    # database password in the startup log if the URL were malformed.
    model_config = SettingsConfigDict(hide_input_in_errors=True, frozen=True)

    # The strict one is the default, so forgetting this can only make a server too careful. Docker
    # Compose sets "local".
    environment: Literal["production", "local"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


class DatabaseSettings(CommonSettings):
    """All that a migration needs, so the job that runs it gets no other secret."""

    # SecretStr because it contains a password: repr() and logs show '**********'.
    database_url: SecretStr

    @property
    def database(self) -> DatabaseAddress:
        return read_database_url(
            self.database_url.get_secret_value(), production=self.is_production
        )

    @model_validator(mode="after")
    def _database_url_is_usable(self) -> Self:
        try:
            _ = self.database
        except ValueError as exc:
            raise ValueError(f"DATABASE_URL {exc}") from None
        return self


class RedisSettings(CommonSettings):
    """All that ending a login lockout needs."""

    redis_url: SecretStr

    @model_validator(mode="after")
    def _redis_url_is_usable(self) -> Self:
        url = self.redis_url.get_secret_value()
        if self.is_production and not url.startswith("rediss://"):
            # Without the second s, the password and everything else would travel unencrypted.
            raise ValueError("REDIS_URL must start with rediss://, with two s, in production")
        if not url.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must start with redis:// or rediss://")
        return self


class Settings(DatabaseSettings, RedisSettings):
    # Signs gateway keys. There is no default, because a default would be public.
    key_signing_secret: SecretStr | None = None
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

    @field_validator("gemini_api_key", "groq_api_key", "admin_password_hash", "key_signing_secret")
    @classmethod
    def _blank_means_unset(cls, value: SecretStr | None) -> SecretStr | None:
        """.env.example lists them with no value, which arrives as an empty string."""
        stripped = value.get_secret_value().strip() if value else ""
        return SecretStr(stripped) if stripped else None

    @model_validator(mode="after")
    def _keys_can_be_signed(self) -> Self:
        secret = self.key_signing_secret
        if secret is None:
            if self.is_production:
                raise ValueError(
                    "KEY_SIGNING_SECRET is missing. Set it to a random text, for example from"
                    " `openssl rand -base64 32`, and keep it: changing it stops every gateway key."
                    " On your own computer, set ENVIRONMENT=local instead"
                )
        elif len(secret.get_secret_value()) < SHORTEST_SECRET:
            raise ValueError(f"KEY_SIGNING_SECRET needs at least {SHORTEST_SECRET} characters")
        return self
