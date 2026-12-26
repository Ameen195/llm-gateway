"""Run migrations with the app's own engine, settings and logging."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from app.core.config import DatabaseSettings
from app.core.database import create_engine
from app.core.logging import configure_logging
from app.models import Base


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    settings = DatabaseSettings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline mode (--sql) is not supported: migrations need a database.")

asyncio.run(main())
