"""What the admin can change in the dashboard, and what has to be confirmed first."""

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from app.core.auth import create_key
from tests.conftest import Gateway, running_gateway
from tests.test_request_logging import ask, send


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        yield running


async def project_of(gateway: Gateway) -> dict[str, Any]:
    projects = await gateway.admin("GET", "/projects")
    [found] = [p for p in projects if gateway.key[:11] in [key["prefix"] for key in p["keys"]]]
    return dict(found)


async def change(gateway: Gateway, body: Any, expect: int = 204) -> Any:
    name = (await project_of(gateway))["name"]
    return await gateway.admin("PATCH", f"/projects/{name}", body, expect=expect)


# --- Budgets -------------------------------------------------------------------------------------


async def test_a_budget_below_what_is_spent_has_to_be_confirmed(gateway: Gateway) -> None:
    await change(gateway, {"monthly_budget_usd": "5"})  # Nothing is spent, so nothing to confirm.
    assert (await send(gateway, ask("gemini/ok", max_tokens=10))).status_code == 200
    await gateway.logs()

    answer = await change(gateway, {"monthly_budget_usd": "0.00001"}, expect=409)
    assert answer["error"]["code"] == "needs_confirmation"
    message = answer["error"]["message"]
    assert "already spent $0.000011 this month, and the new budget is $0.00001." in message
    assert "are refused at once" in message
    assert "Answers from the cache still work." in message
    assert Decimal((await project_of(gateway))["monthly_budget_usd"]) == 5  # Not changed yet.

    await change(gateway, {"monthly_budget_usd": "0.00001", "confirmed": True})
    assert (await send(gateway, ask("gemini/ok", max_tokens=10))).status_code == 429

    await change(gateway, {"monthly_budget_usd": "1"})  # Raising it breaks nothing.
    assert (await send(gateway, ask("gemini/ok", max_tokens=10))).status_code == 200


async def test_removing_a_budget_has_to_be_confirmed(gateway: Gateway) -> None:
    await change(gateway, {"monthly_budget_usd": None})  # There is none, so nothing to confirm.
    await change(gateway, {"monthly_budget_usd": "2.50"})
    assert (await send(gateway, ask("gemini/ok", max_tokens=10))).status_code == 200
    await gateway.logs()

    answer = await change(gateway, {"monthly_budget_usd": None}, expect=409)
    assert answer["error"]["code"] == "needs_confirmation"
    message = answer["error"]["message"]
    assert "may spend $2.5 a month now, and has spent $0.000011 of it." in message
    assert "Without a budget its spending has no limit" in message
    assert Decimal((await project_of(gateway))["monthly_budget_usd"]) == Decimal("2.5")

    await change(gateway, {"monthly_budget_usd": None, "confirmed": True})
    assert (await project_of(gateway))["monthly_budget_usd"] is None


async def test_a_budget_of_nothing_has_to_be_confirmed_as_well(gateway: Gateway) -> None:
    answer = await change(gateway, {"monthly_budget_usd": 0}, expect=409)
    assert "leaves" in answer["error"]["message"]


# --- Keys ----------------------------------------------------------------------------------------


async def test_revoking_a_key_has_to_be_confirmed(gateway: Gateway) -> None:
    await send(gateway, ask("gemini/ok"))
    await gateway.logs()
    prefix = gateway.key[:11]
    answer = await gateway.admin("POST", f"/keys/{prefix}/revoke", {}, expect=409)
    assert answer["error"]["code"] == "needs_confirmation"
    message = answer["error"]["message"]
    assert f"Every app that uses {prefix} is refused from its next request on." in message
    assert "It made 1 request in the last 24 hours." in message
    assert "cannot be undone" in message
    assert "Evaluations" not in message
    assert (await send(gateway, ask("gemini/ok"))).status_code == 200  # It still works.

    await gateway.admin("POST", f"/keys/{prefix}/revoke", {"confirmed": True}, expect=204)
    assert (await send(gateway, ask("gemini/ok"))).status_code == 401
    for confirmed in (False, True):
        await gateway.admin("POST", f"/keys/{prefix}/revoke", {"confirmed": confirmed}, expect=404)


async def test_revoking_says_when_evaluations_stop(gateway: Gateway) -> None:
    key = await create_key(gateway.app.state.engine, f"p-{uuid.uuid4().hex}", evals=True)
    answer = await gateway.admin("POST", f"/keys/{key[:11]}/revoke", {}, expect=409)
    assert "It made no requests in the last 24 hours." in answer["error"]["message"]
    assert "Evaluations that it started stop as well." in answer["error"]["message"]


async def test_a_new_key_is_shown_once(gateway: Gateway) -> None:
    name = f"new {uuid.uuid4().hex} ä/?"
    made = await gateway.admin(
        "POST", "/keys", {"project": f"  {name} ", "requests_per_minute": 7}, expect=201
    )
    projects = await gateway.admin("GET", "/projects")
    [project] = [p for p in projects if p["name"] == name]
    [key] = project["keys"]
    assert key["prefix"] == made["key"][:11]
    assert (key["requests_per_minute"], key["evals"], key["recent_requests"]) == (7, False, 0)
    assert made["key"] not in str(projects)

    gateway.key = made["key"]
    assert (await send(gateway, ask("gemini/ok"))).status_code == 200
    await gateway.logs()
    assert (await project_of(gateway))["keys"][0]["recent_requests"] == 1


async def test_the_limits_of_a_key(gateway: Gateway) -> None:
    prefix = gateway.key[:11]
    await gateway.admin("PATCH", f"/keys/{prefix}", {"requests_per_minute": 1}, expect=204)
    await gateway.admin("PATCH", f"/keys/{prefix}", {"evals": True}, expect=204)
    [key] = (await project_of(gateway))["keys"]
    assert (key["requests_per_minute"], key["evals"]) == (1, True)
    codes = [(await send(gateway, ask("gemini/ok"))).status_code for _ in range(2)]
    assert codes == [200, 429]
    await gateway.admin("PATCH", "/keys/gw_nothing1", {"evals": True}, expect=404)


# --- Everything else -----------------------------------------------------------------------------


async def test_fallbacks_are_replaced_all_at_once(gateway: Gateway) -> None:
    await gateway.fall_back(ok=["groq/ok"])
    chains = [{"model": "gemini/500", "then": ["gemini/429", "groq/ok"]}]
    await change(gateway, {"fallbacks": chains})
    assert (await project_of(gateway))["fallbacks"] == chains
    response = await send(gateway, ask("gemini/500"))
    assert response.headers["X-Gateway-Model"] == "groq/ok"
    await change(gateway, {"fallbacks": []})
    assert (await project_of(gateway))["fallbacks"] == []


@pytest.mark.parametrize(
    ("chains", "problem"),
    [
        ([("gemini/nope", ["groq/ok"])], "no model called 'gemini/nope'"),
        ([("gemini/ok", ["<b>"])], "no model called '<b>'"),
        ([("gemini/ok", ["groq/ok", "groq/ok"])], "asked twice"),
        ([("gemini/ok", ["gemini/ok"])], "asked twice"),
        ([("gemini/ok", ["groq/ok"]), ("gemini/ok", ["groq/500"])], "in the list twice"),
        ([("gemini/ok", ["groq/ok", "groq/500", "groq/429", "mock/echo"])], "At most 3"),
    ],
)
async def test_fallbacks_that_make_no_sense(
    gateway: Gateway, chains: list[tuple[str, list[str]]], problem: str
) -> None:
    await gateway.fall_back(ok=["groq/ok"])
    body = {"fallbacks": [{"model": model, "then": then} for model, then in chains]}
    answer = await change(gateway, body, expect=400)
    assert problem in answer["error"]["message"]
    assert len((await project_of(gateway))["fallbacks"]) == 1  # As before.


async def test_the_cache_and_saved_text(gateway: Gateway) -> None:
    await change(gateway, {"cache_hours": 3})
    await change(gateway, {"saves_text": True, "confirmed": True})
    found = await project_of(gateway)
    assert (found["cache_ttl_seconds"], found["saves_text"]) == (10_800, True)
    await change(gateway, {"cache_hours": None})
    assert (await project_of(gateway))["cache_ttl_seconds"] is None


async def test_saving_text_has_to_be_confirmed(gateway: Gateway) -> None:
    answer = await change(gateway, {"saves_text": True}, expect=409)
    assert answer["error"]["code"] == "needs_confirmation"
    message = answer["error"]["message"]
    for part in (
        "stores what project-",
        "all instructions and earlier messages, and what the model answers",
        "up to 20,000 characters of each",
        "can include private data of your users",
        "deleted after 7 days",
        "Turning this off later does not delete it sooner",
    ):
        assert part in message
    assert (await project_of(gateway))["saves_text"] is False
    await send(gateway, ask("gemini/ok"))
    [row] = await gateway.logs()
    detail = await gateway.admin("GET", f"/requests/{row.id}")
    assert detail["text"] is None

    await change(gateway, {"saves_text": True, "confirmed": True})
    assert (await project_of(gateway))["saves_text"] is True
    # Nothing changes if it is on already, and turning it off is always safe.
    await change(gateway, {"saves_text": True})
    await change(gateway, {"saves_text": False})


async def test_models_to_choose_from(gateway: Gateway) -> None:
    models = await gateway.admin("GET", "/models")
    assert {"gemini/ok", "groq/ok", "mock/echo"} <= set(models)
    assert models == sorted(models)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"confirmed": True},
        {"monthly_budget_usd": "1", "saves_text": True},  # One at a time.
        {"monthly_budget_usd": -1},
        {"monthly_budget_usd": "NaN"},
        {"monthly_budget_usd": "lots"},
        {"cache_hours": 0},
        {"cache_hours": 169},
        {"name": "other"},
    ],
)
async def test_changes_that_are_not_understood(gateway: Gateway, body: Any) -> None:
    await change(gateway, body, expect=400)


async def test_names_that_do_not_exist_or_are_not_allowed(gateway: Gateway) -> None:
    await gateway.admin("PATCH", "/projects/no-such-project", {"saves_text": True}, expect=404)
    for name in ("", "   ", "x" * 101, "two\nlines"):
        await gateway.admin("POST", "/keys", {"project": name}, expect=400)
    async with gateway.app.state.engine.connect() as connection:
        assert not await connection.scalar(
            text("SELECT count(*) FROM projects WHERE name LIKE '%lines%'")
        )
