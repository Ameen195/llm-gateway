# Load test: method

Written and committed before measuring. A trial of a few seconds only checked that the scripts work, and its
numbers were thrown away.

**It runs on one PC with the mock.** The mock answers at once, without a network. So the numbers show what the
gateway itself adds. They say nothing about the speed of the public server on Render, which has a tenth of a
processor, or of real AI models, which take seconds.

## What is measured

| Scenario | How | Result |
|---|---|---|
| Overhead | 20 requests a second for 60 seconds, the first 5 not counted. `/livez`, a chat, and a chat with a budget take turns | p50 and p95 of each |
| Requests a second | 1, 2, 4, 8, 16, 32, 64 and 128 clients, 10 seconds each, the first 2 not counted. Each asks again as soon as it has an answer. It stops after the first step with an error or with p95 above 250 ms | The best step without an error and with p95 at most 250 ms |
| Cache | 2,000 questions, 600 of them repeats, in the same random order each time. Once with the cache and once without | Share answered from the cache, and the cost of both |
| Fallback | A model that always fails, 20 requests a second for 50 seconds, by turns with and without a fallback | Share that got an answer, and how long it took |

- **Every chat takes the full way:** the key is looked up in Postgres, the rate limit is checked in Redis, and the
  request is logged. "With a budget" adds setting money aside before the call and settling it afterwards.
- **3 runs,** each with a new gateway and an empty database. All of them are published, and the result is the median
  of the 3. A run is only repeated if a script breaks, and then RESULTS.md says so.
- **One line for each request** goes into `results/`, so anyone can calculate it again.

## What it cannot show

- Locust, the gateway, Postgres and Redis share the PC, and so do the desktop's other programs.
- Clients that wait for an answer before they ask again slow down together with the gateway. Real users would not,
  so real waiting times under too much load would be worse.
- All budget requests belong to one project. They wait for each other at its budget, and with more projects there
  would be more requests a second.
- The share of repeats is made up. A real saving depends on how often an app really asks the same.
- The mock never streams here, and its answers are short.

## Do it yourself

Needs Docker, about 20 minutes, and Git Bash on Windows:

```
bash loadtest/run.sh
python loadtest/summarize.py
```
