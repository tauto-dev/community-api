"""The error envelope every API renders ``HTTPException`` in.

The frontend reads ``message`` and ``error`` as strings. A structured detail
(e.g. the retryable run-capacity 503, or the 429 rate limit) keeps its full
payload under ``detail`` and has its human text lifted into ``message``;
passing the dict itself through made the frontend crash on string methods.
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from shared.observability.logging import get_logger

logger = get_logger(__name__)

_FALLBACK = "Request failed"


def http_exception_response(exc: StarletteHTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message") or detail.get("error") or _FALLBACK)
        content = {
            "error": str(detail.get("code") or message),
            "message": message,
            "detail": detail,
        }
    else:
        content = {"error": detail, "message": detail}
    # Headers carry meaning too: Retry-After on 429/503, rate-limit counters.
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


def _validation_message(errors: list[dict]) -> str:
    """One readable line for the first failing field, e.g. ``limit: Input should be..."``."""
    if not errors:
        return "Request validation failed"
    first = errors[0]
    loc = [str(part) for part in first.get("loc", ())]
    field = ".".join(loc[1:]) or (loc[0] if loc else "request")
    return f"{field}: {first.get('msg', 'invalid value')}"


def install_error_handlers(app: FastAPI) -> None:
    """Register the envelope on *app*: HTTP errors, validation errors, 404, 500.

    Starlette picks a handler registered for a status code before one
    registered for the exception class. So the 404 and 500 handlers below must
    hand an ``HTTPException`` back to the envelope themselves; left generic,
    they replaced every specific message ("Run not found") with a stock one.
    """

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException):
        return http_exception_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errors = jsonable_encoder(exc.errors())
        return JSONResponse(
            status_code=422,
            content={
                "error": "Validation failed",
                "message": _validation_message(errors),
                # FastAPI's own list, unchanged, for callers that want every field.
                "detail": errors,
            },
        )

    @app.exception_handler(404)
    async def _not_found(request: Request, exc: Exception):
        # "Not Found" is the router's default for an unknown path.
        if isinstance(exc, StarletteHTTPException) and exc.detail != "Not Found":
            return http_exception_response(exc)
        body = {"error": "Resource not found", "message": "Resource not found"}
        return JSONResponse(status_code=404, content=body)

    @app.exception_handler(500)
    async def _internal(request: Request, exc: Exception):
        if isinstance(exc, StarletteHTTPException):
            return http_exception_response(exc)
        logger.error("app.internal_server_error", error=exc)
        body = {"error": "Internal server error", "message": "Internal server error"}
        return JSONResponse(status_code=500, content=body)
