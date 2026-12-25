# Why the semantic cache was removed

Decided by the repository owner on 2026-12-25, **after** seeing the results. `DECISION.md` was written
before measuring and has not been changed.

## What the decision rule said

On the test half, rules alone made no more wrong hits than rules and embeddings together: 0 of 61 each.
So embeddings, the call to Google and the separate opt-in had to go, and the rules would have stayed
under an honest name.

## What was decided on top of that

The wording rules were removed as well. They matched 0 of the 80 reworded pairs, 41 in the test half and
39 in the threshold half. The rule did not foresee that, so this is a separate decision and not a result
of it.

The rules avoided wrong answers, but only by finding nothing. They were about 260 lines of word lists that
the gateway would have had to run and maintain with no measured benefit.

## What this does not show

- **Very small differences,** such as "what's" and "what is", are not among the 200 pairs. The rules do
  match those. How often real users write them was not measured.
- **No wrong hits** in 61 pairs does not mean there are none. The 95% interval goes up to 5.9%.
- **Other models or methods** might do better. Only `gemini-embedding-2` with 768 dimensions was tried.

## Extra check, not in DECISION.md

The gateway had used a provisional threshold of 0.95. Embeddings alone at 0.95, on all 200 pairs, would
have matched 74 of the 80 `same` pairs and also 9 of the 120 `different` ones. It was calculated after the
results were known, and the decision does not depend on it.

## Where things are now

`DECISION.md` says that the rules are in `backend/app/services/question.py`. They are now in `question.py`
in this folder, byte for byte as in the frozen commit. `python -m evals.semantic.measure`, run from
`backend`, still gives every number, and a test compares its output with `results.txt`. The gateway code
is in the Git history, last in commit `5649ef7`.
