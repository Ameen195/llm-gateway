"""What can be uploaded for evaluations, and how much of it.

The limits matter because Neon's free plan is small, and because every answer is stored as well. The
gateway's own limit of 1 MB for a request applies on top of these.
"""

import hashlib
import json
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.providers.base import ChatRequest, JsonObject

MAX_CASES = 1_000
MAX_CHECKS = 10
MAX_INPUT = 20_000
MAX_CHECK_VALUE = 10_000
MAX_PROMPT = 50_000
MAX_ANSWER = 20_000

INPUT = "{{input}}"

_NAME = r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$"

# The gateway decides these for evaluations.
_NOT_SETTINGS = {"model", "messages", "stream", "stream_options", "n", "tools", "functions"}


class _Upload(BaseModel):
    # A misspelled field is an error, or a check could silently be left out.
    model_config = ConfigDict(extra="forbid", frozen=True)

    def sha256(self) -> str:
        """The same for the same content, however it was written down."""
        content = json.dumps(self.stored(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(content.encode()).hexdigest()

    def stored(self) -> JsonObject:
        return self.model_dump(mode="json", exclude={"name"})


class PromptMessage(_Upload):
    role: Literal["system", "developer", "user", "assistant"]
    content: str = Field(min_length=1)


class PromptUpload(_Upload):
    name: str = Field(max_length=100, pattern=_NAME)
    model: str = Field(min_length=1, max_length=200)
    messages: list[PromptMessage] = Field(min_length=1, max_length=50)
    settings: dict[str, Any] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def _is_usable(self) -> Self:
        if not any(INPUT in message.content for message in self.messages):
            raise ValueError(f"no message contains {INPUT}, so every case would be the same")
        if sum(len(message.content) for message in self.messages) > MAX_PROMPT:
            raise ValueError(f"the messages are longer than {MAX_PROMPT} characters together")
        if wrong := sorted(_NOT_SETTINGS & self.settings.keys()):
            raise ValueError(f"these cannot be used as settings: {', '.join(wrong)}")
        if len(json.dumps(self.settings)) > MAX_CHECK_VALUE:
            raise ValueError(f"the settings are longer than {MAX_CHECK_VALUE} characters")
        return self


class Check(_Upload):
    type: Literal["exact", "contains", "regex", "json_schema", "judge"]
    # The expected text, the pattern, the schema or the judge's rubric.
    value: str | JsonObject
    ignore_case: bool = False

    @model_validator(mode="after")
    def _has_the_right_value(self) -> Self:
        if self.type == "json_schema":
            if not isinstance(self.value, dict):
                raise ValueError("the value of a json_schema check must be a JSON object")
            if remote := _remote_reference(self.value):
                raise ValueError(f"a schema can only refer to itself, not to {remote[:100]!r}")
        elif not isinstance(self.value, str) or not self.value.strip():
            raise ValueError(f"the value of a {self.type} check must be text")
        size = len(self.value if isinstance(self.value, str) else json.dumps(self.value))
        if size > MAX_CHECK_VALUE:
            raise ValueError(f"a check is longer than {MAX_CHECK_VALUE} characters")
        if self.ignore_case and self.type in ("json_schema", "judge"):
            raise ValueError(f"ignore_case does not work with {self.type}")
        return self


class Case(_Upload):
    name: str = Field(min_length=1, max_length=100)
    input: str = Field(max_length=MAX_INPUT)
    checks: list[Check] = Field(min_length=1, max_length=MAX_CHECKS)

    @model_validator(mode="after")
    def _has_one_judge_at_most(self) -> Self:
        if sum(check.type == "judge" for check in self.checks) > 1:
            raise ValueError("a case can have one judge check: put everything in one rubric")
        return self

    def stored(self) -> JsonObject:
        return self.model_dump(mode="json")  # Here the name is part of the content.


class LabelledCase(_Upload):
    """An answer that a person has judged, to find out how good a judge is."""

    name: str = Field(min_length=1, max_length=100)
    input: str = Field(max_length=MAX_INPUT)
    answer: str = Field(max_length=MAX_ANSWER)
    rubric: str = Field(min_length=1, max_length=MAX_CHECK_VALUE)
    label: bool

    def stored(self) -> JsonObject:
        return self.model_dump(mode="json")


class DatasetUpload(_Upload):
    """Either `cases` for testing prompts, or `labelled` for checking a judge."""

    name: str = Field(max_length=100, pattern=_NAME)
    cases: list[Case] = Field(default_factory=list, max_length=MAX_CASES)
    labelled: list[LabelledCase] = Field(default_factory=list, max_length=MAX_CASES)

    @model_validator(mode="after")
    def _has_cases_with_different_names(self) -> Self:
        if bool(self.cases) is bool(self.labelled):
            raise ValueError("a dataset needs at least one case, all of the same kind")
        names = [case.name for case in self.cases] + [case.name for case in self.labelled]
        if len(set(names)) < len(names):
            twice = next(name for name in names if names.count(name) > 1)
            raise ValueError(f"two cases are called {twice!r}")
        return self


def _remote_reference(schema: Any) -> str | None:
    """A reference outside the schema. Following it would be a network call of someone's choice."""
    children: list[Any] = []
    if isinstance(schema, dict):
        for name in ("$ref", "$dynamicRef"):
            target = schema.get(name)
            if isinstance(target, str) and not target.startswith("#"):
                return target
        children = list(schema.values())
    elif isinstance(schema, list):
        children = schema
    return next((found for child in children if (found := _remote_reference(child))), None)


def build_request(prompt: JsonObject, case_input: str) -> ChatRequest:
    """Fill in a stored prompt version. Plain replacement, so a template cannot run code."""
    return ChatRequest.model_validate(
        {
            **prompt["settings"],
            "model": prompt["model"],
            "messages": [
                {"role": m["role"], "content": m["content"].replace(INPUT, case_input)}
                for m in prompt["messages"]
            ],
        }
    )
