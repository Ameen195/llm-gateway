# LLM Evaluation and Cost Gateway

An OpenAI-compatible proxy between an app and its LLM providers, adding cost tracking, caching,
fallback, limits and evaluations. **In progress:** the OpenAI-compatible API works with Gemini, Groq
and a mock provider. Requests are logged with their cost, retried, sent to a fallback model if needed,
kept within rate limits and budgets, and answered from a cache if the project wants that. Evaluations
come next.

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
  `mock/fake-price` echoes too, at a made-up price, to demonstrate budgets.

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
| 429 | The key's rate limit, the project's budget, or the provider's own limit was reached |
| 502 | The provider is down, or rejected the gateway's own key |
| 503 | The model keeps failing and is being left alone, or Postgres is down |
| 504 | The provider took too long |

If a provider fails after a stream has started, the stream ends with an `error` event and no `[DONE]`.

## Reliability

- **Retries:** rate limits, server errors and lost connections are retried once on the same model, after
  about half a second. Timeouts are not: they go straight to the fallback.
- **Fallback:** off until a project chooses it, because prompts are then sent to another provider.
  `model` in the reply, and the `X-Gateway-Model` header, name the model that really answered.
  Once the first chunk is sent, the gateway never switches models.
- **Time limits:** 5s to connect, 60s for the first chunk, 20s between chunks, and 120s for all attempts
  together. A reply without streaming gets the full 120s, or 60s while there is a fallback left to try.
- **OpenAI SDK:** it retries failed requests twice by itself. The gateway has already retried, so it
  sends `x-should-retry: false`, and one request never causes more than 4 provider calls.
- **Circuit breaker:** after 5 failures in 30 seconds a model is left alone for 30 seconds. Then one
  request is let through to see if it works again.

## Limits

These commands run with `docker compose exec api python -m app.cli`:

| Command | Effect |
|---|---|
| `set-rate-limit gw_AbCd1234 120` | Requests a minute for a key. The default is 60, with bursts of 10 |
| `set-budget --project demo 5.00` | US dollars per calendar month (UTC). `none` removes it |
| `set-fallback --project demo MODEL FALLBACK...` | Models to try, in order, when one fails |
| `show-budget --project demo` | This month's spent and reserved amounts |
| `reservations --project demo` | Money still set aside by requests that crashed, and how to release it |
| `set-cache --project demo on --hours 24` | Reuse replies to identical requests. `off` stops, and forgets them |
| `clear-cache --project demo` | Forget everything cached so far |

**Budgets** are kept in Postgres. Before each call the gateway reserves the most it could cost, and the
real cost replaces that when the request ends, so requests that arrive together cannot overspend. If a
project has a budget and the app sets no output limit, the gateway sends `max_tokens: 8192`. After a
crash a reservation stays counted, so a total can be too high but not too low.

With a budget, options that cost more than the listed prices are refused with a 400: a `service_tier`
above standard, and tools that the provider runs itself, such as web search.

**Rate limits** are kept in Redis. An allowed request uses 3 commands and a refused one 2, so Upstash's
free 500,000 a month cover about 166,000 requests. The cache adds 1 command for a hit and 2 for a miss,
which leaves at least 100,000. If Redis is down, limits are kept in memory and nothing is cached.

Without a budget those options are allowed, but the logged cost does not include the extra charge.

## Caching

Off until a project turns it on, because a cache has to store replies. They expire after 1 hour by
default, and at most after 7 days.

- **When:** only for requests that ask for repeatable answers, with `temperature: 0` or the header
  `X-Gateway-Cache: on`. `X-Gateway-Cache: off` skips the cache for one request.
- **What matches:** the same project, model, messages and options. Only `stream` and `stream_options`
  may differ. The key is a hash made with a secret of the project, so Redis never holds the prompt.
- **Never kept:** errors, replies that were cut short, answers from a fallback model, and anything over
  64 KB.
- **`X-Cache`** says `HIT`, `SEMANTIC` or `MISS`. A hit costs nothing, works even if the budget is used
  up, and logs the money it saved. It still counts towards the rate limit.
- **Identical requests at the same time** share one provider call. If the first client leaves, the call
  goes on for the others. A client that reads very slowly is cut off rather than hold up the rest.

### Semantic cache

`set-cache --project demo on --semantic` also reuses the reply to a question that means the same. This
is a separate choice for two reasons: every question is sent to Google to be embedded, and Google may use
text from its free tier to improve its products. And a wrong match gives a wrong answer.

Similar embeddings are not enough for a match: to them "Can I evict my landlord?" and "Can my landlord
evict me?" look almost the same. So every word must be the same too, in the same order. The only exceptions
are a short list of differences that cannot change the question, such as "what's" and "what is", "two" and
"2", "how can I" and "how do I", or "Norway's capital" and "the capital of Norway". The list, with its
tests, is in `backend/app/services/question.py`. This misses many reworded questions on purpose: a miss
costs a normal model call, but a wrong match gives someone a wrong answer.

The model, system prompt, earlier messages and options must be identical as well. Questions that depend on
the time, such as those with "today" or "latest", are never matched. The question itself is not stored.

The gateway still uses a provisional similarity threshold of 0.95, and the results below are not applied yet.

#### How it is measured

The rules, the way of measuring and the decision that follows from the result were all fixed before
anything was measured: see `backend/evals/semantic/DECISION.md`.

- **Pairs:** Claude, the AI assistant that also wrote the rules, wrote 200 pairs of questions and labelled
  each one `same` or `different`.
- **Labels:** I labelled the same pairs without seeing Claude's labels. We agreed on 180 of the 200. I
  then reviewed the 20 differences and corrected all 20 of my labels. `corrections.csv` lists each one.
- **One faulty pair:** pair 129 had a blank second question when I first labelled it. I labelled it again
  with the question restored, and it is one of the 20.
- **Limit:** after the corrections my labels are the same as Claude's on every pair. The 180 are
  independent agreement, but the other 20 were decided knowing that Claude disagreed.

#### Results

Measured on 2026-12-25 with `gemini-embedding-2`. Half of the pairs chose the threshold, 0.988, which is the
lowest with no wrong hits there. These are the results on the other half, 102 pairs. A wrong hit is a
`different` pair that matches, and a correct hit is a `same` pair that matches.

| | Wrong hits | 95% interval | Correct hits | 95% interval |
|---|---|---|---|---|
| Rules alone | 0 of 61 (0.0%) | 0.0% to 5.9% | 0 of 41 (0.0%) | 0.0% to 8.6% |
| Embeddings alone | 0 of 61 (0.0%) | 0.0% to 5.9% | 3 of 41 (7.3%) | 1.5% to 19.9% |
| Both | 0 of 61 (0.0%) | 0.0% to 5.9% | 0 of 41 (0.0%) | 0.0% to 8.6% |

- **The rules found none of the reworded questions,** in either half. They accept only very small
  differences, and these pairs differ by more.
- **Embeddings prevented no wrong hits,** because the rules made none.
- **No pair was left out,** in either half: none was labelled `?`.
- **Background, from the threshold half:** all three ways had 0 of 59 wrong hits and 0 of 39 correct hits.

To repeat this without a network, run `uv run python -m evals.semantic.measure` in `backend`. It uses the
embeddings saved in `backend/evals/semantic/embeddings.jsonl`.

## Logging and cost

Every chat request made with a valid key adds a row to `request_logs`: model, status, tokens, cost and
latency. `request_attempts` has one row for each provider call within it. Requests refused for a missing
or invalid key, or by the rate limit, add no rows, and those refused by a budget add at most one a
minute for each key, so nobody can fill the database that way.

- **Cost** is what the calls cost at the provider's paid rate, even if a free tier covered them. It
  includes failed attempts that may be billed, such as timeouts. An unknown price is stored as null,
  not zero.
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
uv run pytest -n 4
```

Tests use the real Postgres and Redis, in a database they create and drop themselves. They never call
Gemini or Groq: those adapters run against a fake server inside the tests.

To create a migration, set `DATABASE_URL` and `REDIS_URL` as in `.env.example`, then run
`uv run alembic revision --autogenerate -m "describe the change"`.
