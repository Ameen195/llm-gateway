import base64
import json
from typing import Any

import pytest

from app.providers.base import ChatRequest
from app.services.usage import (
    TokenUsage,
    estimate_prompt_tokens,
    estimate_tokens,
    message_texts,
    read_usage,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # A real gemini-helium reply: 202 thinking tokens appear only in the total.
        (
            {"completion_tokens": 35, "prompt_tokens": 82, "total_tokens": 319},
            TokenUsage(prompt=82, output=237),
        ),
        # A real gpt-oss-20b reply: its 268 thinking tokens are already in completion_tokens.
        (
            {
                "completion_tokens": 284,
                "prompt_tokens": 77,
                "total_tokens": 361,
                "completion_tokens_details": {"reasoning_tokens": 268},
            },
            TokenUsage(prompt=77, output=284),
        ),
        # No total: completion_tokens is all there is to go on.
        ({"completion_tokens": 35, "prompt_tokens": 82}, TokenUsage(prompt=82, output=35)),
        ({"prompt_tokens": 82, "total_tokens": 100}, TokenUsage(prompt=82, output=18)),
        # A total that is too small must not reduce the output.
        (
            {"completion_tokens": 9, "prompt_tokens": 5, "total_tokens": 5},
            TokenUsage(prompt=5, output=9),
        ),
        (
            {
                "completion_tokens": 1,
                "prompt_tokens": 100,
                "total_tokens": 101,
                "prompt_tokens_details": {"cached_tokens": 60},
            },
            TokenUsage(prompt=100, output=1, cached=60),
        ),
        # Never more cached tokens than prompt tokens, or the cost would be wrong.
        (
            {
                "completion_tokens": 1,
                "prompt_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 60},
            },
            TokenUsage(prompt=10, output=1, cached=10),
        ),
        (
            {"completion_tokens": 1, "prompt_tokens": 10, "prompt_tokens_details": None},
            TokenUsage(prompt=10, output=1, cached=None),
        ),
    ],
)
def test_read_usage(raw: dict[str, Any], expected: TokenUsage) -> None:
    assert read_usage(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "12",
        {},
        {"prompt_tokens": 5},
        {"completion_tokens": 5},
        {"prompt_tokens": -1, "completion_tokens": 5},
        {"prompt_tokens": "5", "completion_tokens": 5},
        {"prompt_tokens": True, "completion_tokens": 5},
        {"prompt_tokens": 2**40, "completion_tokens": 5},
    ],
)
def test_unusable_usage_is_treated_as_missing(raw: Any) -> None:
    assert read_usage(raw) is None


def test_estimates_round_up() -> None:
    assert [estimate_tokens(size) for size in (0, 1, 4, 5, 400)] == [0, 1, 1, 2, 100]


def prompt_tokens(*messages: dict[str, Any], **options: Any) -> int:
    return estimate_prompt_tokens(
        ChatRequest.model_validate({"model": "m", "messages": list(messages), **options})
    )


def test_images_audio_and_files_do_not_count_as_text() -> None:
    megabyte = base64.b64encode(b"x" * 750_000).decode()
    question = {"type": "text", "text": "What is in this picture?"}  # 24 bytes, 6 tokens
    parts = [
        question,
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{megabyte}"}},
        {"type": "input_audio", "input_audio": {"data": megabyte, "format": "wav"}},
        {"type": "file", "file": {"file_data": megabyte, "filename": "a.pdf"}},
        {"type": "something_new", "text": megabyte},
    ]
    assert prompt_tokens({"role": "user", "content": parts}) == 6
    assert prompt_tokens({"role": "user", "content": [question]}) == 6


def test_a_prompt_with_only_an_image_never_counts_as_nothing() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    assert prompt_tokens({"role": "user", "content": [image]}) == 1


def test_all_messages_tool_calls_and_tools_count() -> None:
    call = {"id": "1", "type": "function", "function": {"name": "find", "arguments": '{"q":1}'}}
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "12345678"},
        {"role": "assistant", "content": None, "tool_calls": [call]},  # 4 + 7 bytes
        {"role": "tool", "content": "12345"},
    ]
    assert prompt_tokens(*messages) == 6  # 24 bytes
    tools = [{"type": "function"}]  # 22 bytes as JSON
    assert prompt_tokens(*messages, tools=tools) == 12  # 46 bytes


def test_response_format_and_old_style_functions_count() -> None:
    schema = {"type": "json_schema", "json_schema": {"name": "a", "schema": {"type": "object"}}}
    question = {"role": "user", "content": "12345678"}  # 8 bytes
    # The schema is 83 bytes as JSON: 91 in all.
    assert len(json.dumps(schema)) == 83
    assert prompt_tokens(question, response_format=schema) == 23
    assert prompt_tokens(question, functions=[{"name": "abcdefgh"}]) == 8  # 8 + 22 = 30
    assert prompt_tokens(question, response_format=None) == 2


def test_languages_that_need_more_bytes_count_as_more_tokens() -> None:
    assert prompt_tokens({"role": "user", "content": "你好你好"}) == 3  # 12 bytes


@pytest.mark.parametrize(
    "message",
    [
        {"content": 5, "tool_calls": 5},
        {"content": [5, {"type": "text"}, {"type": "text", "text": 5}]},
        {"tool_calls": [5, {"function": 5}, {"function": {"name": 5}}]},
    ],
)
def test_odd_messages_do_not_raise(message: dict[str, Any]) -> None:
    assert list(message_texts(message)) == []
