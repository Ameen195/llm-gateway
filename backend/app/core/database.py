import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings

log = structlog.stdlib.get_logger("app.database")


class DatabaseUnavailableError(Exception):
    """Postgres cannot be reached, so neither keys nor budgets can be checked."""


def create_engine(settings: Settings) -> AsyncEngine:
    """Build the connection pool. Nothing connects until the first query."""
    return create_async_engine(
        settings.database_url.get_secret_value(),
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
