"""Writes request logs in the background, so that logging never slows down or breaks a reply.

Entries wait in memory and one task writes them in batches. What happens when it goes wrong:

- Queue full: new entries are dropped and counted.
- Postgres down: the batch is kept and retried, with growing pauses.
- One bad entry: it is dropped and counted, and the rest of its batch is saved.
- Shutdown: the queue gets a few seconds to empty, then what is left is counted as lost.
- Hard crash: entries still in memory are lost, and nothing can count them.
"""

import asyncio
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC
from decimal import Decimal
from itertools import islice
from uuid import UUID

import structlog
from sqlalchemy import delete, func, literal, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import InstrumentedAttribute

from app.models import MaintenanceRun, RequestLog, RequestText
from app.services.pricing import Price, cost_of, load_prices, price_on
from app.services.request_log import LogEntry
from app.services.usage import NO_TOKENS

log = structlog.stdlib.get_logger("app.log_writer")

LOG_RETENTION_DAYS = 90
TEXT_RETENTION_DAYS = 7

# Postgres error classes that say "not now" rather than "bad row": connection, login, missing
# database, rollback, out of resources (a full disk too), locked, shutting down, system error.
_TEMPORARY = {"08", "28", "3D", "40", "53", "55", "57", "58"}


class LogWriter:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        max_entries: int = 1_000,
        max_bytes: int = 20_000_000,
        batch_size: int = 100,
        first_retry_seconds: float = 1.0,
        max_retry_seconds: float = 30.0,
        write_timeout_seconds: float = 10.0,
        drop_report_seconds: float = 60.0,
        clean_up_batch_size: int = 500,
    ) -> None:
        self._engine = engine
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._batch_size = batch_size
        self._first_retry_seconds = first_retry_seconds
        self._max_retry_seconds = max_retry_seconds
        self._write_timeout_seconds = write_timeout_seconds
        self._drop_report_seconds = drop_report_seconds
        self._clean_up_batch_size = clean_up_batch_size

        # Entries stay here until they are saved, so the limits cover everything in memory.
        self._pending: deque[LogEntry] = deque()
        self._pending_bytes = 0
        self._expected = 0  # requests still running that will produce an entry
        self._settled = asyncio.Event()  # nothing waiting and nothing expected
        self._settled.set()
        self._wake = asyncio.Event()
        self._stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

        self.dropped = 0
        self._dropped_reported = 0
        self._drop_report: asyncio.TimerHandle | None = None
        self._last_drop_report = float("-inf")
        self._next_clean_up_check = float("-inf")

    @property
    def pending(self) -> int:
        return len(self._pending)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="log-writer")

    async def stop(self, timeout_seconds: float = 3.0) -> None:
        """Save what is waiting, but never hold up a shutdown for longer than the limit."""
        self._stopping.set()
        self._wake.set()
        try:
            async with asyncio.timeout(timeout_seconds):
                # Streams cut off by the shutdown add their entries during this wait.
                await self.settled()
        except TimeoutError:
            log.warning("request_log_shutdown_timeout", seconds=timeout_seconds)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        lost = self.pending + self._expected
        if lost:
            self._drop(lost)
            log.error("request_logs_lost_at_shutdown", lost=lost)
        if self._drop_report is not None:
            self._drop_report.cancel()
        if self.dropped > self._dropped_reported:
            self._report_drops()

    async def settled(self) -> None:
        """Wait until every request so far has been logged."""
        await self._settled.wait()

    def _check_settled(self) -> None:
        if self._pending or self._expected:
            self._settled.clear()
        else:
            self._settled.set()

    def expect_entry(self) -> None:
        self._expected += 1
        self._check_settled()

    def put(self, entry: LogEntry | None) -> None:
        """Queue an entry without ever waiting. None means building the entry failed."""
        self._expected -= 1
        if (
            entry is None
            or len(self._pending) >= self._max_entries
            or self._pending_bytes + entry.size > self._max_bytes
        ):
            self._drop(1)
        else:
            self._pending.append(entry)
            self._pending_bytes += entry.size
            self._wake.set()
        self._check_settled()

    # --- Counting drops --------------------------------------------------------------------

    def _drop(self, count: int) -> None:
        """Count now, but log at most once a minute: a full queue must not flood the log."""
        self.dropped += count
        if count and self._drop_report is None:
            wait = self._last_drop_report + self._drop_report_seconds - time.monotonic()
            self._drop_report = asyncio.get_running_loop().call_later(
                max(0.0, wait), self._report_drops
            )

    def _report_drops(self) -> None:
        self._drop_report = None
        self._last_drop_report = time.monotonic()
        new, self._dropped_reported = self.dropped - self._dropped_reported, self.dropped
        log.error("request_logs_dropped", new=new, total=self.dropped, pending=self.pending)

    # --- Writing ---------------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            await self._drain()
            if not self._stopping.is_set():
                await self._clean_up()

    async def _drain(self) -> None:
        while self._pending:
            await self._write(list(islice(self._pending, self._batch_size)))

    async def _write(self, batch: Sequence[LogEntry]) -> None:
        """Save the batch, which is always the front of the queue, and take it off."""
        pause = self._first_retry_seconds
        while True:
            try:
                async with asyncio.timeout(self._write_timeout_seconds):
                    await self._insert(batch)
            except Exception as exc:
                if _is_temporary(exc):
                    log.warning(
                        "request_logs_not_saved_yet",
                        error=type(exc).__name__,
                        pending=self.pending,
                        retry_in_seconds=pause,
                    )
                    await self._pause(pause)
                    pause = min(pause * 2, self._max_retry_seconds)
                    continue
                if len(batch) > 1:
                    # Something in here is bad. Find it by saving them one at a time.
                    for entry in batch:
                        await self._write([entry])
                    return
                log.error("request_log_rejected", error=type(exc).__name__)
                self._drop(1)
            break
        for _ in batch:
            self._pending_bytes -= self._pending.popleft().size
        self._check_settled()

    async def _pause(self, seconds: float) -> None:
        """Wait before a retry. A shutdown cuts it short, for one last quick try or two."""
        if self._stopping.is_set():
            await asyncio.sleep(min(seconds, 0.5))
            return
        try:
            async with asyncio.timeout(seconds):
                await self._stopping.wait()
        except TimeoutError:
            pass

    async def _insert(self, batch: Sequence[LogEntry]) -> None:
        async with self._engine.begin() as connection:
            prices = await load_prices(connection)
            # Retrying after a lost reply can send rows that were in fact saved. Their IDs
            # match, so doing nothing on conflict keeps them from being counted twice.
            await connection.execute(
                insert(RequestLog).on_conflict_do_nothing(),
                [_row(entry, prices) for entry in batch],
            )
            texts = [
                {
                    "request_log_id": entry.id,
                    "started_at": entry.started_at,
                    "prompt": entry.text[0],
                    "reply": entry.text[1],
                }
                for entry in batch
                if entry.text is not None
            ]
            if texts:
                await connection.execute(insert(RequestText).on_conflict_do_nothing(), texts)

    # --- Cleaning up -----------------------------------------------------------------------

    async def _clean_up(self) -> None:
        """Delete old rows, at most once a day and only straight after saving new ones.

        A timer would wake Neon just to find nothing to do. Right after a write it is awake
        anyway. Small batches keep locks short and let new entries go first.
        """
        if time.monotonic() < self._next_clean_up_check:
            return
        self._next_clean_up_check = time.monotonic() + 3600
        try:
            if not await self._claim_clean_up():
                return
            texts = await self._delete_old(
                RequestText, RequestText.request_log_id, TEXT_RETENTION_DAYS
            )
            logs = await self._delete_old(RequestLog, RequestLog.id, LOG_RETENTION_DAYS)
            log.info("old_request_logs_deleted", logs=logs, texts=texts)
        except Exception as exc:
            log.warning("request_log_clean_up_failed", error=type(exc).__name__)

    async def _claim_clean_up(self) -> bool:
        """True for one caller a day. Kept in the database, so restarts do not repeat it."""
        now = func.now()
        async with asyncio.timeout(self._write_timeout_seconds), self._engine.begin() as connection:
            claimed = await connection.scalar(
                insert(MaintenanceRun)
                .values(name="request_logs", last_run_at=now)
                .on_conflict_do_update(
                    index_elements=["name"],
                    set_={"last_run_at": now},
                    where=MaintenanceRun.last_run_at <= now - text("interval '1 day'"),
                )
                .returning(literal(1))
            )
        return claimed is not None

    async def _delete_old(
        self, table: type[RequestLog | RequestText], key: InstrumentedAttribute[UUID], days: int
    ) -> int:
        oldest = (
            select(key)
            .where(table.started_at < func.now() - text(f"interval '{days} days'"))
            .order_by(table.started_at)
            .limit(self._clean_up_batch_size)
        )
        total = 0
        while not self._stopping.is_set():
            async with (
                asyncio.timeout(self._write_timeout_seconds),
                self._engine.begin() as connection,
            ):
                deleted = (await connection.execute(delete(table).where(key.in_(oldest)))).rowcount
            total += deleted
            if deleted < self._clean_up_batch_size:
                break
            await self._drain()
        return total


def _row(entry: LogEntry, prices: Sequence[Price]) -> dict[str, object]:
    row = asdict(entry)
    del row["text"], row["usage"]
    row |= {
        "prompt_tokens": entry.usage.prompt,
        "cached_tokens": entry.usage.cached,
        "output_tokens": entry.usage.output,
        "tokens_estimated": entry.usage.estimated,
        "cost_usd": None,
        "price_id": None,
    }
    price = None
    if entry.provider is not None and entry.provider_model is not None:
        day = entry.started_at.astimezone(UTC).date()
        price = price_on(prices, entry.provider, entry.provider_model, day)
    if price is not None:
        row |= {"cost_usd": cost_of(entry.usage, price), "price_id": price.id}
    elif entry.usage == NO_TOKENS:
        row["cost_usd"] = Decimal(0)  # Nothing was used, whatever the price is.
    else:
        log.warning("price_missing", provider=entry.provider, model=entry.provider_model)
    return row


def _is_temporary(exc: Exception) -> bool:
    if isinstance(exc, OSError | PoolTimeoutError):  # Includes refused connections and timeouts.
        return True
    if isinstance(exc, DBAPIError):
        sqlstate = getattr(exc.orig, "sqlstate", None) or ""
        return exc.connection_invalidated or sqlstate[:2] in _TEMPORARY
    return False
