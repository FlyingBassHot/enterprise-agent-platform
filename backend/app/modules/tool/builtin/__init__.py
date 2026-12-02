"""Platform-owned baseline tools shared by every Agent.

These are not domain capabilities: they are the minimum an Agent needs to be
useful out of the box (know the time, see an uploaded artifact, reach an
allowlisted service). Handlers are code; the API can never install one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.contracts import ToolDescriptor
from app.core.plan import PLAN_STATUSES, PLAN_TOOL_NAME
from app.modules.tool.builtin.artifacts import parse_artifact_tool, read_artifact_tool
from app.modules.tool.builtin.files import (
    delete_file_tool,
    list_files_tool,
    read_file_tool,
    replace_in_file_tool,
    write_file_tool,
)
from app.modules.tool.builtin.http import http_request_tool
from app.modules.tool.builtin.plan import update_plan_tool
from app.modules.tool.builtin.time import current_time_tool

TOOL_NAMES = (
    "platform_current_time",
    PLAN_TOOL_NAME,
    "platform_read_artifact",
    "platform_parse_artifact",
    "platform_http_request",
    "platform_list_files",
    "platform_read_file",
    "platform_write_file",
    "platform_replace_in_file",
    "platform_delete_file",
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
        "note": {"type": "string"},
    },
    "required": ["artifact_id", "filename", "size", "content", "truncated", "total_chars"],
}

_PARSE_ARTIFACT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "artifact_id": {"type": "string"},
        "filename": {"type": "string"},
        "content_type": {"type": "string"},
        "size": {"type": "integer"},
        "sha256": {"type": "string"},
        "parser": {"type": "string"},
        "metadata": {"type": "object", "additionalProperties": True},
        "total_sections": {"type": "integer"},
        "section_start": {"type": "integer"},
        "char_offset": {"type": "integer"},
        "returned_sections": {"type": "integer"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "locator_type": {"type": "string"},
                    "locator": {"type": ["string", "integer", "null"]},
                    "label": {"type": "string"},
                    "text": {"type": "string"},
                    "chars": {"type": "integer"},
                },
            },
        },
        "truncated": {"type": "boolean"},
        "next_section": {"type": ["integer", "null"]},
        "next_char_offset": {"type": "integer"},
        "status": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": [
        "artifact_id",
        "filename",
        "size",
        "parser",
        "total_sections",
        "sections",
        "truncated",
        "status",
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
                "读取用户上传的附件内容。文本类附件（txt/md/csv 等）返回正文摘录，"
                "二进制附件只返回元数据。只能读取当前用户有权访问的附件。"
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
                        "description": "返回正文的最大字符数",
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
            name="platform_parse_artifact",
            description=(
                "解析当前执行环境中的用户上传附件，支持 PDF、DOCX、XLSX、TXT、MD、CSV，"
                "返回带页码、章节或工作表定位的文本片段。结果有长度上限；用 section_start "
                "和 char_offset 继续读取。扫描件没有文本层时需要 OCR，当前不支持。"
                "只能解析当前用户有权访问的附件。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "artifact_id": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "description": "附件 ID，来自用户上传记录或执行环境资源列表",
                    },
                    "section_start": {
                        "type": "integer",
                        "minimum": 1,
                        "default": 1,
                        "description": "从第几个解析片段开始，1 为第一个；PDF 通常对应页码",
                    },
                    "char_offset": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 0,
                        "description": "在起始片段内的字符偏移，用于续读被截断的长片段",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 20000,
                        "default": 12000,
                        "description": "本次返回的最大字符数",
                    },
                },
                "required": ["artifact_id"],
                "additionalProperties": False,
            },
            output_schema=_PARSE_ARTIFACT_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=60,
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
            name="platform_list_files",
            description=(
                "列出当前工作区根目录下的文件与子目录，并返回 writable 表示当前工作区"
                "是否可写。path 为工作区内相对路径，省略表示根目录。"
                "只能访问当前会话绑定的文件根目录。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "default": "", "maxLength": 1024}
                },
                "additionalProperties": False,
            },
            output_schema={"type": "object", "additionalProperties": True},
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=20,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_read_file",
            description=(
                "读取当前工作区内一个 UTF-8 文本文件。路径必须是相对路径；"
                "二进制文件和超过 2 MB 的文件会被拒绝。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20000,
                        "default": 20000,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={"type": "object", "additionalProperties": True},
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=20,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_write_file",
            description=(
                "在当前工作区内创建或覆盖一个 UTF-8 文本文件。路径必须是相对路径；"
                "只能新增或修改当前工作区，其他工作区或非工作区路径会被拒绝。"
                "写入操作默认按 Agent 的高风险审批策略处理。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "content": {"type": "string", "maxLength": 1048576},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            output_schema={"type": "object", "additionalProperties": True},
            version="1.0.0",
            source_type="native",
            risk_level="high",
            timeout_seconds=30,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_replace_in_file",
            description=(
                "在当前工作区内对文本文件做精确字符串替换。默认只替换第一处；"
                "count=0 表示全部替换。只能修改当前工作区，其他工作区或非工作区"
                "路径会被拒绝。写入操作按高风险审批策略处理。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "old": {"type": "string", "minLength": 1, "maxLength": 200000},
                    "new": {"type": "string", "maxLength": 200000},
                    "count": {"type": "integer", "minimum": 0, "default": 1},
                },
                "required": ["path", "old", "new"],
                "additionalProperties": False,
            },
            output_schema={"type": "object", "additionalProperties": True},
            version="1.0.0",
            source_type="native",
            risk_level="high",
            timeout_seconds=30,
            permission_scope=[],
            requires_approval=False,
            enabled=True,
        ),
        ToolDescriptor(
            name="platform_delete_file",
            description=(
                "删除当前工作区内的一个文件或目录。path 必须是工作区内相对路径；"
                "目录会递归删除其子文件和子目录。只能删除当前工作区，其他工作区"
                "或非工作区路径会被拒绝；不能删除工作区根目录或挂载点，符号链接"
                "本身不会被跟随。删除属于高风险不可逆操作，必须经过人工审批。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1024}
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={"type": "object", "additionalProperties": True},
            version="1.0.0",
            source_type="native",
            risk_level="high",
            timeout_seconds=30,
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
        "platform_parse_artifact": parse_artifact_tool,
        "platform_http_request": http_request_tool,
        "platform_list_files": list_files_tool,
        "platform_read_file": read_file_tool,
        "platform_write_file": write_file_tool,
        "platform_replace_in_file": replace_in_file_tool,
        "platform_delete_file": delete_file_tool,
    }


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
    "TOOL_NAMES",
    "build_descriptors",
    "register",
    "register_builtin_tools",
    "tool_handlers",
]
