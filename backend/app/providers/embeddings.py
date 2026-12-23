"""Turns a question into numbers, so that questions with a similar meaning can be found."""

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import SecretStr

from app.models.semantic_entry import DIMENSIONS
from app.providers.catalog import EmbeddingConfig


class EmbeddingError(Exception):
    """No embedding this time. `refused` means that it certainly was not billed."""

    def __init__(self, detail: str, *, refused: bool) -> None:
        super().__init__(detail)
        self.refused = refused


@dataclass(frozen=True)
class Embedding:
    vector: list[float]
    tokens: int | None


class Embedder(Protocol):
    @property
    def provider(self) -> str: ...

    @property
    def model(self) -> str: ...

    async def embed(self, question: str) -> Embedding: ...

    async def aclose(self) -> None: ...


class GeminiEmbedder:
    """Google's own API: its OpenAI-compatible one does not document the size option."""

    provider = "gemini"

    def __init__(
        self, config: EmbeddingConfig, api_key: SecretStr, connect_timeout_seconds: float
    ) -> None:
        self.model = config.model
        self._client = httpx.AsyncClient(
            base_url=config.base_url,
            # A header, because a key in the URL would end up in logs.
            headers={"x-goog-api-key": api_key.get_secret_value()},
            timeout=httpx.Timeout(None, connect=connect_timeout_seconds),
        )

    async def embed(self, question: str) -> Embedding:
        body = {
            "model": f"models/{self.model}",
            # The format Google documents for comparing sentences with this model.
            "content": {"parts": [{"text": f"task: sentence similarity | query: {question}"}]},
            "outputDimensionality": DIMENSIONS,
        }
        try:
            response = await self._client.post(f"/models/{self.model}:embedContent", json=body)
        except httpx.HTTPError as exc:
            refused = isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
            raise EmbeddingError(type(exc).__name__, refused=refused) from exc
        if not response.is_success:
            raise EmbeddingError(f"HTTP {response.status_code}", refused=True)
        try:
            reply = response.json()
            vector = [float(value) for value in reply["embedding"]["values"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError("unreadable reply", refused=False) from exc
        if len(vector) != DIMENSIONS or not any(vector):
            raise EmbeddingError(f"{len(vector)} dimensions", refused=False)
        tokens = (reply.get("usageMetadata") or {}).get("promptTokenCount")
        return Embedding(vector, tokens if isinstance(tokens, int) else None)

    async def aclose(self) -> None:
        await self._client.aclose()


class MockEmbedder:
    """Needs no network. Questions that share many words are similar, whatever they mean."""

    provider = "mock"
    model = "embedding"

    async def embed(self, question: str) -> Embedding:
        vector = [0.0] * DIMENSIONS
        words = re.findall(r"\w+", question.lower())
        for word in words:
            position = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4]) % DIMENSIONS
            vector[position] += 1.0
        length = math.sqrt(sum(value * value for value in vector)) or 1.0
        return Embedding([value / length for value in vector], len(words))

    async def aclose(self) -> None:
        pass
