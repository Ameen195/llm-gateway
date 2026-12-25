"""Sends the admin's question the same way as an app's: logged, retried and within the budget."""

import asyncio
import uuid

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from app.admin.playground import LONGEST_REPLY, PlaygroundReply, Question
from app.admin.requests import RequestDetail, load_request
from app.api.errors import record_failure, request_info, to_api_error
from app.core.auth import AuthenticatedKey
from app.providers.base import ChatRequest
from app.services.budget import BudgetGuard
from app.services.request_log import RequestRecord
from app.services.router import ProviderRouter


async def answer(request: Request, key: AuthenticatedKey, question: Question) -> PlaygroundReply:
    state = request.app.state
    providers: ProviderRouter = state.providers
    info = request_info(request)
    body = ChatRequest.model_validate(
        {
            "model": question.model,
            "messages": [{"role": "user", "content": question.message}],
            "max_tokens": LONGEST_REPLY,
        }
    )
    record = RequestRecord(state.log_writer, key, info, body.model, streamed=False, request=body)
    budget = BudgetGuard(
        state.engine,
        state.prices,
        project_id=key.project_id,
        budget=key.monthly_budget,
        request_log_id=record.id,
        started_at=info.started_at,
    )
    try:
        # No fallbacks and no cache: the page promises who gets the text, and that they are asked.
        reply = await providers.complete(body, {}, record, budget)
    except BaseException as exc:
        record_failure(record, exc)
        error = to_api_error(exc)
        if error is None or not record.attempts:
            raise  # Nobody was asked, so there is nothing to show but the reason.
        return PlaygroundReply(
            answer="",
            cut_off=False,
            problem=str(error),
            request=await _once_logged(state.engine, record.id),
        )
    record.finish("ok", 200)
    choice = (reply.body.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content")
    return PlaygroundReply(
        answer=content if isinstance(content, str) else "",
        cut_off=choice.get("finish_reason") == "length",
        problem=None,
        request=await _once_logged(state.engine, record.id),
    )


async def _once_logged(engine: AsyncEngine, request_id: uuid.UUID) -> RequestDetail | None:
    """The log is written in the background, usually within milliseconds.

    Reading it back shows the same cost as the Requests page. An answer that was paid for must
    still arrive if that fails.
    """
    try:
        async with asyncio.timeout(3):
            while True:
                if found := await load_request(engine, request_id):
                    return found
                await asyncio.sleep(0.05)
    except Exception:
        return None
