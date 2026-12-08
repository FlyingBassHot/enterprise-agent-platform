from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """Base class for expected application failures."""

    status_code = 400
    code = "application_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.details = details


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class ValidationError(AppError):
    status_code = 422
    code = "validation_error"


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "permission_denied"


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "payload_too_large"


class ProviderFailureKind(StrEnum):
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota"
    PROVIDER_INTERNAL = "provider_internal"
    TRANSPORT = "transport"
    INCOMPLETE_STREAM = "incomplete_stream"
    TIMEOUT = "timeout"
    CONTEXT_OVERFLOW = "context_overflow"
    INVALID_REQUEST = "invalid_request"
    CONTENT_FILTER = "content_filter"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    kind: ProviderFailureKind
    retryable: bool
    http_status: int | None = None
    retry_after_ms: int | None = None
    operation: str | None = None
    classification: str | None = None


class ModelError(AppError):
    status_code = 502
    code = "model_error"

    def __init__(
        self,
        message: str,
        *,
        failure: ProviderFailure | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)
        self.failure = failure


class ToolError(AppError):
    status_code = 502
    code = "tool_error"


class ExecutionError(AppError):
    status_code = 409
    code = "execution_error"


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


def _payload(request: Request, code: str, message: str, details: Any = None) -> dict[str, Any]:
    return ErrorBody(code=code, message=message, details=details).model_dump()


def _serializable_errors(errors: Any) -> list[dict[str, Any]]:
    """Pydantic embeds the original exception in ``ctx``; JSON cannot encode it."""

    cleaned: list[dict[str, Any]] = []
    for item in errors or []:
        entry = dict(item) if isinstance(item, dict) else {"message": str(item)}
        context = entry.get("ctx")
        if isinstance(context, dict):
            entry["ctx"] = {
                key: str(value) if isinstance(value, BaseException) else value
                for key, value in context.items()
            }
        cleaned.append(entry)
    return cleaned


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(request, exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_payload(
                request,
                "validation_error",
                "Request validation failed",
                _serializable_errors(exc.errors()),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "unauthenticated", 403: "permission_denied", 404: "not_found"}.get(
            exc.status_code, "http_error"
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(request, code, str(exc.detail)),
        )
