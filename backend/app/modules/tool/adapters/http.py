from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.modules.tool.exceptions import (
    ToolDefinitionError,
    ToolExecutionError,
    ToolTimeoutError,
)

ENV_REF_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
MAX_ERROR_BODY = 500


def resolve_env_refs(template: str) -> str:
    """Substitute ``${NAME}`` references; missing variables fail closed."""

    def _replace(match: re.Match[str]) -> str:
        from app.core.config import get_settings

        name = match.group(1)
        prefix = get_settings().tool_secret_env_prefix
        if not name.startswith(prefix):
            raise ToolExecutionError(
                f"环境变量引用 {name} 不被允许；请使用 {prefix} 前缀"
            )
        value = os.environ.get(name)
        if value is None:
            raise ToolExecutionError(f"环境变量 {name} 未配置")
        return value

    return ENV_REF_PATTERN.sub(_replace, template)


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _resolved_headers(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise ToolDefinitionError("HTTP 工具配置的 headers 必须是对象")
    headers: dict[str, str] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ToolDefinitionError("HTTP 工具配置的 headers 必须是字符串到字符串的映射")
        headers[name] = resolve_env_refs(value)
    return headers


def _target(config: Mapping[str, Any], arguments: Mapping[str, Any]) -> tuple[str, str, dict, dict]:
    method = str(config.get("method", "GET")).upper()
    if method not in ALLOWED_METHODS:
        raise ToolDefinitionError(f"不支持的 HTTP 方法：{method}")
    url = config.get("url")
    if not isinstance(url, str):
        raise ToolDefinitionError("HTTP 工具配置需要 url")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ToolDefinitionError("HTTP 工具 url 必须是绝对的 http(s) URL")
    if parts.username or parts.password:
        raise ToolDefinitionError("HTTP 工具 url 不能嵌入凭据")

    raw_query = config.get("query") or {}
    if not isinstance(raw_query, Mapping):
        raise ToolDefinitionError("HTTP 工具配置的 query 必须是对象")
    query = {str(key): _stringify(value) for key, value in raw_query.items()}

    if method in {"GET", "DELETE"}:
        query.update({str(key): _stringify(value) for key, value in arguments.items()})
    body_mode = str(config.get("body_mode", "json"))
    if method not in {"GET", "DELETE"} and body_mode not in {"json", "form"}:
        raise ToolDefinitionError(f"不支持的 body_mode：{body_mode}")
    return method, url, query, arguments


async def execute_http_tool(
    config: Mapping[str, Any],
    arguments: Mapping[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_seconds: float = 30.0,
) -> Any:
    method, url, query, body = _target(config, arguments)
    headers = _resolved_headers(config.get("headers") or {})
    body_mode = str(config.get("body_mode", "json"))

    request_kwargs: dict[str, Any] = {"params": query or None, "headers": headers}
    if method not in {"GET", "DELETE"}:
        if body_mode == "form":
            request_kwargs["data"] = {
                str(key): _stringify(value) for key, value in body.items()
            }
        else:
            request_kwargs["json"] = dict(body)

    try:
        async with httpx.AsyncClient(
            transport=transport,
            timeout=timeout_seconds,
            follow_redirects=False,
        ) as client:
            response = await client.request(method, url, **request_kwargs)
    except httpx.TimeoutException as exc:
        raise ToolTimeoutError(
            f"HTTP 工具在 {timeout_seconds} 秒后超时"
        ) from exc
    except httpx.HTTPError as exc:
        raise ToolExecutionError(
            f"HTTP 请求失败：{type(exc).__name__}: {exc}"
        ) from exc

    if not response.is_success:
        snippet = response.text[:MAX_ERROR_BODY]
        raise ToolExecutionError(f"工具端点返回 HTTP {response.status_code}：{snippet}")

    content_type = response.headers.get("content-type", "").lower()
    if "json" in content_type:
        try:
            return response.json()
        except ValueError:
            return response.text
    return response.text
