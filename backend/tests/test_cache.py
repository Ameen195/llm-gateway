"""The exact cache: what is reused, what never is, and for whom."""

import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cli import main as cli
from app.core.auth import clear_cache, create_key, find_key, set_cache
from app.core.redis import RedisLink
from app.providers.base import ChatRequest
from app.services import cache
from app.services.cache import canonical, keyed_hash, may_use_cache
from app.services.replies import ReplyBuilder, as_chunks, worth_keeping
from tests.conftest import REDIS_URL, Gateway, running_gateway
from tests.servers import TOOL_CALL, USAGE, chunk

BOTH = pytest.mark.parametrize("stream", [False, True])


def ask(model: str = "gemini/ok", content: Any = "one two three", **options: Any) -> dict[str, Any]:
    body = {"model": model, "messages": [{"role": "user", "content": content}]}
    return {**body, "temperature": 0, **options}


async def send(gateway: Gateway, body: dict[str, Any], header: str | None = None) -> httpx.Response:
    headers = {} if header is None else {"X-Gateway-Cache": header}
    async with gateway.http() as client:
        return await client.post("/v1/chat/completions", json=body, headers=headers)


def text_of(response: httpx.Response) -> str:
    if not response.headers["Content-Type"].startswith("text/event-stream"):
        content: str = response.json()["choices"][0]["message"]["content"]
        return content
    lines = [line for line in response.text.splitlines() if line.startswith("data: {")]
    events = [json.loads(line.removeprefix("data: ")) for line in lines]
    return "".join(e["choices"][0]["delta"].get("content") or "" for e in events if e["choices"])


# --- When, and under which key -------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "header", "allowed"),
    [
        ({"temperature": 0}, None, True),
        ({"temperature": 0.0}, None, True),
        ({}, None, False),  # Most apps. They may count on variety.
        ({"temperature": 0.7}, None, False),
        ({"temperature": None}, None, False),
        ({"temperature": False}, None, False),
        ({"temperature": "0"}, None, False),
        ({}, "on", True),
        ({"temperature": 1}, " ON ", True),
        ({"temperature": 0}, "off", False),
        ({"temperature": 0}, "maybe", True),
        ({"temperature": 0, "n": 1}, None, True),
        ({"temperature": 0, "n": 2}, "on", False),
        ({"temperature": 0, "tools": [TOOL_CALL]}, None, True),
        ({"temperature": 0, "tools": [{"type": "browser_search"}]}, "on", False),
    ],
)
def test_when_the_cache_is_used(options: dict[str, Any], header: str, allowed: bool) -> None:
    body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], **options}
    assert may_use_cache(ChatRequest.model_validate(body), header) is allowed


def key_of(body: dict[str, Any], salt: str = "s", project: int = 1) -> str:
    return keyed_hash(salt, "exact", project, canonical(ChatRequest.model_validate(body)))


@pytest.mark.parametrize(
    "changed",
    [
        ask("gemini/other"),
        ask(content="one two four"),
        ask(content="one two three "),
        ask(temperature=0.1),
        ask(max_tokens=5),
        ask(max_completion_tokens=5),
        ask(tools=[TOOL_CALL]),
        ask(response_format={"type": "json_object"}),
        ask(seed=1),
        ask(user="someone"),  # End users the app tells apart never see each other's replies.
        ask(an_option_nobody_knows=1),
        {**ask(), "messages": [{"role": "system", "content": "Be brief"}, *ask()["messages"]]},
        {**ask(), "messages": [{"role": "system", "content": "one two three"}]},
    ],
)
def test_anything_that_could_change_the_answer_changes_the_key(changed: dict[str, Any]) -> None:
    assert key_of(changed) != key_of(ask())


def test_what_does_not_change_the_key() -> None:
    same = key_of(ask())
    assert key_of(ask(stream=True)) == same
    assert key_of(ask(stream=False, stream_options={"include_usage": True})) == same
    assert key_of(dict(reversed(ask().items()))) == same


def test_projects_and_secrets_never_share_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    key = key_of(ask())
    assert key_of(ask(), project=2) != key
    assert key_of(ask(), salt="t") != key
    assert "one two three" not in key
    monkeypatch.setattr(cache, "KEY_VERSION", 2)
    assert key_of(ask()) != key


# --- Hits ----------------------------------------------------------------------------------


@pytest.mark.parametrize("first_streams", [False, True])
@BOTH
async def test_the_second_request_does_not_reach_the_provider(
    gateway: Gateway, first_streams: bool, stream: bool
) -> None:
    await gateway.cache()
    first = await send(gateway, ask(stream=first_streams))
    await gateway.logs()
    second = await send(gateway, ask(stream=stream))
    assert [first.headers["X-Cache"], second.headers["X-Cache"]] == ["MISS", "HIT"]
    assert text_of(first) == text_of(second) == ("Hello there")
    assert len(gateway.upstream.requests) == 1
    assert second.headers["X-Gateway-Model"] == "gemini/ok"
    assert second.headers["X-Gateway-Attempts"] == "0"

    miss, hit = await gateway.logs()
    assert (miss.cache_status, miss.saved_usd, miss.attempts) == ("miss", None, 1)
    assert miss.cost_usd == Decimal("0.000011")
    assert (hit.cache_status, hit.cost_usd, hit.attempts) == ("hit", 0, 0)
    assert hit.saved_usd == Decimal("0.000011")
    assert (hit.provider, hit.provider_model, hit.status) == ("gemini", "ok", "ok")
    assert (hit.prompt_tokens, hit.output_tokens, hit.tokens_estimated) == (0, 0, False)
    assert (hit.first_token_ms is not None) is stream


async def test_a_cached_reply_has_the_usual_format(gateway: Gateway) -> None:
    await gateway.cache()
    first = (await send(gateway, ask())).json()
    second = (await send(gateway, ask())).json()
    assert second["id"] != first["id"]
    for name in ("object", "model", "choices", "usage"):
        assert second[name] == first[name]

    async with gateway.sdk() as client:
        options: dict[str, Any] = {**ask(), "stream": True}
        plain = [c async for c in await client.chat.completions.create(**options)]
        options["stream_options"] = {"include_usage": True}
        with_usage = [c async for c in await client.chat.completions.create(**options)]
    assert len(gateway.upstream.requests) == 1
    assert plain[0].choices[0].delta.role == "assistant"
    assert plain[-1].choices[0].finish_reason == "stop"
    assert all(c.usage is None for c in plain)
    assert with_usage[-1].usage is not None
    assert with_usage[-1].usage.total_tokens == 5
    assert with_usage[-1].choices == []


@BOTH
async def test_tool_calls_survive_the_cache(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    body = ask("gemini/calls-tool", tools=[TOOL_CALL])
    await send(gateway, {**body, "stream": stream})
    await gateway.logs()
    hit = await send(gateway, body)
    assert hit.headers["X-Cache"] == "HIT"
    choice = hit.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"] == [{"id": "call_1", **TOOL_CALL}]
    async with gateway.sdk() as client:
        options: dict[str, Any] = {**body, "stream": True}
        chunks = [c async for c in await client.chat.completions.create(**options)]
    calls = chunks[0].choices[0].delta.tool_calls
    assert calls is not None
    assert calls[0].index == 0
    assert calls[0].function is not None
    assert calls[0].function.arguments == '{"q":1}'


async def test_the_header_decides_for_one_request(gateway: Gateway) -> None:
    await gateway.cache()
    ordinary = {name: value for name, value in ask().items() if name != "temperature"}
    assert "X-Cache" not in (await send(gateway, ordinary)).headers
    assert "X-Cache" not in (await send(gateway, ordinary)).headers
    assert (await send(gateway, ordinary, "on")).headers["X-Cache"] == "MISS"
    assert (await send(gateway, ordinary, "on")).headers["X-Cache"] == "HIT"
    assert "X-Cache" not in (await send(gateway, ordinary)).headers
    await send(gateway, ask())
    assert "X-Cache" not in (await send(gateway, ask(), "off")).headers


async def test_nothing_is_cached_unless_the_project_asked(gateway: Gateway) -> None:
    for header in (None, "on"):
        for _ in range(2):
            assert "X-Cache" not in (await send(gateway, ask(), header)).headers
    assert len(gateway.upstream.requests) == 4
    assert {row.cache_status for row in await gateway.logs()} == {None}


async def test_entries_expire(gateway: Gateway) -> None:
    await gateway.cache(hours=2)
    await send(gateway, ask())
    await gateway.logs()
    key = await find_key(gateway.app.state.engine, gateway.key)
    assert key is not None
    assert key.cache_secret is not None
    digest = key_of(ask(), key.cache_secret, key.project_id)
    ttl = await gateway.app.state.redis.ttl(f"cache:v1:{digest}")
    assert 7100 < ttl <= 7200


# --- Never cached --------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize(
    "model", ["500", "400", "empty", "hits-limit", "filtered", "long", "not-json"]
)
async def test_incomplete_and_failed_replies_are_not_kept(
    gateway: Gateway, model: str, stream: bool
) -> None:
    """`long` is complete, but larger than an entry may be."""
    await gateway.cache()
    await send(gateway, ask(f"gemini/{model}", stream=stream))
    await gateway.logs()
    calls = len(gateway.upstream.requests)
    second = await send(gateway, ask(f"gemini/{model}", stream=stream))
    assert second.headers.get("X-Cache") != "HIT"
    assert len(gateway.upstream.requests) > calls


@pytest.mark.parametrize("model", ["cut-off", "drops-connection", "error-event"])
async def test_broken_streams_are_not_kept(gateway: Gateway, model: str) -> None:
    await gateway.cache()
    for _ in range(2):
        response = await send(gateway, ask(f"gemini/{model}", stream=True))
        assert response.headers["X-Cache"] == "MISS"
        assert "error" in response.text
        await gateway.logs()
    assert len(gateway.upstream.requests) == 2


@BOTH
async def test_a_fallbacks_answer_is_not_kept(gateway: Gateway, stream: bool) -> None:
    await gateway.cache()
    await gateway.fall_back(ok=["groq/ok"])
    gateway.upstream.plan["ok"] = ["401"]
    first = await send(gateway, ask(stream=stream))
    assert (first.headers["X-Gateway-Model"], first.headers["X-Cache"]) == ("groq/ok", "MISS")
    await gateway.logs()
    # The model that was asked for works again, so the app must get its answer.
    second = await send(gateway, ask(stream=stream))
    assert (second.headers["X-Gateway-Model"], second.headers["X-Cache"]) == ("gemini/ok", "MISS")
    # Nor was it saved for those who ask the fallback model itself.
    third = await send(gateway, ask("groq/ok", stream=stream))
    assert third.headers["X-Cache"] == "MISS"


# --- For whom ------------------------------------------------------------------------------


async def test_projects_do_not_share_replies(gateway: Gateway) -> None:
    await gateway.cache()
    await send(gateway, ask())
    await gateway.logs()
    engine: AsyncEngine = gateway.app.state.engine
    name = f"other-{uuid.uuid4().hex}"
    gateway.key = await create_key(engine, name)
    await set_cache(engine, name, 3600)
    assert (await send(gateway, ask())).headers["X-Cache"] == "MISS"
    # Another key of the same project does share them.
    gateway.key = await create_key(engine, name)
    assert (await send(gateway, ask())).headers["X-Cache"] == "HIT"


async def test_turning_it_off_or_clearing_it_forgets_everything(gateway: Gateway) -> None:
    engine: AsyncEngine = gateway.app.state.engine
    name = f"cached-{uuid.uuid4().hex}"
    gateway.key = await create_key(engine, name)

    async def secret() -> str | None:
        key = await find_key(engine, gateway.key)
        assert key is not None
        return key.cache_secret

    await set_cache(engine, name, 3600)
    before = await secret()
    assert before
    await send(gateway, ask())
    await set_cache(engine, name, 7200)  # Only a longer life: nothing is forgotten.
    assert await secret() == before
    assert (await send(gateway, ask())).headers["X-Cache"] == "HIT"

    await clear_cache(engine, name)
    assert (await send(gateway, ask())).headers["X-Cache"] == "MISS"
    await set_cache(engine, name, None)
    assert "X-Cache" not in (await send(gateway, ask())).headers
    await set_cache(engine, name, 3600)
    assert (await send(gateway, ask())).headers["X-Cache"] == "MISS"


async def test_commands(
    gateway: Gateway, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    name = f"cache-cli-{uuid.uuid4().hex}"
    engine = gateway.app.state.engine
    gateway.key = await create_key(engine, name)

    async def settings() -> tuple[int | None, bool]:
        key = await find_key(engine, gateway.key)
        assert key is not None
        return key.cache_ttl_seconds, key.semantic_cache

    assert await settings() == (None, False)
    assert await cli(["set-cache", "--project", name, "on"]) == 0
    assert await settings() == (3600, False)
    assert await cli(["set-cache", "--project", name, "on", "--hours", "24", "--semantic"]) == 0
    assert await settings() == (86_400, True)
    assert await cli(["clear-cache", "--project", name]) == 0
    assert await settings() == (86_400, True)
    assert await cli(["set-cache", "--project", name, "off"]) == 0
    assert await settings() == (None, False)
    assert await cli(["set-cache", "--project", "nobody", "on"]) == 1
    assert await cli(["clear-cache", "--project", "nobody"]) == 1
    with pytest.raises(SystemExit):
        await cli(["set-cache", "--project", name, "on", "--hours", "169"])


# --- Limits and problems -------------------------------------------------------------------


async def test_redis_commands_for_each_request(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rate limit's script counts as 3 at Upstash. The cache adds 1 for a hit, 2 for a miss."""
    await gateway.cache()
    commands = 0
    run = RedisLink.run

    async def counted(self: RedisLink, command: Callable[[], Any]) -> Any:
        nonlocal commands
        commands += 1
        return await run(self, command)

    monkeypatch.setattr(RedisLink, "run", counted)
    await send(gateway, ask())
    await gateway.logs()
    assert commands == 3
    await send(gateway, ask())
    assert commands == 3 + 2
    await send(gateway, ask(), "off")
    assert commands == 3 + 2 + 1


async def test_redis_down_is_a_miss(migrated_database: str) -> None:
    down = SecretStr("redis://127.0.0.1:1/0")
    async with running_gateway(migrated_database, redis_url=down) as gateway:
        await gateway.cache()
        for _ in range(2):
            response = await send(gateway, ask())
            assert (response.status_code, response.headers["X-Cache"]) == (200, "MISS")


@pytest.mark.parametrize("damage", ["", "{", "[]", "null", '{"model":"m"}', '{"reply":{}}'])
async def test_a_damaged_entry_is_a_miss_and_is_replaced(gateway: Gateway, damage: str) -> None:
    await gateway.cache()
    key = await find_key(gateway.app.state.engine, gateway.key)
    assert key is not None
    assert key.cache_secret is not None
    digest = key_of(ask(), key.cache_secret, key.project_id)
    await gateway.app.state.redis.set(f"cache:v1:{digest}", damage, ex=60)
    assert (await send(gateway, ask())).headers["X-Cache"] == "MISS"
    await gateway.logs()
    assert (await send(gateway, ask())).headers["X-Cache"] == "HIT"


async def test_hits_are_free_but_count_towards_the_rate_limit(gateway: Gateway) -> None:
    await gateway.cache()
    body = ask(max_tokens=100)
    await send(gateway, body)
    await gateway.logs()
    await gateway.budget("0")  # Nothing left.
    assert (await send(gateway, ask(content="new", max_tokens=100))).status_code == 429
    assert (await send(gateway, body)).headers["X-Cache"] == "HIT"
    assert await gateway.totals() == (Decimal("0.000011"), 0)

    await gateway.change("api_keys", requests_per_minute=60)
    statuses = [(await send(gateway, body)).status_code for _ in range(14)]
    assert 429 in statuses


async def test_savings_use_the_price_of_the_model_that_answered(gateway: Gateway) -> None:
    """The mock with a made-up price: 3 words in at 100 and 3 out at 200 dollars per million."""
    await gateway.cache()
    for _ in range(3):
        await send(gateway, ask("mock/fake-price"))
        await gateway.logs()
    rows = await gateway.logs()
    assert [row.cost_usd for row in rows] == [Decimal("0.0009"), 0, 0]
    assert [row.saved_usd for row in rows] == [None, Decimal("0.0009"), Decimal("0.0009")]


# --- Converting ----------------------------------------------------------------------------


def test_a_rebuilt_stream_equals_the_whole_reply() -> None:
    builder = ReplyBuilder()
    parts = [chunk("Hel"), chunk("lo"), chunk(None)]
    parts[0]["choices"][0]["delta"] |= {"role": "assistant", "reasoning": "Thin"}
    parts[1]["choices"][0]["delta"] |= {"reasoning": "king", "extra_content": {"a": 1}}
    parts[0]["choices"][0]["logprobs"] = {"content": [1], "refusal": None}
    parts[1]["choices"][0]["logprobs"] = {"content": [2], "refusal": None}
    for part in [*parts, {**chunk(None), "choices": [], "usage": USAGE}]:
        builder.add(part)
    reply = builder.build()
    assert reply is not None
    assert reply["object"] == "chat.completion"
    assert reply["usage"] == USAGE
    [choice] = reply["choices"]
    assert choice["message"] == {
        "role": "assistant",
        "content": "Hello",
        "reasoning": "Thinking",
        "extra_content": {"a": 1},
    }
    assert choice["logprobs"] == {"content": [1, 2], "refusal": []}
    assert worth_keeping(reply)

    again = ReplyBuilder()
    for part in as_chunks(reply):
        again.add(part)
    assert again.build() == reply


def test_nothing_is_built_from_an_empty_stream() -> None:
    assert ReplyBuilder().build() is None
