"""The OpenAI-compatible API."""

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from app.api.errors import record_failure, request_info
from app.api.streaming import EventStream, until_disconnect
from app.core.auth import LimitedApiKey
from app.providers.base import ChatRequest, JsonObject
from app.services.budget import BudgetGuard
from app.services.request_log import RequestRecord
from app.services.router import ProviderRouter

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
    providers: ProviderRouter = state.providers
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
        if not body.stream:
            reply = await until_disconnect(
                request, providers.complete(body, key.fallbacks, record, budget)
            )
            headers = _answered_by(reply.model, record)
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
    return EventStream(stream.first, stream.rest, record, _answered_by(stream.model, record))


def _answered_by(model: str, record: RequestRecord) -> dict[str, str]:
    """After a fallback this is not the model that was asked for. `model` in the body agrees."""
    return {"X-Gateway-Model": model, "X-Gateway-Attempts": str(record.calls)}
