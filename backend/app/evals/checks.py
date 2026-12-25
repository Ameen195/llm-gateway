"""The checks that can be slow. They run in a process of their own: see scoring.py.

Keep the imports here few. That process loads this module and nothing else of the app.
"""

import json
import re
from typing import Any


def ready() -> bool:
    import jsonschema  # noqa: F401 - so that loading it does not count as checking time

    return True


def regex_matches(pattern: str, ignore_case: bool, answer: str) -> bool:
    return re.search(pattern, answer, re.IGNORECASE if ignore_case else 0) is not None


def fits_schema(schema: dict[str, Any], answer: str) -> bool:
    """An answer that is not JSON does not fit. That is the model's fault, not an error."""
    from jsonschema import Draft202012Validator
    from referencing import Registry

    try:
        value = json.loads(answer)
    except ValueError:
        return False
    # Our own empty registry. The default one would fetch remote references.
    return bool(Draft202012Validator(schema, registry=Registry()).is_valid(value))


def first_problem(checks: list[tuple[str, Any]]) -> tuple[int, str] | None:
    """Look for a pattern or schema that can never work. Returns its position and what is wrong."""
    from jsonschema import Draft202012Validator, SchemaError

    for position, (kind, value) in enumerate(checks):
        try:
            if kind == "regex":
                re.compile(value)
            else:
                Draft202012Validator.check_schema(value)
        except re.PatternError as exc:
            return position, f"not a valid regular expression: {exc}"
        except SchemaError as exc:
            return position, f"not a valid JSON schema: {exc.message[:200]}"
    return None
