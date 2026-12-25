"""The admin's login.

The browser gets a random token in a cookie that its JavaScript cannot read. The database holds only
a hash of it, and a session ends when that row is gone, whatever the browser still has.

The token is signed. A made-up one is refused without asking the database, so strangers cannot keep
Neon awake with it. The signature depends on the password's hash, so a new password ends every
session.
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.passwords import AdminPassword
from app.models import AdminSession

# The prefix is a rule that browsers enforce: only over HTTPS, only for this exact site.
COOKIE = "__Host-admin"
LASTS = timedelta(hours=12)


async def start_session(engine: AsyncEngine, password: AdminPassword) -> tuple[str, datetime]:
    secret = secrets.token_urlsafe(32)
    token = f"{secret}.{password.sign(secret)}"
    expires_at = datetime.now(UTC) + LASTS
    async with engine.begin() as connection:
        await connection.execute(delete(AdminSession).where(AdminSession.expires_at < func.now()))
        await connection.execute(
            insert(AdminSession).values(token_hash=_hash(token), expires_at=expires_at)
        )
    return token, expires_at


async def find_session(engine: AsyncEngine, password: AdminPassword, token: str) -> datetime | None:
    """When this session ends. None if there is no such session, or it has ended."""
    secret, _, signature = token.partition(".")
    if not password.is_set or not hmac.compare_digest(
        signature.encode(), password.sign(secret).encode()
    ):
        return None
    async with engine.connect() as connection:
        return await connection.scalar(
            select(AdminSession.expires_at).where(
                AdminSession.token_hash == _hash(token), AdminSession.expires_at > func.now()
            )
        )


async def end_session(engine: AsyncEngine, token: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            delete(AdminSession).where(AdminSession.token_hash == _hash(token))
        )


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
