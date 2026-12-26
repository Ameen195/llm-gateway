# Dashboard

[Back to the README](../README.md)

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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="overview-dark.png">
  <img alt="The dashboard's Overview: the key numbers compared with the day before, and 90 requests drawn as lines to Gemini, Groq and the cache, with 5 that switched from Gemini to Groq. Sample data." src="overview-light.png">
</picture>

- **Overview** (above): where the requests went, what they cost, how long they took and which app
  sent them. Each key number is compared with the period before. Choosing a line of the map shows it alone, with its
  requests, cost and time. Every underlined number on the map opens exactly those requests. A switch between two models of one provider is no
  change of line, so it is written below the map.
- **Requests:** every request, with each try, wait and cost. On a wide screen one opens next to the list. Escape closes
  it. The filters are in the address, so a view can be sent to someone.
- **Evaluations:** a bad prompt being caught by comparing it with the old one, message by message. The admin can
  pick any two runs of the same test messages.
- **Settings:** projects with their budgets, fallbacks and keys. The admin can change them, and find one by its name if
  there are many.
- **Playground:** one message to two models. For visitors it runs a copy of the mock in the browser, and nothing is
  sent. The admin can [ask real models](#playground-with-real-models).

A fallback, in the sample data:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="fallback-dark.png">
  <img alt="The list of requests, and one of them open next to it: Gemini failed twice, so the route changes to Groq's line, which answered. Each try has its time and cost." src="fallback-light.png">
</picture>

A prompt change that lost a rule, and was blocked:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="evaluations-dark.png">
  <img alt="The Evaluations page: a changed prompt broke 3 of 30 test messages, with the removed line and the broken messages." src="evaluations-light.png">
</picture>

## Log in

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
  `docker compose exec api python -m app.cli reset-login-limit` ends the wait. On the public server it works
  [a little differently](deployment.md#ending-a-login-lockout).
- **Gateway keys** open nothing in the admin API, and an admin session opens nothing in the API for apps. A new key
  is shown once.
- **Risky changes:** the gateway says what will happen and asks, before a key is revoked, a budget is removed or set
  below what is already spent, or a project starts to save questions and answers. The server itself refuses until
  that is confirmed. It uses the numbers of that moment, not those of a page that was loaded an hour ago.
- **Neon can sleep:** live pages load once and have a Refresh button. Only an evaluation in progress updates by
  itself, while you look at it.
- **Speed:** with 100,000 requests on a Postgres with a quarter of a processor, the list takes 10 ms for a day and
  200 ms for 30 days. The overview takes 25 ms and 1.1 s.

## Playground with real models

At `/admin/playground` the admin sends one message to two models and compares the answers, their time and their cost.
These are real calls. The page names who receives the text before it is sent, and so does the button:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="playground-dark.png">
  <img alt="The admin's Playground: a message, two models, a box that says it goes to Google and Groq, and a button that says Send to Google and Groq." src="playground-light.png">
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

## How it works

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
