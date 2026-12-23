"""Lets identical requests that arrive together share one provider call.

Only requests that may use the cache come here. Two creative requests with the same prompt are meant
to get two different answers.

This is tracked in memory, so it costs no Redis commands. With several servers, each could make one
call.
"""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from types import TracebackType
from typing import Literal, Self

from app.providers.base import JsonObject, ProviderError
from app.services.replies import ReplyBuilder, as_chunks, encoded_size
from app.services.usage import NO_TOKENS, TokenUsage

Source = Literal["provider", "semantic"]


class SlowReaderError(Exception):
    """This client read so slowly that waiting for it would have held up the others."""


class SharedCall:
    """One answer on its way, and everyone waiting for it.

    The chunks are kept once, however many are reading, and each reader only has a position. While
    they fit in the window, someone who joins late still gets the whole reply. Once it is full:

    - nobody else can join, because the beginning is dropped as soon as everyone has read it
    - if there are other readers, the slowest one is cut off, so it cannot hold them up
    - if there is only one reader, the provider is made to wait for it
    """

    def __init__(self, *, live: bool, max_window_bytes: int) -> None:
        self.live = live
        self.done = False
        self.model: str | None = None  # known once the answer has started
        self.source: Source = "provider"
        self.tokens: TokenUsage = NO_TOKENS
        self.leader_left = False
        self.joinable = True

        self._max_window_bytes = max_window_bytes
        self._window: deque[tuple[JsonObject, int]] = deque()
        self._window_bytes = 0
        self._dropped = 0  # chunks no longer in the window
        self._streamed = False
        self._builder = ReplyBuilder()
        self._reply: JsonObject | None = None
        self._error: BaseException | None = None
        self._readers: list[Reader] = []
        self._changed = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    # --- For the task that calls the provider ----------------------------------------------

    def started(self, model: str, source: Source = "provider") -> None:
        self.model, self.source = model, source

    async def add(self, chunk: JsonObject) -> None:
        """Pass a chunk on. Waits only if the single reader is too far behind."""
        size = encoded_size(chunk)
        self._builder.add(chunk)
        self._window.append((chunk, size))
        self._window_bytes += size
        self._streamed = True
        self._notify()
        while self._window_bytes > self._max_window_bytes:
            self.joinable = False
            self._drop_what_everyone_has_read()
            if self._window_bytes <= self._max_window_bytes:
                break
            following = [reader for reader in self._readers if reader.live]
            if len(following) > 1:
                # Among equals, the one that joined last.
                slowest = min(reversed(following), key=lambda reader: reader.position)
                slowest.cut_off = True
                self._readers.remove(slowest)
                self._notify()
            else:
                await self.change()

    def finish(self, reply: JsonObject | None, tokens: TokenUsage) -> None:
        self._reply, self.tokens, self.done = reply, tokens, True
        self._notify()

    def fail(self, error: BaseException) -> None:
        self._error, self.done = error, True
        self._notify()

    def built_reply(self) -> JsonObject | None:
        return self._builder.build()

    @property
    def final_reply(self) -> JsonObject | None:
        return self._reply

    # --- For readers -----------------------------------------------------------------------

    def open_reader(self, *, live: bool, leads: bool) -> Reader:
        reader = Reader(self, live=live, leads=leads)
        self._readers.append(reader)
        return reader

    def close_reader(self, reader: Reader) -> None:
        """Safe to call more than once."""
        if reader.leads and not self.done:
            self.leader_left = True
        if reader in self._readers:
            self._readers.remove(reader)
        self._notify()
        if not self._readers and not self.done and self.task is not None:
            self.joinable = False
            self.task.cancel()  # Nobody is waiting any more, so stop paying for it.

    def chunk_at(self, position: int) -> JsonObject | None:
        index = position - self._dropped
        return self._window[index][0] if index < len(self._window) else None

    def finished_reply(self) -> JsonObject:
        """Only when done. Raises the error if the call failed."""
        if self._error is not None:
            raise self._error
        if self._reply is None:
            raise ProviderError(
                "unavailable", "gateway", "The reply was too long to pass on whole."
            )
        return self._reply

    def finished_chunks(self) -> list[JsonObject]:
        """What is left to send when done: nothing, or everything if it did not come in chunks."""
        if self._error is not None:
            raise self._error
        return [] if self._streamed else list(as_chunks(self.finished_reply()))

    async def change(self) -> None:
        await self._changed.wait()

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def _drop_what_everyone_has_read(self) -> None:
        positions = [reader.position for reader in self._readers if reader.live]
        slowest = min(positions, default=self._dropped + len(self._window))
        while self._window and self._dropped < slowest:
            self._window_bytes -= self._window.popleft()[1]
            self._dropped += 1


class Reader:
    """One client's place in a shared call. Always close it, or the call never stops."""

    def __init__(self, call: SharedCall, *, live: bool, leads: bool) -> None:
        self.call = call
        self.leads = leads
        self.position = 0
        self.cut_off = False
        # Whether it takes chunks as they come. Others wait for the end and hold nobody up.
        self.live = live

    async def reply(self) -> JsonObject:
        while not self.call.done:
            await self.call.change()
        return self.call.finished_reply()

    async def chunks(self) -> AsyncGenerator[JsonObject]:
        """Closing or abandoning this closes the reader, but only once it has been started."""
        with self:
            while True:
                if self.cut_off:
                    raise SlowReaderError
                chunk = self.call.chunk_at(self.position)
                if chunk is not None:
                    self.position += 1
                    self.call._notify()
                    yield chunk
                elif self.call.done:
                    for chunk in self.call.finished_chunks():
                        yield chunk
                    return
                else:
                    await self.call.change()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.call.close_reader(self)


class SharedCalls:
    """The calls in progress, by cache key."""

    def __init__(self, max_window_bytes: int = 1_000_000) -> None:
        self._max_window_bytes = max_window_bytes
        self._calls: dict[str, SharedCall] = {}

    def find(self, digest: str) -> SharedCall | None:
        call = self._calls.get(digest)
        return call if call is not None and call.joinable else None

    def start(
        self, digest: str, *, live: bool, work: Callable[[SharedCall], Awaitable[None]]
    ) -> SharedCall:
        """Run `work` in a task of its own, so that it does not end when one client leaves."""
        call = SharedCall(live=live, max_window_bytes=self._max_window_bytes)

        async def run() -> None:
            try:
                await work(call)
            finally:
                if self._calls.get(digest) is call:
                    del self._calls[digest]

        self._calls[digest] = call
        call.task = asyncio.create_task(run())
        return call
