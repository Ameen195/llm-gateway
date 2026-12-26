import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import DatabaseSettings

log = structlog.stdlib.get_logger("app.database")


class DatabaseUnavailableError(Exception):
    """Postgres cannot be reached, so neither keys nor budgets can be checked."""


# At most 15 connections. During a deploy the old and the new server run side by side. That makes 30
# of the roughly 105 that Neon's smallest size allows, so there is no need for Neon's own pooler.
POOL_SIZE = 5
MAX_OVERFLOW = 10


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """Build the connection pool. Nothing connects until the first query."""
    address = settings.database
    return create_async_engine(
        address.url,
        connect_args={} if address.tls is None else {"ssl": address.tls},
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        # Neon drops idle connections when it scales to zero. Test each connection as it
        # leaves the pool so a request never receives a dead one.
        pool_pre_ping=True,
        # Keep query parameters, which can hold user data, out of exception messages.
        hide_parameters=True,
    )


@asynccontextmanager
async def database_errors(timeout_seconds: float = 5.0) -> AsyncIterator[None]:
    """For queries a request cannot go on without: fail quickly, and as a clear 503."""
    try:
        async with asyncio.timeout(timeout_seconds):
            yield
    except (OSError, DBAPIError, PoolTimeoutError) as exc:  # OSError includes timeouts.
        log.error("database_unavailable", error=type(exc).__name__)
        raise DatabaseUnavailableError from exc
