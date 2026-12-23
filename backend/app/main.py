from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.core.config import Settings
from app.core.database import create_engine
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.redis import create_redis


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory: `uvicorn app.main:create_app --factory`.

    A factory rather than a module-level `app` means importing this module has no side
    effects, and each test can build an app with its own settings.
    """
    settings = settings or Settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Both clients connect lazily, so the app starts, and /livez answers, even while
        # Postgres or Redis is down.
        app.state.engine = create_engine(settings)
        app.state.redis = create_redis(settings)
        try:
            yield
        finally:
            await app.state.redis.aclose()
            await app.state.engine.dispose()

    app = FastAPI(title="LLM Gateway", lifespan=lifespan)
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health.router)
    return app
