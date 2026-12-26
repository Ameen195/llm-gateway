# API

[Back to the README](../README.md)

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

## Models

`GET /v1/models` lists what is available. Names are `<provider>/<model>`.

- **Gemini and Groq:** put `GEMINI_API_KEY` or `GROQ_API_KEY` in `.env` and restart. A provider without
  a key is switched off. The model list is in one file, `backend/app/providers/catalog.toml`.
- **Mock:** needs no key or network. `mock/echo` repeats the last message, `mock/slow` pauses before
  each word, and `mock/rate-limit`, `mock/error` and `mock/stream-error` fail in those ways.
  `mock/fake-price` echoes too, at a made-up price, to demonstrate budgets. `mock/triage` and
  `mock/judge` are for the evaluation demo.

Thinking models spend output tokens before they write anything, so a low `max_tokens` can return an
empty reply.

## Errors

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

## Health endpoints

| Endpoint | Checks | Use it for |
|---|---|---|
| `/livez` | Only that the process is running | Render's health check, keep-alive pings |
| `/health` | Postgres and Redis; 503 if either is down | People and CI, on your own computer |
| `/admin/health` | The same, after logging in | The admin, on a public server |

Each call to the last two queries Postgres, which stops Neon from scaling to zero and uses up its free
compute hours. So `/health` does not exist in production, where strangers could call it.
