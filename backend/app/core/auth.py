"""Gateway API keys: creating, checking and revoking them.

A key is "gw_" plus 256 random bits. Only its SHA-256 hash is stored, so a leaked database
does not leak usable keys. A slow hash such as bcrypt exists to protect guessable passwords;
nobody can guess 256 random bits, and a slow hash would delay every request.

In production a key also carries a signature. A made-up key is then refused without asking the
database, so strangers cannot keep Neon awake with them. Limits for each address would not help
much, because addresses can be faked.
"""

import base64
import hashlib
import hmac
import math
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

import structlog
from fastapi import Depends, Request
from pydantic import SecretStr
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.database import database_errors
from app.core.errors import ApiError
from app.models import ApiKey, Project
from app.services.rate_limit import RateLimiter

log = structlog.stdlib.get_logger("app.auth")

_UNSIGNED_LENGTH = 46  # "gw_" and 32 random bytes in base64
_KEY_FORMAT = re.compile(r"gw_[A-Za-z0-9_-]{43}(?:[A-Za-z0-9_-]{22})?")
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
    evals: bool


class KeySigner:
    """Makes keys, and recognises its own.

    Without a secret, which only works locally, keys have no signature and the database decides.
    With one, every key without the right signature is refused. That includes all keys from before
    the secret was set or changed.
    """

    def __init__(self, secret: SecretStr | None) -> None:
        self._secret = None if secret is None else secret.get_secret_value().encode()

    def new_key(self) -> str:
        key = f"gw_{secrets.token_urlsafe(32)}"
        return key if self._secret is None else key + self._signature(self._secret, key)

    def may_exist(self, key: str) -> bool:
        if not _KEY_FORMAT.fullmatch(key):
            return False
        if self._secret is None:
            return True
        unsigned, signature = key[:_UNSIGNED_LENGTH], key[_UNSIGNED_LENGTH:]
        if hmac.compare_digest(signature, self._signature(self._secret, unsigned)):
            return True
        # Explains why every app is refused after the secret was changed.
        log.warning("gateway_key_has_wrong_signature", prefix=key[:_PREFIX_LENGTH])
        return False

    @staticmethod
    def _signature(secret: bytes, unsigned: str) -> str:
        """128 bits, as 22 characters."""
        digest = hmac.new(secret, f"gateway-key:{unsigned}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest[:16]).decode().rstrip("=")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def create_key(
    engine: AsyncEngine,
    project_name: str,
    *,
    signer: KeySigner,
    evals: bool = False,
    per_minute: int | None = None,
) -> str:
    """Create a key, and its project if needed. This is the only time the key is available."""
    key = signer.new_key()
    async with engine.begin() as connection:
        await connection.execute(insert(Project).values(name=project_name).on_conflict_do_nothing())
        project_id = await connection.scalar(select(Project.id).where(Project.name == project_name))
        await connection.execute(
            insert(ApiKey).values(
                project_id=project_id,
                key_hash=_hash(key),
                prefix=key[:_PREFIX_LENGTH],
                evals=evals,
                **({} if per_minute is None else {"requests_per_minute": per_minute}),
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


async def set_evals(engine: AsyncEngine, prefix: str, allowed: bool) -> bool:
    """Choose whether a key can be used for evaluations. False if there is no such active key."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(ApiKey)
            .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
            .values(evals=allowed)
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


async def replace_fallbacks(
    engine: AsyncEngine, project_name: str, chains: Mapping[str, Sequence[str]]
) -> bool:
    """Set all fallbacks of a project at once. Models that are left out have none."""
    async with engine.begin() as connection:
        result = await connection.execute(
            update(Project)
            .where(Project.name == project_name)
            .values(fallbacks={model: list(chain) for model, chain in chains.items() if chain})
            .returning(Project.id)
        )
        return result.first() is not None


async def set_cache(engine: AsyncEngine, project_name: str, ttl_seconds: int | None) -> bool:
    """Turn the cache on or off. False if the project does not exist."""
    fresh = secrets.token_hex(32)
    # Turning it off changes the secret, so that nothing cached so far can be found again.
    secret = fresh if ttl_seconds is None else func.coalesce(Project.cache_secret, fresh)
    return await _change_cache(
        engine, project_name, cache_ttl_seconds=ttl_seconds, cache_secret=secret
    )


async def clear_cache(engine: AsyncEngine, project_name: str) -> bool:
    """Forget everything cached so far, and carry on."""
    return await _change_cache(engine, project_name, cache_secret=secrets.token_hex(32))


async def _change_cache(engine: AsyncEngine, project_name: str, **settings: Any) -> bool:
    async with engine.begin() as connection:
        result = await connection.execute(
            update(Project)
            .where(Project.name == project_name)
            .values(**settings)
            .returning(Project.id)
        )
        return result.first() is not None


async def find_key(engine: AsyncEngine, key: str, signer: KeySigner) -> AuthenticatedKey | None:
    if not signer.may_exist(key):
        return None  # Not one of ours: no need to ask the database.
    return await _load_key(engine, ApiKey.key_hash == _hash(key))


async def find_key_by_id(engine: AsyncEngine, key_id: int) -> AuthenticatedKey | None:
    """For evaluations, which go on after the request that started them."""
    return await _load_key(engine, ApiKey.id == key_id)


async def _load_key(engine: AsyncEngine, condition: ColumnElement[bool]) -> AuthenticatedKey | None:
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
                    ApiKey.evals,
                )
                .join(Project, Project.id == ApiKey.project_id)
                .where(condition, ApiKey.revoked_at.is_(None))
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
            state = request.app.state
            found = await find_key(state.engine, key.strip(), state.key_signer)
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
    return await take_request(request, key, key.prefix)


async def take_request(request: Request, key: AuthenticatedKey, bucket: str) -> AuthenticatedKey:
    """Count one request against the key's limit, or refuse it."""
    limiter: RateLimiter = request.app.state.rate_limiter
    wait = await limiter.take(bucket, key.requests_per_minute)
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


async def require_evals(request: Request, key: RequireApiKey) -> AuthenticatedKey:
    """Only keys that were given this permission. An app's key can leak, and test data is private.

    These requests have a rate limit of their own. Asking how a run is going must not use up the
    requests that the run itself needs.
    """
    if not key.evals:
        raise ApiError(
            403,
            "This key is not allowed to use evaluations. See `python -m app.cli allow-evals`.",
            "permission_error",
            code="evals_not_allowed",
        )
    return await take_request(request, key, f"{key.prefix}:evals")


EvalsKey = Annotated[AuthenticatedKey, Depends(require_evals)]
