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
from collections import defaultdict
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

from app.admin.requests import RequestDetail, load_request
from app.core.auth import create_key
from app.main import create_app
from app.providers.catalog import Catalog, load_catalog
from app.services.log_writer import TEXT_RETENTION_DAYS
from sample import conversations as said
from sample.conversations import Conversation
from tests.conftest import make_settings, migrated_temporary_database
from tests.servers import serve

OUTPUT = Path(__file__).parent.parent.parent / "frontend" / "src" / "sample" / "requests.json"

LITE, HELIUM = "gemini/gemini-3.5-flash-lite", "gemini/gemini-helium"
SMALL, LARGE = "groq/openai/gpt-oss-20b", "groq/openai/gpt-oss-120b"
FALLBACKS = {LITE: [SMALL], HELIUM: [LARGE]}

MINUTE, HOUR, DAY = 60.0, 3_600.0, 86_400.0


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


def traffic(dice: random.Random) -> list[Sent]:
    """An ordinary month. More of it is recent, so that a short period is not empty."""
    numbers = iter(dice.sample(range(1_000, 9_999), 900))

    def ago() -> float:
        return dice.choices(
            [
                dice.uniform(25 * MINUTE, DAY),
                dice.uniform(DAY, 7 * DAY),
                dice.uniform(7 * DAY, 29.5 * DAY),
            ],
            [30, 32, 38],
        )[0]

    def fresh(options: list[Conversation], low: int | None = None, high: int = 90) -> Conversation:
        chosen = dice.choice(options)
        number = next(numbers) if low is None else dice.randint(low, high)
        return Conversation(chosen.prompt.format(n=number), chosen.reply.format(n=number))

    sent = []
    for _ in range(120):
        streamed = dice.random() < 0.6
        sent.append(Sent("support-chat", LITE, fresh(said.SUPPORT), ago(), stream=streamed))
    for _ in range(70):
        model = dice.choice([SMALL, LITE])
        sent.append(Sent("shop-search", model, fresh(said.SEARCH, 2), ago(), cached=False))
    for _ in range(30):
        model = dice.choice([HELIUM, LARGE])
        sent.append(Sent("newsletter", model, fresh(said.NEWS, 5), ago(), cached=False))

    # Something goes wrong now and then. The numbers are chosen to show each case, nothing more.
    unlucky = [
        *[["503"]] * 9,
        *[["429"]] * 5,
        *[["500", "503"]] * 7,
        *[["503", "503", "503", "503"]] * 2,
        *[["400"]] * 2,
    ]
    for request, problems in zip(dice.sample(sent, len(unlucky)), unlucky, strict=True):
        request.problems = list(problems)
    waits = [r for r in sent if r.project == "support-chat" and not r.problems and not r.stream]
    dice.choice(waits).problems = ["silent"]
    calm = [request for request in sent if request.stream and not request.problems]
    for request in dice.sample(calm, 4):
        request.leaves = True
    return sent


def repeats(dice: random.Random) -> list[list[Sent]]:
    """The same questions again and again. The first of each group fills the cache."""
    groups = []
    for project, model, options in (
        ("support-chat", LITE, said.SUPPORT_REPEATED),
        ("shop-search", SMALL, said.SEARCH_REPEATED),
    ):
        for question in options:
            for start in (*(dice.uniform(1.5, 28) * DAY for _ in range(3)), 20 * HOUR):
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
UNSAFE = [
    Sent("support-chat", LITE, said.UNSAFE, 17 * MINUTE),
    Sent("support-chat", said.UNSAFE_MODEL, said.SUPPORT_REPEATED[1], 21 * MINUTE),
]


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
                groups = repeats(dice)
                questions = {group[0].said.prompt for group in groups}
                # Before the outage, which would make the breaker skip a model for the others.
                await asyncio.gather(
                    *(sender.send(client, request) for request in traffic(dice)),
                    *(
                        sender.send_in_order(
                            client, [r for group in groups for r in group if r.said.prompt == q]
                        )
                        for q in questions
                    ),
                )
                # Two people ask the same thing at the same moment. One call answers both.
                both = Conversation("Is the shop open on Sunday?", "Only online, day and night.")
                await asyncio.gather(
                    *(
                        sender.send(client, Sent("support-chat", LITE, both, 3 * HOUR + second))
                        for second in (1, 0.4)
                    )
                )
                await sender.send_in_order(client, [*EXAMPLES, CACHED_EXAMPLE, *UNSAFE])
                await sender.send_in_order(client, outage(dice))
            await app.state.log_writer.settled()
            now = datetime.now(UTC)
            return await _collect(engine, sender.sent, now)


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


async def _collect(engine: AsyncEngine, sent: dict[str, Sent], now: datetime) -> dict[str, Any]:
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
                text("SELECT id, request_id FROM request_logs ORDER BY started_at DESC, id DESC")
            )
        ).all()
    requests = [await load_request(engine, row.id) for row in rows]
    found = [request for request in requests if request is not None]
    examples = {
        sent[request.request_id].example: str(request.id)
        for request in found
        if sent[request.request_id].example
    }
    return {
        "captured_at": now.isoformat(),
        "examples": examples,
        "requests": [request.model_dump(mode="json") for request in found],
    }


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
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    # One request on each line, so that a change can be read.
    lines = ",\n".join(json.dumps(r, ensure_ascii=False) for r in data["requests"])
    OUTPUT.write_text(
        f'{{"captured_at": {json.dumps(data["captured_at"])},\n'
        f'"examples": {json.dumps(data["examples"])},\n"requests": [\n{lines}\n]}}\n',
        encoding="utf-8",
        newline="\n",
    )
    requests = [RequestDetail.model_validate(request) for request in data["requests"]]
    sys.stdout.write(f"{len(requests)} requests: {summary(requests)}\n")


if __name__ == "__main__":
    main()
