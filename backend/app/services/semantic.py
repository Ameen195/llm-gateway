"""The semantic cache: finds the reply to an earlier question with the same meaning.

Only the last question may be worded differently. The model, system prompt, earlier messages and
options must be identical, and so must the facts in the question (see question.py). Only then does
the similarity of the embeddings decide.
"""

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import delete, func, insert, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import AuthenticatedKey
from app.core.config import Settings
from app.models import Project, SemanticEntry
from app.providers.base import ChatRequest
from app.providers.catalog import Catalog
from app.providers.embeddings import Embedder, EmbeddingError, GeminiEmbedder, MockEmbedder
from app.services.breaker import CircuitBreaker
from app.services.budget import BudgetGuard
from app.services.cache import MAX_ENTRY_BYTES, CachedReply, canonical, keyed_hash
from app.services.question import comparable
from app.services.replies import encoded_size
from app.services.request_log import RequestRecord
from app.services.usage import NO_TOKENS, TokenUsage, byte_length, estimate_tokens

log = structlog.stdlib.get_logger("app.semantic")

_DATABASE_SECONDS = 2.0


@dataclass(frozen=True)
class SemanticQuestion:
    text: str
    project_id: int
    secret: str
    context: str
    words: str
    words_in_order: str
    order_matters: bool


def semantic_question(request: ChatRequest, key: AuthenticatedKey) -> SemanticQuestion | None:
    """None if this request should not be compared with others."""
    if not key.semantic_cache or key.cache_secret is None:
        return None
    last = request.messages[-1]
    if last.get("role") != "user" or not isinstance(last.get("content"), str):
        return None  # Also anything with an image: the question alone would not describe it.
    text: str = last["content"]
    facts = comparable(text)
    if facts is None:
        return None

    def hashed(purpose: str, content: str) -> str:
        assert key.cache_secret is not None  # noqa: S101
        return keyed_hash(key.cache_secret, purpose, key.project_id, content)

    everything_else = request.model_copy(
        update={"messages": [*request.messages[:-1], {**last, "content": ""}]}
    )
    return SemanticQuestion(
        text=text,
        project_id=key.project_id,
        secret=key.cache_secret,
        context=hashed("semantic context", canonical(everything_else)),
        words=hashed("semantic words", "\n".join(facts.words)),
        words_in_order=hashed("semantic order", "\n".join(facts.in_order)),
        order_matters=facts.order_matters,
    )


class SemanticCache:
    """Every problem here is a miss. The app then gets a normal answer."""

    def __init__(
        self,
        engine: AsyncEngine,
        embedder: Embedder | None,
        *,
        threshold: float,
        timeout_seconds: float,
    ) -> None:
        self._engine = engine
        self._embedder = embedder
        self._threshold = threshold
        self._timeout_seconds = timeout_seconds
        # If embeddings stop working, do not make every request wait to find that out.
        self._breaker = CircuitBreaker()

    async def embed(
        self, question: SemanticQuestion, record: RequestRecord, budget: BudgetGuard
    ) -> list[float] | None:
        embedder = self._embedder
        if embedder is None:
            return None
        estimate = estimate_tokens(byte_length(question.text)) + 10  # and the task prefix
        with self._breaker.enter() as permit:
            if not permit.allowed:
                return None
            # Twice the estimate, because a reservation should be on the high side.
            if not await budget.reserve_embedding(embedder.provider, embedder.model, estimate * 2):
                return None
            started = time.perf_counter()
            may_be_billed = TokenUsage(estimate, 0, estimated=True)
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    result = await embedder.embed(question.text)
            except (TimeoutError, EmbeddingError) as exc:
                refused = isinstance(exc, EmbeddingError) and exc.refused
                log.warning("embedding_failed", error=str(exc) or "timeout")
                permit.failed()
                record.embedded(
                    embedder.provider,
                    embedder.model,
                    started,
                    NO_TOKENS if refused else may_be_billed,
                    "embedding_failed",
                )
                return None
            except asyncio.CancelledError:
                record.embedded(
                    embedder.provider, embedder.model, started, may_be_billed, "cancelled"
                )
                raise
            permit.succeeded()
            tokens = may_be_billed if result.tokens is None else TokenUsage(result.tokens, 0)
            record.embedded(embedder.provider, embedder.model, started, tokens, None)
            return result.vector

    async def find(self, question: SemanticQuestion, vector: list[float]) -> CachedReply | None:
        assert self._embedder is not None  # noqa: S101
        similarity = (1 - SemanticEntry.embedding.cosine_distance(vector)).label("similarity")
        query = (
            select(SemanticEntry.reply, similarity)
            .where(
                SemanticEntry.project_id == question.project_id,
                SemanticEntry.context == question.context,
                SemanticEntry.words == question.words,
                or_(
                    SemanticEntry.words_in_order == question.words_in_order,
                    ~SemanticEntry.order_matters & ~literal(question.order_matters),
                ),
                SemanticEntry.embedding_model == self._embedder.model,
                SemanticEntry.expires_at > func.now(),
            )
            .order_by(SemanticEntry.embedding.cosine_distance(vector))
            .limit(1)
        )
        try:
            async with (
                asyncio.timeout(_DATABASE_SECONDS),
                self._engine.connect() as connection,
            ):
                row = (await connection.execute(query)).first()
            if row is None or row.similarity < self._threshold:
                return None
            return CachedReply.decode(row.reply)
        except Exception as exc:
            log.warning("semantic_lookup_failed", error=type(exc).__name__)
            return None

    async def save(
        self,
        question: SemanticQuestion,
        vector: list[float],
        cached: CachedReply,
        ttl_seconds: int,
    ) -> None:
        assert self._embedder is not None  # noqa: S101
        encoded = cached.encode()
        if encoded_size(encoded) > MAX_ENTRY_BYTES:
            return
        # The cache may have been turned off or cleared since this request started. Read and lock
        # the project's row as part of the insert, so that nothing is saved after that.
        still_wanted = (
            select(
                literal(uuid.uuid7(), SemanticEntry.id.type),
                Project.id,
                literal(question.context),
                literal(question.words),
                literal(question.words_in_order),
                literal(question.order_matters),
                literal(self._embedder.model),
                literal(vector, SemanticEntry.embedding.type),
                literal(encoded, SemanticEntry.reply.type),
                func.now() + func.make_interval(0, 0, 0, 0, 0, 0, ttl_seconds),
            )
            .where(
                Project.id == question.project_id,
                Project.cache_secret == question.secret,
                Project.semantic_cache,
            )
            .with_for_update(read=True)
        )
        columns: list[Any] = [
            SemanticEntry.id,
            SemanticEntry.project_id,
            SemanticEntry.context,
            SemanticEntry.words,
            SemanticEntry.words_in_order,
            SemanticEntry.order_matters,
            SemanticEntry.embedding_model,
            SemanticEntry.embedding,
            SemanticEntry.reply,
            SemanticEntry.expires_at,
        ]
        try:
            async with (
                asyncio.timeout(_DATABASE_SECONDS),
                self._engine.begin() as connection,
            ):
                await connection.execute(insert(SemanticEntry).from_select(columns, still_wanted))
                # Postgres is awake anyway, so this is a good moment to delete expired replies.
                await connection.execute(
                    delete(SemanticEntry).where(
                        SemanticEntry.project_id == question.project_id,
                        SemanticEntry.expires_at < func.now(),
                    )
                )
        except Exception as exc:
            log.warning("semantic_save_failed", error=type(exc).__name__)

    async def aclose(self) -> None:
        if self._embedder is not None:
            await self._embedder.aclose()


def build_semantic_cache(
    settings: Settings, catalog: Catalog, engine: AsyncEngine
) -> SemanticCache:
    embedder: Embedder | None = None
    if settings.embeddings == "mock":
        embedder = MockEmbedder()
    elif settings.gemini_api_key is not None:
        embedder = GeminiEmbedder(
            catalog.embedding, settings.gemini_api_key, settings.provider_connect_timeout_seconds
        )
    return SemanticCache(
        engine,
        embedder,
        threshold=settings.semantic_threshold,
        timeout_seconds=settings.embedding_timeout_seconds,
    )
