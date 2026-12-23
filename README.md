# LLM Evaluation and Cost Gateway

An OpenAI-compatible proxy between an app and its LLM providers, adding cost tracking, caching,
fallback, limits and evaluations. **In progress:** the foundation is in place; the gateway API
comes next.

## Run it

Needs Docker.

```
docker compose up --build
```

The API is on http://127.0.0.1:8000. Every setting has a local default. To change one, copy
`.env.example` to `.env`.

`docker compose down` keeps the database. `docker compose down -v` deletes it.

## Health endpoints

| Endpoint | Checks | Use it for |
|---|---|---|
| `/livez` | Only that the process is running | Render's health check, keep-alive pings |
| `/health` | Postgres and Redis; 503 if either is down | People, CI, monitoring |

Never point a frequent ping at `/health`. Each call queries Postgres, which stops Neon from
scaling to zero and uses up its free compute hours.

## Develop

Needs [uv](https://docs.astral.sh/uv/), which also installs Python 3.14.

```
docker compose up -d --wait postgres redis
cd backend
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Tests use the real Postgres and Redis. Migration tests create and drop their own database.

To create a migration, set `DATABASE_URL` and `REDIS_URL` as in `.env.example`, then run
`uv run alembic revision --autogenerate -m "describe the change"`.
