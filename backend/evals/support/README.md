# Support triage: a demonstration

Sorts a customer's message into a category. It shows how a prompt is tested, and that a bad change to it
is caught. It uses only `mock/triage`, a model that follows the rules in its prompt and knows nothing
else, so the result is always the same.

- `prompt.toml` is the prompt that is in use.
- `cases.csv` has 30 messages with the right category.
- `bad-prompt.toml` is the same prompt without the rule for deliveries.

The bad prompt still scores 27 of 30, or 90%, which is above the limit of 85%. Only the comparison with
the prompt in use shows that three cases broke, and `--max-worse 0` turns that into a failure.

This proves that the evaluation works. It says nothing about how well a real model sorts messages.
