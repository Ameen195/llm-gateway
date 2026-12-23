"""Token counts: the provider's own where it sent them, a careful estimate where it did not."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from app.providers.base import ChatRequest, JsonObject

_MAX_COUNT = 2**31 - 1  # what an INTEGER column can hold


@dataclass(frozen=True)
class TokenUsage:
    prompt: int
    # Everything billed as output, thinking included.
    output: int
    # The part of `prompt` billed at the cached rate. None if the provider did not say.
    cached: int | None = None
    estimated: bool = False


NO_TOKENS = TokenUsage(prompt=0, output=0)


def read_usage(raw: Any) -> TokenUsage | None:
    """Read an OpenAI-style usage object. None if it is missing or makes no sense.

    Providers disagree about thinking tokens, which are billed as output. Groq includes them in
    completion_tokens. Gemini leaves them out, so they only show up in total_tokens. Everything
    in the total that is not prompt is output, and that is right for both.
    """
    if not isinstance(raw, dict):
        return None
    prompt = _count(raw.get("prompt_tokens"))
    completion = _count(raw.get("completion_tokens"))
    total = _count(raw.get("total_tokens"))
    if prompt is None or (completion is None and total is None):
        return None
    output = max(completion or 0, (total or 0) - prompt)

    details = raw.get("prompt_tokens_details")
    cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
    return TokenUsage(prompt, output, None if cached is None else min(cached, prompt))


def _count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_COUNT:
        return value
    return None


def estimate_tokens(text_bytes: int) -> int:
    """About 4 characters per token, the figure Google gives for Gemini.

    Bytes rather than characters, because languages that need more bytes per character also
    need more tokens per character.
    """
    return -(-text_bytes // 4)


def byte_length(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def prompt_bytes(request: ChatRequest) -> int:
    """The size of the prompt's text, images left out.

    Tool definitions and response_format count too: a model reads a JSON schema as part of its
    prompt, and a schema can be far longer than the question.
    """
    size = sum(byte_length(text) for message in request.messages for text in message_texts(message))
    options = request.model_extra or {}
    for name in ("tools", "functions", "response_format"):
        if options.get(name):
            size += byte_length(json.dumps(options[name]))
    return size


def estimate_prompt_tokens(request: ChatRequest) -> int:
    # At least 1, so that a prompt with only an image never looks free.
    return max(1, estimate_tokens(prompt_bytes(request)))


def count_media(request: ChatRequest) -> int:
    """How many images, audio clips and files the prompt contains."""
    return sum(
        1
        for message in request.messages
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if not (isinstance(part, dict) and part.get("type") == "text")
    )


def message_texts(message: JsonObject) -> Iterator[str]:
    """The text in a message or streamed delta, tool calls included.

    Images, audio and files are skipped. Their base64 is not text to a model: at 4 bytes per
    token, one photo would look like hundreds of thousands of tokens.
    """
    content = message.get("content")
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                yield from _strings(part, "text")
    yield from _strings(message, "refusal")
    calls = message.get("tool_calls")
    for call in calls if isinstance(calls, list) else []:
        if isinstance(call, dict) and isinstance(call.get("function"), dict):
            yield from _strings(call["function"], "name", "arguments")


def thinking_texts(message: JsonObject) -> Iterator[str]:
    """Thinking that the provider shows. Billed as output, but not part of the reply."""
    yield from _strings(message, "reasoning", "reasoning_content")


def _strings(source: JsonObject, *names: str) -> Iterator[str]:
    for name in names:
        if isinstance(source.get(name), str):
            yield source[name]
