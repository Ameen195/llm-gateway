# LLM Evaluation and Cost Gateway

An app sends its AI requests through this gateway instead of straight to Gemini or Groq. It then knows what every
request costs, survives an outage, and finds out when a changed prompt gives worse answers.

**Live demo:** [llm-gateway-lovat.vercel.app](https://llm-gateway-lovat.vercel.app), with sample data | **Video, 90 seconds:** _the link follows_

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/map-dark.png">
  <img alt="90 requests drawn as lines: 27 answered from the cache, 37 by Gemini and 22 by Groq. 5 switched to Groq when Gemini failed." src="docs/map-light.png">
</picture>

_From the dashboard, with simulated sample data._

| Measured on my laptop, with a mock instead of real AI | |
|---|---|
| Time the gateway adds to a request | 11.8 ms (p50), 19.5 ms (p95) |
| Requests a second, one process, p95 at most 250 ms | 366 (266 to 386 in three runs) |
| Cost saved by the cache, when 30% of the questions are repeats | 30% |
| Requests answered while the main model refuses every one | 100% with a fallback, 0% without |

These are not the speeds of the public server or of real AI models. [Every number, and how to repeat
it](loadtest/RESULTS.md).

```mermaid
flowchart LR
  app["Your app<br>(any OpenAI client)"] --> gateway
  page["Dashboard<br>(Next.js)"] --> gateway
  subgraph gateway["Gateway (FastAPI)"]
    direction TB
    check["Key and rate limit"] --> cache["Cache"] --> budget["Budget"] --> router["Retry, fallback,<br>circuit breaker"]
  end
  gateway --> gemini["Gemini"] & groq["Groq"] & mock["Mock"]
  gateway <--> redis[("Redis<br>limits, cache")]
  gateway <--> postgres[("Postgres<br>keys, log, evaluations")]
```

## What it does

- **One API for several providers.** It speaks OpenAI's format, so an app changes only its address and key.
- **Costs:** every request is logged with its tokens, cost and time, [streamed and failed ones too](docs/logging.md).
- **Outages:** it retries, then [switches to another model](docs/reliability.md). A model that keeps failing is left
  alone for a while.
- **Limits:** rate limits for each key, and monthly budgets that hold even when many requests arrive at once.
- **Repeated questions** come from a [cache](docs/caching.md), if a project wants that.
- **Evaluations:** a changed prompt is [tested on a dataset](docs/evaluations.md), and CI blocks it if cases got worse.
  [Here is one that was blocked](https://github.com/Ameen195/llm-gateway/pull/1): it still scored 90%, but broke 3 cases.
- **A [dashboard](docs/dashboard.md)** for all of it. Visitors see sample data, and the admin sees live data.

## Run it

Needs Docker, and no AI account, because the mock needs no key:

```
docker compose up -d --build --wait
docker compose exec -T api python -m app.cli create-key --project demo
```

Then point any OpenAI client at it, with the key that the second command prints:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="gw_...")
reply = client.chat.completions.create(
    model="mock/echo",
    messages=[{"role": "user", "content": "Hello"}],
)
print(reply.choices[0].message.content)
```

For real models, copy `.env.example` to `.env` and add a Gemini or Groq key. Google may use text sent with a free key
to improve its products, so never send private data.

## Decisions, and what they cost

| Decision | Why | The price |
|---|---|---|
| Set the highest likely cost aside before each call | The real cost is known only afterwards | A request can be refused although it would just have fitted |
| Write the log after the reply | Logging never slows a request down or breaks it | A crash can lose the last few rows |
| Never switch models once an answer has begun | Two models would be mixed in one text | A stream that breaks ends with an error |
| Keep limits in Redis, and in memory if Redis is down | An outage of the cache should not stop every app | Counts start again at that moment |
| Sign the gateway keys | Made-up keys are refused without waking the database | Changing the secret stops every key |

## What did not work

- **I removed my semantic cache.** It was meant to recognise reworded questions. At a useful setting it matched 74 of 80
  reworded pairs, but also 9 of 120 that needed a different answer. At a safe setting it found only 3 of 41. A wrong
  answer is worse than a missed one, so it went. [The details](docs/caching.md#the-semantic-cache-i-removed).
- **The AI judge is not reliable enough yet.** It agreed with my labels on 33 of 40 answers, and 36 were needed. All 7
  disagreements later looked like my own labelling mistakes, but [the result stays](backend/evals/judge/RESULTS.md).
  A second check with 40 new answers, each labelled twice, is under way.

## What I learned

- **Decide what counts as success before measuring.** Both results above were disappointing, and both would have been
  easy to explain away afterwards.
- **Labels made by a person need checking too.** I trusted mine more than the judge, and that was the weak part.
- **A good average can hide damage.** A prompt that scored 90% had stopped handling one kind of message completely.
- **Free hosting changes the design.** The database is only free while it can sleep, so nothing polls it, and made-up
  keys never reach it.
- **A test that cannot fail proves nothing.** So bugs were planted on purpose, to see whether the tests notice.

## How it was built

I built this with [Claude Code](https://claude.com/claude-code), which wrote the code, tests and pages. I also used
Claude in chat to plan the phases and check each one before I approved it. I chose the project, made the final
decisions, ran and tried it myself, and labelled the test data by hand.

## More

[API](docs/api.md) | [Reliability and limits](docs/reliability.md) | [Caching](docs/caching.md) |
[Evaluations](docs/evaluations.md) | [Logging and cost](docs/logging.md) | [Dashboard](docs/dashboard.md) |
[Deployment](docs/deployment.md) | [Load test](loadtest/METHOD.md) | [Development and tests](docs/development.md)

[MIT licence](LICENSE)
