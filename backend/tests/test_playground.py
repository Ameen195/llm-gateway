"""The admin's playground: real models without a gateway key, so its rules must hold on the server.

"gemini" and "groq" are local fakes here, as everywhere. They count what would have been real calls.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.admin.playground import BUDGET, LONGEST_QUESTION, LONGEST_REPLY, PLAYGROUND, PLAYGROUND_KEY
from app.admin.sessions import COOKIE
from app.core.auth import set_cache, set_fallbacks
from app.core.redis import RedisLink
from app.services.budget import set_budget
from app.services.rate_limit import RateLimiter
from tests.conftest import OWN_PAGE, Gateway, create_key, running_gateway
from tests.test_admin_login import expire


class OwnLimiter(RateLimiter):
    def __init__(self, link: RedisLink) -> None:
        super().__init__(link)
        self._own = uuid.uuid4().hex

    async def take(self, key: str, per_minute: int) -> float:
        return await super().take(f"{self._own}:{key}", per_minute)


@pytest.fixture
async def gateway(private_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(private_database) as running:
        # Every playground has the same key prefix, and all tests share one Redis.
        running.app.state.rate_limiter = OwnLimiter(running.app.state.redis_link)
        yield running


async def play(
    gateway: Gateway, model: str = "gemini/ok", message: str = "Hello", expect: int = 200
) -> Any:
    body = {"model": model, "message": message}
    return await gateway.admin("POST", "/playground", body, expect=expect)


async def rows(gateway: Gateway, query: str) -> list[Any]:
    async with gateway.app.state.engine.connect() as connection:
        return list(await connection.execute(text(query)))


async def spend(gateway: Gateway, dollars: Decimal) -> None:
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO budget_months (project_id, month, spent_usd, reserved_usd)"
                " SELECT id, date_trunc('month', now() AT TIME ZONE 'UTC'), :spent, 0"
                " FROM projects WHERE name = :name ON CONFLICT (project_id, month)"
                " DO UPDATE SET spent_usd = :spent, reserved_usd = 0"
            ),
            {"spent": dollars, "name": PLAYGROUND},
        )


# --- Who can use it ------------------------------------------------------------------------------


async def test_real_models_are_refused_without_a_session(gateway: Gateway) -> None:
    """Sent straight to the server, so it does not matter what the page would allow."""
    evals_key = await create_key(gateway.app.state.engine, f"p-{uuid.uuid4().hex}", evals=True)
    ended, expired = await gateway.log_in(), await gateway.log_in()
    works = await gateway.log_in()
    async with httpx.AsyncClient(base_url=gateway.url) as client:

        async def attempt(model: str, headers: dict[str, str]) -> httpx.Response:
            body = {"model": model, "message": "Hello"}
            return await client.post("/admin/playground", json=body, headers=headers)

        cookie = {"Cookie": f"{COOKIE}={ended}", **OWN_PAGE}
        assert (await client.post("/admin/logout", headers=cookie)).status_code == 204
        await expire(gateway, expired)
        strangers: dict[str, dict[str, str]] = {
            "visitor": {},
            "gateway key": {"Authorization": f"Bearer {gateway.key}"},
            "key for evaluations": {"Authorization": f"Bearer {evals_key}"},
            "gateway key as a session": {"Cookie": f"{COOKIE}={gateway.key}"},
            "ended session": {"Cookie": f"{COOKIE}={ended}"},
            "expired session": {"Cookie": f"{COOKIE}={expired}"},
            "changed session": {"Cookie": f"{COOKIE}={works}x"},
            "session as a key": {"Authorization": f"Bearer {works}"},
        }
        for model in ("gemini/ok", "groq/ok", "mock/echo"):
            for who, headers in strangers.items():
                response = await attempt(model, {**headers, **OWN_PAGE})
                assert response.status_code == 401, f"{who}: {model}"
                assert response.json()["error"]["code"] == "login_required"
            # The right session, but sent by a page of another site.
            for site in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.test"}, {}):
                response = await attempt(model, {"Cookie": f"{COOKIE}={works}", **site})
                assert response.status_code == 403

        assert gateway.upstream.requests == []  # No provider was called, not even once.
        assert await rows(gateway, "SELECT id FROM request_logs") == []

        # The same request does get in with a session, or this would prove nothing.
        response = await attempt("gemini/ok", {"Cookie": f"{COOKIE}={works}", **OWN_PAGE})
        assert response.status_code == 200
        assert len(gateway.upstream.requests) == 1


async def test_its_row_among_the_keys_opens_nothing(gateway: Gateway) -> None:
    await play(gateway)
    [stored] = await rows(gateway, "SELECT * FROM api_keys WHERE prefix = 'playground'")
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        for key in (PLAYGROUND_KEY, stored.key_hash, f"gw_{stored.key_hash[:43]}"):
            headers = {"Authorization": f"Bearer {key}"}
            assert (await client.get("/v1/models", headers=headers)).status_code == 401


# --- What it sends, and to whom ------------------------------------------------------------------


async def test_a_question_and_its_answer(gateway: Gateway) -> None:
    found = await play(gateway, message="  How are you?\n")
    assert (found["answer"], found["cut_off"], found["problem"]) == ("Hello there", False, None)
    [sent] = gateway.upstream.requests
    assert sent == {
        "model": "ok",
        "messages": [{"role": "user", "content": "  How are you?\n"}],
        "max_tokens": LONGEST_REPLY,
    }
    request = found["request"]
    assert (request["project"], request["key_prefix"]) == (PLAYGROUND, PLAYGROUND_KEY)
    assert (request["cost_usd"], request["status"]) == ("0.000011000000", "ok")
    # It is the same request as in the list, with its cost.
    assert await gateway.admin("GET", f"/requests/{request['id']}") == request


async def test_a_reply_has_a_longest_length(gateway: Gateway) -> None:
    found = await play(gateway, "mock/echo", "a " * (LONGEST_REPLY + 1))
    assert found["cut_off"] is True
    assert len(found["answer"].split()) == LONGEST_REPLY
    assert (await play(gateway, "gemini/hits-limit"))["cut_off"] is True


@pytest.mark.parametrize(
    "body",
    [
        {"model": "gemini/ok", "message": "Hello", "max_tokens": 100_000},
        {"model": "gemini/ok", "message": "Hello", "fallbacks": ["groq/ok"]},
        {"model": "gemini/ok", "message": "x" * (LONGEST_QUESTION + 1)},
        {"model": "gemini/ok", "message": " \n"},
        {"model": "gemini/ok"},
    ],
)
async def test_the_page_cannot_change_the_rules(gateway: Gateway, body: Any) -> None:
    await gateway.admin("POST", "/playground", body, expect=400)
    assert gateway.upstream.requests == []


async def test_only_the_model_that_was_picked_gets_the_text(gateway: Gateway) -> None:
    """The page says who receives it. Nothing that is set elsewhere may add to that."""
    await play(gateway, "mock/echo")
    engine = gateway.app.state.engine
    await set_fallbacks(engine, PLAYGROUND, {"gemini/500": ["groq/ok"], "gemini/ok": ["groq/ok"]})
    await set_cache(engine, PLAYGROUND, 3600)

    found = await play(gateway, "gemini/500")
    assert (found["answer"], found["problem"]) == ("", "gemini is unavailable.")
    calls = [(a["model"], a["status"]) for a in found["request"]["attempts"]]
    assert calls == [("gemini/500", "error")] * 2  # The usual second try, and then no other model.
    assert [sent["model"] for sent in gateway.upstream.requests] == ["500", "500"]

    for _ in range(2):  # The same question twice is asked twice.
        assert (await play(gateway))["request"]["cache_status"] is None
    assert len(gateway.upstream.requests) == 4


async def test_a_model_that_does_not_exist(gateway: Gateway) -> None:
    answer = await play(gateway, "gemini/nope", expect=404)
    assert answer["error"]["code"] == "model_not_found"


async def test_leaving_the_page_stops_the_call(gateway: Gateway) -> None:
    session = await gateway.log_in()
    async with httpx.AsyncClient(base_url=gateway.url, timeout=0.5) as client:
        with pytest.raises(httpx.ReadTimeout):
            await client.post(
                "/admin/playground",
                json={"model": "gemini/silent", "message": "Hello"},
                headers={"Cookie": f"{COOKIE}={session}", **OWN_PAGE},
            )
    async with asyncio.timeout(3):
        await gateway.upstream.stream_closed.wait()
        await gateway.app.state.log_writer.settled()
    [row] = await rows(gateway, "SELECT status FROM request_logs")
    assert row.status == "cancelled"


async def test_the_text_is_not_kept(
    gateway: Gateway, read_logs: Callable[[], list[dict[str, Any]]]
) -> None:
    found = await play(gateway, "mock/echo", "a very private question")
    assert found["request"]["text"] is None
    assert "very private" not in json.dumps(read_logs())
    assert await rows(gateway, "SELECT * FROM request_texts") == []
    assert (await gateway.admin("GET", "/playground"))["saves_text"] is False

    body = {"saves_text": True, "confirmed": True}
    await gateway.admin("PATCH", f"/projects/{PLAYGROUND}", body, expect=204)
    assert (await gateway.admin("GET", "/playground"))["saves_text"] is True
    found = await play(gateway, "mock/echo", "another question")
    assert found["request"]["text"]["prompt"] == "user: another question"


# --- What it may spend ---------------------------------------------------------------------------


async def test_it_has_a_project_and_a_budget_of_its_own(gateway: Gateway) -> None:
    before = await gateway.admin("GET", "/playground")
    assert Decimal(before["monthly_budget_usd"]) == BUDGET == Decimal("0.50")
    assert before["spent_usd"] == "0"
    # Looking creates nothing.
    assert await rows(gateway, f"SELECT id FROM projects WHERE name = '{PLAYGROUND}'") == []

    # Both sides of the very first question arrive together.
    await asyncio.gather(play(gateway, "gemini/ok"), play(gateway, "groq/ok"))
    [project] = [p for p in await gateway.admin("GET", "/projects") if p["playground"]]
    assert (project["name"], Decimal(project["monthly_budget_usd"])) == (PLAYGROUND, BUDGET)
    assert [key["prefix"] for key in project["keys"]] == [PLAYGROUND_KEY]
    after = await gateway.admin("GET", "/playground")
    assert Decimal(after["spent_usd"]) == Decimal("0.000022")


async def test_nothing_is_called_once_the_budget_is_used_up(gateway: Gateway) -> None:
    await play(gateway)
    await spend(gateway, BUDGET)
    answer = await play(gateway, "groq/ok", expect=429)
    assert answer["error"]["code"] == "budget_exceeded"
    assert len(gateway.upstream.requests) == 1

    # The command line can remove any budget. The playground still has one.
    await set_budget(gateway.app.state.engine, PLAYGROUND, None)
    assert Decimal((await gateway.admin("GET", "/playground"))["monthly_budget_usd"]) == BUDGET
    await play(gateway, "groq/ok", expect=429)
    assert len(gateway.upstream.requests) == 1

    # Another amount is the admin's own choice.
    change = {"monthly_budget_usd": "1"}
    await gateway.admin("PATCH", f"/projects/{PLAYGROUND}", change, expect=204)
    await play(gateway, "groq/ok")


async def test_questions_that_arrive_together_cannot_overspend(gateway: Gateway) -> None:
    await play(gateway)
    # One call may cost up to 1,000 tokens at $4 a million, plus the question.
    await spend(gateway, BUDGET - Decimal("0.0095"))
    before = len(gateway.upstream.requests)
    session = await gateway.log_in()
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        responses = await asyncio.gather(
            *(
                client.post(
                    "/admin/playground",
                    json={"model": "gemini/unique", "message": "Hello"},
                    headers={"Cookie": f"{COOKIE}={session}", **OWN_PAGE},
                )
                for _ in range(6)
            )
        )
    codes = sorted(response.status_code for response in responses)
    assert codes == [200, 200, 429, 429, 429, 429]
    assert len(gateway.upstream.requests) - before == 2


async def test_its_requests_are_limited_too(gateway: Gateway) -> None:
    await play(gateway, "mock/echo")
    await gateway.admin("PATCH", f"/keys/{PLAYGROUND_KEY}", {"requests_per_minute": 1}, expect=204)
    answer = await play(gateway, expect=429)
    assert answer["error"]["code"] == "rate_limit_exceeded"
    assert gateway.upstream.requests == []


async def test_what_cannot_be_changed_in_settings(gateway: Gateway) -> None:
    await play(gateway, "mock/echo")
    for change in (
        {"monthly_budget_usd": None},
        {"monthly_budget_usd": None, "confirmed": True},
        {"fallbacks": [{"model": "gemini/ok", "then": ["groq/ok"]}]},
        {"cache_hours": 1},
    ):
        answer = await gateway.admin("PATCH", f"/projects/{PLAYGROUND}", change, expect=400)
        assert answer["error"]["code"] == "not_possible"
    # No app may spend its budget, and there is no key to revoke.
    await gateway.admin("POST", "/keys", {"project": f" {PLAYGROUND} "}, expect=400)
    revoke = {"confirmed": True}
    await gateway.admin("POST", f"/keys/{PLAYGROUND_KEY}/revoke", revoke, expect=400)


# --- What it offers ------------------------------------------------------------------------------


async def test_every_model_says_who_receives_the_text(gateway: Gateway) -> None:
    models = (await gateway.admin("GET", "/playground"))["models"]
    sent_to = {each["model"]: each["sent_to"] for each in models}
    assert (sent_to["gemini/ok"], sent_to["groq/ok"]) == ("Google", "Groq")
    assert sent_to["mock/echo"] is None
    assert not {"mock/judge", "mock/triage"} & set(sent_to)
    # Only the mock may be without a receiver, whatever provider is added later.
    assert {model.split("/")[0] for model, receiver in sent_to.items() if receiver is None} == {
        "mock"
    }
    assert models[-1]["model"].startswith("mock/")  # After the real ones.


async def test_a_provider_without_a_key_is_not_offered(private_database: str) -> None:
    async with running_gateway(private_database, groq_api_key=None) as gateway:
        models = (await gateway.admin("GET", "/playground"))["models"]
        assert {each["sent_to"] for each in models} == {"Google", None}
        await play(gateway, "groq/ok", expect=404)
