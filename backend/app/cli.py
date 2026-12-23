"""Manage keys, prices and text storage: `python -m app.cli --help`."""

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import create_key, revoke_key, set_text_storage
from app.core.config import Settings
from app.core.database import create_engine
from app.services.pricing import PriceConflictError, load_price_file, sync_prices


async def _create(engine: AsyncEngine, project: str) -> int:
    key = await create_key(engine, project)
    print(key)
    print("Copy it now: only its hash is stored, so it cannot be shown again.", file=sys.stderr)
    return 0


async def _revoke(engine: AsyncEngine, prefix: str) -> int:
    if await revoke_key(engine, prefix):
        print(f"Revoked {prefix}", file=sys.stderr)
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
    revoke = commands.add_parser("revoke-key", help="stop a key from working")
    revoke.add_argument("prefix", help="the key's first 11 characters, e.g. gw_AbCd1234")
    store = commands.add_parser("store-text", help="save a project's prompts and replies, or stop")
    store.add_argument("--project", required=True)
    store.add_argument("state", choices=["on", "off"])
    commands.add_parser("sync-prices", help="copy new entries in prices.toml to the database")
    options = parser.parse_args(arguments)

    engine = create_engine(Settings())
    try:
        if options.command == "create-key":
            return await _create(engine, options.project)
        if options.command == "store-text":
            return await _store_text(engine, options.project, options.state == "on")
        if options.command == "sync-prices":
            return await _sync_prices(engine)
        return await _revoke(engine, options.prefix)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
