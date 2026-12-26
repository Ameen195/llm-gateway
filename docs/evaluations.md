# Evaluations

[Back to the README](../README.md)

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

## Checks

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

So its verdicts should not decide anything alone. [All 7 disagreements](../backend/evals/judge/RESULTS.md) are
listed with the judge's reasons. Changing the judge would need new answers to test it with.

After the results, I reviewed the 7 disagreements, and all 7 looked like my labelling mistakes. The labels and the
result stay as they are, because I had already seen the judge's reasons. A repeat check is planned, with 40 new
answers that are each labelled twice.

A [small run](../backend/evals/shop/README.md) with real models also works from start to end: Gemini answered 8
questions and this judge passed all 8. That is too few cases, and too weak a judge, to say the prompt is good.

## How sure is a result?

- Every score has a 95% interval, and there is a warning if the dataset is too small for the limit. For 85%,
  even a perfect score needs at least 23 cases.
- A comparison uses a sign test on the cases that changed. With fewer than 6 it always says that the
  difference could be chance.
- Runs are only compared if they used the same dataset version, checks and judge. Prompts and datasets never
  change: new content is a new version, and the database refuses to update an old one.
- Each case runs once. A model can answer differently the next time, and one run cannot show that.

## What a run may use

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

## What is stored

Prompts, datasets and expected answers stay until you delete them with `DELETE /v1/evals/datasets/NAME` or
`/v1/evals/prompts/NAME`, which also deletes their runs. Answers and the judge's reasons are deleted
after 30 days, but scores and costs stay. The text goes to the provider of the tested model and the judge's,
and Google may use text from its free tier to improve its products. **Do not upload real customer data.**

## In CI

`backend/evals/support` has a prompt, 30 cases and a bad version of the prompt. The bad one scores 90%, above
the limit of 85%, but breaks three cases, and `--max-worse 0` catches that. CI checks all three exit codes, and
`.github/workflows/prompts.yml` tests every pull request that changes the prompt. Both use only the mock.

Pull requests from forks get no secrets from GitHub, and these workflows need none. They must never use
`pull_request_target`, which would run a stranger's code with access to the secrets.
