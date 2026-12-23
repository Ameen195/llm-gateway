"""The adapter used for Gemini and Groq, against a local fake. Never the real APIs."""

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.providers.base import ChatRequest, ProviderError
from app.providers.catalog import ProviderConfig
from app.providers.openai_compatible import OpenAICompatibleProvider, SSEDecoder
from tests.conftest import GEMINI_KEY, GROQ_KEY, Gateway

ReadLogs = Callable[[], list[dict[str, Any]]]


def ask(model: str, **options: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": "secret-prompt"}], **options}


@pytest.mark.parametrize(
    ("model", "upstream_model", "key"),
    [("gemini/ok", "ok", GEMINI_KEY), ("groq/ok", "ok", GROQ_KEY)],
)
async def test_each_provider_gets_its_own_key_and_model_name(
    gateway: Gateway, model: str, upstream_model: str, key: str
) -> None:
    async with gateway.http() as client:
        reply = (await client.post("/v1/chat/completions", json=ask(model))).json()
    assert reply["model"] == model
    assert reply["choices"][0]["message"]["content"] == "Hello there"
    assert "x_groq" not in reply
    assert gateway.upstream.requests[0]["model"] == upstream_model
    assert gateway.upstream.authorization == [f"Bearer {key}"]  # Not the app's gateway key.


async def test_other_openai_fields_are_passed_through_unchanged(gateway: Gateway) -> None:
    options = {
        "temperature": 0,
        "max_tokens": 50,
        "tools": [{"type": "function", "function": {"name": "f", "parameters": {}}}],
        "reasoning_effort": "low",
        "a_future_option": {"nested": True},
    }
    async with gateway.http() as client:
        await client.post("/v1/chat/completions", json=ask("groq/ok", **options))
    assert gateway.upstream.requests == [ask("ok", **options)]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("model", "status", "code"),
    [
        ("429", 429, "provider_rate_limited"),
        ("500", 502, "provider_unavailable"),
        ("503-html", 502, "provider_unavailable"),
        ("not-json", 502, "provider_unavailable"),
        ("empty", 502, "provider_unavailable"),
        ("400", 400, "provider_bad_request"),
        ("400-bad-key", 502, "provider_rejected"),
        ("401", 502, "provider_rejected"),
        ("404", 502, "provider_rejected"),
    ],
)
async def test_provider_errors(
    gateway: Gateway, model: str, status: int, code: str, stream: bool, read_logs: ReadLogs
) -> None:
    async with gateway.http() as client:
        response = await client.post(
            "/v1/chat/completions", json=ask(f"gemini/{model}", stream=stream)
        )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert response.headers.get("Retry-After") == ("7" if model == "429" else None)

    logs = read_logs()
    # One line for each call: some of these errors are retried.
    assert {line["kind"] for line in logs if line["event"] == "provider_error"} == {
        code.removeprefix("provider_")
    }
    # The fake quotes our provider key in its errors, as real providers sometimes do.
    for secret in (GEMINI_KEY, gateway.key):
        assert secret not in response.text
        assert secret not in str(logs)
    assert "secret-prompt" not in str(logs)
    # Provider details such as our organisation ID are for our logs only.
    assert "org_123" not in response.text


async def test_a_bad_request_explains_what_was_wrong(gateway: Gateway) -> None:
    async with gateway.http() as client:
        response = await client.post("/v1/chat/completions", json=ask("gemini/400"))
    assert response.json()["error"]["message"] == "max_tokens too big ([redacted])"


async def test_unusual_characters_survive_streaming(gateway: Gateway) -> None:
    async with gateway.sdk() as client:
        stream = await client.chat.completions.create(
            model="gemini/unusual-characters",
            messages=[{"role": "user", "content": "hi"}],
            stream=True,
        )
        text = "".join([chunk.choices[0].delta.content or "" async for chunk in stream])
    assert text == "Hello a\u2028b\u0085c é 你好 there"


def test_sse_decoder_handles_any_split_and_skips_comments() -> None:
    raw = 'data: {"a":"é"}\r\n\r\n: keep-alive\n\nevent: x\ndata:[DONE]\n\n'.encode()
    expected = ['{"a":"é"}'.encode(), b"[DONE]"]
    for size in range(1, len(raw) + 1):
        decoder = SSEDecoder()
        parts = [raw[start : start + size] for start in range(0, len(raw), size)]
        assert [event for part in parts for event in decoder.feed(part)] == expected


@pytest.mark.parametrize(
    ("failure", "kind"),
    [(httpx.ConnectTimeout("slow"), "timeout"), (httpx.ConnectError("refused"), "unavailable")],
)
async def test_connecting_has_its_own_limit(
    monkeypatch: pytest.MonkeyPatch, failure: httpx.TransportError, kind: str
) -> None:
    limits: list[dict[str, float | None]] = []

    async def fail(_: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        limits.append(request.extensions["timeout"])
        raise failure

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    provider = OpenAICompatibleProvider(
        "gemini",
        ProviderConfig(base_url="http://provider.test/v1", models=("ok",)),
        SecretStr(GEMINI_KEY),
        connect_timeout_seconds=1.5,
    )
    request = ChatRequest.model_validate(ask("gemini/ok"))
    with pytest.raises(ProviderError) as completing:
        await provider.complete(request, "ok")
    with pytest.raises(ProviderError) as streaming:
        await anext(provider.stream(request, "ok"))
    await provider.aclose()

    assert (completing.value.kind, streaming.value.kind) == (kind, kind)
    # Reading is not limited here: the router times the first chunk and the gaps.
    assert limits == [{"connect": 1.5, "pool": 1.5, "read": None, "write": None}] * 2
