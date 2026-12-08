"""Response envelopes for the REST API (master specification, section 9.10).

Success: ``{"data": ...}``. Endpoints opt in explicitly; there is no middleware
that rewrites responses::

    @router.get("/things/{thing_id}", response_model=DataResponse[ThingRead])
    def read_thing(...) -> DataResponse[ThingRead]:
        return DataResponse(data=ThingRead.model_validate(thing))

Error: ``{"error": {"code": "...", "message": "..."}}``, produced centrally by
the handlers in :mod:`app.core.errors`. :class:`ErrorResponse` describes that
shape for OpenAPI documentation.

The health endpoint is a liveness probe and intentionally keeps its own
``{"status": "ok"}`` body.
"""

from typing import Any

from pydantic import BaseModel


class DataResponse[T](BaseModel):
    """Successful response: the payload under a single ``data`` key."""

    data: T


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """Error response: a stable machine-readable code and a human message."""

    error: ErrorBody


# OpenAPI descriptions for the statuses routes document. Documentation only: it
# has no effect on the errors actually returned (see ``app.core.errors``).
_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: "Bad request",
    401: "Missing, invalid or expired credentials, or inactive account",
    403: "Not allowed to access this resource",
    404: "Resource not found",
    409: "Conflict with the current state of the resource",
    422: "Request validation failed",
    500: "Unexpected server error",
}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """Build a ``responses=`` mapping documenting the error envelope.

    Usage::

        @router.get("/things/{id}", responses=error_responses(401, 404))

    Each listed status is described as an :class:`ErrorResponse`. A documented 422
    replaces FastAPI's default validation-error schema for that route. Every call
    returns fresh dictionaries, so routes never share mutable state.
    """
    unsupported = sorted(set(status_codes) - _ERROR_DESCRIPTIONS.keys())
    if unsupported:
        raise ValueError(f"No error documentation for status code(s) {unsupported}")
    return {
        code: {"model": ErrorResponse, "description": _ERROR_DESCRIPTIONS[code]}
        for code in status_codes
    }
