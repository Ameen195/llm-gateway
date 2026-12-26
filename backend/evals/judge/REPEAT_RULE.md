# The repeat check: when is the judge reliable enough?

Written before anyone labelled these answers and before any model judged them. The [first check](RESULTS.md) said
"not reliable enough", and that result stays. This one uses 40 new answers.

**Judge:** the same as before: `groq/openai/gpt-oss-120b`, with the instructions in `app/evals/judge.py` (version 1)
and the same four rubrics.

**Labels:** one person labels every answer twice, on different days and in a different order, without seeing the
first labels or any verdict. Claude wrote the answers and does not say what it expected.

- `round1.csv` has the answers in the first order, and `round2.csv` will have the same ones in another order.
- Both rounds are published as they were, with how often they agree.
- If they differ on an answer, the same person decides, seeing only the question, the answer and the rubric.
- The final labels are committed before the first verdict.

**The rule is the same as before.** The judge is reliable enough only if both are true:

1. It agrees with the final labels on at least 36 of the 40 answers.
2. It passes at most 2 of the answers that the person failed, however many those are.

An invalid verdict counts as a disagreement. Each answer's first verdict counts, and none is repeated in the hope of
a better one. A call that the provider refuses gives no verdict, so it is sent again.

The result is published next to the first one, whatever it is. The labels, rubrics and instructions do not change
after the results are known.
