import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(pattern=r"^https?://")
    models: tuple[str, ...] = Field(min_length=1)


class EmbeddingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(pattern=r"^https?://")
    model: str = Field(min_length=1)


class Catalog(BaseModel):
    """The contents of catalog.toml. A typo in the file stops the app at startup."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gemini: ProviderConfig
    groq: ProviderConfig
    embedding: EmbeddingConfig


def load_catalog() -> Catalog:
    text = Path(__file__).with_name("catalog.toml").read_text(encoding="utf-8")
    return Catalog.model_validate(tomllib.loads(text))
