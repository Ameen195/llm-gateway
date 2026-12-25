"""`python -m gateway`, run as a real process: its exit codes are what CI acts on."""

import asyncio
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

import gateway as command
from tests.conftest import Gateway, running_gateway
from tests.test_evals import allow_evals, query

SUPPORT = Path(__file__).parent.parent / "evals" / "support"
GOOD, BAD, CASES = (str(SUPPORT / name) for name in ("prompt.toml", "bad-prompt.toml", "cases.csv"))
GOOD_TEXT = Path(GOOD).read_text(encoding="utf-8")


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        await allow_evals(running)
        yield running


async def run(gateway: Gateway, *arguments: str, **environment: str) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "gateway",
        *arguments,
        cwd=Path(__file__).parent.parent,
        env={
            **os.environ,
            "GATEWAY_URL": gateway.url,
            "GATEWAY_API_KEY": gateway.key,
            "PYTHONIOENCODING": "utf-8",
            **environment,
        },
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(40):
        out, error = await process.communicate()
    assert process.returncode is not None
    return process.returncode, out.decode(), error.decode()


async def test_the_good_prompt_passes(gateway: Gateway) -> None:
    code, out, _ = await run(
        gateway, "eval", GOOD, "--dataset", CASES, "--fail-below", "0.85", "--max-cost", "0"
    )
    assert code == 0, out
    assert "30 of 30 (100.0%, 95% interval 88.4% to 100.0%)" in out
    assert "30 calls to mock/triage" in out
    assert out.strip().endswith("PASSED")


async def test_a_bad_prompt_above_the_limit_is_caught_by_the_comparison(gateway: Gateway) -> None:
    """It scores 90%. Only comparing it with the old prompt shows that it broke something."""
    limits = ("--fail-below", "0.85", "--max-cost", "0")
    code, out, _ = await run(gateway, "eval", BAD, "--dataset", CASES, *limits)
    assert code == 0
    assert "27 of 30 (90.0%" in out
    assert "too few to be sure" in out

    compared = ("--compare-with", GOOD, "--max-worse", "0")
    code, out, _ = await run(gateway, "eval", BAD, "--dataset", CASES, *limits, *compared)
    assert code == 1
    assert "3 worse, 0 better" in out
    for name in ("delivery-1", "delivery-2", "delivery-3"):
        assert f'"{name}"' in out
    assert "could be chance" in out
    assert "FAILED: 3 cases got worse, and 0 are allowed" in out

    code, out, _ = await run(gateway, "eval", BAD, "--dataset", CASES, *limits, *compared[:3], "3")
    assert code == 0


async def test_a_score_below_the_limit_fails(gateway: Gateway) -> None:
    code, out, _ = await run(
        gateway, "eval", BAD, "--dataset", CASES, "--fail-below", "0.95", "--max-cost", "0"
    )
    assert code == 1
    assert "FAILED: the score 90.0% is below 95.0%" in out


async def test_everything_that_stops_a_run_is_2(gateway: Gateway, tmp_path: Path) -> None:
    async def problem(*arguments: str, **environment: str) -> str:
        code, _, error = await run(gateway, *arguments, **environment)
        assert code == 2, error
        assert "Traceback" not in error
        return error

    basic = ("eval", GOOD, "--dataset", CASES)
    assert "usage" in await problem("eval")
    assert "usage" in await problem(*basic, "--fail-below", "85")
    assert "cannot be read" in await problem("eval", "nowhere.toml", "--dataset", CASES)
    assert "GATEWAY_API_KEY is not set" in await problem(*basic, GATEWAY_API_KEY="")
    assert "set --max-cost" in await problem(*basic)
    assert "needs --compare-with" in await problem(*basic, "--max-worse", "0")
    assert "HTTP 401" in await problem(*basic, "--max-cost", "0", GATEWAY_API_KEY="gw_wrong")
    broken = tmp_path / "broken.toml"
    broken.write_text("name = ", encoding="utf-8")
    assert "not valid TOML" in await problem("eval", str(broken), "--dataset", CASES)

    # Cases without a result: nothing is known, whatever the others say.
    prompt = tmp_path / "prompt.toml"
    prompt.write_text(GOOD_TEXT.replace("mock/triage", "gemini/400"), "utf-8")
    error = await problem("eval", str(prompt), "--dataset", CASES, "--max-cost", "1")
    assert "30 cases have no result" in error


async def test_a_price_above_the_limit_starts_nothing(gateway: Gateway, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.toml"
    prompt.write_text(GOOD_TEXT.replace("mock/triage", "gemini/ok"), "utf-8")
    code, _, error = await run(
        gateway, "eval", str(prompt), "--dataset", CASES, "--max-cost", "0.001"
    )
    assert code == 2
    assert "more than allowed" in error
    assert gateway.upstream.requests == []


async def test_a_gateway_that_is_down_is_2(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GATEWAY_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw_x")
    monkeypatch.setattr(command, "_RETRY_WAITS", (0, None))
    code = await asyncio.to_thread(command.main, ["eval", GOOD, "--dataset", CASES])
    assert code == 2
    assert "cannot reach" in capsys.readouterr().err


def test_an_unexpected_crash_is_2_and_not_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GATEWAY_API_KEY", "gw_x")
    monkeypatch.setattr(command, "read_prompt", lambda path: 1 / 0)
    assert command.main(["eval", GOOD, "--dataset", CASES]) == 2
    assert "ZeroDivisionError" in capsys.readouterr().err


async def test_a_small_dataset_gets_a_warning(gateway: Gateway, tmp_path: Path) -> None:
    cases = tmp_path / "few.csv"
    cases.write_text("input,expected\nA refund please,billing\n", encoding="utf-8")
    code, out, _ = await run(
        gateway, "eval", GOOD, "--dataset", str(cases), "--fail-below", "0.85", "--max-cost", "0"
    )
    assert code == 0
    assert "with 1 cases, even a perfect score cannot show a true rate above 85.0%" in out
    assert "at least 23" in out


async def test_answers_cannot_give_commands_to_github(gateway: Gateway, tmp_path: Path) -> None:
    attack = "x\n::error::fake\r\n::add-mask::y \x1b[2J"
    dataset = tmp_path / "attack.json"
    check = {"type": "exact", "value": "something else"}
    case = {"name": "::warning::", "input": attack, "checks": [check]}
    dataset.write_text(json.dumps({"cases": [case]}), encoding="utf-8")
    prompt = tmp_path / "echo.toml"
    prompt.write_text(
        'name = "echo"\nmodel = "mock/echo"\n[[messages]]\nrole = "user"\ncontent = "{{input}}"\n',
        encoding="utf-8",
    )
    _, out, _ = await run(
        gateway, "eval", str(prompt), "--dataset", str(dataset), "--max-cost", "0"
    )
    assert "::error::" in out
    assert not [line for line in out.splitlines() if line.lstrip().startswith("::")]
    assert "\x1b" not in out


async def test_a_stopped_run_can_be_continued(gateway: Gateway, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.toml"
    text = GOOD_TEXT.replace("mock/triage", "gemini/no-usage")
    prompt.write_text(text, "utf-8")
    cases = tmp_path / "cases.csv"
    cases.write_text("input,expected\n" + "hi,Hello there\n" * 6, encoding="utf-8")
    await gateway.budget("0")
    code, out, error = await run(
        gateway, "eval", str(prompt), "--dataset", str(cases), "--max-cost", "1"
    )
    assert code == 2
    assert "the run stopped: budget_exceeded" in error
    run_id = out.split("  run ")[1].split()[0]
    assert run_id in error
    code, out, _ = await run(gateway, "show", run_id)
    assert (code, out.strip()) == (0, "stopped, 0 of 6 cases")
    await gateway.budget("1")
    code, out, _ = await run(gateway, "show", run_id, "--resume")
    assert code == 0
    assert "6 of 6 (100.0%" in out


async def test_interrupted_calls_are_never_shown_as_free(gateway: Gateway, tmp_path: Path) -> None:
    code, out, _ = await run(gateway, "eval", GOOD, "--dataset", CASES, "--max-cost", "0")
    assert code == 0
    assert "cost $0.000000, median" in out
    run_id = out.split("  run ")[1].split()[0]
    lose = "UPDATE eval_results SET interrupted_calls = 1, status = :status WHERE id = :id"
    ids = await query(gateway, "SELECT id FROM eval_results WHERE run_id = :run", run=run_id)

    # Repeated since then: there is a score, but the cost is still not certain.
    await query(gateway, lose, status="passed", id=ids[0].id)
    code, out, _ = await run(gateway, "show", run_id)
    assert code == 0
    assert "known cost $0.000000, plus 1 interrupted call that may have been billed" in out

    await query(gateway, lose, status="interrupted", id=ids[1].id)
    await query(
        gateway, "UPDATE eval_results SET error_code = 'interrupted' WHERE id = :id", id=ids[1].id
    )
    code, out, _ = await run(gateway, "show", run_id)
    assert code == 2
    assert "plus 2 interrupted calls that may have been billed" in out
    assert "interrupted, and may have been billed" in out


# --- Checking a judge ------------------------------------------------------------------------


def label_file(tmp_path: Path, *labels: str) -> str:
    path = tmp_path / "labels.csv"
    rows = "".join(
        f'{n},Hi,{answer},"Must say ""hello"".",{label}\n'
        for n, (answer, label) in enumerate(zip(("Hello!", "Go away"), labels, strict=True), 1)
    )
    path.write_text(f"id,question,answer,rubric,label\n{rows}", encoding="utf-8")
    return str(path)


async def test_checking_a_judge(gateway: Gateway, tmp_path: Path) -> None:
    code, out, _ = await run(
        gateway,
        "check-judge",
        label_file(tmp_path, "pass", " FAIL "),
        "--judge",
        "mock/judge",
        "--max-cost",
        "0",
    )
    assert code == 0
    assert "agreed: 2 of 2" in out
    assert "cost $0.000000" in out


@pytest.mark.parametrize("missing", ["", "?", "yes"])
async def test_no_verdicts_before_every_answer_has_a_label(
    gateway: Gateway, tmp_path: Path, missing: str
) -> None:
    code, out, error = await run(
        gateway, "check-judge", label_file(tmp_path, "pass", missing), "--judge", "mock/judge"
    )
    assert code == 2
    assert "the label of case 2 must be pass or fail" in error
    assert out == ""
    assert await gateway.logs() == []


# --- Files -----------------------------------------------------------------------------------


def write(tmp_path: Path, content: str | bytes, name: str = "cases.csv") -> Path:
    path = tmp_path / f"{uuid.uuid4().hex}-{name}"
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return path


def test_csv_from_excel(tmp_path: Path) -> None:
    rows = ["id,input,expected,check", 'a,"one, two",x,contains', ',b,"{""type"": 1}",json_schema']
    content = "\ufeff" + "\r\n".join(rows) + "\r\n"
    first, second = command.read_cases(write(tmp_path, content))["cases"]
    assert first == {
        "name": "a",
        "input": "one, two",
        "checks": [{"type": "contains", "value": "x"}],
    }
    assert (second["name"], second["checks"][0]["value"]) == ("2", {"type": 1})


@pytest.mark.parametrize(
    ("content", "name", "problem"),
    [
        ("input\nx\n", "a.csv", "must have these columns"),
        ("input,expected,expcted\nx,y,z\n", "a.csv", "must have these columns"),
        ("input,expected\nx\n", "a.csv", "wrong number of columns"),
        ("input,expected\nx,y,z\n", "a.csv", "wrong number of columns"),
        ('input,expected\n"x,y\n', "a.csv", "not valid CSV"),
        ("input,expected,check\nx,{,json_schema\n", "a.csv", "not JSON"),
        ("[]", "a.json", "must be an object"),
        ("{", "a.json", "not valid JSON"),
        (b"\xff\xfe\x00", "a.csv", "cannot be read"),
        ("x" * 1_000_001, "a.csv", "The limit is 1,000,000"),
    ],
)
def test_files_that_are_refused(
    tmp_path: Path, content: str | bytes, name: str, problem: str
) -> None:
    with pytest.raises(command.CannotRunError, match=problem):
        command.read_cases(write(tmp_path, content, name))


async def test_runs_of_the_command_are_in_the_log(gateway: Gateway) -> None:
    await run(gateway, "eval", GOOD, "--dataset", CASES, "--max-cost", "0")
    rows: list[Any] = await gateway.logs()
    assert len(rows) == 30
    assert len({row.eval_run_id for row in rows}) == 1
    [saved] = await query(
        gateway, "SELECT status FROM eval_runs WHERE id = :id", id=rows[0].eval_run_id
    )
    assert saved.status == "finished"
