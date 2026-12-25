"""The dashboard's view of requests, its types, and the sample data that visitors see."""

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from app.admin.requests import RequestDetail
from app.describe_admin_api import describe
from tests.conftest import Gateway, running_gateway
from tests.test_request_logging import ask, send

FRONTEND = Path(__file__).parent.parent.parent / "frontend"


@pytest.fixture
async def gateway(private_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(private_database) as running:
        yield running


async def get(gateway: Gateway, path: str, expect: int = 200, **query: Any) -> Any:
    return await gateway.admin("GET", path, expect=expect, **query)


async def test_a_request_with_every_call_made_for_it(gateway: Gateway) -> None:
    await gateway.fall_back(ok=["groq/ok"])
    gateway.upstream.plan = {"ok": ["500", "500", "ok"]}
    await send(gateway, ask("gemini/ok"))
    await gateway.logs()
    [found] = (await get(gateway, "/requests"))["requests"]
    assert (found["requested_model"], found["model"]) == ("gemini/ok", "groq/ok")
    assert [(a["model"], a["status"], a["error_code"]) for a in found["attempts"]] == [
        ("gemini/ok", "error", "provider_unavailable"),
        ("gemini/ok", "error", "provider_unavailable"),
        ("groq/ok", "ok", None),
    ]
    assert found["attempts"][1]["waited_ms"] > 0
    assert found["cost_usd"] == "0.000011000000"  # Text, because a float would round it.

    detail = await get(gateway, f"/requests/{found['id']}")
    assert {**detail, **found} == detail
    assert detail["key_prefix"] == gateway.key[:11]
    assert gateway.key not in json.dumps(detail)
    assert (detail["saves_text"], detail["text"]) == (False, None)


async def test_saved_text_comes_back_unchanged(gateway: Gateway) -> None:
    """It is data. Making it harmless is up to whoever shows it."""
    await gateway.change("projects", store_text=True)
    await send(gateway, ask("mock/echo", content="<script>alert(1)</script>"))
    await gateway.logs()
    [found] = (await get(gateway, "/requests"))["requests"]
    assert "text" not in found
    detail = await get(gateway, f"/requests/{found['id']}")
    assert detail["text"]["prompt"] == "user: <script>alert(1)</script>"
    assert "<script>alert(1)</script>" in detail["text"]["reply"]


async def test_pages_have_every_request_once(gateway: Gateway) -> None:
    for _ in range(7):
        await send(gateway, ask("gemini/ok"))
    await gateway.logs()
    # The same time for some of them, across the end of a page.
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE request_logs SET started_at = date_trunc('hour', started_at)")
        )
    seen, before = [], None
    for expected in (3, 3, 1):
        page = await get(gateway, "/requests", limit=3, **({"before": before} if before else {}))
        assert len(page["requests"]) == expected
        seen += [request["id"] for request in page["requests"]]
        before = page["next"]
    assert before is None
    assert len(set(seen)) == 7
    assert seen == sorted(seen, reverse=True)


async def test_filters_and_their_counts(gateway: Gateway) -> None:
    await gateway.fall_back(ok=["groq/ok"])
    gateway.upstream.plan = {"ok": ["500", "500", "ok"]}
    await send(gateway, ask("gemini/ok"))
    await send(gateway, ask("groq/ok"))
    await send(gateway, ask("gemini/400"))
    await gateway.logs()
    engine = gateway.app.state.engine
    async with engine.begin() as connection:  # The first one was 3 days ago.
        await connection.execute(
            text(
                "UPDATE request_logs SET started_at = started_at - interval '3 days'"
                " WHERE requested_model = 'gemini/ok'"
            )
        )
    [name] = (await get(gateway, "/requests"))["projects"]

    week = await get(gateway, "/requests", days=7)
    assert week["kinds"] == {"fallback": 1, "direct": 1, "failed": 1}
    assert len(week["requests"]) == 3
    day = await get(gateway, "/requests", days=1)
    assert day["kinds"] == {"direct": 1, "failed": 1}

    # The counts stay, so that the other filters can still be seen.
    failed = await get(gateway, "/requests", days=7, kind="failed", project=name)
    assert [r["requested_model"] for r in failed["requests"]] == ["gemini/400"]
    assert failed["kinds"] == week["kinds"]
    other = await get(gateway, "/requests", days=7, project="no-such-project")
    assert (other["requests"], other["kinds"], other["projects"]) == ([], {}, [name])
    await get(gateway, "/requests", expect=400, kind="nonsense")
    await get(gateway, "/requests", expect=400, days=5)


async def test_what_does_not_exist(gateway: Gateway) -> None:
    empty = await get(gateway, "/requests")
    assert (empty["requests"], empty["next"], empty["kinds"]) == ([], None, {})
    await get(gateway, f"/requests/{uuid.uuid4()}", expect=404)
    for before in ("nonsense", "2026-01-01_x", f"2026-01-01T00:00:00_{uuid.uuid4()}"):
        await get(gateway, "/requests", expect=400, before=before)


# --- What the frontend is built with -------------------------------------------------------------


def test_the_frontends_copy_of_the_api_is_up_to_date() -> None:
    saved = (FRONTEND / "openapi.json").read_text(encoding="utf-8")
    assert saved == describe(), "Run: npm run types (in frontend)"


def test_the_sample_data_is_what_the_api_would_send() -> None:
    sample = json.loads((FRONTEND / "src/sample/requests.json").read_text(encoding="utf-8"))
    requests = [RequestDetail.model_validate(request) for request in sample["requests"]]
    times = [request.started_at for request in requests]
    assert times == sorted(times, reverse=True)

    by_id = {str(request.id): request for request in requests}
    fallback, retry, cached = (
        by_id[sample["examples"][k]] for k in ("fallback", "retry", "cached")
    )
    assert [a.status for a in fallback.attempts] == ["error", "error", "ok"]
    assert fallback.attempts[0].model.startswith("gemini/")
    assert fallback.attempts[2].model.startswith("groq/")
    assert [a.status for a in retry.attempts] == ["error", "ok"]
    assert len({a.model for a in retry.attempts}) == 1
    assert cached.cache_status == "hit"
    assert not cached.attempts
    assert cached.cost_usd == 0

    # Every kind of ending is there.
    assert {request.status for request in requests} == {"ok", "error", "cancelled"}
    codes = {a.error_code for request in requests for a in request.attempts}
    assert codes >= {"circuit_open", "provider_timeout", "provider_rate_limited"}


async def test_requests_that_went_from_one_provider_to_another(gateway: Gateway) -> None:
    """What the numbers on the Overview lead to: exactly those requests."""
    await gateway.fall_back(ok=["gemini/unique"], **{"429": ["groq/ok"]})
    gateway.upstream.plan = {"ok": ["500", "500"]}
    await send(gateway, ask("gemini/ok"))  # Another model of the same provider.
    await send(gateway, ask("gemini/429"))
    await send(gateway, ask("gemini/unique"))
    await gateway.logs()
    for ended_at, model in (("gemini", "gemini/unique"), ("groq", "groq/ok")):
        found = await get(gateway, "/requests", kind="fallback", asked="gemini", ended_at=ended_at)
        assert [request["model"] for request in found["requests"]] == [model]
        assert found["kinds"]["fallback"] == 1
    found = await get(gateway, "/requests", asked="groq")
    assert (found["requests"], found["kinds"]) == ([], {})
