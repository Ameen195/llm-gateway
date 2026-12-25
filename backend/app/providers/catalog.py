import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.providers.mock import MockProvider


class QuotaConfig(BaseModel):
    """A provider's own limits, for each of its models."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requests_per_minute: int = Field(gt=0)
    requests_per_day: int = Field(gt=0)
    tokens_per_minute: int = Field(gt=0)
    tokens_per_day: int = Field(gt=0)


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(pattern=r"^https?://")
    models: tuple[str, ...] = Field(min_length=1)
    # Evaluations stay well below these. Without them they only react to a 429.
    quota: QuotaConfig | None = None


class Catalog(BaseModel):
    """The contents of catalog.toml. A typo in the file stops the app at startup."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gemini: ProviderConfig
    groq: ProviderConfig


def known_models(catalog: Catalog) -> set[str]:
    """Every name that an app can ask for, whether its provider has a key or not."""
    return {
        f"{provider}/{name}"
        for provider, names in (
            ("mock", MockProvider.models),
            ("gemini", catalog.gemini.models),
            ("groq", catalog.groq.models),
        )
        for name in names
    }


def load_catalog() -> Catalog:
    text = Path(__file__).with_name("catalog.toml").read_text(encoding="utf-8")
    return Catalog.model_validate(tomllib.loads(text))
