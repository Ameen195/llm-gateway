from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings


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
