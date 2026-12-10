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


_VALIDATION_MESSAGES = {
    "missing": "为必填项",
    "string_too_short": "长度不足",
    "string_too_long": "长度超出限制",
    "string_type": "必须为字符串",
    "int_parsing": "必须为整数",
    "int_type": "必须为整数",
    "float_parsing": "必须为数字",
    "float_type": "必须为数字",
    "bool_parsing": "必须为布尔值",
    "bool_type": "必须为布尔值",
    "list_type": "必须为数组",
    "dict_type": "必须为对象",
    "json_invalid": "JSON 格式无效",
    "value_error": "取值无效",
    "enum": "取值不在允许范围内",
    "greater_than": "必须大于下限",
    "greater_than_equal": "必须大于或等于下限",
    "less_than": "必须小于上限",
    "less_than_equal": "必须小于或等于上限",
    "string_pattern_mismatch": "格式不匹配",
    "datetime_parsing": "日期时间格式无效",
    "date_parsing": "日期格式无效",
    "url_parsing": "URL 格式无效",
}

_HTTP_MESSAGES = {
    400: "请求无效",
    401: "未登录或登录已过期",
    403: "没有权限执行该操作",
    404: "请求的资源不存在",
    405: "请求方法不被允许",
    408: "请求超时",
    409: "当前状态不允许该操作",
    413: "请求内容过大",
    415: "不支持的媒体类型",
    422: "请求参数校验失败",
    429: "请求过于频繁，请稍后重试",
    500: "服务器内部错误",
    502: "后端服务不可用，请稍后重试",
    503: "服务暂不可用，请稍后重试",
    504: "后端响应超时，请稍后重试",
}


def _payload(request: Request, code: str, message: str, details: Any = None) -> dict[str, Any]:
    return ErrorBody(code=code, message=message, details=details).model_dump()


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def pydantic_error_reason(item: dict[str, Any]) -> str:
    raw = str(item.get("msg") or "")
    context = item.get("ctx")
    if isinstance(context, dict):
        error = context.get("error")
        if isinstance(error, BaseException):
            error = str(error)
        if isinstance(error, str) and _has_cjk(error):
            raw = error
    if _has_cjk(raw):
        return raw.split(", ", 1)[1] if raw.startswith("Value error, ") else raw
    return _VALIDATION_MESSAGES.get(str(item.get("type") or ""), "参数无效")


def _validation_message(item: dict[str, Any]) -> str:
    reason = pydantic_error_reason(item)
    location = item.get("loc") or []
    field = ".".join(str(part) for part in location) if location else ""
    return f"字段 {field}：{reason}" if field else reason


def _serializable_errors(errors: Any) -> list[dict[str, Any]]:
    """Pydantic embeds the original exception in ``ctx``; JSON cannot encode it."""

    cleaned: list[dict[str, Any]] = []
    for item in errors or []:
        entry = dict(item) if isinstance(item, dict) else {"message": str(item)}
        entry["msg"] = _validation_message(entry)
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
                "请求参数校验失败",
                _serializable_errors(exc.errors()),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "unauthenticated", 403: "permission_denied", 404: "not_found"}.get(
            exc.status_code, "http_error"
        )
        detail = exc.detail
        message = (
            detail
            if isinstance(detail, str) and any("\u4e00" <= ch <= "\u9fff" for ch in detail)
            else _HTTP_MESSAGES.get(exc.status_code, "请求失败")
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(request, code, message),
        )
