# Logging and cost

[Back to the README](../README.md)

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

## Prices

Prices are in `backend/app/providers/prices.toml`, each with its source and the date it was checked.
To change one, add a new entry with a later `from` date and restart. Existing entries cannot be
changed, so older requests keep the price from their own date.

## When logging goes wrong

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
