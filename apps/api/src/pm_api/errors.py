"""The single error shape (spec section 4) and the handlers that produce it.

{"error": {"code": "quota_exceeded", "message": "...", "request_id": "..."}}
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from pmcloud.logging import request_id_var

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-Id"

STATUS_BY_CODE: dict[str, int] = {
    "unauthorized": 401,
    "plan_required": 402,
    "forbidden": 403,
    "not_found": 404,
    "validation_error": 422,
    "quota_exceeded": 429,
    "rate_limited": 429,
    "internal_error": 500,
}

# Statuses raised by the framework itself (unknown route, wrong method, ...).
_CODE_BY_STATUS: dict[int, str] = {401: "unauthorized", 403: "forbidden", 404: "not_found"}


class ApiError(Exception):
    """An error with a code from the spec. ``status`` overrides the default mapping."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status or STATUS_BY_CODE[code]
        self.headers = headers or {}


def error_body(code: str, message: str, request_id: str | None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "request_id": request_id}}


def error_response(
    code: str, message: str, status: int, headers: dict[str, str] | None = None
) -> JSONResponse:
    request_id = request_id_var.get()
    all_headers = dict(headers or {})
    if request_id:
        all_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(error_body(code, message, request_id), status, headers=all_headers)


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors()[:5]:
        location = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{location}: {err.get('msg', 'invalid')}")
    extra = len(exc.errors()) - len(parts)
    return "; ".join(parts) + (f"; and {extra} more" if extra > 0 else "")


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.code, exc.message, exc.status, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response("validation_error", _validation_message(exc), 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code >= 500:
            code = "internal_error"
        else:
            code = _CODE_BY_STATUS.get(exc.status_code, "validation_error")
        return error_response(code, str(exc.detail), exc.status_code, dict(exc.headers or {}))
