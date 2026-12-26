"""Puts TLS in front of the test Postgres, so that it looks like Neon from the outside."""

import asyncio
import ssl
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

from sqlalchemy import make_url

from tests.conftest import POSTGRES_URL

# What a client sends first to ask for TLS: the length, and a fixed number instead of a version.
SSL_REQUEST = struct.pack("!ii", 8, 80877103)


@dataclass
class TlsPostgres:
    port: int = 0
    names: list[str | None] = field(default_factory=list)  # the server names that clients asked for
    open: int = 0
    most_open: int = 0
    # Clients that got as far as talking to Postgres, which includes sending the password.
    reached: int = 0
    writers: set[asyncio.StreamWriter] = field(default_factory=set)

    def drop_all(self) -> None:
        """What Neon does with idle connections when it goes to sleep."""
        for writer in self.writers:
            writer.transport.abort()


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with suppress(OSError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    writer.close()


@asynccontextmanager
async def tls_redis(context: ssl.SSLContext, url: str) -> AsyncIterator[int]:
    """Puts TLS in front of the test Redis, so that it looks like Upstash. Yields the port."""
    real = make_url(url)
    writers: set[asyncio.StreamWriter] = set()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.add(writer)
        up_reader, up_writer = await asyncio.open_connection(real.host, real.port or 6379)
        await asyncio.gather(_copy(reader, up_writer), _copy(up_reader, writer))
        writers.discard(writer)

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        for writer in writers:
            writer.transport.abort()


@asynccontextmanager
async def tls_postgres(context: ssl.SSLContext | None) -> AsyncIterator[TlsPostgres]:
    """Without a context it says that it has no TLS."""
    state = TlsPostgres()
    real = make_url(POSTGRES_URL)
    if context is not None:
        context.sni_callback = lambda _, name, __: state.names.append(name)

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError, asyncio.IncompleteReadError):
            assert await reader.readexactly(8) == SSL_REQUEST
            if context is None:
                writer.write(b"N")
            else:
                writer.write(b"S")
                await writer.drain()
                await writer.start_tls(context)
            first = await reader.read(65536)
            if not first:
                return
            state.reached += 1
            state.open += 1
            state.most_open = max(state.most_open, state.open)
            state.writers.add(writer)
            try:
                up_reader, up_writer = await asyncio.open_connection(real.host, real.port or 5432)
                up_writer.write(first)
                await asyncio.gather(_copy(reader, up_writer), _copy(up_reader, writer))
            finally:
                state.open -= 1
                state.writers.discard(writer)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    state.port = server.sockets[0].getsockname()[1]
    try:
        yield state
    finally:
        server.close()
        state.drop_all()
