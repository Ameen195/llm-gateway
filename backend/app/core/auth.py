"""Gateway API keys: creating, checking and revoking them.

A key is "gw_" plus 256 random bits. Only its SHA-256 hash is stored, so a leaked database
does not leak usable keys. A slow hash such as bcrypt exists to protect guessable passwords;
nobody can guess 256 random bits, and a slow hash would delay every request.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ApiError
from app.models import ApiKey, Project

_KEY_FORMAT = re.compile(r"gw_[A-Za-z0-9_-]{43}")
_PREFIX_LENGTH = 11  # "gw_" and 8 more characters


@dataclass(frozen=True)
class AuthenticatedKey:
    id: int
    project_id: int
    store_text: bool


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


async def find_key(engine: AsyncEngine, key: str) -> AuthenticatedKey | None:
    if not _KEY_FORMAT.fullmatch(key):
        return None  # Not one of ours: no need to ask the database.
    async with engine.connect() as connection:
        row = (
            await connection.execute(
                select(ApiKey.id, ApiKey.project_id, Project.store_text)
                .join(Project, Project.id == ApiKey.project_id)
                .where(ApiKey.key_hash == _hash(key), ApiKey.revoked_at.is_(None))
            )
        ).first()
    return AuthenticatedKey(*row) if row else None


async def require_api_key(request: Request) -> AuthenticatedKey:
    """Check the key and hand the database connection straight back to the pool.

    Deliberately not a dependency that yields a session: FastAPI keeps those open until the
    response is finished, so each slow stream would hold a connection for minutes and a
    handful of them would block everyone else.
    """
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    found = None
    if scheme.lower() == "bearer":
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
