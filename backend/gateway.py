"""Tests prompts through the gateway: `python -m gateway eval --help`.

Set GATEWAY_API_KEY to a key with the evals permission, and GATEWAY_URL if the gateway is not local.

Exit codes, so that CI can tell a bad prompt from a broken setup:

    0  passed
    1  the quality is too low
    2  it could not be run, so nothing is known about the quality
"""

import argparse
import csv
import io
import json
import os
import sys
import time
import tomllib
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

from app.evals.stats import cases_needed

PASSED, TOO_LOW, COULD_NOT_RUN = 0, 1, 2

MAX_FILE_BYTES = 1_000_000  # The gateway accepts no larger request.
_LONGEST_SHOWN = 300
_RETRY_WAITS: tuple[int | None, ...] = (1, 2, 4, 8, None)

type Json = dict[str, Any]


class CannotRunError(Exception):
    pass


# --- Files -----------------------------------------------------------------------------------


def read_file(path: Path) -> str:
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise CannotRunError(f"{path} has {size:,} bytes. The limit is {MAX_FILE_BYTES:,}.")
        # utf-8-sig, because Excel puts a byte order mark at the start of a CSV file.
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotRunError(f"{path} cannot be read: {exc}") from exc


def read_prompt(path: Path) -> Json:
    try:
        return tomllib.loads(read_file(path))
    except tomllib.TOMLDecodeError as exc:
        raise CannotRunError(f"{path} is not valid TOML: {exc}") from exc


def read_rows(path: Path, columns: set[str], optional: set[str]) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(read_file(path), newline=""), strict=True)
    try:
        found = set(reader.fieldnames or ())
        if not columns <= found or not found <= columns | optional:
            wanted = ", ".join(sorted(columns)) + "".join(f", [{name}]" for name in optional)
            raise CannotRunError(f"{path} must have these columns: {wanted}")
        rows = list(reader)
    except csv.Error as exc:
        raise CannotRunError(f"{path} is not valid CSV: {exc}") from exc
    for number, row in enumerate(rows, 1):
        if None in row or None in row.values():
            raise CannotRunError(f"{path}: case {number} has the wrong number of columns")
    return rows


def read_cases(path: Path) -> Json:
    """A CSV file has one check for each case. A JSON file can have several."""
    if path.suffix.lower() == ".json":
        try:
            content = json.loads(read_file(path))
        except ValueError as exc:
            raise CannotRunError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(content, dict):
            raise CannotRunError(f'{path} must be an object with "cases"')
        return {"name": path.stem, **content}
    cases = []
    for number, row in enumerate(read_rows(path, {"input", "expected"}, {"id", "check"}), 1):
        name = row.get("id") or str(number)
        kind = row.get("check") or "exact"
        value: Any = row["expected"]
        if kind == "json_schema":
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise CannotRunError(f"{path}: case {name} has a schema that is not JSON") from exc
        cases.append(
            {"name": name, "input": row["input"], "checks": [{"type": kind, "value": value}]}
        )
    return {"name": path.stem, "cases": cases}


def read_labelled(path: Path) -> Json:
    labels = {"pass": True, "fail": False}
    labelled = []
    for number, row in enumerate(
        read_rows(path, {"question", "answer", "rubric", "label"}, {"id"}), 1
    ):
        name = row.get("id") or str(number)
        label = labels.get(row["label"].strip().lower())
        if label is None:
            # Before any call, so that nobody sees a verdict before they have finished labelling.
            raise CannotRunError(f"{path}: the label of case {name} must be pass or fail")
        labelled.append(
            {
                "name": name,
                "input": row["question"],
                "answer": row["answer"],
                "rubric": row["rubric"],
                "label": label,
            }
        )
    return {"name": path.stem, "labelled": labelled}


# --- The gateway -----------------------------------------------------------------------------


class Gateway:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def send(self, method: str, path: str, **options: Any) -> Json:
        """Tries again if the gateway is restarting or busy. Uploading twice changes nothing."""
        for wait in _RETRY_WAITS:
            problem = ""
            try:
                response = self._client.request(method, f"/v1/evals{path}", **options)
                if response.is_success:
                    return dict(response.json())
                problem = f"HTTP {response.status_code}: {_message(response)}"
                again = response.status_code in (429, 502, 503, 504)
            except httpx.TransportError as exc:
                problem, again = f"cannot reach {self._client.base_url}: {exc}", True
            except ValueError as exc:
                problem, again = f"the reply is not JSON: {exc}", False
            # A run must not be started twice because the first reply got lost.
            if wait is None or not again or path == "/runs":
                break
            time.sleep(wait)
        raise CannotRunError(problem)

    def start(self, options: Json, max_cost: Decimal | None) -> str:
        limit = {} if max_cost is None else {"max_cost_usd": str(max_cost)}
        return str(self.send("POST", "/runs", json={**options, **limit})["id"])

    def wait_for(self, run_id: str) -> Json:
        """Follow a run to its end. Ctrl+C stops the run too, so that it does not go on costing."""
        shown = 0
        try:
            while True:
                run = self.send("GET", f"/runs/{run_id}")
                done, cases = run["finished_cases"], run["cases"]
                if done > shown and (done == cases or done - shown >= cases / 4):
                    say(f"  {done} of {cases} cases")
                    shown = done
                if run["status"] == "finished":
                    return run
                if run["status"] == "stopped":
                    raise CannotRunError(
                        f"the run stopped: {run['reason']}. To go on: python -m gateway show"
                        f" {run_id} --resume"
                    )
                if run["status"] == "waiting":
                    raise CannotRunError(
                        f"the run is waiting until {_local(run['wait_until'])} ({run['reason']})."
                        f" It goes on by itself. See: python -m gateway show {run_id}"
                    )
                time.sleep(1)
        except KeyboardInterrupt:
            self.send("POST", f"/runs/{run_id}/stop")
            raise CannotRunError(f"run {run_id} was stopped") from None


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["message"])
    except ValueError, LookupError, TypeError:
        return "no explanation"


# --- Output ----------------------------------------------------------------------------------


def say(line: str = "") -> None:
    print(line, flush=True)


def quoted(text: str | None) -> str:
    """Text from a model or a file, as one safe line.

    JSON escapes line breaks and control characters. So an answer cannot rewrite the terminal, or
    start a line with "::", which GitHub Actions would obey as a command.
    """
    if text is None:
        return "(deleted after 30 days)"
    shown = json.dumps(text[:_LONGEST_SHOWN], ensure_ascii=False)
    return shown + (" ..." if len(text) > _LONGEST_SHOWN else "")


def percent(rate: float) -> str:
    return f"{rate:.1%}"


def rated(rate: Json) -> str:
    if not rate["total"]:
        return "0 of 0"
    return (
        f"{rate['count']} of {rate['total']} ({percent(rate['rate'])}, 95% interval"
        f" {percent(rate['low'])} to {percent(rate['high'])})"
    )


def money(amount: str | None) -> str:
    return "unknown" if amount is None else f"${Decimal(amount):.6f}"


def cost_of_run(run: Json) -> str:
    """The known cost, and what could be missing from it. An interrupted call is not free."""
    lost = run["interrupted_calls"]
    if not lost:
        return f"cost {money(run['cost_usd'])}"
    calls = "1 interrupted call" if lost == 1 else f"{lost} interrupted calls"
    return f"known cost {money(run['cost_usd'])}, plus {calls} that may have been billed"


def _local(time_text: str) -> str:
    return datetime.fromisoformat(time_text).astimezone().strftime("%Y-%m-%d %H:%M")


def show_preview(previews: Sequence[Json]) -> None:
    say("Before starting:")
    for preview in previews:
        for model in preview["models"]:
            say(
                f"  {model['calls']} calls to {model['model']} ({model['role']}):"
                f" about {money(model['estimated_cost_usd'])},"
                f" at most {money(model['highest_cost_usd'])}"
            )
    models = [model for preview in previews for model in preview["models"]]
    for name in sorted({model["model"] for model in models}):
        same = [model for model in models if model["model"] == name]
        if (requests := same[0]["requests_left_today"]) is None:
            continue
        calls, tokens = sum(m["calls"] for m in same), sum(m["needed_tokens"] for m in same)
        left = same[0]["tokens_left_today"]
        say(
            f"  {name}: needs {calls} requests and about {tokens:,} tokens. Evaluations may still"
            f" use {requests} and {left:,} today."
        )
        if calls > requests or tokens > left:
            say("    That does not fit in one day. The run will wait, then go on by itself.")
    providers = {model["model"].split("/")[0] for model in models}
    say(f"  The test data is sent to: {', '.join(sorted(providers))}")


def show_case(case: Json) -> None:
    error = case["error"]
    if error == "interrupted":
        error = "interrupted, and may have been billed"
    why = error or ", ".join(case["failed_checks"]) or case["status"]
    say(f"  - {quoted(case['name'])}: {why}{' (answer was cut off)' if case['cut_off'] else ''}")
    if "old_answer" in case:
        say(f"      old: {quoted(case['old_answer'])}")
        say(f"      new: {quoted(case['answer'])}")
    elif case["answer"] is not None:
        say(f"      answer: {quoted(case['answer'])}")
    if case["judge_reason"]:
        say(f"      judge: {quoted(case['judge_reason'])}")


def show_judge(judge: Json | None) -> None:
    if judge is None:
        return
    if judge["checked"] is None:
        say(f"Judge: {judge['model']}. NOT CHECKED against a person's labels with these rubrics.")
        return
    say(f"Judge: {judge['model']}, checked against a person's labels:")
    show_agreement(judge["checked"])


def show_agreement(checked: Json) -> None:
    say(f"  agreed: {rated(checked['agreed'])}")
    say(f"  passed a bad answer: {rated(checked['wrong_passes'])}")
    say(f"  failed a good answer: {rated(checked['wrong_fails'])}")


def show_score(run: Json, limit: float | None) -> None:
    prompt, score = run["prompt"], run["score"]
    say()
    say(f"{prompt['name']} version {prompt['version']}: {rated(score)}")
    say(f"  {cost_of_run(run)}, median time {run['median_latency_ms']} ms")
    if limit is not None and score["low"] <= limit <= score["high"]:
        say(
            f"  WARNING: {run['cases']} cases are too few to be sure. The true rate could be on"
            f" either side of {percent(limit)}."
        )


def show_no_score(run: Json) -> None:
    say()
    say(f"{run['prompt']['name']} version {run['prompt']['version']}: no score")
    say(f"  {cost_of_run(run)}")


def show_comparison(comparison: Json) -> None:
    worse, better = comparison["worse"], comparison["better"]
    say()
    say(f"Compared with the old prompt: {len(worse)} worse, {len(better)} better")
    if worse:
        say("Got worse:")
        for case in worse:
            show_case(case)
    if better:
        say("Got better:")
        for case in better:
            show_case(case)
    if comparison["could_be_chance"]:
        say(f"This difference could be chance (sign test, p = {comparison['chance']:.2f}).")
    else:
        say(f"This is unlikely to be chance (sign test, p = {comparison['chance']:.4f}).")
    say("Each case ran once. A model can answer differently next time, and this cannot show that.")


# --- Commands --------------------------------------------------------------------------------


def evaluate(gateway: Gateway, options: argparse.Namespace) -> int:
    if options.max_worse is not None and options.compare_with is None:
        raise CannotRunError("--max-worse needs --compare-with")
    limit: float | None = options.fail_below
    prompts = [read_prompt(options.prompt)]
    if options.compare_with is not None:
        prompts.append(read_prompt(options.compare_with))
    cases = read_cases(options.dataset)

    dataset = _version(gateway.send("POST", "/datasets", json=cases))
    versions = [_version(gateway.send("POST", "/prompts", json=prompt)) for prompt in prompts]
    if len(versions) == 2 and versions[0] == versions[1]:
        say("Both prompts are the same, so there is nothing to compare.")
        versions.pop()
    say(f"Dataset {dataset['name']} version {dataset['version']}")
    runs = [
        {
            "prompt": version,
            "dataset": dataset,
            "judge": options.judge,
            "use_cache": options.use_cache,
        }
        for version in versions
    ]
    previews = [gateway.send("POST", "/preview", json=run) for run in runs]
    show_preview(previews)
    count = len(cases.get("cases", ()))
    if limit is not None:
        needed = cases_needed(limit)
        if needed is None:
            say("  WARNING: no number of cases can show that a prompt is always right.")
        elif count < needed:
            say(
                f"  WARNING: with {count} cases, even a perfect score cannot show a true rate above"
                f" {percent(limit)}. That takes at least {needed}."
            )
    confirm(options, previews)

    results: list[Json] = []
    for run in runs:
        say(f"Running {run['prompt']['name']} version {run['prompt']['version']}")
        run_id = gateway.start(run, options.max_cost)
        say(f"  run {run_id}")
        results.append(gateway.wait_for(run_id))

    broken = [run for run in results if run["score"] is None]
    for run in results:
        if run["score"] is not None:
            show_score(run, limit)
        else:
            show_no_score(run)
        if run["not_passed"] and (len(results) == 1 or run in broken):
            say("Did not pass:")
            for case in run["not_passed"]:
                show_case(case)
    show_judge(results[0]["judge"])
    if broken:
        raise CannotRunError(
            f"{broken[0]['errors']} cases have no result, so there is no score. To repeat them,"
            f" and perhaps pay twice: python -m gateway show {broken[0]['id']} --retry"
        )

    problems = []
    new = results[0]
    if limit is not None and new["score"]["rate"] < limit:
        problems.append(f"the score {percent(new['score']['rate'])} is below {percent(limit)}")
    if len(results) == 2:
        comparison = gateway.send(
            "GET", "/compare", params={"old": results[1]["id"], "new": new["id"]}
        )
        show_comparison(comparison)
        worse = len(comparison["worse"])
        if options.max_worse is not None and worse > options.max_worse:
            problems.append(f"{worse} cases got worse, and {options.max_worse} are allowed")
    say()
    if problems:
        say(f"FAILED: {', and '.join(problems)}")
        return TOO_LOW
    say("PASSED")
    return PASSED


def check_judge(gateway: Gateway, options: argparse.Namespace) -> int:
    dataset = _version(gateway.send("POST", "/datasets", json=read_labelled(options.labels)))
    run = {"dataset": dataset, "judge": options.judge}
    preview = gateway.send("POST", "/preview", json=run)
    show_preview([preview])
    confirm(options, [preview])
    result = gateway.wait_for(gateway.start(run, options.max_cost))
    return show_judge_check(result)


def show_judge_check(result: Json) -> int:
    if result["agreement"] is None:
        say(f"  {cost_of_run(result)}")
        for case in result["not_passed"]:
            show_case(case)
        raise CannotRunError(f"{result['errors']} cases have no verdict")
    say()
    say(f"{result['judge']['model']} compared with a person's labels:")
    show_agreement(result["agreement"])
    say(f"  {cost_of_run(result)}")
    for kind, title in (("wrong_passes", "Passed, but bad"), ("wrong_fails", "Failed, but good")):
        for case in result["agreement"][kind]["cases"]:
            say(f"  - {title}: {quoted(case['name'])}")
            say(f"      judge: {quoted(case['judge_reason'])}")
    return PASSED


def show(gateway: Gateway, options: argparse.Namespace) -> int:
    if options.resume or options.retry:
        gateway.send("POST", f"/runs/{options.run}/resume", json={"retry": options.retry})
        run = gateway.wait_for(options.run)
    else:
        run = gateway.send("GET", f"/runs/{options.run}")
        if run["status"] != "finished":
            until = f" until {_local(run['wait_until'])}" if run["wait_until"] else ""
            say(f"{run['status']}{until}, {run['finished_cases']} of {run['cases']} cases")
            return PASSED
    if run["prompt"] is None:
        return show_judge_check(run)
    if run["score"] is not None:
        show_score(run, None)
    else:
        show_no_score(run)
    if run["not_passed"]:
        say("Did not pass:")
        for case in run["not_passed"]:
            show_case(case)
    show_judge(run["judge"])
    if run["score"] is None:
        raise CannotRunError(f"{run['errors']} cases have no result, so there is no score")
    return PASSED


def confirm(options: argparse.Namespace, previews: Sequence[Json]) -> None:
    """A person agrees to the cost, or a script sets a limit for all of it together."""
    if options.max_cost is not None:
        highest = [preview["highest_cost_usd"] for preview in previews]
        if None in highest:
            raise CannotRunError("a price is unknown, so --max-cost cannot be checked")
        if (total := sum(map(Decimal, highest), Decimal(0))) > options.max_cost:
            raise CannotRunError(f"this could cost up to {money(str(total))}, more than allowed")
        return
    try:
        answer = input("Start? [y/N] ")
    except EOFError:
        raise CannotRunError("set --max-cost when nobody can answer a question") from None
    if answer.strip().lower() not in ("y", "yes"):
        raise CannotRunError("not started")


def _version(saved: Json) -> Json:
    return {"name": saved["name"], "version": saved["version"]}


# --- Arguments -------------------------------------------------------------------------------


def _share(value: str) -> float:
    share = float(value)
    if not 0 <= share <= 1:
        raise ValueError
    return share


def _count(value: str) -> int:
    count = int(value)
    if count < 0:
        raise ValueError
    return count


def _dollars(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError
    return amount


def parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m gateway",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("eval", help="test a prompt on a dataset")
    run.set_defaults(action=evaluate)
    run.add_argument("prompt", type=Path, help="a TOML file with a name, model and messages")
    run.add_argument("--dataset", type=Path, required=True, help="a CSV or JSON file")
    run.add_argument("--compare-with", type=Path, metavar="PROMPT", help="also run this old prompt")
    run.add_argument("--fail-below", type=_share, metavar="RATE", help="for example 0.85")
    run.add_argument(
        "--max-worse", type=_count, metavar="N", help="fail if more cases than this got worse"
    )
    run.add_argument("--judge", metavar="MODEL", help="needed if the dataset has judge checks")
    run.add_argument("--use-cache", action="store_true", help="allow answers from the cache")

    check = commands.add_parser("check-judge", help="compare a judge with a person's labels")
    check.set_defaults(action=check_judge)
    check.add_argument("labels", type=Path, help="CSV: question, answer, rubric and label")
    check.add_argument("--judge", metavar="MODEL", required=True)

    for command in (run, check):
        command.add_argument(
            "--max-cost",
            type=_dollars,
            metavar="DOLLARS",
            help="start without asking, but only if it cannot cost more than this",
        )

    past = commands.add_parser("show", help="show a run, or go on with it")
    past.set_defaults(action=show)
    past.add_argument("run", help="the run's ID")
    past.add_argument("--resume", action="store_true", help="go on with a stopped run")
    past.add_argument(
        "--retry",
        action="store_true",
        help="go on, and repeat errors and interrupted calls. Those may be paid for twice",
    )
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # An answer can contain characters that a Windows terminal cannot show.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    try:
        options = parse(arguments)  # Wrong arguments end with 2 as well.
        key = os.environ.get("GATEWAY_API_KEY", "").strip()
        if not key:
            raise CannotRunError("GATEWAY_API_KEY is not set")
        url = os.environ.get("GATEWAY_URL", "").strip() or "http://127.0.0.1:8000"
        headers = {"Authorization": f"Bearer {key}"}
        with httpx.Client(base_url=url, headers=headers, timeout=30) as client:
            return int(options.action(Gateway(client), options))
    except CannotRunError as exc:
        print(f"COULD NOT RUN: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("COULD NOT RUN: interrupted", file=sys.stderr)
    except Exception as exc:
        # Python's own exit code for a crash is 1, which would look like a bad prompt.
        print(f"COULD NOT RUN: {type(exc).__name__}: {exc}", file=sys.stderr)
    return COULD_NOT_RUN


if __name__ == "__main__":
    sys.exit(main())
