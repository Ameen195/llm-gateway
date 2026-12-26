# Development

[Back to the README](../README.md)

Needs [uv](https://docs.astral.sh/uv/), which also installs Python 3.14.

```
docker compose up -d --wait postgres redis
cd backend
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -n 4
```

Tests use the real Postgres and Redis, in a database they create and drop themselves. They never call
Gemini or Groq: those adapters run against a fake server inside the tests.

To create a migration, set `ENVIRONMENT` and `DATABASE_URL` as in `.env.example`, then run
`uv run alembic revision --autogenerate -m "describe the change"`.
