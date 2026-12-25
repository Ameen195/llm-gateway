"""The admin's password. Only its hash is stored, in the setting ADMIN_PASSWORD_HASH.

Unlike a gateway key, a person chose it, so it can be guessed. Argon2id makes each guess slow and
expensive in memory. The numbers are OWASP's minimum: this has to fit into 512 MB next to
everything else, and a login should not take long on a small server.
https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
"""

import asyncio
import hashlib
import hmac

import structlog
from argon2 import PasswordHasher, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import SecretStr

log = structlog.stdlib.get_logger("app.passwords")

SHORTEST = 12
LONGEST = 200

_hasher = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def env_line(password_hash: str) -> str:
    """Safe to paste into .env. Without the quotes, Docker Compose would take "$argon2id" and the
    like for names of variables, and replace them with nothing."""
    return f"ADMIN_PASSWORD_HASH='{password_hash}'"


class AdminPassword:
    """Checks the password. Without a usable hash nobody can log in, and everything else works."""

    def __init__(self, setting: SecretStr | None) -> None:
        self._hash = None if setting is None else _usable(setting.get_secret_value())
        # One at a time: each check needs 19 MB, and a flood of them must not use up the memory.
        self._one_at_a_time = asyncio.Lock()

    @property
    def is_set(self) -> bool:
        return self._hash is not None

    async def is_right(self, password: str) -> bool:
        if self._hash is None:
            return False
        async with self._one_at_a_time:
            return await asyncio.to_thread(_verify, self._hash, password)

    def sign(self, text: str) -> str:
        """A signature that only this server can make, and that a new password makes worthless."""
        key = hashlib.sha256((self._hash or "").encode()).digest()
        return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:32]


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerificationError:
        return False


def _usable(value: str) -> str | None:
    # Someone may paste the quotes into a form that does not need them, such as Render's.
    value = value.strip().strip("'\"")
    try:
        extract_parameters(value)
    except InvalidHashError:
        # Not a reason to stop: the apps that use the gateway do not depend on the dashboard.
        log.error(
            "admin_password_hash_is_broken",
            hint="In .env it needs single quotes. See: python -m app.cli hash-password",
        )
        return None
    return value
