"""Evaluations through the API, with the worker running inside the gateway."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from app.cli import main as cli
from app.core.auth import create_key, revoke_key, set_evals
from app.evals import worker as worker_module
from app.evals.judge import Verdict
from app.providers.catalog import QuotaConfig
from tests.conftest import REDIS_URL, Gateway, running_gateway
from tests.test_eval_parts import SLOW_PATTERN, SLOW_TEXT
from tests.test_request_logging import ask, places_containing, send

HELLO = {"type": "exact", "value": "Hello there"}  # What the fake provider always says.
SMALL_QUOTA = QuotaConfig(
    requests_per_minute=10, requests_per_day=5, tokens_per_minute=8_000, tokens_per_day=200_000
)


async def allow_evals(gateway: Gateway) -> None:
    """Swap this gateway's key for one that can run evaluations."""
    gateway.key = await create_key(
        gateway.app.state.engine, f"evals-{uuid.uuid4().hex}", evals=True
    )
    await gateway.change("api_keys", requests_per_minute=60_000)


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        await allow_evals(running)
        yield running


async def api(
    gateway: Gateway, method: str, path: str, body: Any = None, *, expect: int = 200, **options: Any
) -> Any:
    async with gateway.http() as client:
        response = await client.request(method, f"/v1/evals{path}", json=body, **options)
    assert response.status_code == expect, response.text
    return response.json() if response.content else None


async def add_prompt(gateway: Gateway, model: str = "gemini/ok", **changes: Any) -> dict[str, Any]:
    body = {
        "name": "greeter",
        "model": model,
        "messages": [{"role": "user", "content": "Greet {{input}}"}],
        "settings": {"max_tokens": 50},
        **changes,
    }
    saved = await api(gateway, "POST", "/prompts", body)
    return {"name": saved["name"], "version": saved["version"]}


async def add_dataset(gateway: Gateway, *checks: Any, **changes: Any) -> dict[str, Any]:
    """One case for each argument, which is its check or a list of checks."""
    cases = [
        {
            "name": f"case-{number}",
            "input": f"person {number}",
            "checks": check if isinstance(check, list) else [check],
        }
        for number, check in enumerate(checks, 1)
    ]
    saved = await api(gateway, "POST", "/datasets", {"name": "people", "cases": cases, **changes})
    return {"name": saved["name"], "version": saved["version"]}


async def start(gateway: Gateway, *checks: Any, model: str = "gemini/ok", **options: Any) -> str:
    prompt, dataset = await add_prompt(gateway, model), await add_dataset(gateway, *checks)
    run = await api(
        gateway,
        "POST",
        "/runs",
        {"prompt": prompt, "dataset": dataset, **options},
        expect=201,
    )
    return str(run["id"])


async def until(gateway: Gateway, run_id: str, *statuses: str) -> Any:
    async with asyncio.timeout(20):
        while True:
            run = await api(gateway, "GET", f"/runs/{run_id}")
            if run["status"] in statuses:
                return run
            await asyncio.sleep(0.05)


async def finish(gateway: Gateway, *checks: Any, **options: Any) -> Any:
    return await until(gateway, await start(gateway, *checks, **options), "finished", "stopped")


async def query(gateway: Gateway, statement: str, **values: Any) -> list[Any]:
    async with gateway.app.state.engine.begin() as connection:
        result = await connection.execute(text(statement), values)
        return list(result) if result.returns_rows else []


async def case_statuses(gateway: Gateway, run_id: str) -> list[str]:
    rows = await query(
        gateway, "SELECT status FROM eval_results WHERE run_id = :run ORDER BY id", run=run_id
    )
    return [row.status for row in rows]


# --- A run ---------------------------------------------------------------------------------------


async def test_a_run_from_start_to_end(gateway: Gateway) -> None:
    run = await finish(gateway, HELLO, HELLO, {"type": "exact", "value": "Goodbye"})
    assert run["status"] == "finished"
    assert run["score"]["count"] == 2
    assert run["score"]["total"] == 3
    assert run["score"]["low"] < 2 / 3 < run["score"]["high"]
    [failed] = run["not_passed"]
    assert (failed["name"], failed["answer"]) == ("case-3", "Hello there")
    assert failed["failed_checks"] == ["exact"]
    assert Decimal(run["cost_usd"]) == 3 * Decimal("0.000011")
    assert run["judge"] is None

    assert [request["messages"][0]["content"] for request in gateway.upstream.requests] == [
        "Greet person 1",
        "Greet person 2",
        "Greet person 3",
    ]
    rows = await gateway.logs()
    assert {str(row.eval_run_id) for row in rows} == {run["id"]}
    assert {(row.status, row.cache_status, row.cost_usd) for row in rows} == {
        ("ok", None, Decimal("0.000011"))
    }


async def test_normal_requests_have_no_run_in_the_log(gateway: Gateway) -> None:
    await send(gateway, ask("gemini/ok"))
    [row] = await gateway.logs()
    assert row.eval_run_id is None


async def test_evaluation_text_is_only_in_its_own_tables(private_database: str) -> None:
    async with running_gateway(private_database) as gateway:
        await allow_evals(gateway)
        await finish(gateway, {"type": "contains", "value": "Hello"})
        await gateway.logs()
        engine = gateway.app.state.engine
        assert await places_containing(engine, "person 1") == ["dataset_cases"]
        assert await places_containing(engine, "Hello there") == ["eval_results"]


async def test_old_answers_are_deleted_but_scores_stay(private_database: str) -> None:
    async with running_gateway(private_database) as gateway:
        await allow_evals(gateway)
        run = await finish(gateway, HELLO)
        await gateway.logs()
        await query(gateway, "UPDATE eval_results SET answered_at = now() - interval '31 days'")
        await query(gateway, "DELETE FROM maintenance_runs")
        gateway.app.state.log_writer._next_clean_up_check = float("-inf")
        await send(gateway, ask("mock/echo"))
        await gateway.logs()
        async with asyncio.timeout(5):
            while (await query(gateway, "SELECT answer FROM eval_results"))[0].answer is not None:
                await asyncio.sleep(0.05)
        after = await api(gateway, "GET", f"/runs/{run['id']}")
        assert (after["score"], after["cost_usd"]) == (run["score"], run["cost_usd"])


async def test_a_fallback_never_answers_for_the_tested_model(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_module, "_MAX_REFUSALS", 0)
    await gateway.change("projects", fallbacks=json.dumps({"gemini/500": ["groq/ok"]}))
    run = await finish(gateway, HELLO, model="gemini/500")
    assert (run["status"], run["reason"]) == ("stopped", "provider_unavailable")
    assert {request["model"] for request in gateway.upstream.requests} == {"500"}


async def test_the_cache_is_skipped_unless_asked_for(gateway: Gateway) -> None:
    await gateway.cache()
    settings = {"temperature": 0, "max_tokens": 50}
    prompt = await add_prompt(gateway, settings=settings)
    dataset = await add_dataset(gateway, HELLO)
    options = {"prompt": prompt, "dataset": dataset}
    for use_cache, calls, status in (
        (False, 1, None),
        (False, 2, None),
        (True, 3, "miss"),
        (True, 3, "hit"),
    ):
        run = await api(gateway, "POST", "/runs", {**options, "use_cache": use_cache}, expect=201)
        done = await until(gateway, run["id"], "finished")
        assert done["score"]["count"] == 1
        assert len(gateway.upstream.requests) == calls
        assert (await gateway.logs())[-1].cache_status == status


# --- Versions ------------------------------------------------------------------------------------


async def test_changed_content_is_a_new_version(gateway: Gateway) -> None:
    assert await add_prompt(gateway) == {"name": "greeter", "version": 1}
    assert await add_prompt(gateway) == {"name": "greeter", "version": 1}
    assert await add_prompt(gateway, "groq/ok") == {"name": "greeter", "version": 2}
    assert await add_prompt(gateway) == {"name": "greeter", "version": 1}
    assert await add_dataset(gateway, HELLO) == {"name": "people", "version": 1}
    assert await add_dataset(gateway, HELLO) == {"name": "people", "version": 1}
    assert await add_dataset(gateway, HELLO, HELLO) == {"name": "people", "version": 2}


async def test_simultaneous_uploads_get_different_versions(gateway: Gateway) -> None:
    saved = await asyncio.gather(
        *(add_prompt(gateway, settings={"max_tokens": 10 + n % 5}) for n in range(15))
    )
    assert sorted({version["version"] for version in saved}) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE prompt_versions SET content = '{}'",
        "UPDATE dataset_versions SET case_count = 5",
        "UPDATE dataset_cases SET input = 'easier'",
        "UPDATE dataset_cases SET label = true",
    ],
)
async def test_the_database_refuses_to_change_a_version(gateway: Gateway, change: str) -> None:
    await add_prompt(gateway)
    await add_dataset(gateway, HELLO)
    with pytest.raises(DBAPIError, match="cannot be changed"):
        await query(gateway, change)


@pytest.mark.parametrize("path", ["/prompts/greeter", "/datasets/people"])
async def test_deleting_takes_the_runs_with_it(gateway: Gateway, path: str) -> None:
    run = await finish(gateway, HELLO)
    await api(gateway, "DELETE", path, expect=204)
    await api(gateway, "GET", f"/runs/{run['id']}", expect=404)
    await api(gateway, "DELETE", path, expect=404)
    assert await case_statuses(gateway, run["id"]) == []


# --- Who may do what -----------------------------------------------------------------------------

ROUTES = [
    ("POST", "/prompts"),
    ("POST", "/datasets"),
    ("DELETE", "/prompts/greeter"),
    ("DELETE", "/datasets/people"),
    ("POST", "/preview"),
    ("POST", "/runs"),
    ("GET", "/runs/{run}"),
    ("POST", "/runs/{run}/stop"),
    ("POST", "/runs/{run}/resume"),
    ("GET", "/compare?old={run}&new={run}"),
]


async def test_every_route_needs_the_permission(gateway: Gateway) -> None:
    paths = gateway.app.openapi()["paths"]
    listed = [
        (method, path)
        for path, methods in paths.items()
        if path.startswith("/v1/evals")
        for method in methods
    ]
    assert len(listed) == len(ROUTES)  # A new route has to be added above.

    run = await finish(gateway, HELLO)
    allowed = gateway.key
    engine = gateway.app.state.engine
    [project] = await query(
        gateway,
        "SELECT name FROM projects JOIN api_keys ON project_id = projects.id WHERE prefix = :p",
        p=allowed[:11],
    )
    app_key = await create_key(engine, project.name)  # The same project, but an app's key.
    for key, status, code in (
        (app_key, 403, "evals_not_allowed"),
        ("gw_x", 401, "invalid_api_key"),
    ):
        gateway.key = key
        for method, path in ROUTES:
            reply = await api(gateway, method, path.replace("{run}", run["id"]), {}, expect=status)
            assert reply["error"]["code"] == code
            assert "Hello" not in json.dumps(reply)
    gateway.key = app_key
    assert (await send(gateway, ask("gemini/ok"))).status_code == 200


async def test_projects_cannot_see_each_others_evaluations(gateway: Gateway) -> None:
    run = await finish(gateway, HELLO)
    owner = gateway.key
    await allow_evals(gateway)
    for method, path in ROUTES:
        if "{run}" in path or method == "DELETE":
            await api(gateway, method, path.replace("{run}", run["id"]), {}, expect=404)
    options = {
        "prompt": {"name": "greeter", "version": 1},
        "dataset": {"name": "people", "version": 1},
    }
    await api(gateway, "POST", "/runs", options, expect=404)
    gateway.key = owner
    assert (await api(gateway, "GET", f"/runs/{run['id']}"))["score"]["count"] == 1


async def test_the_command_for_the_permission(
    gateway: Gateway,
    migrated_database: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    name = f"cli-{uuid.uuid4().hex}"
    assert await cli(["create-key", "--project", name]) == 0
    gateway.key = capsys.readouterr().out.strip()
    await api(gateway, "DELETE", "/prompts/x", expect=403)
    assert await cli(["allow-evals", gateway.key[:11], "on"]) == 0
    await api(gateway, "DELETE", "/prompts/x", expect=404)
    assert await cli(["allow-evals", gateway.key[:11], "off"]) == 0
    await api(gateway, "DELETE", "/prompts/x", expect=403)
    assert await cli(["create-key", "--project", name, "--evals"]) == 0
    gateway.key = capsys.readouterr().out.strip()
    await api(gateway, "DELETE", "/prompts/x", expect=404)
    assert await cli(["allow-evals", "gw_nobody12", "on"]) == 1


async def test_invalid_uploads_are_not_logged_as_requests(gateway: Gateway) -> None:
    await api(gateway, "POST", "/prompts", {"name": "secret"}, expect=400)
    assert await gateway.logs() == []


@pytest.mark.parametrize("how", ["revoked", "permission removed"])
async def test_a_run_stops_when_its_key_loses_access(gateway: Gateway, how: str) -> None:
    run_id = await start(gateway, HELLO)
    await until(gateway, run_id, "finished")
    engine, prefix = gateway.app.state.engine, gateway.key[:11]
    if how == "revoked":
        await revoke_key(engine, prefix)
    else:
        await set_evals(engine, prefix, False)
    await query(
        gateway, "UPDATE eval_results SET status = 'pending' WHERE run_id = :run", run=run_id
    )
    await query(gateway, "UPDATE eval_runs SET status = 'running' WHERE id = :run", run=run_id)
    gateway.app.state.evals.start_run(uuid.UUID(run_id))
    async with asyncio.timeout(5):
        while True:
            [row] = await query(
                gateway, "SELECT status, reason FROM eval_runs WHERE id = :run", run=run_id
            )
            if row.status == "stopped":
                break
            await asyncio.sleep(0.02)
    assert row.reason == "key_not_allowed"
    assert len(gateway.upstream.requests) == 1


# --- Errors are not scores -----------------------------------------------------------------------


async def test_a_broken_scorer_is_an_error_and_gives_no_score(gateway: Gateway) -> None:
    slow = {"type": "regex", "value": SLOW_PATTERN}
    prompt = await add_prompt(
        gateway, "mock/echo", messages=[{"role": "user", "content": "{{input}}"}]
    )
    cases = [
        {"name": "slow", "input": SLOW_TEXT, "checks": [slow]},
        {"name": "fine", "input": "x", "checks": [{"type": "exact", "value": "x"}]},
    ]
    dataset = await add_dataset(gateway, cases=cases)
    run = await api(gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201)
    done = await until(gateway, run["id"], "finished")
    assert done["score"] is None
    assert done["errors"] == 1
    [broken] = done["not_passed"]
    assert (broken["status"], broken["error"]) == ("error", "scorer_timeout")


async def test_a_provider_error_is_an_error_and_can_be_repeated(gateway: Gateway) -> None:
    gateway.upstream.plan["ok"] = ["400"]
    run = await finish(gateway, HELLO, HELLO)
    assert (run["score"], run["errors"]) == (None, 1)
    assert run["not_passed"][0]["error"] == "provider_bad_request"
    calls = len(gateway.upstream.requests)
    await api(gateway, "POST", f"/runs/{run['id']}/resume", {"retry": True})
    run = await until(gateway, run["id"], "finished")
    assert run["score"]["count"] == 2
    assert len(gateway.upstream.requests) == calls + 1  # Only the one that failed.


async def test_a_busy_provider_is_asked_again_later(gateway: Gateway) -> None:
    gateway.upstream.plan["ok"] = ["429-soon", "429-soon", "ok"]
    run = await finish(gateway, HELLO)
    assert run["score"]["count"] == 1
    assert len(gateway.upstream.requests) == 3


async def test_a_cut_off_answer_is_scored_and_says_so(gateway: Gateway) -> None:
    run = await finish(gateway, {"type": "exact", "value": "all of it"}, model="gemini/hits-limit")
    assert run["score"]["count"] == 0
    assert run["not_passed"][0]["cut_off"] is True


async def test_checks_that_can_never_work_are_refused_at_upload(gateway: Gateway) -> None:
    case = {"name": "a", "input": "x", "checks": [{"type": "regex", "value": "("}]}
    reply = await api(gateway, "POST", "/datasets", {"name": "d", "cases": [case]}, expect=400)
    assert reply["error"]["code"] == "invalid_check"
    assert "Case 'a'" in reply["error"]["message"]


async def test_uploads_larger_than_a_request_are_refused(gateway: Gateway) -> None:
    case = {"name": "a", "input": "x" * 1_100_000, "checks": [HELLO]}
    await api(gateway, "POST", "/datasets", {"name": "d", "cases": [case]}, expect=413)


# --- Crashes, deploys and shutdowns --------------------------------------------------------------


async def share_key(old: Gateway, new: Gateway) -> None:
    new.key = old.key


async def test_a_deploy_repeats_nothing_and_loses_nothing(migrated_database: str) -> None:
    """The new server starts while the old one is working on a run. Both help to finish it."""
    async with running_gateway(migrated_database) as old:
        await allow_evals(old)
        run_id = await start(
            old, *[{"type": "contains", "value": "Answer"}] * 16, model="gemini/unique"
        )
        await old.upstream.wait_for_requests(3)
        async with running_gateway(migrated_database) as new:
            await share_key(old, new)
            await new.upstream.wait_for_requests(1)
            run = await until(new, run_id, "finished")
            assert run["score"]["count"] == 16
            assert len(old.upstream.requests) + len(new.upstream.requests) == 16


async def test_the_new_server_leaves_the_old_ones_call_alone(migrated_database: str) -> None:
    async with running_gateway(migrated_database) as old:
        await allow_evals(old)
        run_id = await start(old, HELLO, model="gemini/silent")  # Does not answer for 10 seconds.
        await old.upstream.wait_for_requests(1)
        async with running_gateway(migrated_database) as new:
            await share_key(old, new)
            async with asyncio.timeout(5):
                while uuid.UUID(run_id) not in new.app.state.evals._runs:
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.5)
            assert await case_statuses(new, run_id) == ["calling"]
            assert new.upstream.requests == []


async def test_a_call_lost_in_a_crash_is_not_repeated_until_someone_asks(
    migrated_database: str,
) -> None:
    async with running_gateway(migrated_database) as crashed:
        await allow_evals(crashed)
        run_id = await start(crashed, HELLO, HELLO, HELLO)
        await until(crashed, run_id, "finished")
        # As if the server had disappeared: one call in progress, one claimed but not yet called.
        ids = [
            row.id
            for row in await query(
                crashed, "SELECT id FROM eval_results WHERE run_id = :run ORDER BY id", run=run_id
            )
        ]
        for case_id, status in zip(ids[:2], ("calling", "pending"), strict=True):
            await query(
                crashed,
                "UPDATE eval_results SET status = :status, answer = NULL, answered_at = NULL,"
                " worker = :worker, lease_until = now() - interval '1 second' WHERE id = :id",
                status=status,
                worker=uuid.uuid4(),
                id=case_id,
            )
        await query(crashed, "UPDATE eval_runs SET status = 'running' WHERE id = :run", run=run_id)
    async with running_gateway(migrated_database) as restarted:
        await share_key(crashed, restarted)
        run = await until(restarted, run_id, "finished")
        assert await case_statuses(restarted, run_id) == ["interrupted", "passed", "passed"]
        assert (run["score"], run["errors"]) == (None, 1)
        assert run["interrupted_calls"] == 1
        assert len(restarted.upstream.requests) == 1

        await api(restarted, "POST", f"/runs/{run_id}/resume", {"retry": True})
        run = await until(restarted, run_id, "finished")
        assert run["score"]["count"] == 3
        assert len(restarted.upstream.requests) == 2
        # Repeating the case does not tell us whether the lost call was billed.
        assert run["interrupted_calls"] == 1
        compared = await api(restarted, "GET", "/compare", params={"old": run_id, "new": run_id})
        assert compared["old"]["interrupted_calls"] == compared["new"]["interrupted_calls"] == 1


async def test_a_shutdown_marks_its_own_calls_at_once(migrated_database: str) -> None:
    async with running_gateway(migrated_database) as old:
        await allow_evals(old)
        old.app.state.evals.stop = lambda stop=old.app.state.evals.stop: stop(0.2)
        run_id = await start(old, HELLO, HELLO, HELLO, model="gemini/silent")
        await old.upstream.wait_for_requests(2)
    async with running_gateway(migrated_database) as new:
        await share_key(old, new)
        statuses = await case_statuses(new, run_id)
        # The third case was never called. The new server may have started it already.
        assert statuses.count("interrupted") == 2
        [lost] = await query(
            new,
            "SELECT sum(interrupted_calls) AS calls FROM eval_results WHERE run_id = :run",
            run=run_id,
        )
        assert lost.calls == 2
        await api(new, "POST", f"/runs/{run_id}/stop")
        [row] = await query(
            new,
            "SELECT count(*) AS cancelled FROM request_logs"
            " WHERE eval_run_id = :run AND status = 'cancelled'",
            run=run_id,
        )
        assert row.cancelled == 2


async def test_repeated_calls_add_to_the_cost(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reply that cannot be used was paid for all the same. Repeating it must not hide that."""
    rubric = {"type": "judge", "value": "Must greet."}
    price = Decimal("0.000011")  # Of every reply of these two models.

    async def again(run_id: str) -> Any:
        await api(gateway, "POST", f"/runs/{run_id}/resume", {"retry": True})
        return await until(gateway, run_id, "finished")

    with monkeypatch.context() as patch:
        patch.setattr(worker_module, "MAX_ANSWER", 3)
        run = await finish(gateway, rubric, judge="gemini/unique")
        assert run["not_passed"][0]["error"] == "answer_too_long"
        assert Decimal(run["cost_usd"]) == price
        assert Decimal((await again(run["id"]))["cost_usd"]) == 2 * price

    run = await again(run["id"])
    assert run["not_passed"][0]["error"] == "judge_invalid"
    assert Decimal(run["cost_usd"]) == 4 * price  # The third answer, and the first verdict.

    monkeypatch.setattr(worker_module, "read_verdict", lambda _: Verdict(True, "It greets."))
    run = await again(run["id"])
    assert run["score"]["count"] == 1
    assert Decimal(run["cost_usd"]) == 5 * price
    assert len(gateway.upstream.requests) == 5
    assert run["interrupted_calls"] == 0


async def test_an_answer_is_saved_before_it_is_scored(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If scoring goes wrong in an unexpected way, the model is not called again."""
    scorer = gateway.app.state.evals.scorer
    original, attempts = scorer.passes, 0

    async def fails_once(*arguments: Any) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("simulated")
        return bool(await original(*arguments))

    monkeypatch.setattr(scorer, "passes", fails_once)
    run = await finish(gateway, HELLO)
    assert run["score"] is None
    assert run["not_passed"][0]["error"] == "internal_error"
    await api(gateway, "POST", f"/runs/{run['id']}/resume", {"retry": True})
    run = await until(gateway, run["id"], "finished")
    assert run["score"]["count"] == 1
    assert (attempts, len(gateway.upstream.requests)) == (2, 1)


async def test_a_database_problem_does_not_cut_off_another_call(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = gateway.app.state.evals
    original, claims = worker._claim, 0

    async def fails_the_second_time(run_id: uuid.UUID) -> Any:
        nonlocal claims
        claims += 1
        if claims == 2:
            await gateway.upstream.wait_for_requests(1)  # The first call is in progress now.
            raise OSError("simulated")
        return await original(run_id)

    monkeypatch.setattr(worker, "_claim", fails_the_second_time)
    check = {"type": "contains", "value": "Answer"}
    run = await finish(gateway, check, check, model="gemini/unique")
    assert run["score"]["count"] == 2
    assert len(gateway.upstream.requests) == 2
    assert {row.status for row in await gateway.logs()} == {"ok"}


async def test_asking_about_a_run_in_progress_reads_no_answers(gateway: Gateway) -> None:
    run_id = await start(gateway, HELLO, HELLO, HELLO, model="gemini/silent")
    statements: list[str] = []
    engine = gateway.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    run = await api(gateway, "GET", f"/runs/{run_id}")
    assert (run["cases"], run["finished_cases"], run["score"]) == (3, 0, None)
    assert statements
    assert not [text for text in statements if "eval_results.answer" in text and "SELECT" in text]
    await api(gateway, "POST", f"/runs/{run_id}/stop")


# --- Limits, budgets and waiting -----------------------------------------------------------------


async def test_a_run_waits_for_the_daily_quota_without_using_the_database(
    private_database: str,
) -> None:
    """5 requests a day, of which 4 are for evaluations. Waiting must let Neon go to sleep."""
    async with running_gateway(private_database, quota=SMALL_QUOTA) as gateway:
        await allow_evals(gateway)
        run_id = await start(gateway, *[HELLO] * 6, model="groq/ok")
        run = await until(gateway, run_id, "waiting")
        assert run["reason"] == "provider_quota"
        assert run["finished_cases"] == len(gateway.upstream.requests) == 4
        await gateway.logs()
        await asyncio.sleep(0.2)

        statements = []
        engine = gateway.app.state.engine.sync_engine
        event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
        await asyncio.sleep(1)
        assert statements == []

        # The rest of the quota is still there for a normal request.
        assert (await send(gateway, ask("groq/ok"))).status_code == 200
        # Tomorrow.
        gateway.app.state.quotas._limits = {}
        await api(gateway, "POST", f"/runs/{run_id}/resume", {})
        assert (await until(gateway, run_id, "finished"))["score"]["count"] == 6


async def test_a_waiting_run_can_be_stopped(private_database: str) -> None:
    async with running_gateway(private_database, quota=SMALL_QUOTA) as gateway:
        await allow_evals(gateway)
        run_id = await start(gateway, *[HELLO] * 6, model="groq/ok")
        await until(gateway, run_id, "waiting")
        await api(gateway, "POST", f"/runs/{run_id}/stop")
        assert (await until(gateway, run_id, "stopped"))["reason"] == "stopped_by_user"
        async with asyncio.timeout(5):
            while gateway.app.state.evals._runs:
                await asyncio.sleep(0.02)
        await api(gateway, "POST", f"/runs/{run_id}/stop", expect=404)


async def test_a_run_stops_at_the_budget_and_can_go_on(gateway: Gateway) -> None:
    # Each call sets aside about 0.0004 dollars and really costs 0.000011.
    await gateway.budget("0.00045")
    run = await finish(gateway, *[HELLO] * 12)
    assert (run["status"], run["reason"]) == ("stopped", "budget_exceeded")
    assert 0 < run["finished_cases"] < 12
    await gateway.budget("1")
    await api(gateway, "POST", f"/runs/{run['id']}/resume", {})
    run = await until(gateway, run["id"], "finished")
    assert run["score"]["count"] == 12
    assert len(gateway.upstream.requests) == 12
    await gateway.logs()
    assert await gateway.totals() == (12 * Decimal("0.000011"), 0)


async def test_the_keys_own_rate_limit_applies(gateway: Gateway) -> None:
    await gateway.change("api_keys", requests_per_minute=300)  # 50 at once, then 5 a second.
    started = time.perf_counter()
    run = await finish(gateway, *[HELLO] * 60, model="mock/echo")
    assert run["finished_cases"] == 60
    assert time.perf_counter() - started > 1.5


async def test_the_preview_and_the_cost_limit(gateway: Gateway) -> None:
    prompt = await add_prompt(gateway)
    dataset = await add_dataset(gateway, HELLO, HELLO)
    options = {"prompt": prompt, "dataset": dataset}
    preview = await api(gateway, "POST", "/preview", options)
    [model] = preview["models"]
    assert (model["model"], model["role"], model["calls"]) == ("gemini/ok", "tested", 2)
    assert 0 < Decimal(preview["estimated_cost_usd"]) < Decimal(preview["highest_cost_usd"])
    assert model["requests_left_today"] is None
    assert gateway.upstream.requests == []

    reply = await api(gateway, "POST", "/runs", {**options, "max_cost_usd": "0.000001"}, expect=400)
    assert reply["error"]["code"] == "max_cost_exceeded"
    limit = preview["highest_cost_usd"]
    run = await api(gateway, "POST", "/runs", {**options, "max_cost_usd": limit}, expect=201)
    done = await until(gateway, run["id"], "finished")
    assert Decimal(done["cost_usd"]) <= Decimal(limit)


async def test_a_call_too_large_for_the_quota_is_refused_before_the_run(
    private_database: str,
) -> None:
    async with running_gateway(private_database, quota=SMALL_QUOTA) as gateway:
        await allow_evals(gateway)
        prompt = await add_prompt(gateway, "groq/ok", settings={})  # So up to 8,192 tokens.
        dataset = await add_dataset(gateway, HELLO)
        reply = await api(
            gateway, "POST", "/preview", {"prompt": prompt, "dataset": dataset}, expect=400
        )
        assert "Set a lower max_tokens" in reply["error"]["message"]
        prompt = await add_prompt(gateway, "groq/ok")
        preview = await api(gateway, "POST", "/preview", {"prompt": prompt, "dataset": dataset})
        assert preview["models"][0]["requests_left_today"] == 4
        assert preview["models"][0]["fits_today"] is True


async def test_only_a_few_runs_at_once(private_database: str) -> None:
    async with running_gateway(private_database, quota=SMALL_QUOTA) as gateway:
        await allow_evals(gateway)
        runs = [await start(gateway, *[HELLO] * 6, model="groq/ok") for _ in range(5)]
        options = {
            "prompt": {"name": "greeter", "version": 1},
            "dataset": {"name": "people", "version": 1},
        }
        reply = await api(gateway, "POST", "/runs", options, expect=429)
        assert reply["error"]["code"] == "too_many_runs"
        await until(gateway, runs[0], "waiting", "finished")
        await api(gateway, "POST", f"/runs/{runs[0]}/stop")
        await api(gateway, "POST", "/runs", options, expect=201)


async def test_normal_requests_stay_fast_during_a_run(gateway: Gateway) -> None:
    """Every check here would take longer than the universe has existed."""
    slow = {"type": "regex", "value": SLOW_PATTERN}
    heavy = {"type": "json_schema", "value": {"type": "string", "pattern": SLOW_PATTERN}}
    prompt = await add_prompt(
        gateway, "mock/echo", messages=[{"role": "user", "content": "{{input}}"}]
    )
    cases = [
        {"name": str(n), "input": json.dumps(SLOW_TEXT), "checks": [slow if n % 2 else heavy]}
        for n in range(6)
    ]
    dataset = await add_dataset(gateway, cases=cases)
    async with gateway.http() as client:

        async def one() -> float:
            started = time.perf_counter()
            reply = await client.post("/v1/chat/completions", json=ask("mock/echo"))
            assert reply.status_code == 200
            return time.perf_counter() - started

        quiet = sorted([await one() for _ in range(30)])
        run = await api(
            gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201
        )
        busy = []
        while (await api(gateway, "GET", f"/runs/{run['id']}"))["status"] == "running":
            busy.append(await one())
        busy.sort()
    done = await api(gateway, "GET", f"/runs/{run['id']}")
    assert done["errors"] == 6
    assert len(busy) > 30
    # Generous, because test machines are busy. A blocked event loop would show as whole seconds.
    assert busy[len(busy) // 2] < quiet[len(quiet) // 2] * 3 + 0.05
    assert busy[-1] < 0.6


async def test_few_calls_run_at_once_over_all_runs(gateway: Gateway) -> None:
    check = {"type": "contains", "value": "Answer"}
    runs = [await start(gateway, *[check] * 4, model="gemini/unique") for _ in range(3)]
    most = 0
    async with asyncio.timeout(15):
        while gateway.app.state.evals._runs:
            most = max(most, gateway.app.state.evals._busy)
            await asyncio.sleep(0.005)
    assert most == 2
    for run_id in runs:
        assert (await api(gateway, "GET", f"/runs/{run_id}"))["score"]["count"] == 4


# --- The judge -----------------------------------------------------------------------------------

HAS_HELLO = {"type": "judge", "value": 'The answer must say "hello".'}
HAS_BYE = {"type": "judge", "value": 'The answer must say "goodbye".'}


async def test_a_judge_decides(gateway: Gateway) -> None:
    run = await finish(gateway, HAS_HELLO, HAS_BYE, judge="mock/judge")
    assert run["score"]["count"] == 1
    [failed] = run["not_passed"]
    assert failed["judge_reason"] == "Missing: goodbye"
    assert run["judge"] == {"model": "mock/judge", "checked": None}


async def test_the_judge_is_not_asked_about_an_answer_that_has_failed(gateway: Gateway) -> None:
    wrong = {"type": "exact", "value": "Something else"}
    run = await finish(gateway, [wrong, HAS_HELLO], [HELLO, HAS_HELLO], judge="mock/judge")
    assert run["score"]["count"] == 1
    calls = [attempt.provider for attempt in await gateway.attempts()]
    assert sorted(calls) == ["gemini", "gemini", "mock"]


async def test_a_judge_that_does_not_give_a_verdict_is_an_error(gateway: Gateway) -> None:
    run = await finish(gateway, HAS_HELLO, judge="groq/ok")  # It says "Hello there".
    assert (run["score"], run["errors"]) == (None, 1)
    assert run["not_passed"][0]["error"] == "judge_invalid"
    # Repeating it asks only the judge again. The answer was saved.
    await api(gateway, "POST", f"/runs/{run['id']}/resume", {"retry": True})
    await until(gateway, run["id"], "finished")
    models = [attempt.provider for attempt in await gateway.attempts()]
    assert models == ["gemini", "groq", "groq"]


@pytest.mark.parametrize(
    ("checks", "judge", "problem"),
    [
        ([HAS_HELLO], "gemini/ok", "mark its own work"),
        ([HAS_HELLO], None, "choose a judge model"),
        ([HELLO], "mock/judge", "needs no judge"),
        ([HAS_HELLO], "groq/nothing", "does not exist"),
    ],
)
async def test_judges_that_are_refused(
    gateway: Gateway, checks: list[Any], judge: str | None, problem: str
) -> None:
    prompt, dataset = await add_prompt(gateway), await add_dataset(gateway, *checks)
    reply = await api(
        gateway,
        "POST",
        "/runs",
        {"prompt": prompt, "dataset": dataset, "judge": judge},
        expect=400,
    )
    assert problem in reply["error"]["message"]


def labelled(name: str, answer: str, label: bool, rubric: str) -> dict[str, Any]:
    return {"name": name, "input": "Hi", "answer": answer, "rubric": rubric, "label": label}


async def check_judge(gateway: Gateway, rubric: str, judge: str = "mock/judge") -> Any:
    answers = [
        labelled("good", "Hello!", True, rubric),
        labelled("bad", "Go away", False, rubric),
        labelled("rude", "Hello, idiot", False, rubric),
        labelled("french", "Bonjour", True, rubric),
    ]
    saved = await api(gateway, "POST", "/datasets", {"name": "labels", "labelled": answers})
    dataset = {"name": saved["name"], "version": saved["version"]}
    run = await api(gateway, "POST", "/runs", {"dataset": dataset, "judge": judge}, expect=201)
    return await until(gateway, run["id"], "finished")


async def test_checking_a_judge_against_labels(gateway: Gateway) -> None:
    rubric = str(HAS_HELLO["value"])
    run = await check_judge(gateway, rubric)
    found = run["agreement"]
    assert (found["agreed"]["count"], found["agreed"]["total"]) == (2, 4)
    assert (found["wrong_passes"]["count"], found["wrong_passes"]["total"]) == (1, 2)
    assert [case["name"] for case in found["wrong_passes"]["cases"]] == ["rude"]
    assert [case["name"] for case in found["wrong_fails"]["cases"]] == ["french"]
    assert run["score"] is None
    assert len(gateway.upstream.requests) == 0

    # Now runs with this judge and this rubric say how good it is. Any change makes that unknown.
    run = await finish(gateway, HAS_HELLO, judge="mock/judge")
    assert run["judge"]["checked"] == found
    run = await finish(gateway, HAS_HELLO, HAS_BYE, judge="mock/judge")
    assert run["judge"]["checked"] is None


async def test_a_judge_checked_with_other_instructions_counts_as_unchecked(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    await check_judge(gateway, str(HAS_HELLO["value"]))
    monkeypatch.setattr("app.evals.store.JUDGE_VERSION", 2)
    run = await finish(gateway, HAS_HELLO, judge="mock/judge")
    assert run["judge"]["checked"] is None


async def test_labelled_answers_cannot_test_a_prompt(gateway: Gateway) -> None:
    prompt = await add_prompt(gateway)
    await check_judge(gateway, str(HAS_HELLO["value"]))
    options = {
        "prompt": prompt,
        "dataset": {"name": "labels", "version": 1},
        "judge": "mock/judge",
    }
    reply = await api(gateway, "POST", "/runs", options, expect=400)
    assert "only check a judge" in reply["error"]["message"]


# --- Comparing -----------------------------------------------------------------------------------


async def test_comparing_lists_every_change(gateway: Gateway) -> None:
    def echo(prompt: str) -> dict[str, Any]:
        return {"messages": [{"role": "user", "content": prompt}]}

    checks = [{"type": "contains", "value": word} for word in ("old", "old", "new", "person")]
    dataset = await add_dataset(gateway, *checks)
    runs = []
    for wording in ("old {{input}}", "new {{input}}"):
        prompt = await add_prompt(gateway, "mock/echo", **echo(wording))
        run = await api(
            gateway, "POST", "/runs", {"prompt": prompt, "dataset": dataset}, expect=201
        )
        runs.append((await until(gateway, run["id"], "finished"))["id"])
    found = await api(gateway, "GET", f"/compare?old={runs[0]}&new={runs[1]}")
    assert [case["name"] for case in found["worse"]] == ["case-1", "case-2"]
    assert [case["name"] for case in found["better"]] == ["case-3"]
    assert found["worse"][0]["old_answer"] == "old person 1"
    assert found["worse"][0]["answer"] == "new person 1"
    assert (found["chance"], found["could_be_chance"]) == (1.0, True)
    assert found["not_compared"] == []


async def test_what_cannot_be_compared(gateway: Gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(old: str, new: str) -> str:
        reply = await api(gateway, "GET", f"/compare?old={old}&new={new}", expect=400)
        return str(reply["error"]["message"])

    first = (await finish(gateway, HELLO))["id"]
    other_data = (await finish(gateway, HELLO, HELLO))["id"]
    assert "different versions of the dataset" in await refused(first, other_data)

    monkeypatch.setattr("app.evals.store.SCORER_VERSION", 2)
    other_checks = (await finish(gateway, HELLO))["id"]
    assert "checks have changed" in await refused(first, other_checks)

    one, two = [
        (await finish(gateway, HAS_HELLO, judge=judge))["id"] for judge in ("mock/judge", "groq/ok")
    ]
    assert "different judges" in await refused(one, two)

    slow = await start(gateway, HELLO, model="gemini/silent")
    assert "is not finished" in await refused(first, slow)
    await api(gateway, "POST", f"/runs/{slow}/stop")


async def test_cases_with_errors_are_listed_apart(gateway: Gateway) -> None:
    good = (await finish(gateway, HELLO, HELLO))["id"]
    gateway.upstream.plan["ok"] = ["400"]
    broken = (await finish(gateway, HELLO, HELLO))["id"]
    found = await api(gateway, "GET", f"/compare?old={good}&new={broken}")
    assert (found["worse"], found["better"]) == ([], [])
    [missing] = found["not_compared"]
    assert missing["error"] == "provider_bad_request"


async def test_the_api_reports_an_unknown_run(gateway: Gateway) -> None:
    for run_id in (uuid.uuid4(), uuid.uuid7()):
        reply = await api(gateway, "GET", f"/runs/{run_id}", expect=404)
        assert reply["error"]["code"] == "not_found"
    async with gateway.http() as client:
        response: httpx.Response = await client.get("/v1/evals/runs/not-an-id")
    assert response.status_code == 400
