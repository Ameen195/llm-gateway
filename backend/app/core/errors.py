"""One error format for the whole API: OpenAI's, so its SDKs raise the right exceptions."""

from collections.abc import Mapping

from starlette.responses import JSONResponse


class ClientDisconnectedError(Exception):
    """The client left before a response had started."""


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        error_type: str,
        *,
        code: str | None = None,
        param: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.headers = headers
        self.body = {
            "error": {"message": message, "type": error_type, "param": param, "code": code}
        }

    def response(self) -> JSONResponse:
        return JSONResponse(self.body, status_code=self.status, headers=self.headers)
