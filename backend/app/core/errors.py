"""Centralised API error handling.

Every error leaves the API as ``{"error": {"code": ..., "message": ...}}`` (master
specification, section 9.10) with the original HTTP status code.

Nothing here echoes internals: validation errors do not repeat the submitted
values, and unexpected exceptions return a fixed message, so database errors,
stack traces and secrets never reach the client. (The exception is re-raised by
Starlette after the response is sent, so the server still logs it.)

Application code raises :class:`ApiError` for errors with a specific, stable
code (e.g. ``EMAIL_ALREADY_REGISTERED``). A plain ``HTTPException``, including
the ones Starlette raises for unknown routes or disallowed methods, is mapped to
a generic code from its status.
"""

from http import HTTPStatus

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.schemas.response import ErrorBody, ErrorResponse

VALIDATION_ERROR_CODE = "VALIDATION_ERROR"
VALIDATION_ERROR_MESSAGE = "Request validation failed."
INTERNAL_ERROR_CODE = "INTERNAL_SERVER_ERROR"
INTERNAL_ERROR_MESSAGE = "An unexpected error occurred."

# Generic codes for HTTPExceptions that do not carry their own.
_STATUS_CODES: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_422_UNPROCESSABLE_CONTENT: VALIDATION_ERROR_CODE,
    status.HTTP_429_TOO_MANY_REQUESTS: "TOO_MANY_REQUESTS",
    status.HTTP_500_INTERNAL_SERVER_ERROR: INTERNAL_ERROR_CODE,
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
}
_NO_BODY_STATUSES = frozenset(
    {status.HTTP_204_NO_CONTENT, status.HTTP_304_NOT_MODIFIED}
)


class ApiError(StarletteHTTPException):
    """An HTTP error with a specific, stable ``code`` and client-safe ``message``.

    For a 5xx status the message is never sent to the client (the code, status and
    headers are); it is only for server-side use.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=message, headers=headers)
        self.code = code


def _error_response(
    status_code: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status_code, headers=headers)


def _default_code(status_code: int) -> str:
    if status_code in _STATUS_CODES:
        return _STATUS_CODES[status_code]
    return "CLIENT_ERROR" if status_code < 500 else "SERVER_ERROR"


def _status_phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Error"


async def http_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    headers = exc.headers  # e.g. WWW-Authenticate, Allow: preserved as raised
    if exc.status_code in _NO_BODY_STATUSES:
        return Response(status_code=exc.status_code, headers=headers)

    code = exc.code if isinstance(exc, ApiError) else _default_code(exc.status_code)
    # Only a plain string detail (an ApiError's message is one) is treated as
    # client-safe text, and never for 5xx errors, whose message may describe
    # internals: those get the standard HTTP phrase. The code is kept either way.
    message = (
        exc.detail
        if isinstance(exc.detail, str) and exc.status_code < 500
        else _status_phrase(exc.status_code)
    )
    return _error_response(exc.status_code, code, message, headers)


async def validation_exception_handler(request: Request, exc: Exception) -> Response:
    # exc.errors() is deliberately not used: it includes the submitted input.
    return _error_response(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        VALIDATION_ERROR_CODE,
        VALIDATION_ERROR_MESSAGE,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> Response:
    return _error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        INTERNAL_ERROR_CODE,
        INTERNAL_ERROR_MESSAGE,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Install the three handlers on ``app``."""
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
