"""The OpenAI-compatible API."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

from fastapi import APIRouter, Request, Response
from starlette.datastructures import State
from starlette.responses import JSONResponse

from app.api.errors import record_failure, request_info
from app.api.streaming import EventStream, until_disconnect
from app.core.auth import AuthenticatedKey, LimitedApiKey
from app.providers.base import ChatRequest, JsonObject
from app.services.budget import BudgetGuard
from app.services.cache import (
    CACHE_HEADER,
    CachedReply,
    canonical,
    keyed_hash,
    may_use_cache,
)
from app.services.replies import as_chunks, as_new, new_id, worth_keeping
from app.services.request_log import RequestRecord
from app.services.router import ProviderRouter
from app.services.semantic import semantic_question
from app.services.shared_calls import Reader, SharedCall

router = APIRouter(prefix="/v1", tags=["gateway"])


@router.get("/models")
async def list_models(request: Request, _: LimitedApiKey) -> JsonObject:
    providers: ProviderRouter = request.app.state.providers
    return {
        "object": "list",
        "data": [
            {"id": model, "object": "model", "created": 0, "owned_by": provider}
            for model, provider in providers.models()
        ],
    }


@router.post("/chat/completions")
async def chat_completions(request: Request, body: ChatRequest, key: LimitedApiKey) -> Response:
    state = request.app.state
    info = request_info(request)
    record = RequestRecord(
        state.log_writer, key, info, body.model, streamed=bool(body.stream), request=body
    )
    budget = BudgetGuard(
        state.engine,
        state.prices,
        project_id=key.project_id,
        budget=key.monthly_budget,
        request_log_id=record.id,
        started_at=info.started_at,
    )
    try:
        body = budget.prepare(body)
    except Exception as exc:
        record_failure(record, exc)
        raise
    if key.cache_ttl_seconds is not None and may_use_cache(body, request.headers.get(CACHE_HEADER)):
        return await _answer_with_cache(request, body, key, record, budget)
    return await _answer(request, body, key, record, budget)


def _headers(model: str, attempts: int, cache: str | None = None) -> dict[str, str]:
    """After a fallback, `model` is not the one that was asked for. The body says the same."""
    headers = {"X-Gateway-Model": model, "X-Gateway-Attempts": str(attempts)}
    return headers if cache is None else {**headers, "X-Cache": cache}


# --- Without the cache ---------------------------------------------------------------------


async def _answer(
    request: Request,
    body: ChatRequest,
    key: AuthenticatedKey,
    record: RequestRecord,
    budget: BudgetGuard,
) -> Response:
    providers: ProviderRouter = request.app.state.providers
    try:
        if not body.stream:
            reply = await until_disconnect(
                request, providers.complete(body, key.fallbacks, record, budget)
            )
            headers = _headers(reply.model, record.calls)
            record.finish("ok", 200)
            return JSONResponse(reply.body, headers=headers)

        # This waits for the first chunk. If every model fails before then, the app gets a real
        # error status instead of a 200 with an error inside.
        stream = await until_disconnect(
            request, providers.stream(body, key.fallbacks, record, budget)
        )
    except BaseException as exc:
        record_failure(record, exc)
        raise
    return EventStream(
        stream.first,
        stream.rest,
        record,
        _headers(stream.model, record.calls),
        include_usage=body.wants_usage_chunk,
    )


# --- With the cache ------------------------------------------------------------------------


async def _answer_with_cache(
    request: Request,
    body: ChatRequest,
    key: AuthenticatedKey,
    record: RequestRecord,
    budget: BudgetGuard,
) -> Response:
    """Look in the cache, then for an identical request in progress, then call a provider."""
    state = request.app.state
    assert key.cache_secret is not None  # noqa: S101
    digest = keyed_hash(key.cache_secret, "exact", key.project_id, canonical(body))

    call: SharedCall | None = state.shared_calls.find(digest)
    if call is None:
        try:
            stored: CachedReply | None = await state.cache.get(digest)
        except BaseException as exc:
            record_failure(record, exc)
            raise
        if stored is not None:
            return _from_store(stored, body, record)
        # Someone may have started the same request while we were looking.
        call = state.shared_calls.find(digest)

    leads = call is None
    if call is None:

        async def work(call: SharedCall) -> None:
            await _produce(call, state, body, key, record, budget, digest)

        call = state.shared_calls.start(digest, live=bool(body.stream), work=work)
    reader = call.open_reader(live=bool(body.stream), leads=leads)

    # The log entry of the first request belongs to the provider call, which may outlive its
    # client. `_produce` finishes it. Requests that joined have an entry of their own.
    own_record = None if leads else record
    try:
        if not body.stream:
            with reader:
                reply = await until_disconnect(request, reader.reply())
            if own_record is not None:
                assert call.model is not None  # noqa: S101
                own_record.answered_from_cache("joined", call.model, call.tokens, reply)
                own_record.finish("ok", 200)
                reply = as_new(reply)
            return JSONResponse(reply, headers=_shared_headers(call, record, leads))

        chunks = _shared_chunks(reader, own_record)

        async def first_chunk() -> JsonObject:
            try:
                return await anext(chunks)
            except BaseException:
                await chunks.aclose()
                raise

        first = await until_disconnect(request, first_chunk())
    except BaseException as exc:
        call.close_reader(reader)  # In case it was interrupted before it had even started.
        if own_record is not None:
            record_failure(own_record, exc)
        raise
    return EventStream(
        first,
        chunks,
        own_record,
        _shared_headers(call, record, leads),
        include_usage=body.wants_usage_chunk,
    )


def _from_store(stored: CachedReply, body: ChatRequest, record: RequestRecord) -> Response:
    reply = as_new(stored.reply)
    record.answered_from_cache("hit", stored.model, stored.tokens, reply)
    headers = _headers(stored.model, 0, "HIT")
    if not body.stream:
        record.finish("ok", 200)
        return JSONResponse(reply, headers=headers)
    first, *rest = as_chunks(reply)

    async def remaining() -> AsyncGenerator[JsonObject]:
        for chunk in rest:
            yield chunk

    return EventStream(first, remaining(), record, headers, include_usage=body.wants_usage_chunk)


def _shared_headers(call: SharedCall, record: RequestRecord, leads: bool) -> dict[str, str]:
    assert call.model is not None  # noqa: S101
    if call.source == "semantic":
        return _headers(call.model, 0, "SEMANTIC")
    # Joining is a hit for the app: it got its answer without a provider call.
    return _headers(call.model, record.calls, "MISS" if leads else "HIT")


async def _shared_chunks(
    reader: Reader, own_record: RequestRecord | None
) -> AsyncGenerator[JsonObject]:
    call = reader.call
    own_id = new_id()
    async with aclosing(reader.chunks()) as chunks:
        async for chunk in chunks:
            if own_record is not None and reader.position <= 1 and call.model is not None:
                own_record.answered_from_cache("joined", call.model)
            yield chunk if own_record is None else {**chunk, "id": own_id}
    if own_record is not None and call.model is not None:
        # Only now is it known what the shared call used, and so what was saved.
        own_record.answered_from_cache("joined", call.model, call.tokens, call.final_reply)


async def _produce(
    call: SharedCall,
    state: State,
    body: ChatRequest,
    key: AuthenticatedKey,
    record: RequestRecord,
    budget: BudgetGuard,
    digest: str,
) -> None:
    """Get the one answer that every identical request will share, and save it."""

    def finish_record() -> None:
        # Its client may have left while others were still waiting. The call was made for it, so
        # its entry has the full cost, and says that nobody received the answer there.
        if call.leader_left:
            record.end_attempt("ok")
            record.finish("cancelled", 200 if call.live else 499)
        else:
            record.finish("ok", 200)

    question = semantic_question(body, key)
    vector: list[float] | None = None
    try:
        if question is not None:
            vector = await state.semantic_cache.embed(question, record, budget)
        if question is not None and vector is not None:
            similar: CachedReply | None = await state.semantic_cache.find(question, vector)
            if similar is not None:
                reply = as_new(similar.reply)
                call.started(similar.model, "semantic")
                record.answered_from_cache("semantic", similar.model, similar.tokens, reply)
                finish_record()
                call.finish(reply, similar.tokens)
                return

        record.missed_cache()
        providers: ProviderRouter = state.providers
        answer: JsonObject | None
        if body.stream:
            stream = await providers.stream(body, key.fallbacks, record, budget)
            model = stream.model
            call.started(model)
            async with aclosing(stream.rest) as rest:
                await call.add(stream.first)
                async for chunk in rest:
                    await call.add(chunk)
            answer = call.built_reply()
        else:
            complete = await providers.complete(body, key.fallbacks, record, budget)
            model, answer = complete.model, complete.body
            call.started(model)
        record.end_attempt("ok")
        finish_record()
        call.finish(answer, record.answer_tokens)
    except BaseException as exc:
        # `model` is known once a stream has started, and then a 200 has been sent.
        sent = 200 if call.live and call.model is not None else None
        record_failure(record, exc, already_sent=sent)
        call.fail(exc)
        if isinstance(exc, asyncio.CancelledError):
            raise
        return

    # Everyone has their answer, so saving it delays nobody. Identical requests that arrive before
    # it is saved still find this call. An answer from a fallback is not what was asked for: it is
    # good enough for those who were waiting, but it must not be kept.
    if answer is None or model != body.model or not worth_keeping(answer):
        return
    assert key.cache_ttl_seconds is not None  # noqa: S101
    cached = CachedReply(model, answer, record.answer_tokens)
    await state.cache.put(digest, cached, key.cache_ttl_seconds)
    if question is not None and vector is not None:
        await state.semantic_cache.save(question, vector, cached, key.cache_ttl_seconds)
