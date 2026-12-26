"""The dashboard's other views: the overview, projects and evaluations, and their sample data."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from app.admin.evals import Comparison, RunSummary
from app.admin.overview import Overview, load_overview
from app.admin.projects import ProjectSettings
from app.core.auth import revoke_key
from sample.make import mock_replies, triage_rules
from tests.conftest import Gateway, create_key
from tests.test_admin_requests import FRONTEND, gateway, get
from tests.test_evals import HELLO, add_dataset, add_prompt, allow_evals, api, until
from tests.test_request_logging import ask, send

__all__ = ["gateway"]  # The fixture: a database of its own for each test.

COST = Decimal("0.000011")  # Of one call to the fake provider.


async def age(gateway: Gateway, **ago: Any) -> None:
    """Move every request that has not been moved yet."""
    await gateway.logs()
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE request_logs SET started_at = :time"
                " WHERE started_at > now() - interval '10 minutes'"
            ),
            {"time": datetime.now(UTC) - timedelta(**ago)},
        )


# --- Overview ------------------------------------------------------------------------------------


async def test_every_kind_of_request_is_counted_once(gateway: Gateway) -> None:
    await gateway.fall_back(ok=["groq/ok"])
    await gateway.cache()
    gateway.upstream.plan = {"ok": ["500", "500", "ok", "500", "ok"]}
    await send(gateway, ask("gemini/ok", content="fallback"))
    await send(gateway, ask("gemini/ok", content="retry"))
    for _ in range(3):
        await send(
            gateway, ask("gemini/ok", content="first try, then the cache twice", temperature=0)
        )
    await send(gateway, ask("gemini/400"))
    await send(gateway, ask("gemini/not-a-model"))
    await gateway.logs()

    found = await get(gateway, "/overview")
    assert found["days"] == 1
    assert found["requests"] == 7
    assert {(r["asked"], r["ended_at"], r["kind"]): r["requests"] for r in found["routes"]} == {
        ("gemini", "groq", "fallback"): 1,
        ("gemini", "gemini", "retry"): 1,
        ("gemini", "gemini", "direct"): 1,
        ("gemini", "gemini", "cached"): 2,
        ("gemini", "gemini", "failed"): 1,
        (None, None, "failed"): 1,
    }
    assert Decimal(found["cost_usd"]) == 3 * COST
    assert Decimal(found["saved_usd"]) == 2 * COST
    assert found["unknown_costs"] == 0
    assert found["p50_ms"] <= found["p95_ms"] <= found["slowest_ms"]
    lines = {(line["cached"], line["provider"]): line for line in found["lines"]}
    assert {line: use["requests"] for line, use in lines.items()} == {
        (True, None): 2,
        (False, "gemini"): 3,
        (False, "groq"): 1,
        (False, None): 1,
    }
    assert Decimal(lines[False, "groq"]["cost_usd"]) == COST
    assert Decimal(lines[True, None]["cost_usd"]) == 0
    assert sum(Decimal(line["cost_usd"]) for line in lines.values()) == 3 * COST
    assert all(line["p50_ms"] <= line["p95_ms"] for line in lines.values())
    assert found["before"] is None
    [project] = found["projects"]
    assert (project["requests"], project["cached"], project["failed"]) == (7, 2, 2)
    assert found["bars"][-1] == {
        "requests": 7,
        "cached": 2,
        "failed": 2,
        "cost_usd": str(found["cost_usd"]),
    }


async def test_only_the_period_counts(gateway: Gateway) -> None:
    for ago in ({"days": 40}, {"days": 20}, {"days": 3}, {"hours": 5, "minutes": 30}):
        await send(gateway, ask("gemini/ok"))
        await age(gateway, **ago)
    for days, requests, bars in ((1, 1, 24), (7, 2, 7), (30, 3, 30)):
        found = await get(gateway, "/overview", days=days)
        assert found["requests"] == requests
        assert len(found["bars"]) == bars
        assert sum(bar["requests"] for bar in found["bars"]) == requests
    # 5.5 hours ago is in the sixth hour from the end.
    day = await get(gateway, "/overview", days=1)
    assert [bar["requests"] for bar in day["bars"]].index(1) == 18
    await get(gateway, "/overview", expect=400, days=2)


async def test_the_period_before_is_compared(gateway: Gateway) -> None:
    await gateway.cache()
    for _ in range(2):
        await send(gateway, ask("gemini/ok", content="the cache", temperature=0))
    await send(gateway, ask("gemini/400"))
    await age(gateway, hours=30)
    await send(gateway, ask("gemini/ok"))
    await age(gateway, days=3)
    await send(gateway, ask("gemini/ok"))
    await gateway.logs()

    day = await get(gateway, "/overview", days=1)
    assert day["requests"] == 1
    before = day["before"]
    assert (before["requests"], before["failed"]) == (3, 1)
    assert (Decimal(before["cost_usd"]), Decimal(before["saved_usd"])) == (COST, COST)
    assert before["p95_ms"] > 0
    # Everything is in the last week, so there is nothing before it.
    week = await get(gateway, "/overview", days=7)
    assert (week["requests"], week["before"]) == (5, None)


async def test_a_request_at_the_very_edge_has_a_bar(gateway: Gateway) -> None:
    await send(gateway, ask("gemini/ok"))
    [row] = await gateway.logs()
    engine = gateway.app.state.engine
    newest = await load_overview(engine, 1, row.started_at)
    assert newest.bars[-1].requests == 1
    oldest = await load_overview(
        engine, 1, row.started_at + timedelta(days=1) - timedelta(milliseconds=1)
    )
    assert oldest.bars[0].requests == 1


async def test_a_gateway_without_requests(gateway: Gateway) -> None:
    found = await get(gateway, "/overview", days=30)
    assert (found["requests"], found["cost_usd"], found["p50_ms"]) == (0, "0", None)
    assert (found["routes"], found["lines"], found["projects"]) == ([], [], [])
    assert found["before"] is None


async def test_unknown_prices_are_not_shown_as_free(gateway: Gateway) -> None:
    await send(gateway, ask("gemini/ok"))
    await send(gateway, ask("gemini/unpriced"))
    await gateway.logs()
    found = await get(gateway, "/overview")
    assert (Decimal(found["cost_usd"]), found["unknown_costs"]) == (COST, 1)


# --- Projects ------------------------------------------------------------------------------------


async def test_projects_with_everything_that_is_set(gateway: Gateway) -> None:
    await gateway.fall_back(ok=["groq/ok", "mock/echo"])
    await gateway.budget("5")
    await gateway.cache(hours=2)
    await send(gateway, ask("gemini/ok", max_tokens=10))
    await gateway.logs()
    engine = gateway.app.state.engine
    old = await create_key(engine, "empty")
    await revoke_key(engine, old[:11])
    new = await create_key(engine, "empty", evals=True)

    empty, used = await get(gateway, "/projects")
    assert empty["name"] == "empty"
    assert (empty["monthly_budget_usd"], empty["spent_usd"], empty["fallbacks"]) == (None, "0", [])
    assert [(k["prefix"], k["evals"], k["revoked_at"] is None) for k in empty["keys"]] == [
        (new[:11], True, True),
        (old[:11], False, False),
    ]
    assert (Decimal(used["monthly_budget_usd"]), Decimal(used["spent_usd"])) == (Decimal(5), COST)
    assert used["cache_ttl_seconds"] == 7200
    assert used["fallbacks"] == [{"model": "gemini/ok", "then": ["groq/ok", "mock/echo"]}]


async def test_no_key_hash_or_cache_secret_is_ever_shown(gateway: Gateway) -> None:
    await gateway.cache()
    shown = json.dumps(await get(gateway, "/projects"))
    async with gateway.app.state.engine.connect() as connection:
        [key_hash] = await connection.scalars(text("SELECT key_hash FROM api_keys"))
        [secret] = await connection.scalars(text("SELECT cache_secret FROM projects"))
    assert gateway.key[:11] in shown
    for private in (gateway.key, key_hash, secret):
        assert private not in shown


# --- Evaluations ---------------------------------------------------------------------------------


async def two_runs(gateway: Gateway) -> tuple[str, str]:
    """The first prompt passes every case. The second one breaks the last case."""
    await allow_evals(gateway)
    dataset = await add_dataset(gateway, HELLO, HELLO, {"type": "contains", "value": "Hello"})
    runs = []
    for model in ("gemini/ok", "gemini/unique"):
        prompt = await add_prompt(gateway, model)
        started = await api(
            gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201
        )
        await until(gateway, started["id"], "finished")
        runs.append(started["id"])
    return runs[0], runs[1]


async def test_two_runs_next_to_each_other(gateway: Gateway) -> None:
    old, new = await two_runs(gateway)
    newest, first = await get(gateway, "/evals/runs")
    assert (newest["id"], first["id"]) == (new, old)
    assert (first["prompt"], first["prompt_version"], first["model"]) == ("greeter", 1, "gemini/ok")
    assert (first["score"]["passed"], first["score"]["total"]) == (3, 3)

    found = await get(gateway, "/evals/compare", old=old, new=new)
    assert (found["old"], found["new"]) == (first, newest)
    assert (found["worse"], found["better"], found["could_be_chance"]) == (3, 0, True)
    case = found["cases"][0]
    assert case["input"] == "person 1"
    assert case["checks"] == [{"type": "exact", "value": "Hello there"}]
    assert case["old"] == {"passed": True, "answer": "Hello there"}
    assert case["new"]["passed"] is False
    assert case["new"]["answer"].startswith("Answer ")
    assert found["old_messages"] == [{"role": "user", "content": "Greet {{input}}"}]


async def test_the_list_says_the_same_as_the_report(gateway: Gateway) -> None:
    """They are added up in different ways: the list in one query, and the report in Python."""
    await two_runs(gateway)
    unknown = {"type": "contains", "value": "Hello"}
    prompts = [await add_prompt(gateway, model) for model in ("gemini/unpriced", "gemini/400")]
    dataset = await add_dataset(gateway, unknown, unknown)
    for prompt in prompts:
        run = await api(
            gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201
        )
        await until(gateway, run["id"], "finished")
    rubric = 'The answer must say "hello".'
    labelled = [
        {"name": str(n), "input": "Hi", "answer": answer, "rubric": rubric, "label": label}
        for n, (answer, label) in enumerate([("Hello", True), ("Bye", False), ("Bye", True)])
    ]
    judged = await api(gateway, "POST", "/datasets", {"name": "judged", "labelled": labelled})
    options = {"dataset": {"name": "judged", "version": judged["version"]}, "judge": "mock/judge"}
    run = await api(gateway, "POST", "/runs", options, expect=201)
    await until(gateway, run["id"], "finished")

    runs = await get(gateway, "/evals/runs")
    assert len(runs) == 5
    seen = set()
    for shown in runs:
        report = await api(gateway, "GET", f"/runs/{shown['id']}")
        for name in ("status", "cases", "finished_cases", "errors", "interrupted_calls"):
            assert shown[name] == report[name], name
        assert shown["median_latency_ms"] == report["median_latency_ms"]
        assert (shown["cost_usd"] is None) == (report["cost_usd"] is None)
        assert Decimal(shown["cost_usd"] or 0) == Decimal(report["cost_usd"] or 0)
        score = report["score"]
        assert shown["score"] == (
            score
            and {
                "passed": score["count"],
                **{name: score[name] for name in ("total", "low", "high")},
            }
        )
        agreement = report["agreement"]
        assert shown["agreed"] == (agreement and agreement["agreed"]["count"])
        seen.add((shown["score"] is None, shown["agreed"], shown["cost_usd"] is None))
    assert {(True, 2, False), (False, None, True), (True, None, False)} <= seen


async def test_what_got_worse_comes_first(gateway: Gateway) -> None:
    old, new = await two_runs(gateway)
    # Only the last case got worse, and the first one got better.
    async with gateway.app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE eval_results SET status = CASE WHEN run_id = :old"
                " THEN CASE name WHEN 'case-1' THEN 'failed' ELSE 'passed' END"
                " ELSE CASE name WHEN 'case-3' THEN 'failed' ELSE 'passed' END END"
                " FROM dataset_cases WHERE dataset_cases.id = case_id"
            ),
            {"old": uuid.UUID(old)},
        )
    found = await get(gateway, "/evals/compare", old=old, new=new)
    assert [case["name"] for case in found["cases"]] == ["case-3", "case-1", "case-2"]
    assert (found["worse"], found["better"]) == (1, 1)


async def test_runs_that_cannot_be_compared(gateway: Gateway) -> None:
    old, _ = await two_runs(gateway)
    await get(gateway, "/evals/compare", expect=404, old=old, new=uuid.uuid4())
    await allow_evals(gateway)  # A key of another project.
    prompt, dataset = await add_prompt(gateway), await add_dataset(gateway, HELLO)
    other = await api(gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201)
    await until(gateway, other["id"], "finished")
    await get(gateway, "/evals/compare", expect=404, old=old, new=other["id"])


# --- The sample ----------------------------------------------------------------------------------


def sample(name: str) -> Any:
    return json.loads((FRONTEND / f"src/sample/{name}.json").read_text(encoding="utf-8"))


def test_all_samples_were_made_together() -> None:
    names = ("requests", "overview", "projects", "evaluations")
    assert len({sample(name)["captured_at"] for name in names}) == 1


def nearest_rank(values: list[int], percent: int) -> int:
    """As Postgres does it in percentile_disc."""
    return sorted(values)[max(0, -(-len(values) * percent // 100) - 1)]


def test_the_sample_overview_agrees_with_the_sample_requests() -> None:
    made = datetime.fromisoformat(sample("overview")["captured_at"])
    requests = sample("requests")["requests"]
    for period in sample("overview")["periods"]:
        found = Overview.model_validate(period)
        since = made - timedelta(days=found.days)
        inside = [r for r in requests if datetime.fromisoformat(r["started_at"]) > since]
        assert found.requests == len(inside) == sum(route.requests for route in found.routes)
        assert found.cost_usd == sum(Decimal(r["cost_usd"]) for r in inside)
        assert found.requests == sum(bar.requests for bar in found.bars)
        assert found.requests == sum(line.requests for line in found.lines)
        assert found.cost_usd == sum(line.cost_usd for line in found.lines)

        for line in found.lines:
            on_it = [
                r["latency_ms"]
                for r in inside
                if (r["cache_status"] in ("hit", "joined")) == line.cached
                and (line.cached or (r["model"] or "/").split("/")[0] == (line.provider or ""))
            ]
            assert len(on_it) == line.requests
            assert line.p50_ms == nearest_rank(on_it, 50)

        assert found.before is not None
        if found.days == 30:
            continue  # Older requests are only counted. The page cannot show them.
        earlier = since - timedelta(days=found.days)
        then = [r for r in requests if earlier < datetime.fromisoformat(r["started_at"]) <= since]
        assert found.before.requests == len(then)
        assert found.before.failed == sum(r["status"] == "error" for r in then)
        assert found.before.cost_usd == sum(Decimal(r["cost_usd"]) for r in then)
        assert found.before.p95_ms == nearest_rank([r["latency_ms"] for r in then], 95)


def test_the_sample_is_compared_with_something_similar() -> None:
    """Ten times as many as the day before would look like a mistake, and so would only good news.

    All of it is simulated all the same, and the page says so.
    """
    for period in sample("overview")["periods"]:
        found = Overview.model_validate(period)
        assert found.before is not None
        assert 0.8 < found.requests / found.before.requests < 1.25
        failed = sum(route.requests for route in found.routes if route.kind == "failed")
        assert failed / found.requests < 0.1
        assert found.before.failed / found.before.requests < 0.1
        assert found.p95_ms is not None
        changes: list[float] = [
            found.requests - found.before.requests,
            failed / found.requests - found.before.failed / found.before.requests,
            float(found.cost_usd - found.before.cost_usd),
            float(found.saved_usd - found.before.saved_usd),
            found.p95_ms - found.before.p95_ms,
        ]
        assert any(change > 0 for change in changes)
        assert any(change < 0 for change in changes)


def test_the_sample_projects() -> None:
    projects = [ProjectSettings.model_validate(p) for p in sample("projects")["projects"]]
    assert [project.name for project in projects] == ["newsletter", "shop-search", "support-chat"]
    month = Overview.model_validate(sample("overview")["periods"][2])
    assert {p.name: p.spent_usd for p in projects} == {p.name: p.cost_usd for p in month.projects}
    for project in projects:
        assert project.monthly_budget_usd is None or project.spent_usd < project.monthly_budget_usd


def test_the_sample_evaluation_is_the_bad_prompt_being_caught() -> None:
    found = Comparison.model_validate(sample("evaluations")["comparison"])
    assert (found.worse, found.better, len(found.cases)) == (3, 0, 30)
    assert [case.name for case in found.cases[:3]] == ["delivery-1", "delivery-2", "delivery-3"]
    assert found.new.score is not None
    assert found.new.score.passed == 27
    runs = [RunSummary.model_validate(run) for run in sample("evaluations")["runs"]]
    assert [run.id for run in runs] == [found.new.id, found.old.id]


async def test_the_browsers_copy_of_the_mock_is_tested_with_real_replies() -> None:
    assert sample("playground")["rules"] == triage_rules()
    saved = json.loads((FRONTEND / "tests/mock-replies.json").read_text(encoding="utf-8"))
    assert saved["replies"] == await mock_replies()


@pytest.mark.parametrize("name", ["requests", "overview", "projects", "evaluations", "playground"])
def test_visitors_see_no_code_in_the_sample(name: str) -> None:
    """Such text is only in the tests, where the page has to show it safely."""
    content = json.dumps(sample(name))
    assert "<script" not in content
    assert "<img" not in content
