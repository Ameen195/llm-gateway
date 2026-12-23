"""The official OpenAI SDK against the gateway, using only the mock provider."""

from collections.abc import AsyncIterator, Callable
from typing import Any

import openai
import pytest
from openai.types.chat import ChatCompletionMessageParam

from app.providers.catalog import load_catalog
from tests.conftest import Gateway, running_gateway

ReadLogs = Callable[[], list[dict[str, Any]]]

QUESTION: list[ChatCompletionMessageParam] = [
    {"role": "system", "content": "Be brief."},
    {"role": "user", "content": "one two three"},
]


async def test_complete(gateway: Gateway) -> None:
    async with gateway.sdk() as client:
        reply = await client.chat.completions.create(model="mock/echo", messages=QUESTION)
    assert reply.model == "mock/echo"
    assert reply.choices[0].message.content == "one two three"
    assert reply.choices[0].finish_reason == "stop"
    assert reply.usage is not None
    assert (reply.usage.prompt_tokens, reply.usage.completion_tokens) == (5, 3)


async def test_stream(gateway: Gateway) -> None:
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="mock/echo", messages=QUESTION, stream=True
        )
        chunks = [chunk async for chunk in stream]
    # Indexing choices[0] on every chunk is what most apps do, so it must be safe.
    text = [chunk.choices[0].delta.content or "" for chunk in chunks]
    assert "".join(text) == "one two three"
    assert len([part for part in text if part]) == 3
    assert {chunk.model for chunk in chunks} == {"mock/echo"}
    assert chunks[-1].choices[0].finish_reason == "stop"


async def test_models_lists_every_configured_model(gateway: Gateway) -> None:
    async with gateway.sdk() as client:
        models = {model.id: model.owned_by for model in (await client.models.list()).data}
    assert models["mock/echo"] == "mock"
    assert models["gemini/ok"] == "gemini"
    assert models["groq/ok"] == "groq"


async def test_a_provider_without_a_key_is_switched_off(migrated_database: str) -> None:
    async with (
        running_gateway(migrated_database, gemini_api_key=None, groq_api_key=None) as gateway,
        gateway.sdk() as client,
    ):
        owners = {model.owned_by for model in (await client.models.list()).data}
        assert owners == {"mock"}
        with pytest.raises(openai.NotFoundError):
            await client.chat.completions.create(model="gemini/ok", messages=QUESTION)


def test_catalog_file_is_valid() -> None:
    catalog = load_catalog()
    assert catalog.gemini.models
    assert catalog.groq.models
    assert catalog.gemini.base_url.startswith("https://")
    assert catalog.groq.base_url.startswith("https://")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("model", "error", "code"),
    [
        ("mock/rate-limit", openai.RateLimitError, "provider_rate_limited"),
        ("mock/error", openai.InternalServerError, "provider_unavailable"),
        ("mock/nope", openai.NotFoundError, "model_not_found"),
        ("nope", openai.NotFoundError, "model_not_found"),
    ],
)
async def test_errors_before_the_first_chunk_have_a_real_status(
    gateway: Gateway, model: str, error: type[openai.APIStatusError], code: str, stream: bool
) -> None:
    async with gateway.sdk() as client:
        with pytest.raises(error) as raised:
            await client.chat.completions.create(model=model, messages=QUESTION, stream=stream)
    assert raised.value.code == code
    if code == "provider_rate_limited":
        assert raised.value.response.headers["Retry-After"] == "1"


async def test_the_sdk_retries_a_rate_limited_provider(gateway: Gateway) -> None:
    """The error format is right only if the SDK recognises it as something to retry."""
    async with gateway.sdk(max_retries=1) as client:
        with pytest.raises(openai.RateLimitError) as raised:
            await client.chat.completions.create(model="mock/rate-limit", messages=QUESTION)
    assert raised.value.response.request.headers["x-stainless-retry-count"] == "1"


async def test_invalid_request_names_the_field_and_does_not_echo_the_prompt(
    gateway: Gateway, read_logs: ReadLogs
) -> None:
    async with gateway.http() as client:
        response = await client.post(
            "/v1/chat/completions", json={"model": "mock/echo", "messages": "private prompt"}
        )
    assert response.status_code == 400
    assert response.json()["error"]["param"] == "messages"
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert "private prompt" not in response.text
    assert "private prompt" not in str(read_logs())


async def test_unknown_path_uses_the_same_error_format(gateway: Gateway) -> None:
    async with gateway.http() as client:
        response = await client.get("/v1/nope")
    assert response.status_code == 404
    assert response.json()["error"]["message"] == "Not Found"


async def test_request_size_limit(migrated_database: str) -> None:
    async def unknown_length() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b"x" * 500

    async with (
        running_gateway(migrated_database, max_request_bytes=1000) as gateway,
        gateway.http() as client,
    ):
        declared = await client.post("/v1/chat/completions", content=b"x" * 1001)
        chunked = await client.post("/v1/chat/completions", content=unknown_length())
        small = {"model": "mock/echo", "messages": [{"role": "user", "content": "hi"}]}
        accepted = await client.post("/v1/chat/completions", json=small)
    assert (declared.status_code, chunked.status_code) == (413, 413)
    assert declared.json()["error"]["code"] == "request_too_large"
    assert "X-Request-ID" in declared.headers
    assert accepted.status_code == 200
