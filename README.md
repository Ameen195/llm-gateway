# LLM Evaluation and Cost Gateway

An OpenAI-compatible proxy between an app and its LLM providers, adding cost tracking, caching,
fallback, limits and evaluations. **In progress:** the OpenAI-compatible API works with Gemini, Groq
and a mock provider, and every request is logged with its tokens and cost. Fallback, limits and
caching come next.

## Run it

Needs Docker.

```
docker compose up --build
```

The API is on http://127.0.0.1:8000. Every setting has a local default. To change one, copy
`.env.example` to `.env`.

`docker compose down` keeps the database. `docker compose down -v` deletes it.

## Use it

Create a gateway key. It is shown once, because only its hash is stored:

```
docker compose exec -T api python -m app.cli create-key --project demo
```

Then point any OpenAI client at the gateway:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="gw_...")
reply = client.chat.completions.create(
    model="mock/echo",
    messages=[{"role": "user", "content": "Hello"}],
)
print(reply.choices[0].message.content)
```

To stop a key from working, pass its first 11 characters to `revoke-key`.

### Models

`GET /v1/models` lists what is available. Names are `<provider>/<model>`.

- **Gemini and Groq:** put `GEMINI_API_KEY` or `GROQ_API_KEY` in `.env` and restart. A provider without
  a key is switched off. The model list is in one file, `backend/app/providers/catalog.toml`.
- **Mock:** needs no key or network. `mock/echo` repeats the last message, `mock/slow` pauses before
  each word, and `mock/rate-limit`, `mock/error` and `mock/stream-error` fail in those ways.

Thinking models spend output tokens before they write anything, so a low `max_tokens` can return an
empty reply.

### Errors

Errors use OpenAI's format, so its SDKs raise their usual exceptions.

| Status | Meaning |
|---|---|
| 400 | The request is invalid, or the provider rejected it |
| 401 | The gateway key is missing, wrong or revoked |
| 404 | Unknown model |
| 413 | The request is larger than 1 MB |
| 429 | The provider is rate limiting; `Retry-After` is passed on if it sent one |
| 502 | The provider is down, or rejected the gateway's own key |
| 504 | The provider took too long |

If a provider fails after a stream has started, the stream ends with an `error` event and no `[DONE]`.

There are separate time limits for connecting (5s), the first chunk (60s), gaps between chunks (20s)
and a whole reply without streaming (120s). They are settings in `backend/app/core/config.py`.

## Logging and cost

Every chat request made with a valid key adds a row to `request_logs`: model, status, tokens, cost and
latency. Requests with a missing or invalid key do not, so strangers cannot fill the database.

- **Cost** is what the call costs at the provider's paid rate, even if a free tier covered it. An
  unknown price is stored as null, not zero.
- **Thinking tokens** are included. Gemini reports them only in `total_tokens`, so output is counted as
  total minus prompt.
- **Cancelled and broken streams** have no final token count. Theirs is estimated from the text, or
  taken from the provider's running count, and the row is marked `tokens_estimated`.
- **Prompt and reply text** is not stored. A project can opt in, and then it is kept for 7 days:
  `docker compose exec api python -m app.cli store-text --project demo on`
- **Old rows** are deleted after 90 days, at most once a day and only right after new rows are written.
  A timer would wake Neon for nothing.

### Prices

Prices are in `backend/app/providers/prices.toml`, each with its source and the date it was checked.
To change one, add a new entry with a later `from` date and restart. Existing entries cannot be
changed, so older requests keep the price from their own date.

### When logging goes wrong

Rows wait in memory and are written in the background, so logging never slows down or breaks a reply.

| Problem | What happens |
|---|---|
| Postgres is down | Rows are kept and retried |
| 1,000 rows or 20 MB are waiting | New rows are dropped and counted in the log |
| Normal shutdown or deploy | Open streams get 5 seconds to finish, then waiting rows get 3 seconds to be saved |
| Hard crash or power cut | Rows still in memory are lost, and nothing can count them |

The last one is a deliberate trade-off. Rows normally wait for milliseconds, or longer if Neon has to
wake up first, so a crash loses very
few. Preventing it would mean writing to Postgres before every reply, which would slow down each
request and make replies depend on the log database. These logs are for monitoring and estimates, not
for billing anyone. If they were, that choice would have to change.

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

Tests use the real Postgres and Redis, in a database they create and drop themselves. They never call
Gemini or Groq: those adapters run against a fake server inside the tests.

To create a migration, set `DATABASE_URL` and `REDIS_URL` as in `.env.example`, then run
`uv run alembic revision --autogenerate -m "describe the change"`.
