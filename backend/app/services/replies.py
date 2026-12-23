"""Converts between a whole reply and streamed chunks, so both can use the same cache entry."""

import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

from app.providers.base import JsonObject

# Text that arrives in pieces. Other fields of a delta are complete, so the last one counts.
_TEXT_FIELDS = ("content", "refusal", "reasoning", "reasoning_content")

_MAX_TEXT = 2_000_000


class ReplyBuilder:
    """Puts the chunks of one streamed reply back together."""

    def __init__(self) -> None:
        self._base: JsonObject = {}
        self._message: JsonObject = {}
        self._text: dict[str, list[str]] = {}
        self._tool_calls: dict[int, JsonObject] = {}
        self._logprobs: dict[str, list[Any]] = {}
        self._finish_reason: str | None = None
        self._usage: JsonObject | None = None
        self._size = 0

    def add(self, chunk: JsonObject) -> None:
        if chunk.get("usage"):
            self._usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            self._base = {
                name: value for name, value in chunk.items() if name not in ("choices", "usage")
            }
            self._finish_reason = choice.get("finish_reason") or self._finish_reason
            for name, value in (choice.get("logprobs") or {}).items():
                self._logprobs.setdefault(name, []).extend(value or [])
            self._add_delta(choice.get("delta") or {})

    def _add_delta(self, delta: JsonObject) -> None:
        for name, value in delta.items():
            if name == "tool_calls":
                for part in value or []:
                    self._add_tool_call(part)
            elif name in _TEXT_FIELDS and isinstance(value, str):
                self._text.setdefault(name, []).append(value)
                self._size += len(value)
            elif value is not None:
                self._message[name] = value

    def _add_tool_call(self, part: JsonObject) -> None:
        call = self._tool_calls.setdefault(part.get("index", len(self._tool_calls)), {})
        function = {**call.get("function", {})}
        for name, value in (part.get("function") or {}).items():
            function[name] = function.get(name, "") + value if name == "arguments" else value
        self._size += len(str(part))
        rest = {name: value for name, value in part.items() if name not in ("index", "function")}
        call.update(rest)
        call["function"] = function

    def build(self) -> JsonObject | None:
        """The whole reply, or None if there was none or it is unreasonably long."""
        if not self._base or self._size > _MAX_TEXT:
            return None
        message: JsonObject = {"role": "assistant", "content": None, **self._message}
        message |= {name: "".join(pieces) for name, pieces in self._text.items()}
        if self._tool_calls:
            message["tool_calls"] = [self._tool_calls[index] for index in sorted(self._tool_calls)]
        choice: JsonObject = {
            "index": 0,
            "message": message,
            "finish_reason": self._finish_reason,
        }
        if self._logprobs:
            choice["logprobs"] = self._logprobs
        reply = {**self._base, "object": "chat.completion", "choices": [choice]}
        return {**reply, "usage": self._usage} if self._usage else reply


def as_chunks(reply: JsonObject) -> Iterator[JsonObject]:
    """Stream a finished reply: everything at once, since there is nothing to wait for."""
    base = {name: value for name, value in reply.items() if name not in ("choices", "usage")}
    base["object"] = "chat.completion.chunk"
    choice = reply["choices"][0]
    delta = {**choice["message"]}
    if delta.get("tool_calls"):
        delta["tool_calls"] = [
            {"index": index, **call} for index, call in enumerate(delta["tool_calls"])
        ]
    first: JsonObject = {"index": 0, "delta": delta, "finish_reason": None}
    if choice.get("logprobs"):
        first["logprobs"] = choice["logprobs"]
    yield {**base, "choices": [first]}
    yield {
        **base,
        "choices": [{"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason")}],
    }
    if reply.get("usage"):
        yield {**base, "choices": [], "usage": reply["usage"]}


def worth_keeping(reply: JsonObject) -> bool:
    """Only one complete answer. Not one cut off by a limit or a filter, and not an empty one."""
    choices = reply.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        return False
    message = choices[0].get("message") or {}
    if choices[0].get("finish_reason") == "tool_calls":
        return bool(message.get("tool_calls"))
    content = message.get("content")
    return (
        choices[0].get("finish_reason") == "stop"
        and isinstance(content, str)
        and bool(content.strip())
    )


def new_id() -> str:
    """Apps may use IDs to tell replies apart, so a reused reply gets one of its own."""
    return f"chatcmpl-cached-{uuid.uuid4().hex}"


def as_new(reply: JsonObject) -> JsonObject:
    return {**reply, "id": new_id(), "created": int(time.time())}


def encoded_size(payload: JsonObject) -> int:
    return len(json.dumps(payload, separators=(",", ":")))
