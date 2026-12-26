# Reliability and limits

[Back to the README](../README.md)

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

**Budgets** are kept in Postgres. Before each call the gateway reserves the most it expects the call to cost, and
the real cost replaces that when the request ends. So a budget holds even when many requests arrive at once.
It is not exact to the cent: the size of a prompt is estimated, and an estimate can be too low. If a
project has a budget and the app sets no output limit, the gateway sends `max_tokens: 8192`. After a
crash a reservation stays counted, so a total can be too high but not too low.

With a budget, options that cost more than the listed prices are refused with a 400: a `service_tier`
above standard, and tools that the provider runs itself, such as web search.

**Rate limits** are kept in Redis. An allowed request uses 3 commands and a refused one 2, so Upstash's
free 500,000 a month cover about 166,000 requests. The cache adds 1 command for a hit and 2 for a miss,
which leaves at least 100,000. If Redis is down, limits are kept in memory and nothing is cached.

Without a budget those options are allowed, but the logged cost does not include the extra charge.
