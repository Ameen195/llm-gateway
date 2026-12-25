"""Works through evaluation runs in the background, inside the API's own process.

Postgres is the queue, and every step is saved there, so a run survives a restart:

- A case is claimed with a lease: nobody else touches it until the lease runs out. During a deploy
  the old and the new server work side by side, and the new one leaves the old one's calls alone.
- `calling` and `judging` are saved just before a provider is called. If a lease runs out in one of
  those, the call may have been billed, so the case becomes `interrupted` instead of being repeated.
- The answer is saved before it is scored, so a problem with scoring never repeats the call.

Nothing here asks the database for work regularly, which would keep Neon awake for nothing. It looks
once at startup and whenever a run is started. A run that has to wait, for example until a daily
quota is back, sleeps in memory.
"""

import asyncio
import time
import uuid
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.errors import record_failure, to_api_error
from app.core.auth import AuthenticatedKey, find_key_by_id
from app.core.database import DatabaseUnavailableError
from app.evals.content import MAX_ANSWER, build_request
from app.evals.judge import InvalidVerdictError, judge_request, read_verdict
from app.evals.preview import tokens_for_quota
from app.evals.scoring import Scorer, ScorerError
from app.evals.store import OPEN
from app.models import EvalResult, EvalRun, PromptVersion
from app.providers.base import ChatRequest, JsonObject, ProviderError
from app.services.budget import BudgetExceededError, BudgetGuard, PriceUnknownError
from app.services.cache import CachedReply, ExactCache, canonical, keyed_hash, may_use_cache
from app.services.log_writer import LogWriter
from app.services.pricing import PriceCache, cost_of
from app.services.quota import Quotas
from app.services.rate_limit import RateLimiter
from app.services.replies import worth_keeping
from app.services.request_log import RequestInfo, RequestRecord, clip
from app.services.router import CircuitOpenError, ModelNotFoundError, ProviderRouter
from app.services.usage import NO_TOKENS, message_texts

log = structlog.stdlib.get_logger("app.evals")

_INTERRUPTED: dict[str, Any] = {
    "status": "interrupted",
    "error_code": "interrupted",
    "lease_until": None,
    "interrupted_calls": EvalResult.interrupted_calls + 1,
}

_CLAIM = text("""
    UPDATE eval_results AS result
    SET worker = :worker, lease_until = now() + make_interval(secs => :lease)
    FROM dataset_cases AS dataset_case
    WHERE dataset_case.id = result.case_id AND result.id = (
        SELECT id FROM eval_results
        WHERE run_id = :run
          AND status IN ('pending', 'answered')
          AND (lease_until IS NULL OR lease_until < now())
          AND EXISTS (SELECT 1 FROM eval_runs WHERE id = :run AND status = 'running')
        ORDER BY status, id  -- 'answered' first: finish what has been paid for
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING result.id, result.status, result.refusals, dataset_case.input, dataset_case.checks,
              coalesce(result.answer, dataset_case.answer) AS answer
""")

# Longer waits are saved on the run, so that people can see them, and end this round of work.
_LONG_WAIT = 60.0
_MAX_REFUSALS = 3


@dataclass(frozen=True)
class _Run:
    id: uuid.UUID
    key: AuthenticatedKey
    prompt: JsonObject | None
    judge_model: str | None
    use_cache: bool


@dataclass(frozen=True)
class _Item:
    id: uuid.UUID
    status: str
    refusals: int
    input: str
    checks: list[JsonObject]
    answer: str | None


@dataclass(frozen=True)
class _Reply:
    body: JsonObject
    cost: Decimal | None
    latency_ms: int


class _PauseError(Exception):
    """Nothing is wrong, but this has to wait. The case goes back in the queue."""

    def __init__(self, seconds: float, reason: str, *, refused: bool = False) -> None:
        super().__init__(reason)
        self.seconds = seconds
        self.reason = reason
        self.refused = refused


class _StopError(Exception):
    """Every other case would end the same way, so the whole run stops."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _CaseError(Exception):
    """This case has no result. It is not a score of 0."""

    def __init__(self, code: str, cost: Decimal | None = Decimal(0)) -> None:
        super().__init__(code)
        self.code = code
        self.cost = cost


class EvalWorker:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        providers: ProviderRouter,
        prices: PriceCache,
        quotas: Quotas,
        rate_limiter: RateLimiter,
        cache: ExactCache,
        log_writer: LogWriter,
        concurrency: int,
        lease_seconds: float,
        scorer: Scorer | None = None,
    ) -> None:
        self._engine = engine
        self._providers = providers
        self._prices = prices
        self._quotas = quotas
        self._rate_limiter = rate_limiter
        self._cache = cache
        self._log_writer = log_writer
        self._concurrency = concurrency
        # For all runs together, so that evaluations never take over the server.
        self._slots = asyncio.Semaphore(concurrency)
        self._lease_seconds = lease_seconds
        self.scorer = scorer or Scorer()
        self._id = uuid.uuid4()
        self._runs: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._wakes: dict[uuid.UUID, asyncio.Event] = {}
        self._others: set[asyncio.Task[None]] = set()
        self._busy = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._stopping = asyncio.Event()

    # --- Starting and stopping -------------------------------------------------------------

    def start(self) -> None:
        self._in_background(self._pick_up_unfinished_runs())

    def start_run(self, run_id: uuid.UUID) -> None:
        """Work on this run, unless that is already happening."""
        if self._stopping.is_set():
            return  # The next server finds it at startup.
        if run_id in self._runs:
            # Perhaps it is asleep, or about to end. It looks at the run again. Never start a second
            # task or cancel the first: that could cut off a call that has been paid for.
            self._wakes[run_id].set()
            return
        self._wakes[run_id] = asyncio.Event()
        self._runs[run_id] = asyncio.create_task(self._work_on(run_id))

    async def stop(self, timeout_seconds: float = 3.0) -> None:
        """Start nothing new, and give calls in progress a moment to end."""
        self._stopping.set()
        for wake in self._wakes.values():
            wake.set()
        with suppress(TimeoutError):
            async with asyncio.timeout(timeout_seconds):
                await self._idle.wait()
        tasks = [*self._runs.values(), *self._others]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.scorer.aclose()

    def _in_background(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._others.add(task)
        task.add_done_callback(self._others.discard)

    async def _pick_up_unfinished_runs(self) -> None:
        pause = 1.0
        while True:
            try:
                async with asyncio.timeout(10), self._engine.connect() as connection:
                    found = await connection.scalars(
                        select(EvalRun.id)
                        .where(EvalRun.status.in_(("running", "waiting")))
                        .order_by(EvalRun.created_at)
                    )
                for run_id in found:
                    if run_id not in self._runs:
                        log.info("eval_run_continued", run=str(run_id))
                        self.start_run(run_id)
                return
            except Exception as exc:
                log.warning("eval_runs_not_loaded", error=type(exc).__name__, retry_in=pause)
                await asyncio.sleep(pause)
                pause = min(pause * 2, 60.0)

    async def _sleep(self, seconds: float, wake: asyncio.Event | None = None) -> None:
        """Ends early when the server is shutting down, or when `wake` is set."""
        with suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await (wake or self._stopping).wait()

    # --- One run ---------------------------------------------------------------------------

    async def _work_on(self, run_id: uuid.UUID) -> None:
        wake, pause = self._wakes[run_id], 1.0
        try:
            while not self._stopping.is_set():
                wake.clear()
                try:
                    if await self._round(run_id, wake) and not wake.is_set():
                        return
                    pause = 1.0
                except Exception as exc:
                    # Postgres is probably down. What was saved is still there.
                    log.warning("eval_run_interrupted", run=str(run_id), error=type(exc).__name__)
                    await self._sleep(pause)
                    pause = min(pause * 2, 60.0)
        finally:
            del self._runs[run_id], self._wakes[run_id]
            if not self._runs:
                # The checking process uses memory, and there is nothing left to check.
                await self.scorer.aclose()

    async def _round(self, run_id: uuid.UUID, wake: asyncio.Event) -> bool:
        """Work until nothing is left or something is in the way. True when the run is over."""
        async with self._engine.connect() as connection:
            row = (
                await connection.execute(
                    select(
                        EvalRun.status,
                        EvalRun.wait_until,
                        EvalRun.api_key_id,
                        EvalRun.judge_model,
                        EvalRun.use_cache,
                        PromptVersion.content,
                    )
                    .outerjoin(PromptVersion, PromptVersion.id == EvalRun.prompt_version_id)
                    .where(EvalRun.id == run_id)
                )
            ).first()
        if row is None or row.status not in ("running", "waiting"):
            return True
        if row.status == "waiting":
            left = (row.wait_until - datetime.now(UTC)).total_seconds() if row.wait_until else 0
            if left > 0:
                await self._sleep(left, wake)
                return False  # Look again: it may have been stopped or resumed.
            await self._set_run(run_id, "waiting", status="running", reason=None, wait_until=None)
        key = await find_key_by_id(self._engine, row.api_key_id)
        if key is None or not key.evals:
            await self._set_run(run_id, "running", status="stopped", reason="key_not_allowed")
            return True

        run = _Run(run_id, key, row.content, row.judge_model, row.use_cache)
        await self._give_up_lost_calls(run_id)
        halt = asyncio.Event()
        lanes = [asyncio.create_task(self._lane(run, halt)) for _ in range(self._concurrency)]
        try:
            # If one lane fails, let the others end their calls: those have been paid for.
            ended = await asyncio.gather(*lanes, return_exceptions=True)
        except asyncio.CancelledError:
            await asyncio.gather(*lanes, return_exceptions=True)  # gather has cancelled them.
            raise
        for end in ended:
            if isinstance(end, BaseException) and not isinstance(end, _StopError | _PauseError):
                raise end
        problems = [end for end in ended if isinstance(end, _StopError | _PauseError)]
        if self._stopping.is_set():
            return True

        for problem in problems:
            if isinstance(problem, _StopError):
                await self._set_run(run_id, "running", status="stopped", reason=problem.reason)
                log.info("eval_run_stopped", run=str(run_id), reason=problem.reason)
                return True
        if problems:
            seconds = max(
                problem.seconds for problem in problems if isinstance(problem, _PauseError)
            )
            await self._set_run(
                run_id,
                "running",
                status="waiting",
                reason=problems[0].reason,
                wait_until=datetime.now(UTC) + timedelta(seconds=seconds),
            )
            log.info("eval_run_waiting", run=str(run_id), seconds=round(seconds))
            return False

        async with self._engine.connect() as connection:
            unfinished = await connection.scalar(
                select(func.count())
                .select_from(EvalResult)
                .where(EvalResult.run_id == run_id, EvalResult.status.in_(OPEN))
            )
        if unfinished:
            # Another server is working on them, or was. Its leases end soon.
            await self._sleep(min(5.0, self._lease_seconds / 4))
            return False
        await self._set_run(run_id, "running", status="finished", finished_at=func.now())
        log.info("eval_run_finished", run=str(run_id))
        return True

    async def _give_up_lost_calls(self, run_id: uuid.UUID) -> None:
        async with self._engine.begin() as connection:
            await connection.execute(
                update(EvalResult)
                .where(
                    EvalResult.run_id == run_id,
                    EvalResult.status.in_(("calling", "judging")),
                    EvalResult.lease_until < func.now(),
                )
                .values(_INTERRUPTED)
            )

    async def _set_run(self, run_id: uuid.UUID, expected: str, **values: Any) -> None:
        """Only if nobody has stopped or deleted it in the meantime."""
        async with self._engine.begin() as connection:
            await connection.execute(
                update(EvalRun)
                .where(EvalRun.id == run_id, EvalRun.status == expected)
                .values(**values)
            )

    async def _lane(self, run: _Run, halt: asyncio.Event) -> _StopError | _PauseError | None:
        """Take one case after the other. Several lanes work on a run at the same time."""
        try:
            return await self._take_cases(run, halt)
        except Exception:
            halt.set()  # So that the others stop after the case they are working on.
            raise

    async def _take_cases(self, run: _Run, halt: asyncio.Event) -> _StopError | _PauseError | None:
        while not (halt.is_set() or self._stopping.is_set()):
            async with self._slots:
                if halt.is_set() or self._stopping.is_set():
                    return None
                item = await self._claim(run.id)
                if item is None:
                    return None
                self._busy += 1
                self._idle.clear()
                try:
                    await self._advance(run, item)
                    continue
                except _StopError as stop:
                    halt.set()
                    await self._put_back(item, refused=False)
                    return stop
                except _PauseError as exc:
                    pause = exc
                    await self._put_back(item, refused=exc.refused)
                finally:
                    self._busy -= 1
                    if not self._busy:
                        self._idle.set()
            if pause.seconds > _LONG_WAIT:
                halt.set()
                return pause
            await self._sleep(pause.seconds)  # Without a slot, so other runs can go on.
        return None

    async def _claim(self, run_id: uuid.UUID) -> _Item | None:
        async with self._engine.begin() as connection:
            row = (
                await connection.execute(
                    _CLAIM, {"run": run_id, "worker": self._id, "lease": self._lease_seconds}
                )
            ).first()
        return None if row is None else _Item(**row._mapping)

    async def _put_back(self, item: _Item, *, refused: bool) -> None:
        await self._save(
            item,
            status=item.status,
            worker=None,
            lease_until=None,
            refusals=EvalResult.refusals + int(refused),
        )

    # --- One case --------------------------------------------------------------------------

    async def _advance(self, run: _Run, item: _Item) -> None:
        """Take a case one step further: get its answer, or score the answer it has."""
        try:
            if item.status == "pending":
                await self._get_answer(run, item)
            else:
                await self._score(run, item)
        except _CaseError as exc:
            # Costs are added up, because a repeated case may have been paid for before.
            cost = (
                {"cost_usd": EvalResult.cost_usd + exc.cost}
                if item.status == "pending"
                else {"judge_cost_usd": EvalResult.judge_cost_usd + exc.cost}
            )
            await self._save(item, status="error", error_code=exc.code, lease_until=None, **cost)
        except _StopError, _PauseError, OSError, SQLAlchemyError:
            raise  # Not about this case. OSError includes a database that cannot be reached.
        except Exception:
            # A bug. Without this the same case would be tried again for ever.
            log.exception("eval_case_failed", case=str(item.id))
            await self._save(item, status="error", error_code="internal_error", lease_until=None)
        except asyncio.CancelledError:
            # The server is shutting down. Say so now, instead of leaving it to the next one.
            with suppress(Exception):
                await asyncio.shield(self._interrupted(item))
            raise

    async def _interrupted(self, item: _Item) -> None:
        async with asyncio.timeout(2), self._engine.begin() as connection:
            await connection.execute(
                update(EvalResult)
                .where(EvalResult.id == item.id, EvalResult.worker == self._id)
                .where(EvalResult.status.in_(("calling", "judging")))
                .values(_INTERRUPTED)
            )

    async def _get_answer(self, run: _Run, item: _Item) -> None:
        assert run.prompt is not None  # noqa: S101
        request = build_request(run.prompt, item.input)
        reply = await self._call(run, item, request, "calling")
        choice = reply.body["choices"][0]
        answer = "".join(message_texts(choice.get("message") or {}))
        if len(answer) > MAX_ANSWER:
            raise _CaseError("answer_too_long", reply.cost)
        await self._save(
            item,
            status="answered",
            answer=clip(answer, MAX_ANSWER),
            finish_reason=clip(str(choice.get("finish_reason")), 50),
            answered_at=func.now(),
            latency_ms=reply.latency_ms,
            cost_usd=EvalResult.cost_usd + reply.cost,
            lease_until=None,
            refusals=0,
        )

    async def _score(self, run: _Run, item: _Item) -> None:
        answer = item.answer or ""
        results: list[JsonObject] = []
        for check in item.checks:
            passed = None
            if check["type"] != "judge":
                try:
                    passed = await self.scorer.passes(check, answer)
                except ScorerError as exc:
                    raise _CaseError(exc.code) from exc
            results.append({"type": check["type"], "passed": passed})

        done: dict[str, Any] = {}
        rubric = next((c["value"] for c in item.checks if c["type"] == "judge"), None)
        # A case that has failed already cannot be saved by the judge, so do not pay for it.
        if rubric is not None and not any(result["passed"] is False for result in results):
            assert run.judge_model is not None  # noqa: S101
            request = judge_request(run.judge_model, rubric, item.input, answer)
            reply = await self._call(run, item, request, "judging")
            try:
                verdict = read_verdict(reply.body)
            except InvalidVerdictError as exc:
                raise _CaseError("judge_invalid", reply.cost) from exc
            for result in results:
                if result["type"] == "judge":
                    result["passed"] = verdict.passed
            done = {
                "judge_reason": clip(verdict.reason, len(verdict.reason)),
                "judge_cost_usd": EvalResult.judge_cost_usd + reply.cost,
            }
            if run.prompt is None:
                done["answered_at"] = func.now()  # When its text should be deleted.
        failed = any(result["passed"] is False for result in results)
        await self._save(
            item,
            status="failed" if failed else "passed",
            checks=results,
            lease_until=None,
            **done,
        )

    async def _save(self, item: _Item, **values: Any) -> bool:
        """Save a step. An answer has been paid for, so keep trying while the lease lasts.

        False if the case is no longer ours, or has been deleted.
        """
        deadline = time.monotonic() + self._lease_seconds / 4
        while True:
            try:
                async with asyncio.timeout(10), self._engine.begin() as connection:
                    result = await connection.execute(
                        update(EvalResult)
                        .where(EvalResult.id == item.id, EvalResult.worker == self._id)
                        .where(EvalResult.status.in_(OPEN))
                        .values(**values)
                        .returning(EvalResult.id)
                    )
                    return result.first() is not None
            except Exception as exc:
                if time.monotonic() > deadline:
                    raise
                log.warning("eval_result_not_saved_yet", error=type(exc).__name__)
                await asyncio.sleep(1)

    # --- Calling a provider ----------------------------------------------------------------

    async def _call(self, run: _Run, item: _Item, request: ChatRequest, status: str) -> _Reply:
        """One call through the gateway's own path: limits, budget, prices and log included."""
        provider, _, model = request.model.partition("/")
        started_at, started = datetime.now(UTC), time.perf_counter()
        record = RequestRecord(
            self._log_writer,
            run.key,
            RequestInfo(f"eval-{item.id.hex}", started_at, started),
            request.model,
            streamed=False,
            request=request,
            eval_run_id=run.id,
        )
        budget = BudgetGuard(
            self._engine,
            self._prices,
            project_id=run.key.project_id,
            budget=run.key.monthly_budget,
            request_log_id=record.id,
            started_at=started_at,
        )
        try:
            request = budget.prepare(request)
            digest = self._cache_key(run, request) if status == "calling" else None
            if digest is not None and (stored := await self._cache.get(digest)) is not None:
                record.answered_from_cache("hit", stored.model, stored.tokens, stored.reply)
                record.finish("ok", 200)
                return _Reply(stored.reply, Decimal(0), _ms_since(started))

            async with self._quotas.reserve(provider, model, tokens_for_quota(request)) as wait:
                if wait:
                    raise _PauseError(wait, "provider_quota")
                per_minute = run.key.requests_per_minute
                if wait := await self._rate_limiter.take(run.key.prefix, per_minute):
                    raise _PauseError(wait, "key_rate_limit")
                lease = func.now() + timedelta(seconds=self._lease_seconds)
                if not await self._save(item, status=status, lease_until=lease):
                    # The checks before this took so long that someone else has it now.
                    raise _PauseError(0.0, "lost_lease")
                started = time.perf_counter()
                # No fallbacks: another model's answer would be scored as if this one had given it.
                reply = await self._providers.complete(request, {}, record, budget)
        except _PauseError:
            self._log_writer.expect_none()  # Nothing happened that belongs in the log.
            raise
        except BaseException as exc:
            record_failure(record, exc)
            if not isinstance(exc, Exception):
                raise
            raise await self._explain(exc, record, item) from exc
        if digest is not None:
            record.missed_cache()
        record.finish("ok", 200)
        ttl = run.key.cache_ttl_seconds
        if digest is not None and ttl is not None and worth_keeping(reply.body):
            cached = CachedReply(reply.model, reply.body, record.answer_tokens)
            await self._cache.put(digest, cached, ttl)
        return _Reply(reply.body, await self._cost(record), _ms_since(started))

    def _cache_key(self, run: _Run, request: ChatRequest) -> str | None:
        """None unless the run asked for the cache: old answers say nothing about today's model."""
        key = run.key
        if not run.use_cache or key.cache_ttl_seconds is None or key.cache_secret is None:
            return None
        if not may_use_cache(request, None):
            return None
        return keyed_hash(key.cache_secret, "exact", key.project_id, canonical(request))

    async def _explain(
        self, exc: Exception, record: RequestRecord, item: _Item
    ) -> _StopError | _PauseError | _CaseError | Exception:
        """What a failed call means for the case: wait, stop the run, or an error."""
        billed = any(attempt.usage != NO_TOKENS for attempt in record.attempts)
        match exc:
            case DatabaseUnavailableError():
                return _PauseError(5.0, "database_unavailable")
            case BudgetExceededError():
                # Calls in progress have more set aside than they will cost. Let them end first.
                if item.refusals < _MAX_REFUSALS:
                    return _PauseError(2.0**item.refusals, "budget_exceeded", refused=True)
                return _StopError("budget_exceeded")
            case PriceUnknownError():
                return _StopError("price_unknown")
            case ModelNotFoundError():
                return _StopError("model_not_available")
            case CircuitOpenError():
                asked, busy = exc.retry_after, True
            case ProviderError(kind="rejected"):
                return _StopError("provider_rejected")
            case ProviderError(kind="rate_limited" | "unavailable" | "timeout") if (
                exc.refused and not billed
            ):
                asked, busy = _seconds(exc.retry_after), True
                if asked > _LONG_WAIT:
                    return _PauseError(asked, "provider_quota")
            case _:
                asked, busy = 0.0, False
        if busy:
            if item.refusals < _MAX_REFUSALS:
                return _PauseError(max(asked, 2.0**item.refusals), "provider_busy", refused=True)
            # Nothing was billed, and the other cases would fare no better.
            return _StopError("provider_unavailable")
        error = to_api_error(exc)
        if error is None:
            log.error("eval_case_failed", error=type(exc).__name__)
        code = error.code if error is not None and error.code else "internal_error"
        return _CaseError(code, await self._cost(record))

    async def _cost(self, record: RequestRecord) -> Decimal | None:
        """Of every attempt, retries included. None if a price is unknown."""
        total = Decimal(0)
        for attempt in record.attempts:
            if attempt.usage == NO_TOKENS:
                continue
            price = await self._prices.find(
                attempt.provider, attempt.provider_model, datetime.now(UTC).date()
            )
            if price is None:
                return None
            total += cost_of(attempt.usage, price)
        return total


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _seconds(retry_after: str | None) -> float:
    try:
        return max(0.0, float(retry_after or 0))
    except ValueError:
        return 0.0
