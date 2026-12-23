"""Turns every exception a request can end with into an OpenAI-style error response."""

import asyncio

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import Response

from app.core.errors import ApiError, ClientDisconnectedError
from app.providers.base import ErrorKind, ProviderError
from app.services.request_log import RequestInfo, RequestRecord
from app.services.router import ModelNotFoundError

log = structlog.stdlib.get_logger("app.provider")

_STATUS: dict[ErrorKind, int] = {
    "rate_limited": 429,
    "timeout": 504,
    "unavailable": 502,
    "bad_request": 400,
    # Not 401 or 404: the app's own key and request are fine, ours are not.
    "rejected": 502,
}


def from_provider_error(exc: ProviderError) -> ApiError:
    # A provider's "bad request" text can quote the prompt, which must not be logged.
    detail = "(sent to the client)" if exc.kind == "bad_request" else exc.detail
    log.warning("provider_error", provider=exc.provider, kind=exc.kind, detail=detail)
    error_type = {
        "rate_limited": "rate_limit_error",
        "bad_request": "invalid_request_error",
    }.get(exc.kind, "provider_error")
    return ApiError(
        _STATUS[exc.kind],
        exc.message,
        error_type,
        code=f"provider_{exc.kind}",
        headers={"Retry-After": exc.retry_after} if exc.retry_after else None,
    )


def record_failure(
    record: RequestRecord, exc: BaseException, *, already_sent: int | None = None
) -> None:
    """Log how a request failed. `already_sent` is the status, if a stream had started."""
    match exc:
        case ProviderError():
            status = already_sent or _STATUS[exc.kind]
            record.finish("error", status, f"provider_{exc.kind}", refused=exc.refused)
        case ModelNotFoundError():
            record.finish("error", 404, "model_not_found")
        case ClientDisconnectedError() | asyncio.CancelledError():
            record.finish("cancelled", already_sent or 499)
        case _:
            record.finish("error", already_sent or 500, "internal_error")


def request_info(request: Request) -> RequestInfo:
    state = request.state
    return RequestInfo(state.request_id, state.started_at, state.started)


async def _api_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, ApiError)  # noqa: S101
    return exc.response()


async def _provider_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, ProviderError)  # noqa: S101
    return from_provider_error(exc).response()


async def _model_not_found(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, ModelNotFoundError)  # noqa: S101
    message = f"Model {exc.model[:100]!r} does not exist. See GET /v1/models."
    return ApiError(
        404, message, "invalid_request_error", code="model_not_found", param="model"
    ).response()


async def _invalid_request(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Only with a valid key. Anyone can send nonsense, and must not be able to fill the table.
    key = getattr(request.state, "api_key", None)
    if key is not None:
        body = exc.body if isinstance(exc.body, dict) else {}
        RequestRecord(
            request.app.state.log_writer,
            key,
            request_info(request),
            str(body.get("model", "")),
            streamed=body.get("stream") is True,
        ).finish("error", 400, "invalid_request")
    first = exc.errors()[0]
    # Drop the leading "body". Never include the input itself: it is the user's prompt.
    param = ".".join(str(part) for part in first["loc"][1:]) or None
    return ApiError(
        400, f"Invalid request: {first['msg']}", "invalid_request_error", param=param
    ).response()


async def _http_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)  # noqa: S101
    return ApiError(
        exc.status_code, str(exc.detail), "invalid_request_error", headers=exc.headers
    ).response()


async def _client_disconnected(_: Request, __: Exception) -> Response:
    # Nobody receives this. 499 is nginx's code for it, and makes our request log clear.
    return Response(status_code=499)


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(ProviderError, _provider_error)
    app.add_exception_handler(ModelNotFoundError, _model_not_found)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(ClientDisconnectedError, _client_disconnected)
