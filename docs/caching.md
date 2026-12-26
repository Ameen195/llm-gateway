# Caching

[Back to the README](../README.md)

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

## The semantic cache I removed

**What I built:** a second, opt-in cache that also reused the reply to a reworded question. The wording had
to match under strict rules, and then embeddings from `gemini-embedding-2` had to agree. Embeddings alone
are not safe: to them, entering a flat "with notice" and "without notice" is almost the same question.

**How I measured it:** Claude, the AI assistant that also wrote the rules, wrote 200 pairs of questions.
Half of them chose the similarity threshold, 0.988, and the other half was the test. The rules, the method
and how the result would decide were
[committed before measuring](../backend/evals/semantic/DECISION.md).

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
[a separate decision, made after measuring](../backend/evals/semantic/REMOVAL.md), because they matched none of
the 80 reworded pairs.

**Extra check, not part of the decision rule:** a lower threshold finds more, but gives wrong answers. At 0.95,
which the gateway had used until then, embeddings alone match 74 of the 80 `same` pairs and also 9 of the 120
`different` ones.

To repeat all of this without a network, run `uv run python -m evals.semantic.measure` in `backend`.
