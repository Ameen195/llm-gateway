"""Prints the admin API as OpenAPI: `python -m app.describe_admin_api > ../frontend/openapi.json`.

The frontend's types come from this file. CI makes both again and fails if anything differs.
"""

import json
import sys

from fastapi import FastAPI

from app.api import admin


def describe() -> str:
    app = FastAPI(title="LLM Gateway admin API", version="1")
    app.include_router(admin.public)
    app.include_router(admin.router)
    return json.dumps(app.openapi(), indent=2) + "\n"


if __name__ == "__main__":
    sys.stdout.reconfigure(newline="\n")  # type: ignore[union-attr]
    sys.stdout.write(describe())
