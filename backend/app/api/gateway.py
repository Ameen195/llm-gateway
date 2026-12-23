"""The OpenAI-compatible API."""

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from app.api.errors import record_failure, request_info
from app.api.streaming import EventStream, until_disconnect
from app.core.auth import RequireApiKey
from app.providers.base import ChatRequest, JsonObject
from app.services.request_log import RequestRecord
from app.services.router import ProviderRouter

router = APIRouter(prefix="/v1", tags=["gateway"])


@router.get("/models")
async def list_models(request: Request, _: RequireApiKey) -> JsonObject:
    providers: ProviderRouter = request.app.state.providers
    return {
        "object": "list",
        "data": [
            {"id": model, "object": "model", "created": 0, "owned_by": provider}
            for model, provider in providers.models()
        ],
    }


@router.post("/chat/completions")
async def chat_completions(request: Request, body: ChatRequest, key: RequireApiKey) -> Response:
    providers: ProviderRouter = request.app.state.providers
    record = RequestRecord(
        request.app.state.log_writer,
        key,
        request_info(request),
        body.model,
        streamed=bool(body.stream),
        request=body,
    )
    try:
        if not body.stream:
            reply = await until_disconnect(request, providers.complete(body, record))
            record.finish("ok", 200)
            return JSONResponse(reply)

        chunks = providers.stream(body, record)

        async def first_chunk() -> JsonObject:
            return await anext(chunks)

        # Wait for the first chunk before answering. If the provider fails before then, the app
        # gets a real error status instead of a 200 with an error inside.
        first = await until_disconnect(request, first_chunk())
    except BaseException as exc:
        record_failure(record, exc)
        raise
    return EventStream(first, chunks, record)
