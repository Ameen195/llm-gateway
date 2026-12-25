"""The admin's playground: one message to a real model, without a gateway key.

It has a project of its own, so that its cost stays separate and has a budget. Every rule here is
kept by the server, whatever the page sends:

- only the model that was picked gets the text: no fallbacks, whatever the project says
- a budget always applies, and each reply has a longest length
"""

import secrets
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.requests import RequestDetail
from app.admin.shown import Shown
from app.core.auth import AuthenticatedKey, find_key_by_id
from app.models import ApiKey, Project
from app.services.budget import budget_status

PLAYGROUND = "admin-playground"
# Every logged request belongs to a key. This row stands in for one, and nobody can use it: a real
# key starts with "gw_", and no text is known that has this row's hash.
PLAYGROUND_KEY = "playground"

BUDGET = Decimal("0.50")
LONGEST_QUESTION = 4_000  # characters
# A model's thinking counts as well, so much less could leave no room for an answer.
LONGEST_REPLY = 1_000  # tokens

# Who runs the models, for "your text goes to". The mock is part of the gateway.
_RECEIVERS = {"gemini": "Google", "groq": "Groq"}
# These two only make sense with the instructions of the evaluation demo.
_NOT_FOR_CHAT = {"mock/triage", "mock/judge"}


class PlaygroundModel(Shown):
    model: str
    # The company that receives the text. Null if it stays in the gateway.
    sent_to: str | None


class PlaygroundState(Shown):
    # Only those that can be asked right now: a provider without a key is left out.
    models: list[PlaygroundModel]
    monthly_budget_usd: Decimal
    spent_usd: Decimal
    # Whether the gateway stores the questions and answers.
    saves_text: bool
    longest_question: int
    longest_reply_tokens: int


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: Annotated[str, Field(min_length=1, max_length=200)]
    message: Annotated[str, StringConstraints(max_length=LONGEST_QUESTION, pattern=r"\S")]


class PlaygroundReply(Shown):
    # Empty if there is none.
    answer: str
    # The reply was longer than allowed, and ends in the middle.
    cut_off: bool
    # Why there is no answer.
    problem: str | None
    # As on the Requests page. Null if it could not be saved in time.
    request: RequestDetail | None


async def load_playground(
    engine: AsyncEngine, models: Sequence[tuple[str, str]]
) -> PlaygroundState:
    """Changes nothing. The project is created with the first question."""
    status = await budget_status(engine, PLAYGROUND)
    async with engine.connect() as connection:
        saves = await connection.scalar(
            select(Project.store_text).where(Project.name == PLAYGROUND)
        )
    budget = None if status is None else status["budget"]
    return PlaygroundState(
        models=[
            PlaygroundModel(model=model, sent_to=_RECEIVERS.get(provider))
            for model, provider in sorted(models, key=lambda each: (each[1] == "mock", each[0]))
            if model not in _NOT_FOR_CHAT
        ],
        monthly_budget_usd=BUDGET if budget is None else budget,
        spent_usd=Decimal(0) if status is None else status["spent"],
        saves_text=bool(saves),
        longest_question=LONGEST_QUESTION,
        longest_reply_tokens=LONGEST_REPLY,
    )


async def playground_key(engine: AsyncEngine) -> AuthenticatedKey:
    """What the playground's requests are logged and limited under. Created when first needed."""
    find = select(ApiKey.id).where(ApiKey.prefix == PLAYGROUND_KEY, ApiKey.revoked_at.is_(None))
    async with engine.connect() as connection:
        key_id = await connection.scalar(find)
    if key_id is None:
        key_id = await _create(engine)
    key = await find_key_by_id(engine, key_id)
    assert key is not None  # noqa: S101
    # The command line can remove any budget. This one applies all the same.
    return key if key.monthly_budget is not None else replace(key, monthly_budget=BUDGET)


async def _create(engine: AsyncEngine) -> int:
    """Both sides of the first question arrive together, so each step may already be done."""
    async with engine.begin() as connection:
        await connection.execute(
            insert(Project)
            .values(name=PLAYGROUND, monthly_budget_usd=BUDGET)
            .on_conflict_do_nothing()
        )
        project_id = await connection.scalar(select(Project.id).where(Project.name == PLAYGROUND))
        key_id: int | None = await connection.scalar(
            insert(ApiKey)
            .values(project_id=project_id, prefix=PLAYGROUND_KEY, key_hash=secrets.token_hex(32))
            # It opens nothing, so revoking it on the command line has no meaning either.
            .on_conflict_do_update(index_elements=["prefix"], set_={"revoked_at": None})
            .returning(ApiKey.id)
        )
    assert key_id is not None  # noqa: S101
    return key_id
