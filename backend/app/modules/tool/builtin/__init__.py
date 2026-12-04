"""Platform-owned baseline tools shared by every Agent.

These are not domain capabilities: they are the minimum an Agent needs to be
useful out of the box (know the time, see an uploaded artifact, reach an
allowlisted service). Handlers are code; the API can never install one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.contracts import AgentSnapshot, ToolDescriptor
from app.core.plan import PLAN_STATUSES, PLAN_TOOL_NAME
from app.modules.tool.builtin.artifacts import read_artifact_tool
from app.modules.tool.builtin.browser import browser_tool
from app.modules.tool.builtin.calculator import calculator_tool
from app.modules.tool.builtin.http import http_request_tool
from app.modules.tool.builtin.plan import update_plan_tool
from app.modules.tool.builtin.sandbox import run_code_tool
from app.modules.tool.builtin.search import web_search_tool
from app.modules.tool.builtin.time import current_time_tool
from app.modules.tool.builtin.tool_search import search_tools_tool
from app.modules.tool.builtin.web_fetch import web_fetch_tool

TOOL_NAMES = (
    "platform_current_time",
    PLAN_TOOL_NAME,
    "platform_read_artifact",
    "platform_http_request",
    "platform_calculator",
    "platform_run_code",
    "platform_web_search",
    "platform_web_fetch",
    "platform_browser",
    "platform_search_tools",
)

SEARCH_TOOL_NAME = "platform_search_tools"

# L1 baseline: code-owned capabilities every Agent gets unless the platform
# disables the descriptor. Time is deliberately absent: it is L0 context.
BASELINE_TOOL_NAMES = (
    PLAN_TOOL_NAME,
    "platform_read_artifact",
    "platform_http_request",
    "platform_web_search",
    "platform_web_fetch",
    "platform_browser",
    "platform_calculator",
    "platform_run_code",
    SEARCH_TOOL_NAME,
)

_CALLABLE = Callable[[dict[str, Any], Any], Awaitable[Any]]

_CURRENT_TIME_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "timezone": {"type": "string"},
        "iso8601": {"type": "string"},
        "date": {"type": "string"},
        "weekday": {"type": "string"},
        "utc_offset": {"type": "string"},
        "epoch_seconds": {"type": "integer"},
    },
    "required": ["timezone", "iso8601", "date", "weekday", "utc_offset", "epoch_seconds"],
}

_READ_ARTIFACT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "artifact_id": {"type": "string"},
        "filename": {"type": "string"},
        "content_type": {"type": "string"},
        "size": {"type": "integer"},
        "content": {"type": ["string", "null"]},
        "truncated": {"type": "boolean"},
        "total_chars": {"type": "integer"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "text": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "metadata": {"type": "object"},
                },
                "required": ["index", "text", "truncated", "metadata"],
            },
        },
        "metadata": {"type": "object"},
        "note": {"type": "string"},
    },
    "required": [
        "artifact_id",
        "filename",
        "size",
        "content",
        "truncated",
        "total_chars",
        "sections",
        "metadata",
    ],
}

_HTTP_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "url": {"type": "string"},
        "content_type": {"type": "string"},
        "location": {"type": "string"},
        "text": {"type": "string"},
        "truncated": {"type": "boolean"},
    },
    "required": ["status", "url", "content_type", "location", "text", "truncated"],
}

_CALCULATOR_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "expression": {"type": "string"},
        "result": {"type": ["number", "integer"]},
    },
    "required": ["expression", "result"],
}

_RUN_CODE_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "stdout": {"type": "string"},
        "stderr": {"type": "string"},
        "exit_code": {"type": "integer"},
        "duration_ms": {"type": "integer"},
        "timed_out": {"type": "boolean"},
        "truncated": {"type": "boolean"},
    },
    "required": [
        "stdout",
        "stderr",
        "exit_code",
        "duration_ms",
        "timed_out",
        "truncated",
    ],
}

_SEARCH_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "count": {"type": "integer"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "snippet": {"type": "string"},
                },
                "required": ["title", "url", "snippet"],
            },
        },
    },
    "required": ["query", "count", "results"],
}

_WEB_FETCH_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "final_url": {"type": "string"},
        "title": {"type": "string"},
        "content_type": {"type": "string"},
        "text": {"type": "string"},
        "links": {"type": "array", "items": {"type": "string"}},
        "truncated": {"type": "boolean"},
    },
    "required": [
        "url",
        "final_url",
        "title",
        "content_type",
        "text",
        "links",
        "truncated",
    ],
}

_BROWSER_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "final_url": {"type": "string"},
        "title": {"type": "string"},
        "text": {"type": "string"},
        "truncated": {"type": "boolean"},
        "total_chars": {"type": "integer"},
        "action_errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "type": {"type": "string"},
                    "error": {"type": "string"},
                },
                "required": ["index", "type", "error"],
            },
        },
    },
    "required": [
        "url",
        "final_url",
        "title",
        "text",
        "truncated",
        "total_chars",
        "action_errors",
    ],
}

_SEARCH_TOOLS_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "count": {"type": "integer"},
        "tools": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "display_name": {"type": "string"},
                    "description": {"type": "string"},
                    "risk_level": {"type": "string"},
                    "source_type": {"type": "string"},
                },
                "required": [
                    "name",
                    "display_name",
                    "description",
                    "risk_level",
                    "source_type",
                ],
            },
        },
    },
    "required": ["query", "count", "tools"],
}


class _ToolRegistry(Protocol):
    def register(self, descriptor: ToolDescriptor, handler: _CALLABLE) -> None: ...

    def unregister(self, name: str) -> None: ...

    def __contains__(self, name: object) -> bool: ...


def build_descriptors() -> list[ToolDescriptor]:
    return [
        ToolDescriptor(
            name="platform_current_time",
            description=(
                "返回平台当前时间。模型自身无法获知真实时间，需要日期、星期或时间戳时"
                "必须调用本工具。支持 IANA 时区（例如 Asia/Shanghai），默认 UTC。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "tz": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "IANA 时区名，例如 Asia/Shanghai；默认 UTC",
                    }
                },
                "additionalProperties": False,
            },
            output_schema=_CURRENT_TIME_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=10,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name=PLAN_TOOL_NAME,
            description=(
                "维护本次任务的计划清单（待办列表）。任务超过一步时，先调用本工具列出步骤；"
                "开始某步前标为 in_progress，只有确认结果后才标为 done，阻塞时标为 blocked。"
                "计划会每轮重新注入，修改方法变化时同步更新。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "maxLength": 40},
                                "title": {"type": "string", "minLength": 1, "maxLength": 200},
                                "status": {"type": "string", "enum": list(PLAN_STATUSES)},
                            },
                            "required": ["id", "title", "status"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["plan"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "title": {"type": "string"},
                                "status": {"type": "string"},
                            },
                            "required": ["id", "title", "status"],
                        },
                    },
                    "count": {"type": "integer"},
                },
                "required": ["plan", "count"],
            },
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=10,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_read_artifact",
            description=(
                "读取用户上传的附件内容。文本类附件（txt/md/csv 等）返回正文摘录；"
                "PDF 与 Office 文档（doc/docx/xls/xlsx/ppt/pptx/odt/ods/odp/rtf 等）"
                "解析为正文，并返回按页/表/幻灯片/章节划分的 sections 与 metadata，"
                "正文受 max_chars 限制；不支持的二进制附件只返回元数据。"
                "只能读取当前用户有权访问的附件。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "description": "附件 ID，来自用户上传记录",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 20000,
                        "default": 8000,
                        "description": "返回正文的最大字符数；sections 内文本合计同样受限",
                    },
                },
                "required": ["artifact_id"],
                "additionalProperties": False,
            },
            output_schema=_READ_ARTIFACT_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=30,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_http_request",
            description=(
                "向管理员白名单内的 HTTPS/HTTP 服务发起 GET 或 POST 请求，用于查询"
                "外部系统数据。白名单为空时禁止出网；内网与保留地址一律拒绝；"
                "不自动跟随重定向。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["GET", "POST"],
                        "default": "GET",
                    },
                    "url": {"type": "string", "minLength": 1, "maxLength": 2048},
                    "headers": {
                        "type": "object",
                        "maxProperties": 20,
                        "additionalProperties": {"type": "string", "maxLength": 1024},
                    },
                    "json": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": "POST 请求体（JSON 对象）",
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 30,
                        "default": 20,
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema=_HTTP_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="medium",
            timeout_seconds=40,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_calculator",
            description=(
                "执行确定性的算术计算。支持数字、括号以及 + - * / // % ** 运算符；"
                "不接受变量、函数或代码。需要精确计算时使用本工具。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 256,
                        "description": "算术表达式，例如 (1200 * 3) / 7",
                    }
                },
                "required": ["expression"],
                "additionalProperties": False,
            },
            output_schema=_CALCULATOR_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=5,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_run_code",
            description=(
                "在平台 Docker 沙箱中运行 Python（或已配置的 Node.js）代码，"
                "返回 stdout、stderr 与退出码。容器无网络、只读根文件系统、非 root、"
                "丢弃全部 capabilities，并受内存/CPU/进程数与超时限制；代码不会在"
                "宿主机执行。Docker 或镜像不可用时会直接报错，不回退到宿主机。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 100_000,
                        "description": "要执行的完整代码",
                    },
                    "language": {
                        "type": "string",
                        "enum": ["python", "javascript"],
                        "default": "python",
                        "description": "默认 python；javascript 需要配置 APP_SANDBOX_NODE_IMAGE",
                    },
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "description": "宿主侧超时；实际值不超过 APP_SANDBOX_TIMEOUT_SECONDS",
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
            output_schema=_RUN_CODE_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="high",
            timeout_seconds=60,
            permission_scope=[],
            requires_approval=False,
            enabled=get_settings().sandbox_enabled,
        ),
        ToolDescriptor(
            name="platform_web_search",
            description=(
                "通过平台配置的搜索服务检索网页，返回标题、链接和摘要。"
                "需要最新信息或外部资料时使用；没有搜索结果或服务未配置时如实说明。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                        "description": "搜索关键词或问题",
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "description": "返回条数，默认由平台配置决定",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema=_SEARCH_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=20,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_web_fetch",
            description=(
                "读取公开网页并抽取标题、正文和链接，用于搜索结果的后续阅读与引用。"
                "只允许公网地址；遇到登录墙、二进制内容或私有地址会失败。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "minLength": 8,
                        "maxLength": 2048,
                        "description": "要读取的 http/https 网页地址",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 30000,
                        "description": "返回正文最大字符数",
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema=_WEB_FETCH_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=25,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_browser",
            description=(
                "使用无头 Chromium 打开 http/https 页面，并按顺序执行点击、输入、"
                "等待元素和按键操作，返回页面标题、最终 URL 与可见文本。"
                "高风险操作，需要人工审批；禁止 file://、chrome:// 等非 http(s) 地址，"
                "每次调用使用独立临时浏览器会话且不下载文件。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "minLength": 8,
                        "maxLength": 2048,
                        "description": "要打开的 http/https 页面地址",
                    },
                    "actions": {
                        "type": "array",
                        "maxItems": 20,
                        "description": "按顺序执行的操作；失败的操作会记录在 action_errors 中",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {
                                    "type": "string",
                                    "enum": ["click", "type", "wait", "press"],
                                },
                                "selector": {
                                    "type": "string",
                                    "maxLength": 500,
                                    "description": "CSS selector；click/type/wait 必填，press 可选",
                                },
                                "text": {
                                    "type": "string",
                                    "maxLength": 4000,
                                    "description": "type 操作要输入的文本",
                                },
                                "key": {
                                    "type": "string",
                                    "maxLength": 50,
                                    "description": "press 操作的按键，如 Enter、Tab、Escape",
                                },
                            },
                            "required": ["type"],
                            "additionalProperties": False,
                        },
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 30000,
                        "description": "返回可见文本的最大字符数，不超过平台配置上限",
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema=_BROWSER_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="high",
            timeout_seconds=max(60, int(get_settings().browser_timeout_seconds) * 2 + 10),
            permission_scope=[],
            requires_approval=False,
            enabled=get_settings().browser_enabled,
        ),
        ToolDescriptor(
            name=SEARCH_TOOL_NAME,
            description=(
                "在平台已启用的扩展工具中检索。需要某项外部能力但工具列表里没有时，"
                "先用本工具查找；命中工具会在下一轮自动加入可用工具列表。"
                "查询用自然语言描述任务，不要用它调用业务工具。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                        "description": "描述需要的能力或任务，例如：查询订单数据库",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "description": "最多返回多少个候选工具",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema=_SEARCH_TOOLS_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=5,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
    ]


def tool_handlers() -> dict[str, _CALLABLE]:
    return {
        "platform_current_time": current_time_tool,
        PLAN_TOOL_NAME: update_plan_tool,
        "platform_read_artifact": read_artifact_tool,
        "platform_http_request": http_request_tool,
        "platform_calculator": calculator_tool,
        "platform_web_search": web_search_tool,
        "platform_web_fetch": web_fetch_tool,
        "platform_browser": browser_tool,
        "platform_run_code": run_code_tool,
        SEARCH_TOOL_NAME: search_tools_tool,
    }


def effective_tool_names(bound: Sequence[str]) -> list[str]:
    """Baseline first, then Agent-bound tools, without duplicates."""

    return list(dict.fromkeys([*BASELINE_TOOL_NAMES, *bound]))


def with_baseline_tools(snapshot: AgentSnapshot) -> AgentSnapshot:
    names = effective_tool_names(snapshot.tool_names)
    if names == list(snapshot.tool_names):
        return snapshot
    return snapshot.model_copy(update={"tool_names": names})


def register_builtin_tools(registry: _ToolRegistry) -> list[ToolDescriptor]:
    """Register the baseline tools; safe to call repeatedly."""

    descriptors = build_descriptors()
    handlers = tool_handlers()
    for descriptor in descriptors:
        if descriptor.name in registry:
            registry.unregister(descriptor.name)
        registry.register(descriptor, handlers[descriptor.name])
    return descriptors


def register(registry: Any = None) -> list[ToolDescriptor]:
    """Entry point used by the app lifespan (mirrors domain plugin packs)."""

    if registry is None:
        from app.modules.tool.registry import get_native_registry

        registry = get_native_registry()
    return register_builtin_tools(registry)


__all__ = [
    "BASELINE_TOOL_NAMES",
    "TOOL_NAMES",
    "build_descriptors",
    "effective_tool_names",
    "register",
    "register_builtin_tools",
    "tool_handlers",
    "with_baseline_tools",
]
