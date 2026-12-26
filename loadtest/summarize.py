"""Turns the raw numbers into RESULTS.md: `python loadtest/summarize.py`. Needs only Python 3.12.

A test runs this again, and fails if RESULTS.md says anything else than the raw numbers do.
"""

import csv
import gzip
import json
import sys
from decimal import Decimal
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
STEPS = (1, 2, 4, 8, 16, 32, 64, 128)
STEP_SECONDS, WARM_UP, SLOWEST_P95 = 10, 2, 250.0
OVERHEAD_WARM_UP = 5

type Row = dict[str, str]
type Step = tuple[int, float, float, float, int]  # at once, requests a second, p50, p95, errors


def read(folder: Path, scenario: str) -> list[Row]:
    with gzip.open(folder / f"{scenario}.csv.gz", "rt", encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def between(rows: list[Row], start: float, end: float) -> list[Row]:
    return [row for row in rows if start <= float(row["second"]) < end]


def times(rows: list[Row]) -> list[float]:
    return [float(row["ms"]) for row in rows]


def percentile(values: list[float], percent: int) -> float:
    """The smallest value that at least this share of the values does not exceed."""
    ordered = sorted(values)
    return ordered[max(0, -(-len(ordered) * percent // 100) - 1)]


# --- The measures --------------------------------------------------------------------------------


def overhead(folder: Path) -> dict[str, float]:
    rows = between(read(folder, "overhead"), OVERHEAD_WARM_UP, 1e9)
    found = {}
    for kind in ("livez", "chat", "chat with a budget"):
        one = times([row for row in rows if row["kind"] == kind])
        found[f"{kind} p50"], found[f"{kind} p95"] = percentile(one, 50), percentile(one, 95)
    return found


def steps(folder: Path, scenario: str) -> list[Step]:
    rows = read(folder, scenario)
    found = []
    for number, users in enumerate(STEPS):
        start, end = number * STEP_SECONDS + WARM_UP, (number + 1) * STEP_SECONDS
        step = between(rows, start, end)
        if step:
            one = times(step)
            errors = sum(row["status"] != "200" for row in step)
            rate = len(step) / (end - start)
            found.append((users, rate, percentile(one, 50), percentile(one, 95), errors))
    return found


def highest(found: list[Step]) -> float:
    """The most requests a second in a step without errors and with p95 within the limit."""
    return max((rate for _, rate, _, p95, bad in found if not bad and p95 <= SLOWEST_P95), default=0)


def cache(folder: Path) -> dict[str, float]:
    with (folder / "costs.csv").open(encoding="utf-8", newline="") as file:
        costs = list(csv.DictReader(file))

    def cost(project: str) -> Decimal:
        return sum((Decimal(r["cost_usd"]) for r in costs if r["project"] == project), Decimal(0))

    rows = read(folder, "cache")
    hits = [row for row in rows if row["cache"] == "HIT"]
    misses = [row for row in rows if row["cache"] == "MISS"]
    return {
        "questions": len(rows),
        "hits": 100 * len(hits) / len(rows),
        "without": float(cost("nocache")),
        "with": float(cost("cache")),
        "saved": float(100 * (1 - cost("cache") / cost("nocache"))),
        "hit p50": percentile(times(hits), 50),
        "miss p50": percentile(times(misses), 50),
    }


def fallback(folder: Path) -> dict[str, float]:
    rows = read(folder, "fallback")
    found: dict[str, float] = {}
    for kind in ("fallback", "nofallback"):
        one = [row for row in rows if row["kind"] == kind]
        answered = sum(row["status"] == "200" for row in one)
        found |= {
            f"{kind} requests": len(one),
            f"{kind} answered": 100 * answered / len(one),
            f"{kind} p50": percentile(times(one), 50),
            f"{kind} p95": percentile(times(one), 95),
            f"{kind} slowest": max(times(one)),
        }
    return found


def tool(folder: Path) -> tuple[int, float]:
    """(the most that Locust needed of one processor, in %, answers a second from /livez)"""
    files = [folder / f"limit-{kind}.tool.json" for kind in ("plain", "budget")]
    busiest = max(json.loads(file.read_text())["locust_cpu_percent"] for file in files)
    return busiest, len(between(read(folder, "tool"), 2, 10)) / 8


# --- The page ------------------------------------------------------------------------------------


def table(head: list[str], rows: list[list[str]]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def by_run(runs: list[dict[str, float]], names: dict[str, str], show: str = "{:.1f}") -> str:
    """A line for each measure: every run, and the median of them."""
    head = ["", *(f"Run {number + 1}" for number in range(len(runs))), "Median"]
    rows = []
    for key, name in names.items():
        values = [run[key] for run in runs]
        rows.append([name, *map(show.format, values), f"**{show.format(median(values))}**"])
    return table(head, rows)


def page(results: Path) -> str:
    folders = sorted(results.glob("run-*"))
    computer = (results / "computer.md").read_text(encoding="utf-8").strip()
    limits = [
        {kind: highest(steps(folder, f"limit-{kind}")) for kind in ("plain", "budget")}
        for folder in folders
    ]
    cached = [cache(folder) for folder in folders]
    failed = [fallback(folder) for folder in folders]
    tools = [tool(folder) for folder in folders]

    def every_step(kind: str) -> str:
        rows = [
            [f"{number + 1}", f"{users}", f"{rate:.0f}", f"{p50:.1f}", f"{p95:.1f}", f"{errors}"]
            for number, folder in enumerate(folders)
            for users, rate, p50, p95, errors in steps(folder, f"limit-{kind}")
        ]
        head = ["Run", "At once", "Requests a second", "p50 ms", "p95 ms", "Errors"]
        return table(head, rows)

    parts = [
        "# Load test: results",
        """\
**Measured on one PC, with the mock instead of real AI models. This says nothing about the speed of
the public server on Render, or of Gemini and Groq.** [METHOD.md](METHOD.md) was committed before
measuring. Every request is in [`results/`](results), one line each, and
`python loadtest/summarize.py` makes this page from them.""",
        computer,
        "## Overhead",
        """\
In milliseconds, at 20 requests a second. The mock answers at once, so all of this is the gateway,
plus HTTP and the network inside Docker. `/livez` does nothing, which shows how much those two take.""",
        by_run(
            [overhead(folder) for folder in folders],
            {
                "livez p50": "`/livez`, p50",
                "livez p95": "`/livez`, p95",
                "chat p50": "Chat, p50",
                "chat p95": "Chat, p95",
                "chat with a budget p50": "Chat with a budget, p50",
                "chat with a budget p95": "Chat with a budget, p95",
            },
        ),
        """\
Five clients ask at the same moment and then pause, so most requests wait for another one. One client
alone gets its answers sooner, as the first line for each run below shows.""",
        "## Requests a second",
        "The most in one step without an error and with p95 at most 250 ms, for one gateway process.",
        by_run(limits, {"plain": "Chat", "budget": "Chat with a budget"}, "{:.0f}"),
        """\
**The runs differ a lot,** and one was much slower from the start. The desktop's other programs share
the processor, so read these as "a few hundred", not as exact numbers.""",
        "Every step, chat:",
        every_step("plain"),
        "Every step, chat with a budget:",
        every_step("budget"),
        f"""\
**Was the tool the limit?** No. Locust needed at most {max(busiest for busiest, _ in tools)}% of one processor in
these steps, and got {median(rate for _, rate in tools):,.0f} answers a second from `/livez`.""",
        "## Cache",
        f"""\
The same {cached[0]["questions"]:,} questions with and without the cache, at the mock's made-up price.
**30% are repeats because the test was written that way,** so the saving is not a discovery. It shows
whether the cache finds the repeats, and whether the bill goes down by as much.""",
        by_run(
            cached,
            {
                "hits": "Answered from the cache, %",
                "without": "Cost without the cache, made-up $",
                "with": "Cost with the cache, made-up $",
                "saved": "Saved, %",
                "hit p50": "From the cache, p50 ms",
                "miss p50": "Not from the cache, p50 ms",
            },
        ),
        "## Fallback",
        f"""\
The first model refuses every request with "too busy, try again in 1 second" (a 429).
{sum(run["fallback requests"] for run in failed):,} requests in all with a fallback, and
{sum(run["nofallback requests"] for run in failed):,} without one.""",
        by_run(
            failed,
            {
                "fallback answered": "With a fallback, answered, %",
                "nofallback answered": "Without one, answered, %",
                "fallback p50": "With a fallback, p50 ms",
                "fallback p95": "With a fallback, p95 ms",
                "fallback slowest": "With a fallback, slowest ms",
            },
        ),
        """\
**Every fallback took about a second.** The gateway waits the second that the busy model asks for,
tries it once more, and only then switches. It never leaves a busy model alone, because busy is not
broken. A model with server errors is left alone after 5 failures, but this test did not measure that.
Because each answer took a second, there were about 10 requests a second instead of the planned 20.""",
    ]
    return "\n\n".join(parts) + "\n"


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "results"
    target = folder / "RESULTS.md" if len(sys.argv) > 1 else HERE / "RESULTS.md"
    target.write_text(page(folder), encoding="utf-8", newline="\n")
