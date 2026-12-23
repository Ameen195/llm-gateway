"""The OpenAI-compatible API."""

from fastapi import APIRouter, Request, Response
from starlette.responses import JSONResponse

from app.api.errors import from_provider_error
from app.api.streaming import EventStream, until_disconnect
from app.core.auth import RequireApiKey
from app.providers.base import ChatRequest, JsonObject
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
async def chat_completions(request: Request, body: ChatRequest, _: RequireApiKey) -> Response:
    providers: ProviderRouter = request.app.state.providers
    if not body.stream:
        return JSONResponse(await until_disconnect(request, providers.complete(body)))

    chunks = providers.stream(body)

    async def first_chunk() -> JsonObject:
        return await anext(chunks)

    # Wait for the first chunk before answering. If the provider fails before then, the app
    # gets a real error status instead of a 200 with an error inside.
    first = await until_disconnect(request, first_chunk())
    return EventStream(first, chunks, lambda exc: from_provider_error(exc).body)
