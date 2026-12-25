# Shop answers: a small run with real models

One model answers 8 customer questions, and another one judges the answers. It shows that the whole path
works with real providers. CI does not run it, because it needs real calls.

- `prompt.toml` is the prompt being tested.
- `cases.csv` has the questions and rubrics. Both come from `../judge/answers_to_label.csv`, so the judge has
  been checked with exactly these rubrics.

8 cases are far too few to say how good the prompt is.
