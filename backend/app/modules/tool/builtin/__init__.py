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
from app.modules.tool.builtin.artifacts import parse_artifact_tool, read_artifact_tool
from app.modules.tool.builtin.browser import browser_tool
from app.modules.tool.builtin.calculator import calculator_tool
from app.modules.tool.builtin.capabilities import capabilities_tool
from app.modules.tool.builtin.create_artifact import create_artifact_tool
from app.modules.tool.builtin.files import (
    delete_file_tool,
    list_files_tool,
    read_file_tool,
    replace_in_file_tool,
    write_file_tool,
)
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
    "platform_parse_artifact",
    "platform_http_request",
    "platform_list_files",
    "platform_read_file",
    "platform_write_file",
    "platform_replace_in_file",
    "platform_delete_file",
    "platform_calculator",
    "platform_run_code",
    "platform_web_search",
    "platform_web_fetch",
    "platform_browser",
    "platform_search_tools",
    "create_artifact",
    "platform_capabilities",
)

SEARCH_TOOL_NAME = "platform_search_tools"
CAPABILITIES_TOOL_NAME = "platform_capabilities"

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
    "create_artifact",
    CAPABILITIES_TOOL_NAME,
)

# Workspace file tools are exposed by the runtime only when the execution is
# bound to a file root: a read-only root gets the read tools, a writable root
# additionally gets the write tools. Binding an Agent is not required.
WORKSPACE_READ_TOOL_NAMES = (
    "platform_list_files",
    "platform_read_file",
)

WORKSPACE_WRITE_TOOL_NAMES = (
    "platform_write_file",
    "platform_replace_in_file",
    "platform_delete_file",
)

WORKSPACE_TOOL_NAMES = (*WORKSPACE_READ_TOOL_NAMES, *WORKSPACE_WRITE_TOOL_NAMES)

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

_CAPABILITIES_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "observed_at": {"type": "string"},
        "category": {"type": ["string", "null"]},
        "query": {"type": ["string", "null"]},
        "capabilities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "category": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "status": {"type": "string"},
                    "scope": {"type": "string"},
                    "constraints": {"type": "object"},
                    "reason": {"type": "string"},
                    "usage": {"type": "string"},
                    "source": {"type": "string"},
                },
                "required": ["id", "category", "title", "status"],
            },
        },
        "categories": {"type": "array"},
        "provider_errors": {"type": "object"},
        "truncated": {"type": "boolean"},
    },
    "required": ["observed_at"],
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


_CREATE_ARTIFACT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "artifact_id": {"type": "string"},
        "conversation_id": {"type": ["string", "null"]},
        "execution_id": {"type": ["string", "null"]},
        "filename": {"type": "string"},
        "format": {"type": "string"},
        "mime_type": {"type": "string"},
        "size": {"type": "integer"},
        "version": {"type": "integer"},
        "status": {"type": "string"},
        "checksum": {"type": ["string", "null"]},
        "preview_url": {"type": "string"},
        "download_url": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": [
        "id",
        "filename",
        "format",
        "status",
        "preview_url",
        "download_url",
    ],
}

_CREATE_ARTIFACT_CONTENT: dict[str, Any] = {
    "type": "object",
    "description": (
        "Format-specific content. md: {text}. html: {html}. "
        "docx/pdf: {title, subtitle?, author?, sections:[{heading?, body?, "
        "bullets?, table?:{headers, rows}, image?:{data(base64), mime?, "
        "caption?, width_inches?}, chart?:{kind:bar|line, title?, labels, "
        "values, width_inches?, height_inches?, caption?}}], footer?}. "
        "xlsx: {title?, sheets:[{name, columns?:[{header, width?}], "
        "rows:[[cell]], freeze_header?}]}. "
        "xlsx cells are string/number/boolean or {value, type: text|number|"
        "boolean|formula, bold?, italic?, fill?, number_format?}; formulas are "
        "validated and must start with =. "
        "csv: {headers:[string], rows:[[string|number|boolean|null]]}. "
        "json: {value: any JSON value}."
    ),
    "properties": {
        "text": {"type": "string"},
        "html": {"type": "string"},
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "author": {"type": "string"},
        "sections": {"type": "array"},
        "sheets": {"type": "array"},
        "chart": {"type": "object"},
        "headers": {"type": "array"},
        "rows": {"type": "array"},
        "value": {},
        "footer": {"type": "string"},
    },
    "additionalProperties": True,
}


def _create_artifact_descriptor() -> ToolDescriptor:
    return ToolDescriptor(
        name="create_artifact",
        display_name="生成成果文件",
        description=(
            "生成并持久化一个真实文件（md/html/docx/pdf/xlsx/csv/json），供用户在右侧工作台预览"
            "和下载。需要独立成果文件时必须调用本工具；普通回复不要生成 .md 文件。"
            "filename 使用中文或英文文件名并带正确扩展名；content 必须是该格式的结构化"
            " JSON（不是 Markdown 代码围栏，也不要传 Python/Shell 代码）。"
            "对于较大的 md/html/csv/json，先用 platform_write_file 分块写入工作区，"
            "再用 source_path 引用文件，避免工具参数被 max_tokens 截断。"
            "工具返回成功后才能向用户声明文件已生成。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 180,
                    "description": "展示用文件名，例如 项目分析报告.docx；服务端只保留文件名部分",
                },
                "format": {
                    "type": "string",
                    "enum": ["md", "html", "docx", "pdf", "xlsx", "csv", "json"],
                    "description": "目标文件格式；扩展名必须与格式一致",
                },
                "content": _CREATE_ARTIFACT_CONTENT,
                "source_path": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 1024,
                    "description": (
                        "当前工作区内的相对路径；md/html/csv/json 可从该文件读取正文，"
                        "docx/pdf/xlsx 仍必须使用 content"
                    ),
                },
            },
            "required": ["filename", "format"],
            "anyOf": [{"required": ["content"]}, {"required": ["source_path"]}],
            "additionalProperties": False,
        },
        output_schema=_CREATE_ARTIFACT_OUTPUT,
        version="1.0.0",
        source_type="native",
        risk_level="low",
        timeout_seconds=120,
        permission_scope=[],
        requires_approval=False,
        enabled=True,
    )


class _ToolRegistry(Protocol):
    def register(self, descriptor: ToolDescriptor, handler: _CALLABLE) -> None: ...

    def unregister(self, name: str) -> None: ...

    def __contains__(self, name: object) -> bool: ...


def build_descriptors() -> list[ToolDescriptor]:
    return [
        ToolDescriptor(
            name="platform_current_time",
            display_name="当前时间",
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
            display_name="任务计划",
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
            display_name="读取附件",
            description=(
                "读取用户上传的附件内容。文本类附件（txt/md/csv 等）返回正文摘录；"
                "PDF 与 Office 文档（doc/docx/xls/xlsx/ppt/pptx/odt/ods/odp/rtf 等）"
                "解析为正文，并返回按页/表/幻灯片/章节划分的 sections 与 metadata，"
                "正文受 max_chars 限制；扫描/图片型 PDF 在启用 OCR 且安装 tesseract "
                "语言包时会自动识别（受 OCR 页数上限约束）；不支持的二进制附件只返回元数据。"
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
            name="platform_parse_artifact",
            display_name="解析附件",
            description=(
                "解析当前执行环境中的用户上传附件，支持 PDF、DOCX、XLSX、TXT、MD、CSV，"
                "返回带页码、章节、工作表或幻灯片定位的文本片段。用 section_start "
                "和 char_offset 继续读取。配置 OCR 后可尝试识别扫描 PDF。"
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
            display_name="HTTP 请求",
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
            display_name="列出文件",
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
            display_name="读取文件",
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
            display_name="写入文件",
            description=(
                "在当前工作区内创建、覆盖或追写一个 UTF-8 文本文件。路径必须是相对路径；"
                "大文件应拆成多个小块，首块 append=false，后续块 append=true，避免单次"
                "工具参数超过模型输出上限。写入后可用 create_artifact 的 source_path "
                "引用该文件生成可下载成果。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "content": {"type": "string", "maxLength": 1048576},
                    "append": {"type": "boolean", "default": False},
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
            display_name="文件内替换",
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
            display_name="删除文件",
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
        ToolDescriptor(
            name="platform_calculator",
            display_name="计算器",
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
            display_name="运行代码",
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
            display_name="网页搜索",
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
            display_name="网页读取",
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
            display_name="浏览器自动化",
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
            display_name="工具检索",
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
        _create_artifact_descriptor(),
        ToolDescriptor(
            name=CAPABILITIES_TOOL_NAME,
            display_name="平台能力查询",
            description=(
                "查询当前执行真实可用的平台能力、状态和限制。仅当用户询问平台是否"
                "支持某项能力，或执行前不确定时调用；不要凭记忆判断平台能力。"
                "不传参数返回分类索引；传 category 或 query 返回匹配详情。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": [
                            "document", "tool", "skill", "knowledge",
                            "workspace", "runtime", "model", "memory",
                        ],
                        "description": "只查询指定能力域",
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "自然语言能力问题或关键词，例如：扫描 PDF OCR",
                    },
                    "include_unavailable": {
                        "type": "boolean",
                        "default": True,
                        "description": "是否返回明确不可用的能力及原因",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 20,
                    },
                },
                "additionalProperties": False,
            },
            output_schema=_CAPABILITIES_OUTPUT,
            version="1.0.0",
            source_type="native",
            risk_level="low",
            timeout_seconds=10,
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
        "platform_calculator": calculator_tool,
        "platform_web_search": web_search_tool,
        "platform_web_fetch": web_fetch_tool,
        "platform_browser": browser_tool,
        "platform_run_code": run_code_tool,
        SEARCH_TOOL_NAME: search_tools_tool,
        "create_artifact": create_artifact_tool,
        CAPABILITIES_TOOL_NAME: capabilities_tool,
    }


def effective_tool_names(bound: Sequence[str]) -> list[str]:
    """Baseline first, then Agent-bound tools, without duplicates."""

    return list(dict.fromkeys([*BASELINE_TOOL_NAMES, *bound]))


def with_baseline_tools(snapshot: AgentSnapshot) -> AgentSnapshot:
    names = effective_tool_names(snapshot.tool_names)
    if names == list(snapshot.tool_names):
        return snapshot
    return snapshot.model_copy(update={"tool_names": names})


def with_workspace_tools(
    snapshot: AgentSnapshot,
    *,
    workspace_path: str | None,
    workspace_writable: bool,
) -> AgentSnapshot:
    """Expose workspace file tools only for an execution bound to a root.

    Without a bound root the handlers have nowhere to write, so the tools stay
    hidden. Read tools cover a read-only root; write tools additionally require
    the resolved workspace to be writable for this execution.
    """

    if not workspace_path:
        return snapshot
    extra = WORKSPACE_WRITE_TOOL_NAMES if workspace_writable else WORKSPACE_READ_TOOL_NAMES
    names = list(dict.fromkeys([*snapshot.tool_names, *extra]))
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
    "CAPABILITIES_TOOL_NAME",
    "TOOL_NAMES",
    "WORKSPACE_READ_TOOL_NAMES",
    "WORKSPACE_TOOL_NAMES",
    "WORKSPACE_WRITE_TOOL_NAMES",
    "build_descriptors",
    "effective_tool_names",
    "register",
    "register_builtin_tools",
    "tool_handlers",
    "with_baseline_tools",
    "with_workspace_tools",
]
