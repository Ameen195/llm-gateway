# Shop answers: a small run with real models

One model answers 8 customer questions, and another one judges the answers. It shows that the whole path
works with real providers. CI does not run it, because it needs real calls.

- `prompt.toml` is the prompt being tested.
- `cases.csv` has the questions and rubrics. Both come from `../judge/answers_to_label.csv`, so the judge was
  checked with exactly these rubrics.

**Result on 2026-12-25:** 8 of 8 passed (95% interval 63.1% to 100%), for $0.002795 at paid prices. That says
little about the prompt. 8 cases are far too few, and the judge turned out
[not to be reliable enough](../judge/RESULTS.md). One answer also promised a tracking link that the prompt never
mentions. It passed, because no rubric asks about invented details.
