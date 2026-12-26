"""Makes the dashboard's sample data: `python -m sample.make` with Postgres and Redis running.

The gateway is the real one, so retries, fallbacks, caching, prices and logs all work as they do
in production. Only the providers are fake: local servers whose failures, speeds, token counts and
answers are made up. No request leaves this computer, and the data says nothing about the real
Gemini or Groq.

It uses a temporary database. The times are spread over 30 days afterwards, and the page moves them
to the visitor's own time.
"""

import asyncio
import json
import random
import sys
import tomllib
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.admin.evals import load_comparison, load_runs
from app.admin.overview import Days, load_overview
from app.admin.projects import load_projects
from app.admin.requests import RequestDetail, RequestSummary, load_request
from app.admin.shown import Shown
from app.main import create_app
from app.providers.base import ChatRequest
from app.providers.catalog import Catalog, load_catalog
from app.providers.mock import MockProvider
from app.services.log_writer import TEXT_RETENTION_DAYS
from gateway import read_cases, read_prompt
from sample import conversations as said
from sample.conversations import Conversation
from tests.conftest import create_key, make_settings, migrated_temporary_database
from tests.servers import serve

BACKEND = Path(__file__).parent.parent
OUTPUT = BACKEND.parent / "frontend" / "src" / "sample"
MOCK_REPLIES = BACKEND.parent / "frontend" / "tests" / "mock-replies.json"
SUPPORT = BACKEND / "evals" / "support"

LITE, HELIUM = "gemini/gemini-3.5-flash-lite", "gemini/gemini-helium"
SMALL, LARGE = "groq/openai/gpt-oss-20b", "groq/openai/gpt-oss-120b"
FALLBACKS = {LITE: [SMALL], HELIUM: [LARGE]}

MINUTE, HOUR, DAY = 60.0, 3_600.0, 86_400.0

# Days since a project was created, and its monthly budget in dollars.
FIRST_USED: dict[str, tuple[int, str | None]] = {
    "support-chat": (171, "0.25"),
    "shop-search": (98, None),
    "newsletter": (41, "0.05"),
}
# For the tests only. The page has to show it as text.
SCRIPT = "<script>document.title = 'This ran'</script> <b>bold</b>"


@dataclass
class Sent:
    """One request that an app sends."""

    project: str
    model: str
    said: Conversation
    ago: float  # seconds before now
    # What the providers do with each call for it. After these, they answer.
    problems: list[str] = field(default_factory=list)
    stream: bool = False
    cached: bool = True
    leaves: bool = False  # hangs up in the middle of the answer
    example: str | None = None

    @property
    def body(self) -> dict[str, Any]:
        rules = {
            "support-chat": said.SUPPORT_RULES,
            "shop-search": said.SEARCH_RULES,
            "newsletter": said.NEWS_RULES,
        }[self.project]
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": rules},
                {"role": "user", "content": self.said.prompt},
            ],
            "max_tokens": 400,
            "temperature": 0 if self.cached else 0.7,
            "stream": self.stream,
        }


class FakeProviders:
    """Both providers in one server. The question decides what happens."""

    def __init__(self, dice: random.Random) -> None:
        self._dice = dice
        self.replies: dict[str, str] = {}
        self.problems: dict[str, list[str]] = defaultdict(list)

    @property
    def app(self) -> Starlette:
        return Starlette(routes=[Route("/v1/chat/completions", self._chat, methods=["POST"])])

    def expect(self, sent: Sent) -> None:
        self.replies[sent.said.prompt] = sent.said.reply
        self.problems[sent.said.prompt] += sent.problems

    async def _chat(self, request: Request) -> Response:
        body = await request.json()
        prompt = body["messages"][-1]["content"]
        problem = self.problems[prompt].pop(0) if self.problems[prompt] else None
        if problem == "silent":
            await asyncio.sleep(30)
        if problem is not None:
            await asyncio.sleep(self._dice.uniform(0.08, 0.4))
            wait = {"Retry-After": "1"} if problem == "429" else {}
            return JSONResponse({"error": {"message": "simulated"}}, int(problem), headers=wait)

        # The same range for every model. A difference would look like a claim about them.
        seconds = self._dice.uniform(0.4, 1.9)
        reply = self.replies[prompt]
        words = sum(len(message["content"].split()) for message in body["messages"])
        thinking = self._dice.randint(40, 160)
        output = round(len(reply.split()) * 1.4) + thinking
        usage = {"prompt_tokens": round(words * 1.4) + 8, "completion_tokens": output}
        usage["total_tokens"] = sum(usage.values())
        if body.get("stream"):
            events = self._events(reply, usage, seconds)
            return StreamingResponse(events, media_type="text/event-stream")
        await asyncio.sleep(seconds)
        choice = {"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}
        return JSONResponse(
            {
                "id": "sample",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{"index": 0, **choice}],
                "usage": usage,
            }
        )

    async def _events(self, reply: str, usage: dict[str, int], seconds: float) -> Any:
        def event(delta: dict[str, str], finish: str | None = None, **more: Any) -> str:
            chunk = {
                "id": "sample",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "sample",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                **more,
            }
            return f"data: {json.dumps(chunk)}\n\n"

        await asyncio.sleep(seconds / 2)
        words = reply.split(" ")
        for word in words:
            yield event({"content": f"{word} "})
            await asyncio.sleep(seconds / 2 / len(words))
        yield event({}, "stop", usage=usage)
        yield "data: [DONE]\n\n"


@dataclass
class Window:
    """A stretch of time, and how many of its requests go wrong in which way."""

    start: float  # seconds before now
    end: float
    requests: int
    retried: int  # the second try works
    switched: int  # the other provider answers
    both_failed: int
    failed: int  # in the app without a fallback
    silent: int = 0  # the provider never answers
    left: int = 0  # the app hangs up in the middle
    # Days before now at which each repeated question is asked again and again.
    repeats: tuple[float, ...] = ()


# Every period that the page can show has one before it that is about as busy. Some things were
# better then and some were worse, as in an ordinary shop. All of it is made up.
RECENT = [
    Window(25 * MINUTE, DAY, 54, 3, 3, 1, 2, repeats=(0.83,)),
    Window(DAY, 2 * DAY, 56, 3, 2, 2, 4, left=1, repeats=(1.85,)),
    Window(2 * DAY, 7 * DAY, 92, 6, 5, 1, 2, silent=1, left=2, repeats=(4.5,)),
    Window(7 * DAY, 14 * DAY, 268, 10, 9, 5, 12, left=3, repeats=(9, 12.5)),
    Window(14 * DAY, 29.5 * DAY, 250, 14, 9, 3, 6, left=3, repeats=(20, 26)),
]
# Only to compare the last 30 days with. Nobody can open these.
EARLIER = [
    Window(30.5 * DAY, 59 * DAY, 700, 27, 18, 9, 24, left=5, repeats=(34, 40, 45, 50, 55, 58)),
]


def traffic(dice: random.Random, windows: list[Window]) -> list[Sent]:
    """What three apps ask. The newsletter is younger than the others."""
    numbers = iter(dice.sample(range(1_000, 9_999), 900))

    def fresh(options: list[Conversation], low: int | None = None, high: int = 90) -> Conversation:
        chosen = dice.choice(options)
        number = next(numbers) if low is None else dice.randint(low, high)
        return Conversation(chosen.prompt.format(n=number), chosen.reply.format(n=number))

    sent = []
    for window in windows:
        share = [12, 7, 3 if window.start < 30 * DAY else 0]
        here = []
        for app in dice.choices(["support", "search", "news"], share, k=window.requests):
            ago = dice.uniform(window.start, window.end)
            if app == "support":
                streamed = dice.random() < 0.6
                here.append(Sent("support-chat", LITE, fresh(said.SUPPORT), ago, stream=streamed))
            elif app == "search":
                model = dice.choice([SMALL, LITE])
                question = fresh(said.SEARCH, 2)
                here.append(Sent("shop-search", model, question, ago, cached=False))
            else:
                model = dice.choice([HELIUM, LARGE])
                question = fresh(said.NEWS, 5)
                here.append(Sent("newsletter", model, question, ago, cached=False))

        def some(times: int, fits: Callable[[Sent], bool], here: list[Sent] = here) -> list[Sent]:
            return dice.sample(
                [r for r in here if not r.problems and not r.leaves and fits(r)], times
            )

        def has_fallback(request: Sent) -> bool:
            return request.project != "shop-search" and request.model in FALLBACKS

        for request in some(window.silent, lambda r: has_fallback(r) and not r.stream):
            request.problems = ["silent"]
        for request in some(window.switched, has_fallback):
            request.problems = ["500", "503"]
        for request in some(window.both_failed, has_fallback):
            request.problems = ["503"] * 4
        for request in some(window.failed, lambda r: r.project == "shop-search"):
            request.problems = dice.choice([["500", "503"], ["400"]])
        for request in some(window.retried, lambda _: True):
            request.problems = [dice.choice(["503", "503", "429"])]
        for request in some(window.left, lambda r: r.stream):
            request.leaves = True
        sent += here
    return sent


def repeats(dice: random.Random, windows: list[Window]) -> list[list[Sent]]:
    """The same questions again and again. The first of each group fills the cache."""
    groups = []
    for project, model, options in (
        ("support-chat", LITE, said.SUPPORT_REPEATED),
        ("shop-search", SMALL, said.SEARCH_REPEATED),
    ):
        for question in options:
            for start in (day * DAY for window in windows for day in window.repeats):
                times = sorted((dice.uniform(0, 19 * HOUR) for _ in range(5)), reverse=True)
                groups.append([Sent(project, model, question, start - after) for after in times])
                groups[-1].insert(0, Sent(project, model, question, start))
    return [sorted(group, key=lambda request: -request.ago) for group in groups]


def outage(dice: random.Random) -> list[Sent]:
    """One model is down for a while. After enough failures the gateway stops asking it."""
    start = 2.2 * DAY
    return [
        Sent(
            "support-chat",
            HELIUM,
            Conversation(f"Summarise complaint {number}.", f"Complaint {number}: late parcel."),
            start - minute * MINUTE,
            problems=["503", "503"],
        )
        for minute, number in enumerate(dice.sample(range(100, 999), 14))
    ]


EXAMPLES = [
    Sent("support-chat", LITE, said.FALLBACK, 4 * MINUTE, ["500", "503"], example="fallback"),
    Sent("support-chat", LITE, said.RETRY, 9 * MINUTE, ["503"], stream=True, example="retry"),
]
CACHED_EXAMPLE = Sent("support-chat", LITE, said.CACHED, 13 * MINUTE, example="cached")
MISSPELLED = Sent("shop-search", said.MISSPELLED_MODEL, said.SEARCH_REPEATED[0], 21 * MINUTE)


@dataclass
class Sender:
    url: str
    keys: dict[str, str]
    fakes: FakeProviders
    sent: dict[str, Sent] = field(default_factory=dict)  # by request ID

    async def send(self, client: httpx.AsyncClient, request: Sent) -> None:
        self.fakes.expect(request)
        name = f"sample-{len(self.sent) + 1:04}"
        self.sent[name] = request
        headers = {"Authorization": f"Bearer {self.keys[request.project]}", "X-Request-ID": name}
        with suppress(httpx.RemoteProtocolError):
            async with client.stream(
                "POST", f"{self.url}/v1/chat/completions", json=request.body, headers=headers
            ) as response:
                lines = 0
                async for _ in response.aiter_lines():
                    lines += 1
                    if request.leaves and lines > 8:
                        return

    async def send_in_order(self, client: httpx.AsyncClient, requests: list[Sent]) -> None:
        for request in requests:
            await self.send(client, request)


async def make(database_url: str) -> dict[str, Any]:
    dice = random.Random(7)  # noqa: S311
    fakes = FakeProviders(dice)
    real = load_catalog()
    async with serve(fakes.app) as providers_url:
        local = {"base_url": f"{providers_url}/v1", "quota": None}
        catalog = Catalog(
            gemini=real.gemini.model_copy(update=local), groq=real.groq.model_copy(update=local)
        )
        settings = make_settings(
            database_url=SecretStr(database_url),
            gemini_api_key=SecretStr("not-a-real-key"),
            groq_api_key=SecretStr("not-a-real-key"),
            provider_response_timeout_with_fallback_seconds=6,
            provider_response_timeout_seconds=6,
        )
        app = create_app(settings, catalog)
        async with serve(app) as url:
            engine: AsyncEngine = app.state.engine
            keys = {
                name: await create_key(engine, name)
                for name in ("support-chat", "shop-search", "newsletter")
            }
            await _set_up(engine)
            sender = Sender(url, keys, fakes)
            limits = httpx.Limits(max_connections=40)
            async with httpx.AsyncClient(timeout=60, limits=limits) as client:
                await _ordinary_days(client, sender, dice, EARLIER)
                await app.state.log_writer.settled()
                # That was another month, so it does not count towards this one's budget. And the
                # cache has forgotten its answers.
                async with engine.begin() as connection:
                    await connection.execute(text("DELETE FROM budget_months"))
                    await connection.execute(
                        text("UPDATE projects SET cache_secret = md5(random()::text)")
                    )
                # Before the outage, which would make the breaker skip a model for the others.
                await _ordinary_days(client, sender, dice, RECENT)
                # Two people ask the same thing at the same moment. One call answers both.
                both = Conversation("Is the shop open on Sunday?", "Only online, day and night.")
                await asyncio.gather(
                    *(
                        sender.send(client, Sent("support-chat", LITE, both, 3 * HOUR + second))
                        for second in (1, 0.4)
                    )
                )
                await sender.send_in_order(client, [*EXAMPLES, CACHED_EXAMPLE, MISSPELLED])
                await sender.send_in_order(client, outage(dice))
            await app.state.log_writer.settled()
            now = datetime.now(UTC)
            files = {
                "requests": await _requests(engine, sender.sent, now),
                "overview": await _overview(engine, now),
                "examples": {},
                "projects": await _projects(engine, now),
            }
            # The first page shows only these three, so it does not have to load all of them.
            made = files["requests"]
            files["examples"] = {
                name: next(
                    {
                        key: value
                        for key, value in request.items()
                        if key in RequestSummary.model_fields
                    }
                    for request in made["requests"]
                    if request["id"] == example
                )
                for name, example in made["examples"].items()
            }
            # Last, so that these requests are not among the apps' own.
            files["evaluations"] = await _evaluations(engine, url, now)
            return {"captured_at": now.isoformat(), "files": files}


async def _ordinary_days(
    client: httpx.AsyncClient, sender: Sender, dice: random.Random, windows: list[Window]
) -> None:
    groups = repeats(dice, windows)
    questions = sorted({group[0].said.prompt for group in groups})
    ordinary = traffic(dice, windows)
    dice.shuffle(ordinary)
    # Weeks pass here in seconds, and failures answer sooner than successes. If they came first, it
    # would look like an outage, and the gateway would stop asking the model.
    calm = [request for request in ordinary if not request.problems][:100]
    ordinary = calm + [request for request in ordinary if request not in calm]
    await asyncio.gather(
        *(sender.send(client, request) for request in ordinary),
        *(
            sender.send_in_order(
                client, [r for group in groups for r in group if r.said.prompt == question]
            )
            for question in questions
        ),
    )


async def _set_up(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE projects SET fallbacks = :chains, cache_ttl_seconds = 86400,"
                " cache_secret = md5(random()::text), store_text = (name = 'support-chat')"
            ),
            {"chains": json.dumps(FALLBACKS)},
        )
        # One app has no fallbacks, so its failures stay failures.
        await connection.execute(
            text("UPDATE projects SET fallbacks = '{}' WHERE name = 'shop-search'")
        )
        await connection.execute(text("UPDATE api_keys SET requests_per_minute = 60000"))


async def _requests(engine: AsyncEngine, sent: dict[str, Sent], now: datetime) -> dict[str, Any]:
    async with engine.begin() as connection:
        for request_id, request in sent.items():
            await connection.execute(
                text("UPDATE request_logs SET started_at = :time WHERE request_id = :id"),
                {"time": now - timedelta(seconds=request.ago), "id": request_id},
            )
        # What the daily clean-up would have done by now.
        await connection.execute(
            text(
                "DELETE FROM request_texts USING request_logs WHERE request_logs.id ="
                " request_log_id AND request_logs.started_at < :limit"
            ),
            {"limit": now - timedelta(days=TEXT_RETENTION_DAYS)},
        )
        rows = (
            await connection.execute(
                text(
                    "SELECT id, request_id FROM request_logs WHERE started_at > :since"
                    " ORDER BY started_at DESC, id DESC"
                ),
                {"since": now - timedelta(days=30)},
            )
        ).all()
    requests = [await load_request(engine, row.id) for row in rows]
    found = [request for request in requests if request is not None]
    examples = {
        sent[request.request_id].example: str(request.id)
        for request in found
        if sent[request.request_id].example
    }
    return {"examples": examples, "requests": _json(found)}


async def _overview(engine: AsyncEngine, now: datetime) -> dict[str, Any]:
    periods: tuple[Days, ...] = (1, 7, 30)
    return {"periods": _json([await load_overview(engine, days, now) for days in periods])}


async def _projects(engine: AsyncEngine, now: datetime) -> dict[str, Any]:
    """Give the projects the settings of apps that have been in use for a while."""
    await create_key(engine, "support-chat", evals=True)
    await create_key(engine, "support-chat")
    keys = [
        # project, days old, requests a minute, days since it was revoked
        ("support-chat", 64, 120, None),
        ("support-chat", 12, 60, None),
        ("support-chat", 171, 60, 64),
        ("shop-search", 98, 300, None),
        ("newsletter", 41, 20, None),
    ]
    async with engine.begin() as connection:
        ids = {
            name: list(
                await connection.scalars(
                    text(
                        "SELECT api_keys.id FROM api_keys JOIN projects ON projects.id = project_id"
                        " WHERE name = :name ORDER BY api_keys.id"
                    ),
                    {"name": name},
                )
            )
            for name in FIRST_USED
        }
        for name, age, per_minute, revoked in keys:
            await connection.execute(
                text(
                    "UPDATE api_keys SET created_at = :created, revoked_at = :revoked,"
                    " requests_per_minute = :per_minute WHERE id = :id"
                ),
                {
                    "id": ids[name].pop(0),
                    "created": now - timedelta(days=age),
                    "revoked": None if revoked is None else now - timedelta(days=revoked),
                    "per_minute": per_minute,
                },
            )
        for name, (age, budget) in FIRST_USED.items():
            await connection.execute(
                text(
                    "UPDATE projects SET created_at = :created, monthly_budget_usd = :budget"
                    " WHERE name = :name"
                ),
                {"created": now - timedelta(days=age), "budget": budget, "name": name},
            )
    return {"projects": _json(await load_projects(engine, now))}


async def _evaluations(engine: AsyncEngine, url: str, now: datetime) -> dict[str, Any]:
    """The prompt that is in use, and the bad change that CI refused. Both really run."""
    key = await create_key(engine, "support-chat", evals=True)
    old_prompt, new_prompt = (read_prompt(SUPPORT / f"{n}.toml") for n in ("prompt", "bad-prompt"))
    client = httpx.AsyncClient(base_url=f"{url}/v1/evals", timeout=60)
    client.headers["Authorization"] = f"Bearer {key}"
    runs = []
    async with client:
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE api_keys SET requests_per_minute = 60000"))
        dataset = await client.post("/datasets", json=read_cases(SUPPORT / "cases.csv"))
        for prompt in (old_prompt, new_prompt):
            saved = await client.post("/prompts", json=prompt)
            started = await client.post(
                "/runs",
                json={
                    name: {"name": reply.json()["name"], "version": reply.json()["version"]}
                    for name, reply in (("prompt", saved), ("dataset", dataset))
                },
            )
            runs.append(run := uuid.UUID(started.raise_for_status().json()["id"]))
            while (await client.get(f"/runs/{run}")).json()["status"] != "finished":  # noqa: ASYNC110
                await asyncio.sleep(0.1)
    async with engine.begin() as connection:
        for run, minutes in zip(runs, (184, 183), strict=True):
            await connection.execute(
                text("UPDATE eval_runs SET created_at = :time WHERE id = :id"),
                {"time": now - timedelta(minutes=minutes), "id": run},
            )
    return {
        "runs": _json(await load_runs(engine)),
        "comparison": _json([await load_comparison(engine, *runs)])[0],
    }


async def mock_replies() -> list[dict[str, Any]]:
    """What the real mock says. A browser test checks that the page's own copy says the same."""
    rules = triage_rules()
    questions = [
        "My parcel has not arrived.",
        "I was charged twice, and the app is slow!",
        "Do you sell gift cards?",
        "  Two   spaces\nand a new line ",
        "Paid with 100% cr\u00e9dit \U0001f642",
        SCRIPT,
    ]
    examples = []
    for model in ("echo", "triage"):
        for instructions in (rules, "- parcels: parcel, courier", ""):
            for question in questions:
                messages = [
                    *([{"role": "system", "content": instructions}] if instructions else []),
                    {"role": "user", "content": question},
                ]
                request = ChatRequest(model=f"mock/{model}", messages=messages)
                reply = await MockProvider().complete(request, model)
                examples.append(
                    {
                        "model": model,
                        "instructions": instructions,
                        "question": question,
                        "reply": reply["choices"][0]["message"]["content"],
                        "output_tokens": reply["usage"]["completion_tokens"],
                    }
                )
    return examples


def triage_rules() -> str:
    prompt = tomllib.loads((SUPPORT / "prompt.toml").read_text(encoding="utf-8"))
    return str(prompt["messages"][0]["content"]).strip()


def _json(shown: Sequence[Shown]) -> list[Any]:
    return [item.model_dump(mode="json") for item in shown]


def summary(requests: list[RequestDetail]) -> dict[str, int]:
    """How many of each kind there are, to see that nothing is missing."""
    counts: dict[str, int] = defaultdict(int)
    for request in requests:
        counts[request.status] += 1
        counts[f"cache {request.cache_status}"] += 1
        models = {attempt.model for attempt in request.attempts}
        counts["changed model"] += len(models) > 1
        counts["tried again"] += len(request.attempts) > len(models)
        counts["skipped"] += any(attempt.status == "skipped" for attempt in request.attempts)
    return dict(counts)


def main() -> None:
    with migrated_temporary_database() as url:
        data = asyncio.run(make(url))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, content in data["files"].items():
        # All of it was made at the same moment, so the page can move all of it by the same amount.
        write(OUTPUT / f"{name}.json", {"captured_at": data["captured_at"], **content})
    write(OUTPUT / "playground.json", {"rules": triage_rules()})
    write(MOCK_REPLIES, {"replies": asyncio.run(mock_replies())})
    requests = [
        RequestDetail.model_validate(request) for request in data["files"]["requests"]["requests"]
    ]
    sys.stdout.write(f"{len(requests)} requests: {summary(requests)}\n")


def write(path: Path, content: dict[str, Any]) -> None:
    """Each item of a list on a line of its own, so that a change can be read."""
    parts = []
    for name, value in content.items():
        if isinstance(value, list):
            lines = ",\n".join(json.dumps(item, ensure_ascii=False) for item in value)
            parts.append(f"{json.dumps(name)}: [\n{lines}\n]")
        else:
            parts.append(f"{json.dumps(name)}: {json.dumps(value, ensure_ascii=False)}")
    path.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
