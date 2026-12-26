"""The background writer when things go wrong, against a real Postgres."""

import asyncio
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.services.log_writer import LogWriter
from app.services.request_log import AttemptEntry, LogEntry
from app.services.usage import TokenUsage
from tests.conftest import create_key, find_key

ReadLogs = Callable[[], list[dict[str, Any]]]


def attempt(**changes: Any) -> AttemptEntry:
    base = AttemptEntry(
        id=uuid.uuid7(),
        number=1,
        provider="gemini",
        provider_model="ok",
        status="ok",
        error_code=None,
        waited_ms=0,
        latency_ms=1,
        usage=TokenUsage(1, 1),
    )
    return replace(base, **changes)


@dataclass
class Database:
    engine: AsyncEngine
    project_id: int
    api_key_id: int

    def entry(self, **changes: Any) -> LogEntry:
        base = LogEntry(
            id=uuid.uuid7(),
            request_id="r",
            project_id=self.project_id,
            api_key_id=self.api_key_id,
            started_at=datetime.now(UTC),
            requested_model="gemini/ok",
            streamed=False,
            status="ok",
            http_status=200,
            error_code=None,
            latency_ms=1,
            first_token_ms=None,
            attempts=(attempt(),),
        )
        return replace(base, **changes)

    async def scalar(self, query: str) -> Any:
        async with self.engine.connect() as connection:
            return await connection.scalar(text(query))

    async def saved(self) -> int:
        count: int = await self.scalar(
            f"SELECT count(*) FROM request_logs WHERE project_id = {self.project_id}"
        )
        return count


async def connect(url: str) -> Database:
    engine = create_async_engine(url)
    key = await find_key(engine, await create_key(engine, f"writer-{uuid.uuid4().hex}"))
    assert key is not None
    return Database(engine, key.project_id, key.id)


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[Database]:
    database = await connect(migrated_database)
    yield database
    await database.engine.dispose()


@pytest.fixture
async def private_db(private_database: str) -> AsyncIterator[Database]:
    database = await connect(private_database)
    yield database
    await database.engine.dispose()


@pytest.fixture
async def unreachable() -> AsyncIterator[AsyncEngine]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    engine = create_async_engine(
        f"postgresql+asyncpg://u:p@127.0.0.1:{port}/x", connect_args={"timeout": 0.2}
    )
    yield engine
    await engine.dispose()


def add(writer: LogWriter, *entries: LogEntry | None) -> None:
    for entry in entries:
        writer.expect_entry()
        writer.put(entry)


async def test_saves_everything_in_batches(db: Database) -> None:
    writer = LogWriter(db.engine, batch_size=10)
    add(writer, *[db.entry() for _ in range(25)])
    writer.start()
    async with asyncio.timeout(5):
        await writer.settled()
    assert await db.saved() == 25
    assert (writer.pending, writer.dropped) == (0, 0)
    await writer.stop()


async def test_full_queue_drops_new_entries_and_counts_them(
    db: Database, read_logs: ReadLogs
) -> None:
    writer = LogWriter(db.engine, max_entries=3)
    kept = [db.entry() for _ in range(3)]
    add(writer, *kept, db.entry(), db.entry())
    assert (writer.pending, writer.dropped) == (3, 2)

    writer.start()
    await writer.stop()
    assert await db.saved() == 3
    # Nothing lost its place in the count when the queue emptied.
    assert writer.dropped == 2


async def test_queue_is_limited_by_size_as_well(db: Database) -> None:
    writer = LogWriter(db.engine, max_bytes=50_000)
    big = db.entry(text=("x" * 20_000, "y" * 20_000))
    add(writer, big, replace(big, id=uuid.uuid7()), db.entry())
    # The second big one does not fit. The small one after it does.
    assert (writer.pending, writer.dropped) == (2, 1)
    writer.start()
    await writer.stop()
    assert await db.saved() == 2


async def test_drops_are_logged_with_a_running_total_but_not_every_time(
    unreachable: AsyncEngine, read_logs: ReadLogs, db: Database
) -> None:
    from app.core.logging import configure_logging

    configure_logging("INFO")
    writer = LogWriter(unreachable, max_entries=0, drop_report_seconds=0.3)
    for _ in range(50):
        add(writer, db.entry())
    await asyncio.sleep(0.05)
    for _ in range(30):
        add(writer, db.entry())
        await asyncio.sleep(0)
    await asyncio.sleep(0.4)
    add(writer, db.entry())
    await writer.stop(0.1)

    reports = [line for line in read_logs() if line["event"] == "request_logs_dropped"]
    assert [(line["new"], line["total"]) for line in reports] == [(50, 50), (30, 80), (1, 81)]


async def test_postgres_down_keeps_entries_and_saves_them_later(
    db: Database, unreachable: AsyncEngine
) -> None:
    writer = LogWriter(unreachable, first_retry_seconds=0.05, max_retry_seconds=0.1)
    add(writer, *[db.entry() for _ in range(5)])
    writer.start()
    await asyncio.sleep(0.6)
    assert (writer.pending, writer.dropped) == (5, 0)

    writer._engine = db.engine  # Postgres is back.
    async with asyncio.timeout(5):
        await writer.settled()
    assert await db.saved() == 5
    assert writer.dropped == 0
    await writer.stop()


async def test_writing_the_same_entries_twice_saves_them_once(db: Database) -> None:
    """As when Postgres saved them but the connection broke before it could say so."""
    writer = LogWriter(db.engine)
    batch = [db.entry(text=("p", "r")) for _ in range(3)]
    await writer._insert(batch)
    await writer._insert(batch)
    assert await db.saved() == 3


@pytest.mark.parametrize(
    "bad",
    [
        {"project_id": -1},  # Postgres refuses it
        {"request_id": "\ud800"},  # it cannot even be sent
        {"request_id": "\x00"},
        {"attempts": (None,)},  # a bug in our own code
    ],
)
async def test_one_bad_entry_does_not_take_the_others_with_it(
    db: Database, bad: dict[str, Any]
) -> None:
    writer = LogWriter(db.engine)
    add(writer, db.entry(), db.entry(**bad), db.entry())
    writer.start()
    async with asyncio.timeout(5):
        await writer.settled()
    assert await db.saved() == 2
    assert writer.dropped == 1
    add(writer, db.entry())  # and the writer is still alive
    await writer.stop()
    assert await db.saved() == 3


async def test_stop_waits_for_requests_that_are_still_finishing(db: Database) -> None:
    writer = LogWriter(db.engine)
    writer.start()
    writer.expect_entry()
    stopping = asyncio.create_task(writer.stop())
    await asyncio.sleep(0.2)
    assert not stopping.done()
    writer.put(db.entry())
    await stopping
    assert await db.saved() == 1


async def test_stop_gives_up_in_time_and_counts_what_was_lost(
    db: Database, unreachable: AsyncEngine, read_logs: ReadLogs
) -> None:
    from app.core.logging import configure_logging

    configure_logging("INFO")
    writer = LogWriter(unreachable)
    writer.start()
    add(writer, *[db.entry() for _ in range(4)])
    started = time.perf_counter()
    await writer.stop(0.5)
    assert time.perf_counter() - started < 1.5
    assert writer.dropped == 4
    [lost] = [line for line in read_logs() if line["event"] == "request_logs_lost_at_shutdown"]
    assert lost["lost"] == 4


# --- Cleaning up ---------------------------------------------------------------------------


async def add_old_rows(db: Database) -> None:
    """Five of each age: 100 days, 30 days and 1 day. All with text."""
    writer = LogWriter(db.engine)
    for days in (100, 30, 1):
        when = datetime.now(UTC) - timedelta(days=days)
        await writer._insert([db.entry(started_at=when, text=("p", "r")) for _ in range(5)])


async def test_old_rows_go_after_new_ones_are_saved(private_db: Database) -> None:
    db = private_db
    await add_old_rows(db)
    writer = LogWriter(db.engine, clean_up_batch_size=2)
    writer.start()
    add(writer, db.entry())
    async with asyncio.timeout(5):
        while await db.scalar("SELECT count(*) FROM request_logs") != 11:
            await asyncio.sleep(0.02)  # 30 days, 1 day, and the new one
    assert await db.scalar("SELECT count(*) FROM request_texts") == 5  # only 1 day old
    await writer.stop()


async def test_clean_up_runs_once_a_day_even_after_restarts(private_db: Database) -> None:
    db = private_db
    await LogWriter(db.engine)._clean_up()
    await add_old_rows(db)
    for _ in range(2):  # Two restarts: each starts with no memory of the last run.
        writer = LogWriter(db.engine)
        writer.start()
        add(writer, db.entry())
        await writer.settled()
        await asyncio.sleep(0.2)
        await writer.stop()
    assert await db.scalar("SELECT count(*) FROM request_logs") == 17

    async with db.engine.begin() as connection:
        await connection.execute(
            text("UPDATE maintenance_runs SET last_run_at = now() - interval '25 hours'")
        )
    await LogWriter(db.engine)._clean_up()
    assert await db.scalar("SELECT count(*) FROM request_logs") == 12


async def test_an_idle_writer_never_touches_the_database(private_db: Database) -> None:
    """Neon only sleeps if nothing asks it anything."""
    db = private_db
    await add_old_rows(db)
    statements: list[str] = []
    event.listen(
        db.engine.sync_engine,
        "before_cursor_execute",
        lambda _c, _cur, statement, *_: statements.append(statement),
    )
    writer = LogWriter(db.engine)
    writer.start()
    await asyncio.sleep(0.5)
    assert statements == []

    add(writer, db.entry())
    await writer.settled()
    await asyncio.sleep(0.2)
    # The new row is saved first. Only then does anything get deleted.
    kinds = [statement.split()[0] for statement in statements]
    assert "DELETE" in kinds
    insert = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO request_logs"))
    assert insert < kinds.index("DELETE")
    await writer.stop()


async def test_new_entries_are_saved_during_a_long_clean_up(private_db: Database) -> None:
    db = private_db
    await add_old_rows(db)
    writer = LogWriter(db.engine, clean_up_batch_size=1)
    waiting: list[int] = []
    delete_old = writer._drain

    async def drain() -> None:
        waiting.append(writer.pending)
        await delete_old()

    writer._drain = drain  # type: ignore[method-assign]
    writer.start()
    add(writer, db.entry())
    await writer.settled()
    add(writer, db.entry())
    async with asyncio.timeout(5):
        while await db.scalar("SELECT count(*) FROM request_logs") != 12:
            await asyncio.sleep(0.02)
    await writer.stop()
    assert len(waiting) > 5  # It looked for new entries between the small batches.
