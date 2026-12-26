"""Two probes with different jobs.

/livez answers "is the process running?" and touches nothing else. Render's health check and
any keep-alive ping must use this one. Pinging /health would wake Neon every time and use up
its free compute hours.

/health answers "can the app do its work?" by checking Postgres and Redis. It is for people and CI.
In production it does not exist, or strangers could keep Neon awake with it. There the admin gets
the same answer from /admin/health, after logging in.
"""

import asyncio
from collections.abc import Awaitable
from typing import Literal

import structlog
from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings

router = APIRouter(tags=["health"])
details = APIRouter(tags=["health"])
log = structlog.stdlib.get_logger("app.health")

CheckResult = Literal["ok", "unavailable"]


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class Health(BaseModel):
    status: CheckResult
    checks: dict[str, CheckResult]


async def _ping_postgres(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def _ping_redis(redis: Redis) -> None:
    await redis.ping()


async def _check(name: str, ping: Awaitable[None], timeout_seconds: float) -> CheckResult:
    try:
        async with asyncio.timeout(timeout_seconds):
            await ping
    except Exception as exc:
        # The reason goes to the log only. The endpoint is public, and driver messages
        # contain host names and user names.
        log.warning("health_check_failed", check=name, error=type(exc).__name__, detail=str(exc))
        return "unavailable"
    return "ok"


@router.get("/livez")
async def livez() -> Liveness:
    return Liveness()


@details.get("/health", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": Health}})
async def health(request: Request, response: Response) -> Health:
    settings: Settings = request.app.state.settings
    timeout = settings.health_timeout_seconds
    postgres, redis = await asyncio.gather(
        _check("postgres", _ping_postgres(request.app.state.engine), timeout),
        _check("redis", _ping_redis(request.app.state.redis), timeout),
    )
    healthy = postgres == "ok" and redis == "ok"
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(
        status="ok" if healthy else "unavailable",
        checks={"postgres": postgres, "redis": redis},
    )
