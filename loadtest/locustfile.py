"""Sends the requests of one scenario and writes one line for each. See METHOD.md and run.sh."""

import csv
import gzip
import itertools
import json
import os
import random
import time
from pathlib import Path

import gevent
from locust import FastHttpUser, LoadTestShape, constant, constant_throughput, events, task

SCENARIO = os.environ["SCENARIO"]
OUT = Path(os.environ["OUT"])
SHORT = os.environ.get("SHORT") == "1"  # Only to see that the scripts work.

ROWS: list[list] = []
STARTED = time.time()

# --- What is asked -------------------------------------------------------------------------------

QUESTION = "Which of our three delivery options is the cheapest for a parcel of two kilograms?"
REPEATED = 0.3
CACHE_REQUESTS = 100 if SHORT else 2_000


def chat(kind: str, project: str, model: str, text: str = QUESTION) -> tuple[str, str, dict]:
    messages = [{"role": "user", "content": text}]
    return kind, project, {"model": model, "temperature": 0, "messages": messages}


HEALTH = ("livez", "", {})
PLAIN = chat("chat", "plain", "mock/echo")
BUDGET = chat("chat with a budget", "budget", "mock/fake-price")


def questions() -> list[str]:
    """The same list every time: 70% new questions, and 30% that were asked before."""
    choose = random.Random(1)
    repeats = round(CACHE_REQUESTS * REPEATED)
    is_new = [True] * (CACHE_REQUESTS - repeats - 1) + [False] * repeats
    choose.shuffle(is_new)
    asked: list[str] = []
    result = []
    for new in [True, *is_new]:  # The first one cannot be a repeat.
        if new:
            asked.append(f"{QUESTION} Order {len(asked):06}.")
            result.append(asked[-1])
        else:
            result.append(choose.choice(asked))
    return result


match SCENARIO:
    case "overhead":
        plan = itertools.cycle([HEALTH, PLAIN, BUDGET])
        users, wait, seconds = 5, constant_throughput(4), 60
    case "tool":
        plan, users, wait, seconds = itertools.cycle([HEALTH]), 64, constant(0), 10
    case "limit-plain":
        plan, users, wait, seconds = itertools.cycle([PLAIN]), 0, constant(0), None
    case "limit-budget":
        plan, users, wait, seconds = itertools.cycle([BUDGET]), 0, constant(0), None
    case "cache" | "nocache":
        plan = iter([chat(SCENARIO, SCENARIO, "mock/fake-price", text) for text in questions()])
        users, wait, seconds = 10, constant(0), 300  # It ends sooner, after the last question.
    case "fallback":
        names = ("fallback", "nofallback")
        plan = itertools.cycle([chat(name, name, "mock/rate-limit") for name in names])
        users, wait, seconds = 10, constant_throughput(2), 50
    case _:
        raise SystemExit(f"Unknown scenario: {SCENARIO}")


class App(FastHttpUser):
    wait_time = wait

    @task
    def ask(self) -> None:
        following = next(plan, None)
        if following is None:
            while len(ROWS) < CACHE_REQUESTS:  # The others are still waiting for answers.
                gevent.sleep(0.05)
            self.environment.runner.quit()
            gevent.sleep(60)
        kind, project, body = following
        if kind == "livez":
            self.client.get("/livez", name=kind)
            return
        headers = {"Authorization": f"Bearer {os.environ[f'KEY_{project.upper()}']}"}
        self.client.post("/v1/chat/completions", json=body, headers=headers, name=kind)


# --- How many at once ----------------------------------------------------------------------------

STEPS = (1, 2, 4, 8, 16, 32, 64, 128)
STEP_SECONDS, WARM_UP = (3, 1) if SHORT else (10, 2)
SLOWEST_P95 = 250.0


def step_is_fine(number: int) -> bool:
    start, end = number * STEP_SECONDS + WARM_UP, (number + 1) * STEP_SECONDS
    found = [row for row in ROWS if start <= row[1] < end]
    slow = sum(row[2] > SLOWEST_P95 for row in found)
    return bool(found) and all(row[3] == 200 for row in found) and slow <= 0.05 * len(found)


class Shape(LoadTestShape):
    checked = 0

    def tick(self) -> tuple[int, float] | None:
        """How many users there should be now. None ends the scenario."""
        now = self.get_run_time()
        if seconds is not None:
            return (users, users) if now < (6 if SHORT else seconds) else None
        number = int(now // STEP_SECONDS)
        while self.checked < number:
            if not step_is_fine(self.checked):
                return None
            self.checked += 1
        return (STEPS[number], STEPS[number]) if number < len(STEPS) else None


# --- What is written down ------------------------------------------------------------------------

busiest = 0.0


@events.test_start.add_listener
def begin(environment, **_) -> None:
    global STARTED
    STARTED = time.time()

    def look() -> None:
        global busiest
        while True:
            gevent.sleep(1)
            busiest = max(busiest, getattr(environment.runner, "current_cpu_usage", 0) or 0)

    gevent.spawn(look)


@events.request.add_listener
def note(name, response_time, response, start_time, **_) -> None:
    headers = getattr(response, "headers", None) or {}
    ROWS.append(
        [
            name,
            round(start_time - STARTED, 3),
            round(response_time, 2),
            getattr(response, "status_code", 0),
            headers.get("X-Cache", ""),
            headers.get("X-Gateway-Attempts", ""),
        ]
    )


@events.quitting.add_listener
def write(**_) -> None:
    with gzip.open(OUT / f"{SCENARIO}.csv.gz", "wt", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["kind", "second", "ms", "status", "cache", "attempts"])
        writer.writerows(ROWS)
    # A tool that needs a whole processor measures itself.
    report = {"locust_cpu_percent": round(busiest)}
    (OUT / f"{SCENARIO}.tool.json").write_text(json.dumps(report) + "\n", encoding="utf-8")
