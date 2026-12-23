from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import gateway, health
from app.api.errors import add_error_handlers
from app.core.config import Settings
from app.core.database import create_engine
from app.core.logging import configure_logging
from app.core.middleware import BodyLimitMiddleware, RequestContextMiddleware
from app.core.redis import RedisLink, create_redis
from app.providers.catalog import Catalog, load_catalog
from app.services.cache import ExactCache
from app.services.log_writer import LogWriter
from app.services.pricing import PriceCache
from app.services.rate_limit import RateLimiter
from app.services.router import build_router
from app.services.semantic import build_semantic_cache
from app.services.shared_calls import SharedCalls


def create_app(settings: Settings | None = None, catalog: Catalog | None = None) -> FastAPI:
    """Application factory: `uvicorn app.main:create_app --factory`.

    A factory rather than a module-level `app` means importing this module has no side
    effects, and each test can build an app with its own settings and providers.
    """
    settings = settings or Settings()
    catalog = catalog or load_catalog()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Both clients connect lazily, so the app starts, and /livez answers, even while
        # Postgres or Redis is down.
        app.state.engine = create_engine(settings)
        app.state.redis = create_redis(settings)
        app.state.providers = build_router(settings, catalog)
        app.state.prices = PriceCache(app.state.engine)
        link = RedisLink(app.state.redis, timeout_seconds=settings.redis_timeout_seconds)
        await link.start()
        app.state.redis_link = link
        app.state.rate_limiter = RateLimiter(link)
        app.state.cache = ExactCache(link)
        app.state.shared_calls = SharedCalls()
        app.state.semantic_cache = build_semantic_cache(settings, catalog, app.state.engine)
        app.state.log_writer = LogWriter(app.state.engine)
        app.state.log_writer.start()
        try:
            yield
        finally:
            # First, while the database pool is still open.
            await app.state.log_writer.stop()
            await app.state.redis_link.stop()
            await app.state.semantic_cache.aclose()
            await app.state.providers.aclose()
            await app.state.redis.aclose()
            await app.state.engine.dispose()

    app = FastAPI(title="LLM Gateway", lifespan=lifespan)
    app.state.settings = settings
    # The last one added runs first, so even a rejected body gets a request ID and a log line.
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(RequestContextMiddleware)
    add_error_handlers(app)
    app.include_router(health.router)
    app.include_router(gateway.router)
    return app
