"""Manage gateway API keys: `python -m app.cli --help`."""

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import create_key, revoke_key
from app.core.config import Settings
from app.core.database import create_engine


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


async def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-key", help="create a key and print it once")
    create.add_argument("--project", required=True, help="created if it does not exist")
    revoke = commands.add_parser("revoke-key", help="stop a key from working")
    revoke.add_argument("prefix", help="the key's first 11 characters, e.g. gw_AbCd1234")
    options = parser.parse_args(arguments)

    engine = create_engine(Settings())
    try:
        if options.command == "create-key":
            return await _create(engine, options.project)
        return await _revoke(engine, options.prefix)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
