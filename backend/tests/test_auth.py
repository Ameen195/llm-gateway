import hashlib

import httpx
import openai
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.cli import main as cli
from app.core.auth import create_key, find_key, revoke_key
from app.models import ApiKey
from tests.conftest import REDIS_URL, Gateway

UNKNOWN_KEY = "gw_" + "a" * 43


def engine_of(gateway: Gateway) -> AsyncEngine:
    engine: AsyncEngine = gateway.app.state.engine
    return engine


async def test_only_a_hash_of_the_key_is_stored(gateway: Gateway) -> None:
    async with engine_of(gateway).connect() as connection:
        query = select(ApiKey.__table__).where(ApiKey.prefix == gateway.key[:11])
        row = (await connection.execute(query)).one()
    assert row.key_hash == hashlib.sha256(gateway.key.encode()).hexdigest()
    assert gateway.key not in str(row)
    assert len(gateway.key) == 46  # "gw_" and 32 random bytes in base64


async def test_keys_belong_to_the_project_they_were_created_for(gateway: Gateway) -> None:
    engine = engine_of(gateway)
    first, second, other = [await create_key(engine, name) for name in ("p1", "p1", "p2")]
    found = [await find_key(engine, key) for key in (first, second, other)]
    assert found[0]
    assert found[1]
    assert found[2]
    assert found[0].project_id == found[1].project_id != found[2].project_id
    assert len({key.id for key in found if key}) == 3


@pytest.mark.parametrize("path", ["/v1/models", "/v1/chat/completions"])
async def test_missing_wrong_and_revoked_keys_get_the_same_401(gateway: Gateway, path: str) -> None:
    revoked = await create_key(engine_of(gateway), "revoked-project")
    assert await revoke_key(engine_of(gateway), revoked[:11])

    headers = [
        {},
        {"Authorization": ""},
        {"Authorization": gateway.key},  # no "Bearer"
        {"Authorization": f"Basic {gateway.key}"},
        {"Authorization": "Bearer nonsense"},
        {"Authorization": f"Bearer {UNKNOWN_KEY}"},
        {"Authorization": f"Bearer {gateway.key}x"},
        {"Authorization": f"Bearer {revoked}"},
    ]
    body = {"model": "mock/echo", "messages": [{"role": "user", "content": "hi"}]}
    method = "GET" if path == "/v1/models" else "POST"
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        responses = [await client.request(method, path, json=body, headers=h) for h in headers]

    assert [response.status_code for response in responses] == [401] * len(headers)
    assert len({response.text for response in responses}) == 1
    assert responses[0].json()["error"]["code"] == "invalid_api_key"
    assert responses[0].headers["WWW-Authenticate"] == "Bearer"


async def test_wrong_key_is_an_authentication_error_in_the_sdk(gateway: Gateway) -> None:
    async with gateway.sdk(api_key=UNKNOWN_KEY) as client:
        with pytest.raises(openai.AuthenticationError):
            await client.models.list()


async def test_malformed_keys_never_reach_the_database(gateway: Gateway) -> None:
    await engine_of(gateway).dispose()
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        await client.get("/v1/models", headers={"Authorization": "Bearer nonsense"})
    assert engine_of(gateway).pool.checkedin() == 0  # type: ignore[attr-defined]


async def test_cli_creates_and_revokes_a_working_key(
    gateway: Gateway,
    migrated_database: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    capsys.readouterr()

    assert await cli(["create-key", "--project", "from-cli"]) == 0
    key = capsys.readouterr().out.strip()  # Only the key is on stdout, so it can be piped.
    async with gateway.sdk(api_key=key) as client:
        assert (await client.models.list()).data
        assert await cli(["revoke-key", key[:11]]) == 0
        with pytest.raises(openai.AuthenticationError):
            await client.models.list()
    assert await cli(["revoke-key", key[:11]]) == 1  # Already revoked.


async def test_revoking_keeps_the_row_for_the_audit_trail(gateway: Gateway) -> None:
    key = await create_key(engine_of(gateway), "audit")
    await revoke_key(engine_of(gateway), key[:11])
    async with engine_of(gateway).connect() as connection:
        query = text("SELECT revoked_at FROM api_keys WHERE prefix = :prefix")
        assert await connection.scalar(query, {"prefix": key[:11]}) is not None
