# LLM Evaluation and Cost Gateway

An OpenAI-compatible proxy between an app and its LLM providers, adding cost tracking, caching,
fallback, limits and evaluations. **In progress:** the OpenAI-compatible API works with Gemini, Groq
and a mock provider. Requests are logged with their cost, retried, sent to a fallback model if needed,
kept within rate limits and budgets, and answered from a cache if the project wants that. Prompts can be
tested on a dataset, by hand or in CI. A [dashboard](#dashboard) shows all of it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/overview-dark.png">
  <img alt="The dashboard's Overview: 93 requests drawn as lines to Gemini, Groq and the cache, with 5 that switched from Gemini to Groq. Sample data." src="docs/overview-light.png">
</picture>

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
  `mock/fake-price` echoes too, at a made-up price, to demonstrate budgets. `mock/triage` and
  `mock/judge` are for the evaluation demo.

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
- **`X-Cache`** says `HIT` or `MISS`. A hit costs nothing, works even if the budget is used
  up, and logs the money it saved. It still counts towards the rate limit.
- **Identical requests at the same time** share one provider call. If the first client leaves, the call
  goes on for the others. A client that reads very slowly is cut off rather than hold up the rest.

### The semantic cache I removed

**What I built:** a second, opt-in cache that also reused the reply to a reworded question. The wording had
to match under strict rules, and then embeddings from `gemini-embedding-2` had to agree. Embeddings alone
are not safe: to them, entering a flat "with notice" and "without notice" is almost the same question.

**How I measured it:** Claude, the AI assistant that also wrote the rules, wrote 200 pairs of questions.
Half of them chose the similarity threshold, 0.988, and the other half was the test. The rules, the method
and how the result would decide were
[committed before measuring](backend/evals/semantic/DECISION.md).

I labelled the pairs `same` or `different` without seeing Claude's labels. Then I reviewed the 20 that
differed and corrected all 20 of mine. One of them, pair 129, had a blank question when I first labelled
it. My final labels are therefore the same as Claude's, and only the other 180 are independent agreement.

| Test half, 102 pairs | Wrong hits | 95% interval | Correct hits | 95% interval |
|---|---|---|---|---|
| Rules alone | 0 of 61 (0.0%) | 0.0% to 5.9% | 0 of 41 (0.0%) | 0.0% to 8.6% |
| Embeddings alone | 0 of 61 (0.0%) | 0.0% to 5.9% | 3 of 41 (7.3%) | 1.5% to 19.9% |
| Both | 0 of 61 (0.0%) | 0.0% to 5.9% | 0 of 41 (0.0%) | 0.0% to 8.6% |

On the other half, all three had 0 of 59 wrong hits and 0 of 39 correct hits. No pair was left out.

**Why I removed it:** embeddings prevented no wrong hit that the rules had missed, so the decision rule said
to drop them. Removing the rules too was
[a separate decision, made after measuring](backend/evals/semantic/REMOVAL.md), because they matched none of
the 80 reworded pairs.

**Extra check, not part of the decision rule:** a lower threshold finds more, but gives wrong answers. At 0.95,
which the gateway had used until then, embeddings alone match 74 of the 80 `same` pairs and also 9 of the 120
`different` ones.

To repeat all of this without a network, run `uv run python -m evals.semantic.measure` in `backend`.

## Evaluations

A dataset is a list of inputs with checks. An evaluation runs a prompt on all of them, and can compare it
with the prompt it is meant to replace.

```
docker compose exec -T api python -m app.cli create-key --project demo --evals
cd backend
export GATEWAY_API_KEY=gw_...
uv run python -m gateway eval evals/support/prompt.toml --dataset evals/support/cases.csv --fail-below 0.85
```

In PowerShell, set the key with `$env:GATEWAY_API_KEY = "gw_..."`.

| Option | Effect |
|---|---|
| `--fail-below 0.85` | Fail if a smaller share of the cases passes |
| `--compare-with old.toml` | Also run the old prompt, and list every case that got worse or better |
| `--max-worse 0` | Fail if more cases than this got worse. A prompt can break something and still score well |
| `--judge MODEL` | The model that decides the `judge` checks |
| `--max-cost 0.10` | Start without asking, but only if the run cannot cost more. In US dollars |
| `--use-cache` | Allow answers from the cache. Normally they are skipped, because old answers say nothing new |

**Exit codes:** 0 is passed, 1 is not good enough, and 2 is "could not be run". CI can then tell a bad prompt
from a broken setup.

**Example:** [this pull request](https://github.com/Ameen195/llm-gateway/pull/1) removes one rule from a prompt.
The new prompt still scores 90%, above the limit of 85%, but the check is red because 3 cases got worse. It
uses the mock model, and was closed without merging.

**Files:** a prompt is a TOML file, like `backend/evals/support/prompt.toml`. A dataset is a CSV file with the
columns `input` and `expected`, and optionally `id` and `check`, or a JSON file if a case needs several checks.
At most 1,000 cases and 1 MB.

### Checks

`exact`, `contains`, `regex`, `json_schema` and `judge`. A case passes if all of its checks do.

- **A check that breaks is an error, not a fail.** A run with errors has no score, because leaving them out
  would make it look better than it is.
- **`regex` and `json_schema` run in a process of their own,** which is killed after 1 second. A bad pattern can
  otherwise run for years, and would hold up every request in the meantime.
- **`judge` asks another model** whether the answer meets a rubric. It must not be the model being tested. The
  answer is passed as data with a warning, and any reply that is not a proper verdict is an error. That makes
  it harder for an answer to talk the judge into a pass, but not impossible.
- **Judges make mistakes too.** `python -m gateway check-judge labels.csv --judge MODEL` compares one with a
  person's labels. Until that is done with the same model, instructions and rubrics, every result says that
  the judge is not checked.

**The judge tested here is not reliable enough.** `groq/openai/gpt-oss-120b` was compared with one person's labels
for 40 answers. The labels and the rule were committed before the first verdict. The rule was not met:

| | Result | 95% interval | Needed |
|---|---|---|---|
| Agrees with the labels | 33 of 40 | 67% to 93% | at least 36 |
| Passed a bad answer | 3 of 20 | 3% to 38% | at most 2 |
| Failed a good answer | 4 of 20 | 6% to 44% | |

So its verdicts should not decide anything alone. [All 7 disagreements](backend/evals/judge/RESULTS.md) are
listed with the judge's reasons. Changing the judge would need new answers to test it with.

After the results, I reviewed the 7 disagreements, and all 7 looked like my labelling mistakes. The labels and the
result stay as they are, because I had already seen the judge's reasons. A repeat check is planned, with 40 new
answers that are each labelled twice.

A [small run](backend/evals/shop/README.md) with real models also works from start to end: Gemini answered 8
questions and this judge passed all 8. That is too few cases, and too weak a judge, to say the prompt is good.

### How sure is a result?

- Every score has a 95% interval, and there is a warning if the dataset is too small for the limit. For 85%,
  even a perfect score needs at least 23 cases.
- A comparison uses a sign test on the cases that changed. With fewer than 6 it always says that the
  difference could be chance.
- Runs are only compared if they used the same dataset version, checks and judge. Prompts and datasets never
  change: new content is a new version, and the database refuses to update an old one.
- Each case runs once. A model can answer differently the next time, and one run cannot show that.

### What a run may use

- **Permission:** only keys made with `--evals`. An app's key cannot upload, start or read anything here, so a
  leaked one does not expose test data.
- **Normal requests come first.** 2 evaluation calls run at a time, and evaluations use at most 70% of Groq's
  requests and tokens, per minute and per day. If the day's share is used up, the run waits and goes on by
  itself.
- **Budgets, rate limits and the log** apply as for any other request. In `request_logs`, `eval_run_id` tells
  evaluation costs apart. Fallbacks are off, or another model's answer would be scored.
- **Restarts:** each answer is saved before it is scored. If the server crashes during a call, nobody can know
  whether it was billed, so the case is marked `interrupted` and only repeated with `show RUN --retry`. During
  a deploy, the new server leaves the old one's calls alone until their lease runs out.
- **Cost:** includes repeated calls. Interrupted calls are not in it, because their cost is unknown, so the
  report counts them separately as calls that may have been billed, also after a repeat.
- **Waiting** happens in memory, without asking the database, so Neon can sleep.

### What is stored

Prompts, datasets and expected answers stay until you delete them with `DELETE /v1/evals/datasets/NAME` or
`/v1/evals/prompts/NAME`, which also deletes their runs. Answers and the judge's reasons are deleted
after 30 days, but scores and costs stay. The text goes to the provider of the tested model and the judge's,
and Google may use text from its free tier to improve its products. **Do not upload real customer data.**

### In CI

`backend/evals/support` has a prompt, 30 cases and a bad version of the prompt. The bad one scores 90%, above
the limit of 85%, but breaks three cases, and `--max-worse 0` catches that. CI checks all three exit codes, and
`.github/workflows/prompts.yml` tests every pull request that changes the prompt. Both use only the mock.

Pull requests from forks get no secrets from GitHub, and these workflows need none. They must never use
`pull_request_target`, which would run a stranger's code with access to the secrets.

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
| `/health` | Postgres and Redis; 503 if either is down | People and CI, on your own computer |
| `/admin/health` | The same, after logging in | The admin, on a public server |

Each call to the last two queries Postgres, which stops Neon from scaling to zero and uses up its free
compute hours. So `/health` does not exist in production, where strangers could call it.

## On a public server

Not deployed yet. `ENVIRONMENT` is `production` unless something else is set, and Docker Compose sets `local`. In
production the gateway refuses to start without these two:

- **A secret for signing keys,** `KEY_SIGNING_SECRET`, with at least 32 characters. There is no default, because a
  default would be public. Made-up keys are then refused without asking Postgres, so strangers cannot keep Neon awake.
- **An encrypted database.** `DATABASE_URL` is Neon's address exactly as Neon shows it. The gateway also checks the
  server's certificate, which `sslmode=require` alone would not.

**Warning: setting or changing the secret stops every older key at once.** Keys made without it have no signature, and
the others have the wrong one. The dashboard still lists them, but apps get a 401 and need new keys. Putting the old
secret back makes the old keys work again.

**Neon's direct address, for the app and for migrations.** With "Connection pooling" turned off, the address has no
`-pooler` in it, and the gateway refuses one that does. Neon says migrations need the direct one. The app has a pool of
its own with at most 15 connections, or 30 while a deployment replaces it, and Neon's smallest size allows about 105.
A second pool would add nothing.

`render.yaml` describes the service. GitHub updates the tables and then tells Render to deploy, only on `main`, after
all tests, and only while the repository variable `DEPLOY` is `on`.

## Dashboard

Shows each request as a route on a transit map: every provider is a line and every try is a stop, so a
fallback is a change of line. It needs Node 22 or newer:

```
cd frontend
npm ci
npm run build
npm start
```

Then open http://127.0.0.1:3000. Visitors see sample data, which needs neither Docker nor the gateway. The admin
sees the same pages with live data at `/admin`.

- **Overview** (at the top of this page): where the requests went, what they cost, how long they took and which app
  sent them. Every underlined number on the map opens exactly those requests. A switch between two models of one provider is no
  change of line, so it is written below the map.
- **Requests:** every request, with each try, wait and cost.
- **Evaluations:** a bad prompt being caught by comparing it with the old one, message by message. The admin can
  pick any two runs of the same test messages.
- **Settings:** projects with their budgets, fallbacks and keys. The admin can change them.
- **Playground:** one message to two models. For visitors it runs a copy of the mock in the browser, and nothing is
  sent. The admin can [ask real models](#playground-with-real-models).

A fallback, in the sample data:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/fallback-dark.png">
  <img alt="One request: Gemini failed twice, so the route changes to Groq's line, which answered. Each try has its time and cost." src="docs/fallback-light.png">
</picture>

A prompt change that lost a rule, and was blocked:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/evaluations-dark.png">
  <img alt="The Evaluations page: a changed prompt broke 3 of 30 test messages, with the removed line and the broken messages." src="docs/evaluations-light.png">
</picture>

### Log in

1. Start the gateway: `docker compose up -d --build --wait`
2. Choose a password. The command asks for it twice and does not show it:

   ```
   docker compose exec api python -m app.cli hash-password
   ```

3. Paste the line that it prints into `.env`, **with its single quotes**. The hash contains `$` signs, and without
   the quotes Docker Compose would replace parts of it.
4. Restart: `docker compose up -d --wait`
5. Run `npm start` in `frontend` and open http://127.0.0.1:3000/admin

On Render, open the service, then **Environment** and **Add variable**. The key is `ADMIN_PASSWORD_HASH`, and the
value is only the part between the quotes. Choose **Save and deploy**. Render's documentation does not say that it
changes `$` signs. If it did, the login page would say that no admin password is set.

- **Password:** only its Argon2id hash is stored. A new one ends every session. A missing or broken hash switches
  only the login off, and the gateway goes on working for its apps.
- **Session:** 12 hours, in a cookie that JavaScript cannot read. The database holds a hash of it, and logging out
  deletes that, so a copied cookie is worth nothing afterwards.
- **Wrong passwords:** at most 5 in 15 minutes for each address, and 30 an hour altogether, because addresses can be
  faked. A stranger can use up the total and keep you out for up to an hour. Sessions that are open go on, and
  `docker compose exec api python -m app.cli reset-login-limit` ends the wait.
- **Gateway keys** open nothing in the admin API, and an admin session opens nothing in the API for apps. A new key
  is shown once.
- **Risky changes:** the gateway says what will happen and asks, before a key is revoked, a budget is removed or set
  below what is already spent, or a project starts to save questions and answers. The server itself refuses until
  that is confirmed. It uses the numbers of that moment, not those of a page that was loaded an hour ago.
- **Neon can sleep:** live pages load once and have a Refresh button. Only an evaluation in progress updates by
  itself, while you look at it.
- **Speed:** with 100,000 requests on a Postgres with a quarter of a processor, the list takes 10 ms for a day and
  200 ms for 30 days. The overview takes 25 ms and 0.9 s.

### Playground with real models

At `/admin/playground` the admin sends one message to two models and compares the answers, their time and their cost.
These are real calls. The page names who receives the text before it is sent, and so does the button:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/playground-dark.png">
  <img alt="The admin's Playground: a message, two models, a box that says it goes to Google and Groq, and a button that says Send to Google and Groq." src="docs/playground-light.png">
</picture>

The server keeps these rules, whatever a page sends:

- **Only with an admin session.** Visitors and gateway keys are refused before any provider is called.
- **A project of its own,** `admin-playground`, with a budget of $0.50 a month. The amount can be changed in Settings,
  but not removed. No app can get a key for it.
- **At most 1,000 tokens for each answer,** and 4,000 characters for a message. A model's thinking counts as part of
  its answer, so a hard question can use up all of it before anything is written. The page then says so.
- **Only the models that were picked.** No fallbacks and no cache, so the text goes to nobody else. A model that fails
  is asked once more.
- **The text is not saved** unless that is switched on in Settings.

With a free Gemini key, Google may use the text to improve its products, and people may read it
([terms](https://ai.google.dev/gemini-api/terms)). Groq does not keep it by default, but may store it for up to 30
days to fix errors or look into abuse ([its data page](https://console.groq.com/docs/your-data)).

### How it works

- **The sample data is simulated.** `python -m sample.make` sends requests through the real gateway, but local
  servers stand in for Gemini and Groq. Retries, fallbacks and caching really happened. The speeds, failures,
  token counts and answers are made up, and so are the costs that follow from them. None of it says anything about
  the real providers. Two things on the Evaluations page are real: the pull request, and the check of the judge.
- **The dates move.** The page shifts them to the visitor's own time, so the last 24 hours are never empty.
- **Text is shown as text.** Prompts, answers and names can contain anything, so React never adds them as HTML. A
  Content-Security-Policy also blocks every script that the build did not make, and no other site can put a page
  in a frame. The tests put a script tag into an answer to check this.
- **Nothing is loaded from other sites,** the font included.
- **The types come from the API.** CI fails if they no longer match. `npm run types` makes them again.
- **The visitors' playground copies the mock.** A test compares it with what the real mock says.
- **Tests** run in a real browser: `npm test` for the sample, with no gateway at all, and `npm run test:live` for the
  live pages. The second one needs `bash .github/scripts/test-gateway.sh up`, a throwaway gateway with its own
  database, ports and password.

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

To create a migration, set `ENVIRONMENT` and `DATABASE_URL` as in `.env.example`, then run
`uv run alembic revision --autogenerate -m "describe the change"`.
