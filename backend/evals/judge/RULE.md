# When is the judge reliable enough?

Written before any model judged these answers. The 40 labels are a person's, and were committed earlier.

**Judge:** `groq/openai/gpt-oss-120b`, with the instructions in `app/evals/judge.py` (version 1).

It is reliable enough only if both are true:

1. It agrees with the labels on at least 36 of the 40 answers.
2. It passes at most 2 of the 20 answers that the person failed.

An invalid verdict counts as a disagreement. Each answer's first verdict counts, and none is repeated in the
hope of a better one.

Otherwise the README must say that this judge is not reliable enough.

The labels, rubrics and instructions do not change after the results are known. A judge that needs changes has
to be tested with new answers, because these ones would then have been used to tune it.
