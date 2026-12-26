"""Who can get in, who cannot, and for how long."""

import asyncio
import getpass
import hashlib
import os
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import event, text

from app.admin.sessions import COOKIE
from app.cli import main as cli
from app.core.login_guard import LoginGuard
from app.core.passwords import AdminPassword, env_line, hash_password
from app.core.redis import RedisDownError
from tests.conftest import (
    ADMIN_HASH,
    ADMIN_PASSWORD,
    OWN_PAGE,
    REDIS_URL,
    Gateway,
    create_key,
    make_settings,
    running_gateway,
)
from tests.test_request_logging import ask


@pytest.fixture
async def gateway(migrated_database: str) -> AsyncIterator[Gateway]:
    async with running_gateway(migrated_database) as running:
        yield running


async def call(
    gateway: Gateway, method: str, path: str, *, cookie: str | None = None, **options: Any
) -> httpx.Response:
    headers = {**OWN_PAGE, **options.pop("headers", {})}
    if cookie is not None:
        headers["Cookie"] = f"{COOKIE}={cookie}".encode()  # Bytes, because it could be anything.
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        return await client.request(method, path, headers=headers, **options)


async def try_password(gateway: Gateway, password: str, address: str = "1.1.1.1") -> httpx.Response:
    return await call(
        gateway,
        "POST",
        "/admin/login",
        json={"password": password},
        headers={"X-Forwarded-For": f"{address}, 10.0.0.1"},
    )


def admin_routes(gateway: Gateway) -> list[tuple[str, str]]:
    return [route for route in all_routes(gateway) if route[1].startswith("/admin")]


def all_routes(gateway: Gateway) -> list[tuple[str, str]]:
    """Every method and path, found in the app itself, so that none is forgotten."""

    def walk(routes: Any) -> Iterator[APIRoute]:
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
            elif (included := getattr(route, "original_router", None)) is not None:
                yield from walk(included.routes)
            else:
                # Anything else could hide a route from this test, so only what is known may pass.
                assert route.path in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")

    return [
        (method, route.path.replace("{request_id}", str(uuid.uuid4())).format_map(Anything()))
        for route in walk(gateway.app.routes)
        for method in route.methods or ()
    ]


class Anything(dict[str, str]):
    def __missing__(self, name: str) -> str:
        return "something"


PUBLIC = [("POST", "/admin/login")]


async def expire(gateway: Gateway, session: str) -> None:
    async with gateway.app.state.engine.begin() as connection:
        changed = await connection.execute(
            text(
                "UPDATE admin_sessions SET expires_at = now() - interval '1 second'"
                " WHERE token_hash = :hash"
            ),
            {"hash": hashlib.sha256(session.encode()).hexdigest()},
        )
    assert changed.rowcount == 1


async def is_stored(gateway: Gateway, session: str) -> bool:
    async with gateway.app.state.engine.connect() as connection:
        return bool(
            await connection.scalar(
                text("SELECT count(*) FROM admin_sessions WHERE token_hash = :hash"),
                {"hash": hashlib.sha256(session.encode()).hexdigest()},
            )
        )


# --- Every route ---------------------------------------------------------------------------------


async def test_every_admin_route_is_closed_to_everyone_else(gateway: Gateway) -> None:
    engine = gateway.app.state.engine
    evals_key = await create_key(engine, f"p-{uuid.uuid4().hex}", evals=True)
    expired, ended = await gateway.log_in(), await gateway.log_in()
    assert (await call(gateway, "POST", "/admin/logout", cookie=ended)).status_code == 204
    assert ("POST", "/admin/playground") in admin_routes(gateway)
    works = await gateway.log_in()
    secret, _, signature = works.partition(".")
    # Last, because every login deletes expired sessions. This one has to be refused for its age,
    # while its row is still there.
    await expire(gateway, expired)

    routes = [route for route in admin_routes(gateway) if route not in PUBLIC]
    assert len(routes) >= 15
    assert set(admin_routes(gateway)) > set(PUBLIC)
    strangers: dict[str, dict[str, Any]] = {
        "visitor": {},
        "gateway key": {"headers": {"Authorization": f"Bearer {gateway.key}"}},
        "gateway key for evaluations": {"headers": {"Authorization": f"Bearer {evals_key}"}},
        "gateway key as a session": {"cookie": gateway.key},
        "expired session": {"cookie": expired},
        "ended session": {"cookie": ended},
        "made-up session": {"cookie": "x.y"},
        "signature of another session": {"cookie": f"{secret}x.{signature}"},
        "session without its signature": {"cookie": secret},
    }
    for who, credentials in strangers.items():
        for method, path in routes:
            response = await call(gateway, method, path, json={}, **credentials)
            assert response.status_code == 401, f"{who}: {method} {path}"
            assert response.json()["error"]["code"] == "login_required"

    assert await is_stored(gateway, expired)
    assert not await is_stored(gateway, ended)

    # The same requests do get in with a session. Otherwise the test above would prove nothing.
    for method, path in routes:
        if path != "/admin/logout":
            response = await call(gateway, method, path, json={}, cookie=works)
            assert response.status_code != 401, f"{method} {path}"


async def test_a_session_opens_nothing_in_the_api_for_apps(gateway: Gateway) -> None:
    session = await gateway.log_in()
    for method, path in (("GET", "/v1/models"), ("POST", "/v1/chat/completions")):
        response = await call(gateway, method, path, json=ask("gemini/ok"), cookie=session)
        assert response.status_code == 401


async def test_nothing_is_kept_by_caches(gateway: Gateway) -> None:
    session = await gateway.log_in()
    for path, options in (
        ("/admin/projects", {"cookie": session}),
        ("/admin/projects", {}),
        ("/admin/nothing-here", {}),
    ):
        response = await call(gateway, "GET", path, **options)
        assert response.headers["Cache-Control"] == "no-store"
    assert "Cache-Control" not in (await call(gateway, "GET", "/livez")).headers


# --- Sessions ------------------------------------------------------------------------------------


async def test_the_cookie_is_locked_down(gateway: Gateway) -> None:
    response = await try_password(gateway, ADMIN_PASSWORD)
    name, *attributes = response.headers["Set-Cookie"].split("; ")
    assert name.startswith("__Host-admin=")
    assert set(attributes) == {
        "HttpOnly",
        "Secure",
        "SameSite=strict",
        "Path=/",
        "Max-Age=43200",
    }
    # The token itself is only in the cookie, where JavaScript cannot read it.
    assert set(response.json()) == {"ends_at"}


async def test_logging_out_ends_the_session_on_the_server(gateway: Gateway) -> None:
    """Whoever copied the cookie cannot use it any more, and other sessions go on."""
    session, other = await gateway.log_in(), await gateway.log_in()
    assert (await call(gateway, "GET", "/admin/session", cookie=session)).status_code == 200
    response = await call(gateway, "POST", "/admin/logout", cookie=session)
    assert response.status_code == 204
    assert 'admin=""' in response.headers["Set-Cookie"]
    assert "Max-Age=0" in response.headers["Set-Cookie"]
    assert (await call(gateway, "GET", "/admin/session", cookie=session)).status_code == 401
    assert (await call(gateway, "GET", "/admin/session", cookie=other)).status_code == 200


async def test_the_database_cannot_open_a_session(gateway: Gateway) -> None:
    session = await gateway.log_in()
    async with gateway.app.state.engine.connect() as connection:
        rows = (await connection.execute(text("SELECT * FROM admin_sessions"))).all()
    assert session.partition(".")[0] not in str(rows)
    for row in rows:
        response = await call(gateway, "GET", "/admin/session", cookie=row.token_hash)
        assert response.status_code == 401


async def test_expired_sessions_are_cleaned_up(gateway: Gateway) -> None:
    session = await gateway.log_in()
    await expire(gateway, session)
    assert await is_stored(gateway, session)
    await gateway.log_in()
    assert not await is_stored(gateway, session)


async def test_a_new_password_ends_every_session(gateway: Gateway) -> None:
    session = await gateway.log_in()
    gateway.app.state.admin_password = AdminPassword(SecretStr(hash_password("another password")))
    assert (await call(gateway, "GET", "/admin/session", cookie=session)).status_code == 401
    assert (await try_password(gateway, ADMIN_PASSWORD)).status_code == 401
    assert (await try_password(gateway, "another password")).status_code == 200


# --- Other sites ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({"Sec-Fetch-Site": "same-origin"}, True),
        ({"Sec-Fetch-Site": "same-site"}, False),
        ({"Sec-Fetch-Site": "cross-site"}, False),
        ({"Sec-Fetch-Site": "cross-site", "Origin": "http://dashboard.test"}, False),
        ({"Sec-Fetch-Site": "none"}, False),
        # Old browsers send only the origin.
        ({"Origin": "https://dashboard.test", "X-Forwarded-Host": "dashboard.test"}, True),
        ({"Origin": "https://evil.test", "X-Forwarded-Host": "dashboard.test"}, False),
        ({"Origin": "null"}, False),
        ({}, False),
    ],
)
async def test_changes_must_come_from_the_dashboard(
    gateway: Gateway, headers: dict[str, str], allowed: bool
) -> None:
    session = await gateway.log_in()
    async with httpx.AsyncClient(base_url=gateway.url) as client:
        for path, body in (
            ("/admin/logout", None),
            ("/admin/login", {"password": ADMIN_PASSWORD}),
        ):
            response = await client.post(
                path, json=body, headers={"Cookie": f"{COOKIE}={session}", **headers}
            )
            assert (response.status_code < 300) is allowed, path
            if not allowed:
                assert response.json()["error"]["code"] == "other_site"


# --- Wrong passwords -----------------------------------------------------------------------------


async def test_five_wrong_passwords_and_then_a_wait(gateway: Gateway) -> None:
    for _ in range(5):
        response = await try_password(gateway, "wrong")
        assert response.json()["error"]["code"] == "wrong_password"
        assert "Set-Cookie" not in response.headers
    # Now not even the right one is tried.
    response = await try_password(gateway, ADMIN_PASSWORD)
    assert (response.status_code, response.json()["error"]["code"]) == (429, "too_many_logins")
    assert 0 < int(response.headers["Retry-After"]) <= 900
    # Someone else is not affected.
    assert (await try_password(gateway, ADMIN_PASSWORD, "2.2.2.2")).status_code == 200


async def test_the_right_password_does_not_count(gateway: Gateway) -> None:
    for _ in range(3):
        for _ in range(4):
            assert (await try_password(gateway, "wrong")).status_code == 401
        assert (await try_password(gateway, ADMIN_PASSWORD)).status_code == 200


async def test_faked_addresses_run_into_the_total(gateway: Gateway) -> None:
    codes = [(await try_password(gateway, "wrong", f"3.3.3.{n}")).status_code for n in range(35)]
    assert codes == [401] * 30 + [429] * 5
    assert (await try_password(gateway, ADMIN_PASSWORD, "4.4.4.4")).status_code == 429


async def test_simultaneous_guesses_are_all_counted(gateway: Gateway) -> None:
    responses = await asyncio.gather(*(try_password(gateway, f"guess {n}") for n in range(12)))
    codes = sorted(response.status_code for response in responses)
    assert codes == [401] * 5 + [429] * 7


async def test_the_limits_hold_without_redis(gateway: Gateway) -> None:
    now = 0.0

    class Down:
        redis = gateway.app.state.redis

        async def run(self, _: Any) -> Any:
            raise RedisDownError

    guard = LoginGuard(Down(), clock=lambda: now)  # type: ignore[arg-type]
    assert [await guard.take("a") for _ in range(6)] == [0, 0, 0, 0, 0, 900]
    assert await guard.take("b") == 0
    await guard.forgive("b")
    now = 901.0
    assert await guard.take("a") == 0
    others = [await guard.take(f"c{n}") for n in range(30)]
    assert others.count(0) == 24  # 30, less the 5 and the 1 of before.
    now = 3_601.0
    assert await guard.take("d") == 0


async def test_guessing_never_asks_the_database(gateway: Gateway) -> None:
    """Strangers must not be able to keep Neon awake."""
    statements: list[str] = []
    engine = gateway.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    await try_password(gateway, "wrong")
    for cookie in ("x", "x.y", f"{'a' * 43}.{'0' * 32}", "é.ü"):
        response = await call(gateway, "GET", "/admin/overview", cookie=cookie)
        assert response.status_code == 401
    assert statements == []


async def test_the_password_is_never_in_the_log(
    gateway: Gateway, read_logs: Callable[[], list[dict[str, Any]]]
) -> None:
    await try_password(gateway, "wrong-but-close-to-the-real-one")
    await try_password(gateway, "x" * 300)
    session = (await try_password(gateway, ADMIN_PASSWORD)).headers["Set-Cookie"]
    written = str(read_logs())
    assert "login_refused" in written
    for private in ("wrong-but-close", "xxxxx", ADMIN_PASSWORD, ADMIN_HASH, session.split("=")[1]):
        assert private not in written


# --- The setting ---------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "  ", "=19456,t=2,p=1", "not a hash"])
async def test_without_a_usable_hash_only_the_login_is_off(
    migrated_database: str, value: str | None
) -> None:
    setting = None if value is None else SecretStr(value)
    async with running_gateway(migrated_database, admin_password_hash=setting) as gateway:
        for password in ("", ADMIN_PASSWORD, "None"):
            response = await try_password(gateway, password)
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "no_admin_password"
        assert (await call(gateway, "GET", "/admin/overview", cookie="a.b")).status_code == 401
        async with gateway.http() as client:
            reply = await client.post("/v1/chat/completions", json=ask("gemini/ok"))
        assert reply.status_code == 200


@pytest.mark.parametrize("quote", ["", "'", '"'])
async def test_quotes_around_the_hash_do_no_harm(quote: str) -> None:
    password = AdminPassword(SecretStr(f" {quote}{ADMIN_HASH}{quote} "))
    assert await password.is_right(ADMIN_PASSWORD)
    assert not await password.is_right(ADMIN_PASSWORD + " ")


def test_the_hash_is_as_expensive_as_owasp_asks_for() -> None:
    assert hash_password("x").startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert hash_password("x") != hash_password("x")


# --- The commands --------------------------------------------------------------------------------


def answers(monkeypatch: pytest.MonkeyPatch, *typed: str) -> None:
    remaining = list(typed)
    monkeypatch.setattr(getpass, "getpass", lambda _: remaining.pop(0))


async def test_the_command_prints_a_line_for_env(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)  # It needs nothing else to work.
    answers(monkeypatch, "correct horse battery", "correct horse battery")
    assert await cli(["hash-password"]) == 0
    printed = capsys.readouterr()
    [line] = printed.out.splitlines()
    assert line.startswith("ADMIN_PASSWORD_HASH='$argon2id$")
    assert line.endswith("'")
    assert "correct horse" not in printed.out + printed.err
    value = line.removeprefix("ADMIN_PASSWORD_HASH='").removesuffix("'")
    assert await AdminPassword(SecretStr(value)).is_right("correct horse battery")
    assert "Render" in printed.err


@pytest.mark.parametrize(
    ("typed", "problem"),
    [
        (["short"], "12 to 200 characters"),
        (["x" * 201], "12 to 200 characters"),
        (["long enough to use", "long enough to usf"], "not the same"),
    ],
)
async def test_passwords_that_the_command_refuses(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    typed: list[str],
    problem: str,
) -> None:
    answers(monkeypatch, *typed)
    assert await cli(["hash-password"]) == 1
    printed = capsys.readouterr()
    assert problem in printed.err
    assert printed.out == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pseudo-terminals like these")
def test_typing_is_really_hidden() -> None:
    """In a real terminal, because that is what shows or hides what someone types."""
    import pty

    password = "typed but never shown"
    child, terminal = pty.fork()  # type: ignore[attr-defined, unused-ignore]
    if child == 0:
        os.execv(sys.executable, [sys.executable, "-m", "app.cli", "hash-password"])  # noqa: S606
    seen = b""
    for prompt in (b"hidden): ", b"again: "):
        while prompt not in seen:
            seen += os.read(terminal, 1024)
        os.write(terminal, f"{password}\n".encode())
    try:
        while piece := os.read(terminal, 1024):
            seen += piece
    except OSError:
        pass  # Linux says this when the other side has closed.
    _, status = os.waitpid(child, 0)
    assert status == 0
    assert b"ADMIN_PASSWORD_HASH='$argon2id$" in seen
    assert password.encode() not in seen


async def test_it_does_not_ask_if_the_typing_would_show(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For example with `docker compose exec -T`."""
    if sys.platform == "win32":
        pytest.skip("Windows reads the console directly")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.cli",
        "hash-password",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # Without a terminal to fall back on.
    )
    out, error = await process.communicate(b"a password in the open\na password in the open\n")
    assert process.returncode == 1
    assert out == b""
    assert b"cannot be hidden" in error


def test_the_line_has_single_quotes() -> None:
    assert env_line("$a$b") == "ADMIN_PASSWORD_HASH='$a$b'"


async def test_the_wait_can_be_ended(
    monkeypatch: pytest.MonkeyPatch, migrated_database: str
) -> None:
    url = REDIS_URL.rsplit("/", 1)[0] + "/14"  # It deletes every counter, so not those of others.
    monkeypatch.setenv("REDIS_URL", url)
    monkeypatch.setenv("DATABASE_URL", migrated_database)
    async with running_gateway(migrated_database, redis_url=SecretStr(url)) as gateway:
        gateway.app.state.login_guard = LoginGuard(gateway.app.state.redis_link)
        for _ in range(6):
            response = await try_password(gateway, "wrong")
        assert response.status_code == 429
        assert await cli(["reset-login-limit"]) == 0
        assert (await try_password(gateway, ADMIN_PASSWORD)).status_code == 200
        redis = Redis.from_url(url)
        assert [key async for key in redis.scan_iter(match="login:*")] == [b"login:total"]
        await redis.flushdb()
        await redis.aclose()


def test_settings_do_not_show_the_hash() -> None:
    settings = make_settings(admin_password_hash=SecretStr(ADMIN_HASH))
    assert ADMIN_HASH not in repr(settings)
