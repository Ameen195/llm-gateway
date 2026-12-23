"""The semantic cache, with a mock embedding model in which shared words mean similarity."""

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import clear_cache, create_key, find_key, set_cache
from app.providers.base import ChatRequest
from app.providers.embeddings import MockEmbedder
from app.services.cache import CachedReply
from app.services.semantic import SemanticCache, semantic_question
from app.services.usage import TokenUsage
from tests.conftest import GEMINI_KEY, Gateway, running_gateway
from tests.test_cache import ask, send, text_of
from tests.test_request_logging import places_containing

QUESTION = "What is the capital of Norway?"
REWORDED = "Tell me the capital of Norway please"


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    # The mock embeddings of reworded questions are less alike than real ones.
    async with running_gateway(migrated_database, semantic_threshold=0.5) as running:
        await running.cache(semantic=True)
        yield running


async def asked(gateway: Gateway, question: Any, **options: Any) -> str:
    """Ask, wait until the answer has been saved, and return what X-Cache says."""
    response = await send(gateway, ask(content=question, **options))
    assert response.status_code == 200
    await settled(gateway)
    return str(response.headers["X-Cache"])


async def settled(gateway: Gateway) -> None:
    async with asyncio.timeout(5):
        while gateway.app.state.shared_calls._calls:
            await asyncio.sleep(0.01)
    await gateway.logs()


async def entries(gateway: Gateway) -> int:
    query = text(
        "SELECT count(*) FROM semantic_entries JOIN api_keys USING (project_id)"
        " WHERE prefix = :prefix"
    )
    async with gateway.app.state.engine.connect() as connection:
        count: int = await connection.scalar(query, {"prefix": gateway.key[:11]})
    return count


# --- Matching ------------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_a_reworded_question_gets_the_earlier_answer(gateway: Gateway, stream: bool) -> None:
    assert await asked(gateway, QUESTION) == "MISS"
    response = await send(gateway, ask(content=REWORDED, stream=stream))
    assert response.headers["X-Cache"] == "SEMANTIC"
    assert response.headers["X-Gateway-Model"] == "gemini/ok"
    assert text_of(response) == "Hello there"
    assert len(gateway.upstream.requests) == 1

    _, row = await gateway.logs()
    assert (row.cache_status, row.attempts, row.status) == ("semantic", 0, "ok")
    assert (row.cost_usd, row.saved_usd) == (0, Decimal("0.000011"))  # The mock is free.
    attempts = await gateway.attempts()
    assert [(a.kind, a.provider, a.status) for a in attempts] == [
        ("embedding", "mock", "ok"),
        ("chat", "gemini", "ok"),
        ("embedding", "mock", "ok"),
    ]


@pytest.mark.parametrize(
    "other",
    [
        "What is the capital of Sweden?",
        "What is not the capital of Norway?",
        "What is the 2nd capital of Norway?",
        "What was the capital of Norway in May?",
        "Where is the capital of Norway?",
        "What was the capital of Norway?",
        "What is my capital of Norway?",
        "What is the capital for Norway?",
        "Is Norway the capital of what?",
    ],
)
async def test_a_different_question_does_not(gateway: Gateway, other: str) -> None:
    await asked(gateway, QUESTION)
    assert await asked(gateway, other) == "MISS"
    assert len(gateway.upstream.requests) == 2


async def test_similar_facts_are_not_enough_without_similar_embeddings(gateway: Gateway) -> None:
    gateway.app.state.semantic_cache._threshold = 0.99
    await asked(gateway, QUESTION)
    assert await asked(gateway, REWORDED) == "MISS"


def body_with(*earlier: dict[str, str], question: str = QUESTION, **options: Any) -> dict[str, Any]:
    messages = [*earlier, {"role": "user", "content": question}]
    return {**ask(**options), "messages": messages}


SYSTEM = {"role": "system", "content": "Answer in French."}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (body_with(), body_with(SYSTEM, question=REWORDED)),
        (
            body_with(SYSTEM),
            body_with({"role": "system", "content": "Answer in Dutch."}, question=REWORDED),
        ),
        (
            body_with({"role": "user", "content": "I mean the state"}),
            body_with({"role": "user", "content": "I mean the dish"}, question=REWORDED),
        ),
        (body_with(), body_with(question=REWORDED, model="groq/ok")),
        (body_with(), body_with(question=REWORDED, max_tokens=5)),
        (body_with(), body_with(question=REWORDED, response_format={"type": "json_object"})),
        (body_with(), body_with(question=REWORDED, user="someone-else")),
    ],
)
async def test_everything_but_the_question_must_be_identical(
    gateway: Gateway, first: dict[str, Any], second: dict[str, Any]
) -> None:
    for body in (first, second):
        assert (await send(gateway, body)).headers["X-Cache"] == "MISS"
        await settled(gateway)
    again = {**first, "messages": [*first["messages"][:-1], second["messages"][-1]]}
    assert (await send(gateway, again)).headers["X-Cache"] == "SEMANTIC"


@pytest.mark.parametrize(
    "question",
    [
        "What is the current capital of Norway?",
        "What is the latest capital of Norway?",
        "What is the capital of Norway today?",
        "What is the capital of Norway now?",
        "Cuál es la capital de Noruega",
        [{"type": "text", "text": QUESTION}],
        [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}],
        "x" * 501,
    ],
)
async def test_unsafe_questions_are_never_embedded(gateway: Gateway, question: Any) -> None:
    for _ in range(2):
        await asked(gateway, question)
    assert {attempt.kind for attempt in await gateway.attempts()} == {"chat"}
    assert await entries(gateway) == 0


async def test_projects_do_not_share_similar_questions(gateway: Gateway) -> None:
    await asked(gateway, QUESTION)
    engine: AsyncEngine = gateway.app.state.engine
    name = f"other-{uuid.uuid4().hex}"
    gateway.key = await create_key(engine, name)
    await set_cache(engine, name, 3600, semantic=True)
    assert await asked(gateway, REWORDED) == "MISS"


async def test_it_needs_its_own_opt_in(gateway: Gateway) -> None:
    await gateway.cache(semantic=False)
    await asked(gateway, QUESTION)
    assert await asked(gateway, REWORDED) == "MISS"
    assert await entries(gateway) == 0
    assert {attempt.kind for attempt in await gateway.attempts()} == {"chat"}


async def test_different_embedding_models_are_never_compared(gateway: Gateway) -> None:
    await asked(gateway, QUESTION)
    embedder = MockEmbedder()
    embedder.model = "embedding-2"  # The same size, and here even the same numbers.
    gateway.app.state.semantic_cache._embedder = embedder
    assert await asked(gateway, REWORDED) == "MISS"
    async with gateway.app.state.engine.connect() as connection:
        models = await connection.scalars(
            text(
                "SELECT embedding_model FROM semantic_entries JOIN api_keys USING (project_id)"
                " WHERE prefix = :prefix ORDER BY 1"
            ),
            {"prefix": gateway.key[:11]},
        )
        assert list(models) == ["embedding", "embedding-2"]


# --- Forgetting ----------------------------------------------------------------------------


async def named_project(gateway: Gateway) -> tuple[AsyncEngine, str]:
    engine: AsyncEngine = gateway.app.state.engine
    name = f"semantic-{uuid.uuid4().hex}"
    gateway.key = await create_key(engine, name)
    await set_cache(engine, name, 3600, semantic=True)
    return engine, name


@pytest.mark.parametrize("how", ["off", "clear", "exact only"])
async def test_turning_it_off_or_clearing_it_deletes_the_rows(gateway: Gateway, how: str) -> None:
    engine, name = await named_project(gateway)
    await asked(gateway, QUESTION)
    assert await entries(gateway) == 1
    if how == "clear":
        await clear_cache(engine, name)
    else:
        await set_cache(engine, name, None if how == "off" else 3600)
    assert await entries(gateway) == 0
    await set_cache(engine, name, 3600, semantic=True)
    assert await asked(gateway, REWORDED) == "MISS"


@pytest.mark.parametrize("how", ["off", "clear", "exact only"])
async def test_a_request_that_ends_afterwards_saves_nothing(gateway: Gateway, how: str) -> None:
    engine, name = await named_project(gateway)
    request = asyncio.create_task(send(gateway, ask("gemini/unique", QUESTION)))
    await gateway.upstream.wait_for_requests(1)
    if how == "clear":
        await clear_cache(engine, name)
    else:
        await set_cache(engine, name, None if how == "off" else 3600)
    assert (await request).status_code == 200
    await settled(gateway)
    assert await entries(gateway) == 0


async def test_saving_and_clearing_at_the_same_moment_leaves_nothing(gateway: Gateway) -> None:
    engine, name = await named_project(gateway)
    semantic: SemanticCache = gateway.app.state.semantic_cache
    vector = (await MockEmbedder().embed(QUESTION)).vector
    reply = (await send(gateway, ask())).json()
    await settled(gateway)

    async def save() -> None:
        key = await find_key(engine, gateway.key)
        assert key is not None
        question = semantic_question(ChatRequest.model_validate(ask(content=QUESTION)), key)
        assert question is not None
        await semantic.save(question, vector, CachedReply("m", reply, TokenUsage(1, 1)), 3600)

    for _ in range(15):
        await asyncio.gather(*(save() for _ in range(5)), clear_cache(engine, name))
        # What is left was saved with the new secret, after the clearing.
        key = await find_key(engine, gateway.key)
        assert key is not None
        current = semantic_question(ChatRequest.model_validate(ask(content=QUESTION)), key)
        assert current is not None
        async with engine.connect() as connection:
            stale = await connection.scalar(
                text(
                    "SELECT count(*) FROM semantic_entries"
                    " WHERE project_id = :project AND context <> :context"
                ),
                {"project": key.project_id, "context": current.context},
            )
        assert stale == 0


async def expire(gateway: Gateway) -> None:
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE semantic_entries SET expires_at = now() - '1s'::interval")
        )


async def test_expired_entries_are_ignored_and_deleted_by_the_next_save(
    private_database: str,
) -> None:
    async with running_gateway(private_database, semantic_threshold=0.5) as gateway:
        await gateway.cache(semantic=True)
        # Not the daily clean-up: this is about the lookup, and the next save.
        gateway.app.state.log_writer._next_clean_up_check = float("inf")
        await asked(gateway, QUESTION)
        await expire(gateway)
        assert await entries(gateway) == 1
        assert await asked(gateway, REWORDED) == "MISS"
        assert await entries(gateway) == 1  # The new one. The old one has gone.


async def test_the_daily_clean_up_deletes_expired_entries_of_idle_projects(
    private_database: str,
) -> None:
    async with running_gateway(private_database, semantic_threshold=0.5) as gateway:
        await gateway.cache(semantic=True)
        await asked(gateway, QUESTION)
        await expire(gateway)
        async with gateway.app.state.engine.begin() as connection:
            await connection.execute(text("DELETE FROM maintenance_runs"))
        gateway.app.state.log_writer._next_clean_up_check = float("-inf")
        idle, gateway.key = gateway.key, await create_key(gateway.app.state.engine, "busy")
        await send(gateway, ask("mock/echo"))
        await gateway.logs()
        await asyncio.sleep(0.2)
        gateway.key = idle
        assert await entries(gateway) == 0


async def test_neither_the_question_nor_guessable_hashes_are_stored(private_database: str) -> None:
    async with running_gateway(private_database, semantic_threshold=0.5) as gateway:
        await gateway.cache(semantic=True)
        await asked(gateway, "What is the capital of Zubrowka in 1932?")
        engine = gateway.app.state.engine
        assert await entries(gateway) == 1
        for word in ("zubrowka", "Zubrowka", "1932"):
            assert await places_containing(engine, word) == []
        key = await find_key(engine, gateway.key)
        assert key is not None
        async with engine.connect() as connection:
            row = (
                await connection.execute(text("SELECT context, wording FROM semantic_entries"))
            ).one()
        wording = ["what", "is", "the", "capital", "of", "Zubrowka", "in", "1932"]
        for separator in ("\n", " ", ""):
            guess = hashlib.sha256(separator.join(wording).encode()).hexdigest()
            assert guess not in row


# --- What it costs, and when it fails --------------------------------------------------------


@pytest.fixture
async def gemini(migrated_database: str) -> AsyncIterator[Gateway]:
    """With the real Gemini adapter, against the fake provider."""
    async with running_gateway(
        migrated_database,
        semantic_threshold=0.5,
        embeddings="gemini",
        embedding_timeout_seconds=0.3,
    ) as running:
        await running.cache(semantic=True)
        yield running


async def test_the_request_google_gets(gemini: Gateway) -> None:
    await asked(gemini, QUESTION)
    assert gemini.upstream.embedded == [
        {
            "model": "models/test-embedding",
            "content": {
                "parts": [{"text": f"task: sentence similarity | query: {QUESTION}"}],
            },
            "outputDimensionality": 768,
        }
    ]
    assert gemini.upstream.embedding_keys == [GEMINI_KEY]


async def test_embeddings_are_logged_and_count_towards_the_budget(gemini: Gateway) -> None:
    await gemini.budget("5")
    await asked(gemini, QUESTION, max_tokens=100)
    assert await asked(gemini, REWORDED, max_tokens=100) == "SEMANTIC"
    first, second = await gemini.logs()
    # 12 embedding tokens at 1.00 per million, and the usual 0.000011 for the answer.
    assert (first.cost_usd, second.cost_usd) == (Decimal("0.000023"), Decimal("0.000012"))
    assert (first.prompt_tokens, second.prompt_tokens) == (3, 0)  # Those of the answer only.
    assert (first.attempts, second.attempts) == (1, 0)
    assert second.saved_usd == Decimal("0.000011")
    assert await gemini.totals() == (Decimal("0.000035"), 0)


async def test_no_embedding_without_a_budget_for_it(gemini: Gateway) -> None:
    await gemini.budget("0")
    response = await send(gemini, ask(content=QUESTION, max_tokens=100))
    assert response.status_code == 429
    assert gemini.upstream.embedded == []


@pytest.mark.parametrize(
    ("problem", "cost"),
    [("fails", "0"), ("hangs", "0.000018"), ("wrong-size", "0.000018")],
)
async def test_a_failed_embedding_is_only_a_miss(gemini: Gateway, problem: str, cost: str) -> None:
    gemini.upstream.embedding = problem
    started = time.perf_counter()
    assert await asked(gemini, QUESTION) == "MISS"
    assert time.perf_counter() - started < 1.5
    embedding, chat = await gemini.attempts()
    assert (embedding.status, embedding.error_code) == ("error", "embedding_failed")
    # 30 bytes are 8 tokens, and 10 for the prefix. A refused call was not billed.
    assert embedding.cost_usd == Decimal(cost)
    assert chat.status == "ok"
    assert await entries(gemini) == 0
    assert await asked(gemini, QUESTION) == "HIT"  # The exact cache does not need it.


async def test_broken_embeddings_are_not_tried_every_time(gemini: Gateway) -> None:
    gemini.upstream.embedding = "hangs"
    names = ["Norway", "Sweden", "Denmark", "Finland", "Iceland", "Estonia", "Latvia", "Poland"]
    for name in names:
        await asked(gemini, f"What is the capital of {name}?")
    assert len(gemini.upstream.embedded) == 5


async def test_without_a_gemini_key_only_the_exact_cache_works(migrated_database: str) -> None:
    async with running_gateway(
        migrated_database, gemini_api_key=None, embeddings="gemini"
    ) as gateway:
        await gateway.cache(semantic=True)
        for expected in ("MISS", "HIT"):
            assert await asked(gateway, QUESTION, model="groq/ok") == expected
        assert gateway.upstream.embedded == []


async def test_a_broken_database_lookup_is_only_a_miss(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asked(gateway, QUESTION)
    monkeypatch.setattr(CachedReply, "decode", lambda _: 1 / 0)
    assert await asked(gateway, REWORDED) == "MISS"


async def test_identical_reworded_questions_share_one_embedding(gemini: Gateway) -> None:
    async with gemini.http() as client:
        body = ask("gemini/unique", QUESTION)
        responses: list[httpx.Response] = await asyncio.gather(
            *(client.post("/v1/chat/completions", json=body) for _ in range(5))
        )
    assert {text_of(response) for response in responses} == {"Answer 1"}
    assert len(gemini.upstream.embedded) == 1
