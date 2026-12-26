"""Manage keys, limits, fallbacks and prices: `python -m app.cli --help`."""

import argparse
import asyncio
import getpass
import sys
import warnings
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from pydantic import SecretStr, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import (
    KeySigner,
    clear_cache,
    create_key,
    revoke_key,
    set_cache,
    set_evals,
    set_fallbacks,
    set_rate_limit,
    set_text_storage,
)
from app.core.config import DatabaseSettings, RedisSettings, Settings
from app.core.database import create_engine
from app.core.login_guard import PREFIX as LOGIN_PREFIX
from app.core.passwords import LONGEST, SHORTEST, env_line, hash_password
from app.core.redis import create_redis
from app.providers.catalog import known_models, load_catalog
from app.services.budget import budget_status, old_reservations, set_budget
from app.services.pricing import PriceConflictError, load_price_file, sync_prices


async def _create(engine: AsyncEngine, project: str, evals: bool) -> int:
    signer = KeySigner(Settings().key_signing_secret)
    key = await create_key(engine, project, signer=signer, evals=evals)
    print(key)
    print("Copy it now: only its hash is stored, so it cannot be shown again.", file=sys.stderr)
    return 0


async def _revoke(engine: AsyncEngine, prefix: str) -> int:
    if await revoke_key(engine, prefix):
        print(f"Revoked {prefix}", file=sys.stderr)
        return 0
    print(f"No active key starts with {prefix!r}", file=sys.stderr)
    return 1


async def _evals(engine: AsyncEngine, prefix: str, allowed: bool) -> int:
    if await set_evals(engine, prefix, allowed):
        print(f"{prefix} can {'now' if allowed else 'no longer'} run evaluations", file=sys.stderr)
        return 0
    print(f"No active key starts with {prefix!r}", file=sys.stderr)
    return 1


async def _store_text(engine: AsyncEngine, project: str, enabled: bool) -> int:
    if await set_text_storage(engine, project, enabled):
        state = "are now saved for 7 days" if enabled else "are no longer saved"
        print(f"Prompts and replies of {project} {state}", file=sys.stderr)
        return 0
    print(f"No project is called {project!r}", file=sys.stderr)
    return 1


def _no_project(name: str) -> int:
    print(f"No project is called {name!r}", file=sys.stderr)
    return 1


async def _cache(engine: AsyncEngine, project: str, state: str, hours: int) -> int:
    if state == "off":
        if not await set_cache(engine, project, None):
            return _no_project(project)
        print(f"{project}: cache off, and everything cached is forgotten", file=sys.stderr)
        return 0
    if not await set_cache(engine, project, hours * 3600):
        return _no_project(project)
    period = "1 hour" if hours == 1 else f"{hours} hours"
    print(f"{project}: replies are cached for {period}", file=sys.stderr)
    return 0


async def _clear_cache(engine: AsyncEngine, project: str) -> int:
    if not await clear_cache(engine, project):
        return _no_project(project)
    print(f"{project}: everything cached is forgotten", file=sys.stderr)
    return 0


async def _rate_limit(engine: AsyncEngine, prefix: str, per_minute: int) -> int:
    if await set_rate_limit(engine, prefix, per_minute):
        print(f"{prefix} may now make {per_minute} requests a minute", file=sys.stderr)
        return 0
    print(f"No active key starts with {prefix!r}", file=sys.stderr)
    return 1


async def _fallback(engine: AsyncEngine, project: str, model: str, chain: list[str]) -> int:
    known = known_models(load_catalog())
    unknown = [name for name in (model, *chain) if name not in known]
    if unknown:
        print(f"Unknown model: {', '.join(unknown)}", file=sys.stderr)
        return 1
    if not await set_fallbacks(engine, project, {model: chain}):
        return _no_project(project)
    state = f"then tries {', then '.join(chain)}" if chain else "has no fallback"
    print(f"{project}: {model} {state}", file=sys.stderr)
    return 0


async def _budget(engine: AsyncEngine, project: str, budget: Decimal | None) -> int:
    if not await set_budget(engine, project, budget):
        return _no_project(project)
    return await _show_budget(engine, project)


async def _show_budget(engine: AsyncEngine, project: str) -> int:
    status = await budget_status(engine, project)
    if status is None:
        return _no_project(project)
    limit = "no budget" if status["budget"] is None else f"budget ${status['budget']:.2f}"
    print(
        f"{project}, {status['month']:%B %Y}: {limit}, spent ${status['spent']:.6f}, "
        f"reserved ${status['reserved']:.6f}"
    )
    return 0


async def _reservations(engine: AsyncEngine, project: str, minutes: int, release: bool) -> int:
    if await budget_status(engine, project) is None:
        return _no_project(project)
    rows = await old_reservations(engine, project, timedelta(minutes=minutes), release=release)
    for row in rows:
        print(f"{row.created_at:%Y-%m-%d %H:%M} UTC  ${row.amount_usd:.6f}  {row.request_log_id}")
    if not rows:
        print(f"No reservations are older than {minutes} minutes", file=sys.stderr)
        return await _show_budget(engine, project)
    total = sum((row.amount_usd for row in rows), Decimal(0))
    action = "released" if release else "found, use --release to stop counting them"
    print(f"{len(rows)} older than {minutes} minutes, ${total:.6f}: {action}", file=sys.stderr)
    return await _show_budget(engine, project)


class CannotHideError(Exception):
    pass


def _ask_hidden(prompt: str) -> str:
    """For secrets. They are never arguments, because those are saved in the shell's history."""
    try:
        with warnings.catch_warnings():
            # getpass only warns when it cannot hide the typing. Then rather do not ask at all.
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt)
    except (getpass.GetPassWarning, EOFError) as exc:
        print(
            "The typing cannot be hidden here. Run this in a terminal, and without -T if you use"
            " docker compose exec.",
            file=sys.stderr,
        )
        raise CannotHideError from exc


def _hash_password() -> int:
    password = _ask_hidden("New admin password (typing stays hidden): ")
    if not SHORTEST <= len(password) <= LONGEST:
        print(f"It needs {SHORTEST} to {LONGEST} characters.", file=sys.stderr)
        return 1
    if _ask_hidden("The same again: ") != password:
        print("These were not the same. Nothing was made.", file=sys.stderr)
        return 1
    print("\nPut this line into .env, with its single quotes:\n", file=sys.stderr)
    print(env_line(hash_password(password)))
    print(
        "\nOn Render, enter only the part between the quotes. Then restart the gateway."
        "\nA new password ends every session.",
        file=sys.stderr,
    )
    return 0


async def _reset_login_limit(live: bool) -> int:
    """With `live`, for the public server from any computer, because Render has no command line."""
    if live:
        typed = _ask_hidden("Upstash's address, rediss://... (typing stays hidden): ").strip()
        try:
            settings = RedisSettings(environment="production", redis_url=SecretStr(typed))
        except ValidationError:
            print("It must start with rediss://. Nothing was changed.", file=sys.stderr)
            return 1
    else:
        settings = RedisSettings()
    redis = create_redis(settings)
    try:
        keys = [key async for key in redis.scan_iter(match=f"{LOGIN_PREFIX}*")]
        if keys:
            await redis.delete(*keys)
    except (RedisError, OSError, ValueError) as error:
        # Only the kind of error: the text can contain the address.
        print(f"Redis does not answer: {type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        await redis.aclose()
    print("Wrong passwords so far are forgotten. You can log in again.", file=sys.stderr)
    return 0


def _dollars(value: str) -> Decimal | None:
    if value == "none":
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        amount = Decimal(-1)
    if not amount.is_finite() or not 0 <= amount < 1_000_000_000:
        raise argparse.ArgumentTypeError("must be an amount in dollars, such as 5.00, or none")
    return amount


def _cache_hours(value: str) -> int:
    if not value.isdecimal() or not 0 < int(value) <= 168:
        raise argparse.ArgumentTypeError("must be a whole number of hours, from 1 to 168 (7 days)")
    return int(value)


def _positive(value: str) -> int:
    if not value.isdecimal() or not 0 < int(value) <= 1_000_000:
        raise argparse.ArgumentTypeError("must be a whole number from 1 to 1000000")
    return int(value)


async def _sync_prices(engine: AsyncEngine) -> int:
    entries = load_price_file()
    try:
        await sync_prices(engine, entries)
    except PriceConflictError as error:
        print(f"Nothing was changed. {error}", file=sys.stderr)
        return 1
    print(f"{len(entries)} prices are up to date", file=sys.stderr)
    return 0


async def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-key", help="create a key and print it once")
    create.add_argument("--project", required=True, help="created if it does not exist")
    create.add_argument(
        "--evals",
        action="store_true",
        help="also allow evaluations. Never use such a key in an app: it can read test data",
    )
    evals = commands.add_parser("allow-evals", help="let a key run evaluations, or stop it")
    evals.add_argument("prefix", help="the key's first 11 characters")
    evals.add_argument("state", choices=["on", "off"])
    revoke = commands.add_parser("revoke-key", help="stop a key from working")
    revoke.add_argument("prefix", help="the key's first 11 characters, e.g. gw_AbCd1234")
    store = commands.add_parser("store-text", help="save a project's prompts and replies, or stop")
    store.add_argument("--project", required=True)
    store.add_argument("state", choices=["on", "off"])
    rate = commands.add_parser("set-rate-limit", help="limit a key's requests per minute")
    rate.add_argument("prefix", help="the key's first 11 characters")
    rate.add_argument("per_minute", type=_positive)
    cache = commands.add_parser(
        "set-cache",
        help="reuse replies to identical requests",
        description="Reuse replies to identical requests with temperature 0, or with the header "
        "X-Gateway-Cache: on. Replies are then stored until they expire.",
    )
    cache.add_argument("--project", required=True)
    cache.add_argument("state", choices=["on", "off"])
    cache.add_argument("--hours", type=_cache_hours, default=1, help="1 to 168, default: 1")
    clear = commands.add_parser("clear-cache", help="forget a project's cached replies")
    clear.add_argument("--project", required=True)
    fallback = commands.add_parser(
        "set-fallback",
        help="choose which models to try when one fails",
        description="Choose which models to try, in order, when one fails. Prompts are then also "
        "sent to those providers. Leave out FALLBACK to turn it off for a model.",
    )
    fallback.add_argument("--project", required=True)
    fallback.add_argument("model")
    fallback.add_argument("fallback", nargs="*")
    budget = commands.add_parser("set-budget", help="limit what a project may spend each month")
    budget.add_argument("--project", required=True)
    budget.add_argument("amount", type=_dollars, help="US dollars per calendar month, or none")
    show = commands.add_parser("show-budget", help="show this month's spent and reserved amounts")
    show.add_argument("--project", required=True)
    held = commands.add_parser(
        "reservations",
        help="show reservations left behind by a crash, and release them",
        description="Before each provider call the gateway reserves the most it could cost. That "
        "is replaced by the real cost when the request ends. If the gateway crashes, or a log row "
        "is dropped, the reservation stays and counts against the budget until the month ends.",
        epilog="RISK: releasing assumes these requests cost nothing, but the provider may have "
        "billed them. The total can then be too low and the project can go over its budget. Only "
        "release reservations older than your longest request. If one is in fact still running, "
        "its cost is added when it ends, but until then the budget looks emptier than it is.",
    )
    held.add_argument("--project", required=True)
    held.add_argument(
        "--older-than", type=_positive, default=60, metavar="MINUTES", help="default: 60"
    )
    held.add_argument("--release", action="store_true", help="stop counting them (see RISK)")
    commands.add_parser("sync-prices", help="copy new entries in prices.toml to the database")
    commands.add_parser(
        "hash-password",
        help="choose the dashboard's admin password",
        description="Asks for a password without showing it, and prints a line for .env.",
    )
    reset = commands.add_parser(
        "reset-login-limit", help="allow logins again after too many attempts"
    )
    reset.add_argument(
        "--live", action="store_true", help="for the public server: asks for Upstash's address"
    )
    options = parser.parse_args(arguments)

    try:
        if options.command == "hash-password":
            return _hash_password()
        if options.command == "reset-login-limit":
            return await _reset_login_limit(options.live)
    except CannotHideError:
        return 1
    engine = create_engine(DatabaseSettings())
    try:
        if options.command == "create-key":
            return await _create(engine, options.project, options.evals)
        if options.command == "allow-evals":
            return await _evals(engine, options.prefix, options.state == "on")
        if options.command == "store-text":
            return await _store_text(engine, options.project, options.state == "on")
        if options.command == "set-cache":
            return await _cache(engine, options.project, options.state, options.hours)
        if options.command == "clear-cache":
            return await _clear_cache(engine, options.project)
        if options.command == "set-rate-limit":
            return await _rate_limit(engine, options.prefix, options.per_minute)
        if options.command == "set-fallback":
            return await _fallback(engine, options.project, options.model, options.fallback)
        if options.command == "set-budget":
            return await _budget(engine, options.project, options.amount)
        if options.command == "show-budget":
            return await _show_budget(engine, options.project)
        if options.command == "reservations":
            return await _reservations(engine, options.project, options.older_than, options.release)
        if options.command == "sync-prices":
            return await _sync_prices(engine)
        return await _revoke(engine, options.prefix)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
