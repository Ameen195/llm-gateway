"""Turns every exception a request can end with into an OpenAI-style error response."""

import asyncio
import math
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import Response

from app.core.database import DatabaseUnavailableError
from app.core.errors import ApiError, ClientDisconnectedError
from app.providers.base import ErrorKind, ProviderError
from app.services.budget import (
    BudgetExceededError,
    InvalidLimitError,
    PriceUnknownError,
    UnpricedOptionError,
    seconds_until_next_month,
)
from app.services.request_log import RequestInfo, RequestRecord
from app.services.router import CircuitOpenError, ModelNotFoundError
from app.services.shared_calls import SlowReaderError

_STATUS: dict[ErrorKind, int] = {
    "rate_limited": 429,
    "timeout": 504,
    "unavailable": 502,
    "bad_request": 400,
    # Not 401 or 404: the app's own key and request are fine, ours are not.
    "rejected": 502,
}

# OpenAI's SDKs retry 429 and 5xx twice by default, and obey this header. We have already retried,
# so without it one request could turn into three times as many provider calls.
_DO_NOT_RETRY = {"x-should-retry": "false"}


def to_api_error(exc: BaseException) -> ApiError | None:
    """The response for an expected problem. None for anything unexpected."""
    match exc:
        case ApiError():
            return exc
        case ProviderError():
            error_type = {
                "rate_limited": "rate_limit_error",
                "bad_request": "invalid_request_error",
            }.get(exc.kind, "provider_error")
            retry_after = {"Retry-After": exc.retry_after} if exc.retry_after else {}
            return ApiError(
                _STATUS[exc.kind],
                exc.message,
                error_type,
                code=f"provider_{exc.kind}",
                headers={**retry_after, **_DO_NOT_RETRY},
            )
        case ModelNotFoundError():
            return ApiError(
                404,
                f"Model {exc.model[:100]!r} does not exist. See GET /v1/models.",
                "invalid_request_error",
                code="model_not_found",
                param="model",
            )
        case CircuitOpenError():
            # Nothing was called, so the SDK may retry. It waits as long as we ask.
            return ApiError(
                503,
                f"{exc.model} keeps failing, so it is not being called for a moment.",
                "provider_error",
                code="circuit_open",
                headers={"Retry-After": str(max(1, math.ceil(exc.retry_after)))},
            )
        case BudgetExceededError():
            return ApiError(
                429,
                f"This request could cost up to ${exc.needed:.6f} more, which does not fit in what"
                f" is left of the project's monthly budget of ${exc.budget:.2f}. Lower max_tokens,"
                " or wait until next month.",
                "rate_limit_error",
                code="budget_exceeded",
                headers={
                    "Retry-After": str(seconds_until_next_month(datetime.now(UTC))),
                    **_DO_NOT_RETRY,
                },
            )
        case PriceUnknownError():
            return ApiError(
                400,
                f"{exc.model} has no known price, so it cannot be used by a project with a budget.",
                "invalid_request_error",
                code="price_unknown",
                param="model",
            )
        case InvalidLimitError():
            return ApiError(
                400,
                f"Invalid request: {exc.param} must be a whole number above 0.",
                "invalid_request_error",
                code="invalid_request",
                param=exc.param,
            )
        case SlowReaderError():
            return ApiError(
                408,
                "This connection read the stream too slowly, so it was closed.",
                "invalid_request_error",
                code="client_too_slow",
            )
        case UnpricedOptionError():
            return ApiError(
                400,
                exc.message,
                "invalid_request_error",
                code="unpriced_option",
                param=exc.param,
            )
        case DatabaseUnavailableError():
            return ApiError(
                503,
                "The gateway cannot check API keys and budgets right now. Try again shortly.",
                "server_error",
                code="database_unavailable",
                headers={"Retry-After": "5"},
            )
    return None


def record_failure(
    record: RequestRecord, exc: BaseException, *, already_sent: int | None = None
) -> None:
    """Log how a request failed. `already_sent` is the status, if a stream had started."""
    if isinstance(exc, ClientDisconnectedError | asyncio.CancelledError):
        record.finish("cancelled", already_sent or 499)
        return
    error = to_api_error(exc)
    status, code = (error.status, error.code) if error else (500, "internal_error")
    refused = isinstance(exc, ProviderError) and exc.refused
    record.finish(
        "error",
        already_sent or status,
        code,
        refused=refused,
        # Until next month, every request of this project ends the same way. An app that keeps
        # trying must not fill the table with copies of one fact.
        repetitive=isinstance(exc, BudgetExceededError),
    )


def request_info(request: Request) -> RequestInfo:
    state = request.state
    return RequestInfo(state.request_id, state.started_at, state.started)


async def _expected_error(_: Request, exc: Exception) -> Response:
    error = to_api_error(exc)
    assert error is not None  # noqa: S101
    return error.response()


async def _invalid_request(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Only with a valid key. Anyone can send nonsense, and must not be able to fill the table.
    key = getattr(request.state, "api_key", None)
    if key is not None and request.url.path == "/v1/chat/completions":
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
    for expected in (
        ApiError,
        ProviderError,
        ModelNotFoundError,
        CircuitOpenError,
        BudgetExceededError,
        PriceUnknownError,
        InvalidLimitError,
        UnpricedOptionError,
        SlowReaderError,
        DatabaseUnavailableError,
    ):
        app.add_exception_handler(expected, _expected_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(ClientDisconnectedError, _client_disconnected)
