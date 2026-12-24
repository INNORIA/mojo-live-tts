"""Unified API errors and exception handlers."""

from __future__ import annotations

import contextlib
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("mojo.errors")


class APIError(Exception):
    """An error that renders as the unified JSON error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        type: str = "invalid_request_error",
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.type = type
        self.param = param
        self.headers = headers or {}


def error_payload(
    request: Request,
    code: str,
    message: str,
    type_: str = "invalid_request_error",
    param: str | None = None,
) -> dict[str, Any]:
    request_id = getattr(request.state, "request_id", None) or "req_unknown"
    return {
        "error": {
            "code": code,
            "message": message,
            "type": type_,
            "param": param,
            "request_id": request_id,
        }
    }


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    type_: str = "invalid_request_error",
    param: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=error_payload(request, code, message, type_, param),
        headers=headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(APIError)
    async def _api_error(request: Request, exc: APIError) -> JSONResponse:
        return error_response(
            request,
            exc.status_code,
            exc.code,
            exc.message,
            type_=exc.type,
            param=exc.param,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = [str(part) for part in first.get("loc", []) if part not in ("body", "query", "path", "header")]
        param = ".".join(loc) or None
        msg = first.get("msg") or "Invalid request"
        detail = f"Invalid value for '{param}': {msg}" if param else f"Invalid request: {msg}"
        return error_response(
            request,
            422,
            "invalid_request",
            detail,
            type_="invalid_request_error",
            param=param,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code_map = {
            400: ("bad_request", "invalid_request_error"),
            401: ("unauthenticated", "authentication_error"),
            403: ("forbidden", "permission_error"),
            404: ("not_found", "not_found_error"),
            405: ("method_not_allowed", "invalid_request_error"),
            409: ("conflict", "invalid_request_error"),
            410: ("gone", "invalid_request_error"),
            413: ("payload_too_large", "invalid_request_error"),
            422: ("invalid_request", "invalid_request_error"),
            429: ("rate_limit_exceeded", "rate_limit_error"),
        }
        code, type_ = code_map.get(exc.status_code, ("http_error", "api_error"))
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        headers = dict(exc.headers or {})
        return error_response(request, exc.status_code, code, detail, type_=type_, headers=headers)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        if not request_id:
            import secrets as _secrets

            request_id = "req_" + _secrets.token_hex(8)
            with contextlib.suppress(Exception):
                request.state.request_id = request_id
        logger.exception("Unhandled error on %s %s [%s]", request.method, request.url.path, request_id)
        return error_response(
            request,
            500,
            "internal_error",
            "An unexpected error occurred. Contact the administrator with the request id.",
            type_="api_error",
            headers={"X-Request-Id": request_id},
        )
