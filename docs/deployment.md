# Deployment

[Back to the README](../README.md)

The gateway runs on Render, with Neon for Postgres and Upstash for Redis, all in Singapore. The dashboard is on
Vercel. All four on their free plans.

`ENVIRONMENT` is `production` unless something else is set, and Docker Compose sets `local`. In production the gateway
refuses to start without these three:

- **A secret for signing keys,** `KEY_SIGNING_SECRET`, with at least 32 characters. There is no default, because a
  default would be public. Made-up keys are then refused without asking Postgres, so strangers cannot keep Neon awake.
- **An encrypted database.** `DATABASE_URL` is Neon's address exactly as Neon shows it. The gateway also checks the
  server's certificate, which `sslmode=require` alone would not.
- **An encrypted Redis.** `REDIS_URL` has to start with `rediss://`, with two s.

## Changing the signing secret

**Warning: setting or changing the secret stops every older key at once.** Keys made without it have no signature, and
the others have the wrong one. The dashboard still lists them, but apps get a 401 and need new keys. Putting the old
secret back makes the old keys work again.

## After changing REDIS_URL

Log in to the dashboard, then open `/api/admin/health` on the dashboard's address in the same browser. `redis` has to
say `ok`. The gateway keeps running without Redis and counts the limits in its own memory, so `/livez` and the dashboard
look normal with a wrong address. The only other sign is the line `redis_down` in Render's log.

## Which Neon address

The direct one, for the app and for migrations. With "Connection pooling" turned off, the address has no
`-pooler` in it, and the gateway refuses one that does. Neon says migrations need the direct one. The app has a pool of
its own with at most 15 connections, or 30 while a deployment replaces it, and Neon's smallest size allows about 105.
A second pool would add nothing.

## How a version gets online

`render.yaml` describes the service. GitHub updates the tables and then tells Render to deploy, only on `main`, after
all tests, and only while the repository variable `DEPLOY` is `on`.

The migrations run while the old version is still serving. So each one has to work with the version before it too: add
first, and remove only in a later deployment.

Once a week, `.github/workflows/live.yml` runs 30 mock cases against the public gateway. It shows that everything still
works together. It also keeps the Redis database alive, which Upstash deletes after about 30 days without requests.

## How the dashboard reaches the gateway

`frontend/vercel.json` passes `/api/admin/` on to Render, and nothing else. The browser only talks to the dashboard's own
address, so the login cookie belongs to that address and other sites cannot use it. Vercel's caching is off for these
answers, because they are private.

**When the gateway sleeps:** Render stops it after 15 minutes without a request, and starting takes about a minute. Until
then an answer can be a 502 or Render's own page. The dashboard only accepts the gateway's own JSON. For anything else
it says "The gateway is waking up" and asks again every 3 seconds, for up to 100 seconds. It never sends a change or a
question to a model twice. After a long break it wakes the gateway with a harmless read first.

## Ending a login lockout

After 30 wrong passwords in an hour, from anyone, nobody can log in for up to an hour. Sessions that are open go on
working. Render's free plan has no command line, so the reset runs on your own computer:

```
cd backend
uv run python -m app.cli reset-login-limit --live
```

It asks for Upstash's address, the same one as in Render's `REDIS_URL`, and does not show what you type or paste. It
saves nothing, needs no other setting, and deletes only the counted attempts. You can log in at once.

- **No computer with the code at hand?** Open the database in Upstash's console and delete every key that starts with
  `login:`. This way has not been tried yet.
- **Redis was down at the time?** Then the gateway counted in its own memory. Restart it on Render.
- **It keeps happening?** Somebody is guessing. They get 30 tries an hour, so a long password is safe.

## Undoing a bad deployment

1. **Stop new ones:** set the repository variable `DEPLOY` to `off`.
2. **Backend:** choose **Rollback** on Render. The database is not changed, and does not have to be, because the old
   version works with the new tables.
3. **Dashboard:** Vercel's Instant Rollback goes back one version on the free plan. New versions then stay offline until
   that is undone.
4. **Damaged data:** Neon can go back up to 6 hours, but everything written since is lost.
5. Afterwards: `git revert`, wait for the tests, and turn `DEPLOY` on again.
