"""Gateway API keys: creating, checking and revoking them.

A key is "gw_" plus 256 random bits. Only its SHA-256 hash is stored, so a leaked database
does not leak usable keys. A slow hash such as bcrypt exists to protect guessable passwords;
nobody can guess 256 random bits, and a slow hash would delay every request.
"""

import hashlib
import math
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.database import database_errors
from app.core.errors import ApiError
from app.models import ApiKey, Project, SemanticEntry
from app.services.rate_limit import RateLimiter

_KEY_FORMAT = re.compile(r"gw_[A-Za-z0-9_-]{43}")
_PREFIX_LENGTH = 11  # "gw_" and 8 more characters


@dataclass(frozen=True)
class AuthenticatedKey:
    id: int
    prefix: str
    project_id: int
    store_text: bool
    requests_per_minute: int
    monthly_budget: Decimal | None
    fallbacks: dict[str, list[str]]
    cache_ttl_seconds: int | None
    cache_secret: str | None
    semantic_cache: bool


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def create_key(engine: AsyncEngine, project_name: str) -> str:
    """Create a key, and its project if needed. This is the only time the key is available."""
    key = f"gw_{secrets.token_urlsafe(32)}"
    async with engine.begin() as connection:
        await connection.execute(insert(Project).values(name=project_name).on_conflict_do_nothing())
        project_id = await connection.scalar(select(Project.id).where(Project.name == project_name))
        await connection.execute(
            insert(ApiKey).values(
                project_id=project_id, key_hash=_hash(key), prefix=key[:_PREFIX_LENGTH]
            )
        )
    return key


async def revoke_key(engine: AsyncEngine, prefix: str) -> bool:
    """Revoke the active key with this prefix. False if there is none."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(ApiKey)
            .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
            .returning(ApiKey.id)
        )
        return result.first() is not None


async def set_text_storage(engine: AsyncEngine, project_name: str, enabled: bool) -> bool:
    """Choose whether a project's prompts and replies are saved. False if it does not exist."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(Project)
            .where(Project.name == project_name)
            .values(store_text=enabled)
            .returning(Project.id)
        )
        return result.first() is not None


async def set_rate_limit(engine: AsyncEngine, prefix: str, per_minute: int) -> bool:
    """False if there is no active key with this prefix."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(ApiKey)
            .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
            .values(requests_per_minute=per_minute)
            .returning(ApiKey.id)
        )
        return result.first() is not None


async def set_fallbacks(
    engine: AsyncEngine, project_name: str, changes: Mapping[str, Sequence[str]]
) -> bool:
    """Set what to try after each model. An empty list removes a model's fallbacks."""
    async with engine.begin() as connection:
        current = await connection.scalar(
            select(Project.fallbacks).where(Project.name == project_name).with_for_update()
        )
        if current is None:
            return False
        merged = {**current, **{model: list(chain) for model, chain in changes.items()}}
        await connection.execute(
            update(Project)
            .where(Project.name == project_name)
            .values(fallbacks={model: chain for model, chain in merged.items() if chain})
        )
        return True


async def set_cache(
    engine: AsyncEngine, project_name: str, ttl_seconds: int | None, *, semantic: bool = False
) -> bool:
    """Turn the cache on or off. False if the project does not exist."""
    return await _change_cache(
        engine,
        project_name,
        new_secret=ttl_seconds is None,
        delete_semantic=not semantic,
        cache_ttl_seconds=ttl_seconds,
        semantic_cache=semantic,
    )


async def clear_cache(engine: AsyncEngine, project_name: str) -> bool:
    """Forget everything cached so far, and carry on."""
    return await _change_cache(engine, project_name, new_secret=True, delete_semantic=True)


async def _change_cache(
    engine: AsyncEngine,
    project_name: str,
    *,
    new_secret: bool,
    delete_semantic: bool,
    **settings: Any,
) -> bool:
    fresh = secrets.token_hex(32)
    async with engine.begin() as connection:
        # The order matters. A request that is just finishing may be about to save an entry. It
        # locks the project's row to do so (see SemanticCache.save). Either it gets there first,
        # and is deleted below, or it finds that the secret has changed, and saves nothing.
        project_id = await connection.scalar(
            update(Project)
            .where(Project.name == project_name)
            .values(
                cache_secret=fresh if new_secret else func.coalesce(Project.cache_secret, fresh),
                **settings,
            )
            .returning(Project.id)
        )
        if project_id is None:
            return False
        if delete_semantic:
            await connection.execute(
                delete(SemanticEntry).where(SemanticEntry.project_id == project_id)
            )
        return True


async def find_key(engine: AsyncEngine, key: str) -> AuthenticatedKey | None:
    if not _KEY_FORMAT.fullmatch(key):
        return None  # Not one of ours: no need to ask the database.
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(
                    ApiKey.id,
                    ApiKey.prefix,
                    ApiKey.project_id,
                    Project.store_text,
                    ApiKey.requests_per_minute,
                    Project.monthly_budget_usd.label("monthly_budget"),
                    Project.fallbacks,
                    Project.cache_ttl_seconds,
                    Project.cache_secret,
                    Project.semantic_cache,
                )
                .join(Project, Project.id == ApiKey.project_id)
                .where(ApiKey.key_hash == _hash(key), ApiKey.revoked_at.is_(None))
            )
        ).first()
    return AuthenticatedKey(**row._mapping) if row else None


async def require_api_key(request: Request) -> AuthenticatedKey:
    """Check the key and hand the database connection straight back to the pool.

    Deliberately not a dependency that yields a session: FastAPI keeps those open until the
    response is finished, so each slow stream would hold a connection for minutes and a
    handful of them would block everyone else.
    """
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    found = None
    if scheme.lower() == "bearer":
        async with database_errors():
            found = await find_key(request.app.state.engine, key.strip())
    if found is None:
        # The same answer for missing, unknown and revoked keys, so it gives nothing away.
        raise ApiError(
            401,
            "Missing or invalid API key. Send 'Authorization: Bearer <gateway key>'.",
            "invalid_request_error",
            code="invalid_api_key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.api_key = found  # For error handlers, which cannot use dependencies.
    return found


RequireApiKey = Annotated[AuthenticatedKey, Depends(require_api_key)]


async def require_rate_limit(request: Request, key: RequireApiKey) -> AuthenticatedKey:
    """Runs after the key check, so requests with an invalid key never use a Redis command."""
    limiter: RateLimiter = request.app.state.rate_limiter
    wait = await limiter.take(key.prefix, key.requests_per_minute)
    if wait > 0:
        # These get no row in request_logs. An app stuck in a loop could otherwise fill the
        # database with its own refusals. The normal log still has a line for each.
        raise ApiError(
            429,
            f"Rate limit reached: this key allows {key.requests_per_minute} requests a minute.",
            "rate_limit_error",
            code="rate_limit_exceeded",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    return key


LimitedApiKey = Annotated[AuthenticatedKey, Depends(require_rate_limit)]
