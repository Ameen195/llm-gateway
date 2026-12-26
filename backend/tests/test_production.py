"""What only matters on a public server: secrets, encryption, and strangers who wake Neon."""

import asyncio
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import trustme
from alembic import command
from alembic.config import Config
from pydantic import SecretStr, ValidationError
from redis.asyncio import Redis
from sqlalchemy import event, make_url, text

from app.cli import main as cli
from app.core.auth import KeySigner
from app.core.config import DatabaseSettings, RedisSettings, Settings
from app.core.database import MAX_OVERFLOW, POOL_SIZE, create_engine
from app.core.database_url import read_database_url
from app.core.login_guard import LoginGuard
from tests.conftest import (
    ADMIN_PASSWORD,
    ALEMBIC_INI,
    REDIS_URL,
    UNSIGNED,
    Gateway,
    create_key,
    find_key,
    running_gateway,
)
from tests.test_admin_login import all_routes, call
from tests.tls import TlsPostgres, tls_postgres, tls_redis

UPSTASH = "cool-mouse-12345.upstash.io"
NEON = "ep-cool-darkness-123456.ap-southeast-1.aws.neon.tech"
LIKE_NEON = f"postgresql://owner:hunter2@{NEON}/neondb?sslmode=require&channel_binding=require"
SECRET = "s" * 43 + "="  # As long as the one that Render makes.
SIGNER = KeySigner(SecretStr(SECRET))

ReadLogs = Callable[[], list[dict[str, Any]]]


# --- Settings ------------------------------------------------------------------------------------


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.delenv("ENVIRONMENT")  # Production is what you get without saying anything.
    monkeypatch.setenv("DATABASE_URL", LIKE_NEON)
    monkeypatch.setenv("REDIS_URL", "rediss://default:hunter2@cache.upstash.io:6379")
    monkeypatch.setenv("KEY_SIGNING_SECRET", SECRET)
    return monkeypatch


def test_neons_address_works_as_it_is(production: pytest.MonkeyPatch) -> None:
    settings = Settings()
    assert settings.is_production
    address = settings.database
    assert address.url.render_as_string(hide_password=False) == (
        f"postgresql+asyncpg://owner:hunter2@{NEON}/neondb"
    )
    assert isinstance(address.tls, ssl.SSLContext)
    assert address.tls.verify_mode is ssl.CERT_REQUIRED
    assert address.tls.check_hostname


@pytest.mark.parametrize("value", [None, "", "  ", "x" * 31, "\n" + "x" * 31])
def test_no_start_without_a_good_signing_secret(
    production: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        production.delenv("KEY_SIGNING_SECRET")
    else:
        production.setenv("KEY_SIGNING_SECRET", value)
    with pytest.raises(ValidationError, match="KEY_SIGNING_SECRET") as error:
        Settings()
    assert "hunter2" not in str(error.value)
    assert "xxxx" not in str(error.value)


def test_no_file_that_we_ship_contains_a_signing_secret() -> None:
    root = Path(__file__).parent.parent.parent
    lines = [
        line.strip()
        for name in ("docker-compose.yml", ".env.example", "backend/Dockerfile", "render.yaml")
        for line in (root / name).read_text(encoding="utf-8").splitlines()
        if "KEY_SIGNING_SECRET" in line and not line.lstrip().startswith("#")
    ]
    assert sorted(lines) == [
        "- key: KEY_SIGNING_SECRET",
        "KEY_SIGNING_SECRET:",
        "KEY_SIGNING_SECRET=",
    ]


@pytest.mark.parametrize("url", ["redis://:hunter2@cache.upstash.io:6379", "http://hunter2", ""])
def test_redis_without_encryption_is_refused(production: pytest.MonkeyPatch, url: str) -> None:
    production.setenv("REDIS_URL", url)
    with pytest.raises(ValidationError, match="REDIS_URL must start with rediss://") as error:
        Settings()
    assert "hunter2" not in str(error.value)


def test_redis_without_encryption_is_fine_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    assert RedisSettings().redis_url.get_secret_value() == "redis://127.0.0.1:6379/0"


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        (LIKE_NEON.replace("123456.", "123456-pooler."), "without '-pooler'"),
        (LIKE_NEON.partition("?")[0], "must contain sslmode=require"),
        (LIKE_NEON.replace("sslmode=require", "sslmode=disable"), "must contain sslmode=require"),
        (LIKE_NEON.replace("sslmode=require", "sslmode=prefer"), "must contain sslmode=require"),
        (LIKE_NEON.replace("postgresql:", "mysql:"), "must start with postgresql://"),
        ("hunter2", "must start with postgresql://"),
        ("postgresql://owner:hunter2@:x/neondb", "must start with postgresql://"),
    ],
)
def test_unsafe_addresses_are_refused(
    production: pytest.MonkeyPatch, url: str, problem: str
) -> None:
    production.setenv("DATABASE_URL", url)
    with pytest.raises(ValidationError) as error:
        DatabaseSettings()
    assert problem in str(error.value)
    assert "hunter2" not in str(error.value)


def test_a_local_database_needs_no_tls_but_never_loses_it_silently() -> None:
    local = "postgresql://a:b@127.0.0.1/c"
    assert read_database_url(local, production=False).tls is None
    assert read_database_url(f"{local}?sslmode=disable", production=False).tls is False
    assert isinstance(
        read_database_url(f"{local}?sslmode=require", production=False).tls, ssl.SSLContext
    )
    with pytest.raises(ValueError, match="unknown sslmode"):
        read_database_url(f"{local}?sslmode=prefer", production=False)


# --- TLS, with the app's own connection settings -------------------------------------------------


@pytest.fixture
def authority(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> trustme.CA:
    """A certificate authority that this computer trusts for the length of a test."""
    ca = trustme.CA()
    ca.cert_pem.write_to_path(tmp_path / "ca.pem")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "ca.pem"))
    return ca


@pytest.fixture(autouse=True)
def _neon_and_upstash_are_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Their names lead to this computer, so names in certificates are checked for real."""
    real = socket.getaddrinfo

    def look_up(host: Any, *args: Any, **kwargs: Any) -> Any:
        return real("127.0.0.1" if host in (NEON, UPSTASH) else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", look_up)


def server_context(ca: trustme.CA, name: str = NEON) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert(name).configure_cert(context)
    return context


def through(postgres: TlsPostgres, database_url: str) -> str:
    """The address of this database as Neon would show it."""
    url = make_url(database_url).set(drivername="postgresql", host=NEON, port=postgres.port)
    address = url.render_as_string(hide_password=False)
    return f"{address}?sslmode=require&channel_binding=require"


def like_upstash(port: int, url: str) -> SecretStr:
    return SecretStr(f"rediss://{UPSTASH}:{port}/{make_url(url).database}")


def engine_for(url: str) -> Any:
    return create_engine(DatabaseSettings(environment="production", database_url=SecretStr(url)))


async def test_connects_with_tls_and_says_which_database_it_wants(
    authority: trustme.CA, migrated_database: str
) -> None:
    async with tls_postgres(server_context(authority)) as postgres:
        engine = engine_for(through(postgres, migrated_database))
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT 1")) == 1
        await engine.dispose()
    assert postgres.names == [NEON]  # Neon needs the name to find the database.


@pytest.mark.parametrize("wrong", ["unknown authority", "another name", "no TLS"])
async def test_an_impostor_never_gets_the_password(
    authority: trustme.CA, migrated_database: str, wrong: str
) -> None:
    context = None
    if wrong == "unknown authority":
        context = server_context(trustme.CA())
    elif wrong == "another name":
        context = server_context(authority, "ep-other.ap-southeast-1.aws.neon.tech")
    async with tls_postgres(context) as postgres:
        engine = engine_for(through(postgres, migrated_database))
        with pytest.raises((ssl.SSLCertVerificationError, ConnectionError)):
            async with engine.connect():
                pass
        await engine.dispose()
    assert postgres.reached == 0


async def test_busy_moments_stay_within_the_pool(
    authority: trustme.CA, migrated_database: str
) -> None:
    async with tls_postgres(server_context(authority)) as postgres:
        engine = engine_for(through(postgres, migrated_database))

        async def query(number: int) -> int:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT pg_sleep(0.02)"))
                found: int = await connection.scalar(text("SELECT :n"), {"n": str(number)})
                return int(found)

        assert await asyncio.gather(*map(query, range(100))) == list(range(100))
        await engine.dispose()
    assert postgres.most_open == POOL_SIZE + MAX_OVERFLOW == 15


async def test_the_next_request_works_after_neon_slept(
    authority: trustme.CA, migrated_database: str
) -> None:
    async with tls_postgres(server_context(authority)) as postgres:
        engine = engine_for(through(postgres, migrated_database))
        for _ in range(3):
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT 1")) == 1
            postgres.drop_all()
            await asyncio.sleep(0.05)
        await engine.dispose()
    assert postgres.reached == 3


def test_the_migration_job_needs_only_the_database(
    production: pytest.MonkeyPatch, authority: trustme.CA, empty_database: str
) -> None:
    """The commands of the deploy job, on a new database with Neon's kind of address."""
    production.delenv("REDIS_URL")
    production.delenv("KEY_SIGNING_SECRET")

    with served_in_background(server_context(authority)) as postgres:
        production.setenv("DATABASE_URL", through(postgres, empty_database))
        command.upgrade(Config(ALEMBIC_INI), "head")
        assert asyncio.run(cli(["sync-prices"])) == 0
        command.upgrade(Config(ALEMBIC_INI), "head")  # Doing it again changes nothing.
        assert asyncio.run(cli(["sync-prices"])) == 0


@contextmanager
def served_in_background(context: ssl.SSLContext) -> Iterator[TlsPostgres]:
    """Alembic starts an event loop of its own, so the server needs another thread."""
    with asyncio.Runner() as runner:
        loop = runner.get_loop()
        server = tls_postgres(context)
        postgres = runner.run(server.__aenter__())
        thread = threading.Thread(target=loop.run_forever)
        thread.start()
        try:
            yield postgres
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join()
            runner.run(server.__aexit__(None, None, None))


# --- Signed keys ---------------------------------------------------------------------------------


def made_up_keys() -> dict[str, str]:
    key = SIGNER.new_key()
    return {
        "unsigned": UNSIGNED.new_key(),
        "signed with another secret": KeySigner(SecretStr("t" * 43)).new_key(),
        "signature of another key": SIGNER.new_key()[:46] + key[46:],
        "one character changed": ("gw_A" if key[3] != "A" else "gw_B") + key[4:],
        "signature cut short": key[:-1],
        "signature made longer": key + "A",
        "random, in the right format": "gw_" + "a" * 65,
    }


def test_only_our_own_keys_can_exist() -> None:
    key = SIGNER.new_key()
    assert SIGNER.may_exist(key)
    assert len(key) == 68
    for what, made_up in made_up_keys().items():
        assert not SIGNER.may_exist(made_up), what


def test_without_a_secret_old_keys_go_on_working() -> None:
    assert UNSIGNED.may_exist(UNSIGNED.new_key())
    assert UNSIGNED.may_exist(SIGNER.new_key())
    assert not UNSIGNED.may_exist("gw_x")


@pytest.fixture
async def public(authority: trustme.CA, migrated_database: str) -> AsyncIterator[Gateway]:
    """The gateway as it will be on Render, with a database behind an address like Neon's."""
    async with (
        tls_postgres(server_context(authority)) as postgres,
        tls_redis(server_context(authority, UPSTASH), REDIS_URL) as redis_port,
        running_gateway(
            through(postgres, migrated_database),
            redis_url=like_upstash(redis_port, REDIS_URL),
            environment="production",
            key_signing_secret=SecretStr(SECRET),
        ) as gateway,
    ):
        yield gateway


async def test_an_app_works_in_production(public: Gateway) -> None:
    assert len(public.key) == 68
    async with public.sdk() as client:
        reply = await client.chat.completions.create(
            model="mock/echo", messages=[{"role": "user", "content": "hello"}]
        )
    assert reply.choices[0].message.content == "hello"
    [row] = await public.logs()
    assert row.status == "ok"


async def test_the_dashboard_makes_signed_keys(public: Gateway) -> None:
    made = (await public.admin("POST", "/keys", {"project": "signed"}, expect=201))["key"]
    assert SIGNER.may_exist(made)
    async with httpx.AsyncClient(base_url=public.url) as client:
        headers = {"Authorization": f"Bearer {made}"}
        assert (await client.get("/v1/models", headers=headers)).status_code == 200


async def test_setting_or_changing_the_secret_stops_every_older_key(
    public: Gateway, read_logs: ReadLogs
) -> None:
    engine = public.app.state.engine
    older = await create_key(engine, "older")
    assert await find_key(engine, older)  # It is in the database, and works without a secret.
    async with httpx.AsyncClient(base_url=public.url) as client:

        async def status(key: str) -> int:
            headers = {"Authorization": f"Bearer {key}"}
            return (await client.get("/v1/models", headers=headers)).status_code

        assert await status(older) == 401
        assert await status(public.key) == 200
        public.app.state.key_signer = KeySigner(SecretStr("t" * 43))
        assert await status(public.key) == 401
        # Changing it back helps, because nothing was deleted.
        public.app.state.key_signer = SIGNER
        assert await status(public.key) == 200
    refused = [line for line in read_logs() if line["event"] == "gateway_key_has_wrong_signature"]
    assert [line["prefix"] for line in refused] == [older[:11], public.key[:11]]
    assert public.key not in str(read_logs())


async def test_strangers_never_reach_the_database(public: Gateway) -> None:
    """Each query would keep Neon awake for 5 more minutes."""
    engine = public.app.state.engine
    await public.logs()
    connections = 0

    def count(*_: Any) -> None:
        nonlocal connections
        connections += 1

    event.listen(engine.sync_engine.pool, "checkout", count)
    session = f"{'a' * 43}.{'b' * 32}"
    chat = {"model": "mock/echo", "messages": [{"role": "user", "content": "hi"}]}
    routes = all_routes(public)
    assert len(routes) >= 30
    for method, path in routes:
        for headers in (
            {},
            *({"Authorization": f"Bearer {key}"} for key in made_up_keys().values()),
            {"Cookie": f"__Host-admin={session}"},
        ):
            response = await call(public, method, path, json=chat, headers=headers)
            if path == "/livez":
                assert response.status_code == 200
            elif path == "/admin/login":
                assert response.status_code == 400
            else:
                assert response.status_code == 401, f"{method} {path} {headers}"
    wrong = await call(public, "POST", "/admin/login", json={"password": "not the password"})
    assert wrong.status_code == 401
    assert connections == 0

    # The counter works, so the 0 above means something.
    async with httpx.AsyncClient(base_url=public.url) as client:
        headers = {"Authorization": f"Bearer {public.key}"}
        assert (await client.get("/v1/models", headers=headers)).status_code == 200
    assert connections == 1


# --- Health --------------------------------------------------------------------------------------


async def test_only_the_admin_can_ask_for_health(public: Gateway) -> None:
    async with httpx.AsyncClient(base_url=public.url) as client:
        assert (await client.get("/livez")).status_code == 200
        assert (await client.get("/health")).status_code == 404
        assert (await client.get("/admin/health")).status_code == 401
    healthy = {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}
    assert await public.admin("GET", "/health") == healthy


# --- Redis ---------------------------------------------------------------------------------------


async def test_a_lockout_on_the_public_server_can_be_ended_from_another_computer(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    authority: trustme.CA,
    migrated_database: str,
) -> None:
    """Render has no command line, so the reset has to work with nothing but Upstash's address."""
    plain = REDIS_URL.rsplit("/", 1)[0] + "/12"  # The reset deletes the counters of all tests here.
    async with (
        tls_redis(server_context(authority, UPSTASH), plain) as port,
        running_gateway(migrated_database, redis_url=like_upstash(port, plain)) as gateway,
        Redis.from_url(plain) as redis,
    ):
        await redis.flushdb()
        await redis.set("rate:gw_other", "1", ex=60)
        gateway.app.state.login_guard = LoginGuard(gateway.app.state.redis_link)

        async def log_in(password: str, address: str) -> int:
            headers = {"X-Forwarded-For": address}
            body = {"password": password}
            return (
                await call(gateway, "POST", "/admin/login", json=body, headers=headers)
            ).status_code

        # A stranger with ever new addresses uses up the total, so even you have to wait.
        wrong = [await log_in("wrong", f"stranger-{number}") for number in range(31)]
        assert wrong == [401] * 30 + [429]
        assert await log_in(ADMIN_PASSWORD, "you") == 429

        # The other computer knows nothing about the server.
        for name in ("ENVIRONMENT", "REDIS_URL", "DATABASE_URL"):
            monkeypatch.delenv(name, raising=False)
        address = like_upstash(port, plain).get_secret_value()
        for typed, expected in (
            (address.replace("rediss:", "redis:"), 1),
            (address.replace(UPSTASH, "127.0.0.1"), 1),  # not the server in the certificate
            (address, 0),
        ):
            monkeypatch.setattr("getpass.getpass", lambda _, typed=typed: typed)
            assert await cli(["reset-login-limit", "--live"]) == expected
            assert await log_in(ADMIN_PASSWORD, "you") == (429 if expected else 200)
        assert await redis.exists("rate:gw_other")  # Nothing else was deleted.
        assert UPSTASH not in "".join(capsys.readouterr())
        await redis.flushdb()


async def test_everything_in_redis_expires(migrated_database: str) -> None:
    """When Upstash is full it drops keys with an expiry date first, and any others after that."""
    url = make_url(REDIS_URL).set(database="13").render_as_string(hide_password=False)
    async with Redis.from_url(url, decode_responses=True) as redis:
        await redis.flushdb()
        async with running_gateway(migrated_database, redis_url=SecretStr(url)) as gateway:
            await gateway.cache()
            async with gateway.sdk() as client:
                for _ in range(2):
                    await client.chat.completions.create(
                        model="mock/echo",
                        messages=[{"role": "user", "content": "hello"}],
                        temperature=0,
                    )
            for password in ("wrong wrong wrong", ADMIN_PASSWORD, "wrong wrong wrong"):
                await call(gateway, "POST", "/admin/login", json={"password": password})
            await gateway.admin("POST", "/playground", {"model": "mock/echo", "message": "hello"})
            expiry = {key: await redis.ttl(key) async for key in redis.scan_iter()}
        await redis.flushdb()
    assert {key.partition(":")[0] for key in expiry} == {"rate", "cache", "login"}
    assert all(0 <= seconds <= 7 * 24 * 3600 for seconds in expiry.values()), expiry
