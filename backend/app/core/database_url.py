"""Turns the address that Neon shows into what asyncpg understands.

Neon's address ends in `?sslmode=require&channel_binding=require`. Those are options of libpq, and
asyncpg refuses to connect with them. So they are taken out here, and TLS is set up from them.
"""

import ssl
from dataclasses import dataclass

from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError

_SCHEMES = {"postgresql", "postgres", "postgresql+asyncpg"}
_VERIFIED = {"require", "verify-ca", "verify-full"}


@dataclass(frozen=True)
class DatabaseAddress:
    url: URL
    # None leaves it to asyncpg, which uses TLS if the server offers it. Only for local databases.
    tls: ssl.SSLContext | bool | None


def read_database_url(text: str, *, production: bool) -> DatabaseAddress:
    """The errors never quote the address, because it contains the password."""
    try:
        url = make_url(text.strip())
    except ArgumentError, ValueError:
        raise ValueError("must start with postgresql:// and be a complete address") from None
    if url.drivername not in _SCHEMES or not url.host:
        raise ValueError("must start with postgresql:// and name a server")
    if url.host.split(".")[0].endswith("-pooler"):
        # We have a small pool of our own, and migrations must not go through Neon's.
        raise ValueError(
            "must be Neon's direct address, without '-pooler'. Turn off 'Connection pooling' where"
            " Neon shows the address"
        )
    mode = url.query.get("sslmode")
    # Leaving out channel_binding is safe, because we check the server's certificate and name.
    url = url.set(drivername="postgresql+asyncpg").difference_update_query(
        ["sslmode", "channel_binding"]
    )
    return DatabaseAddress(url, _tls(mode, production=production))


def _tls(mode: str | tuple[str, ...] | None, *, production: bool) -> ssl.SSLContext | bool | None:
    if mode in _VERIFIED:
        # Stricter than libpq, where "require" encrypts but accepts any certificate. Then somebody
        # in between could pretend to be the database and read the password.
        return ssl.create_default_context()
    if production:
        raise ValueError("must contain sslmode=require, so that the connection is encrypted")
    if mode is None:
        return None
    if mode == "disable":
        return False
    # "prefer" and "allow" silently go on without encryption if there is none.
    raise ValueError("has an unknown sslmode. Use require, or disable for a local database")
