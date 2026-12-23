import pytest
from pydantic import ValidationError

from app.core.config import Settings

DATABASE_URL = "postgresql+asyncpg://user:hunter2@db/gateway"
REDIS_URL = "redis://:hunter2@cache:6379/0"


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    monkeypatch.delenv("LOG_LEVEL", raising=False)


def test_reads_environment() -> None:
    settings = Settings()
    assert settings.database_url.get_secret_value() == DATABASE_URL
    assert settings.redis_url.get_secret_value() == REDIS_URL
    assert settings.log_level == "INFO"


@pytest.mark.parametrize("name", ["DATABASE_URL", "REDIS_URL"])
def test_missing_url_is_an_error_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name)
    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DATABASE_URL", "postgresql://user:hunter2@db/gateway"),
        ("REDIS_URL", "http://:hunter2@cache:6379"),
    ],
)
def test_malformed_url_is_rejected_without_printing_the_password(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError, match="must start with") as error:
        Settings()
    assert "hunter2" not in str(error.value)


def test_secrets_are_masked_when_printed() -> None:
    settings = Settings()
    assert "hunter2" not in f"{settings!r} {settings} {settings.model_dump_json()}"


def test_blank_provider_keys_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "  hunter2\r")
    settings = Settings()
    assert settings.gemini_api_key is None
    assert settings.groq_api_key is not None
    assert settings.groq_api_key.get_secret_value() == "hunter2"
    assert "hunter2" not in repr(settings)
