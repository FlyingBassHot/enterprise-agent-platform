"""Read an uploaded artifact through the execution module boundary.

Chat uploads become artifacts, but a generic Agent has no way to look at them
without a template tool. This tool inlines text artifacts for the model and
returns metadata only for binary ones, leaving parsing to domain tools.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.modules.knowledge.exceptions import DocumentParseError, UnsupportedDocumentTypeError
from app.modules.knowledge.parsers import parse_document

TEXT_CONTENT_PREFIXES = ("text/",)
TEXT_CONTENT_TYPES = {
    "application/csv",
    "application/json",
    "application/x-ndjson",
    "application/x-yaml",
    "application/xml",
    "application/yaml",
}
TEXT_SUFFIXES = {
    ".csv",
    ".html",
    ".ini",
    ".log",
    ".md",
    ".toml",
    ".tsv",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
DEFAULT_MAX_CHARS = 8000
DEFAULT_PARSE_CHARS = 12000
MAX_PARSE_CHARS = 20000


async def _load_artifact(artifact_id: str, ctx: ToolContext) -> tuple[Any, bytes]:
    if ctx.execution_id:
        # Inside a run, reads go through the workspace so only resources that
        # belong to this execution's environment are reachable.
        from app.modules.execution.environments import read_workspace_resource

        return await read_workspace_resource(ctx.execution_id, artifact_id, ctx.user)

    from app.modules.execution.artifacts import read_artifact_for_tool

    return await read_artifact_for_tool(artifact_id, ctx.user)


async def read_artifact_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    artifact_id = str(arguments["artifact_id"]).strip()
    info, data = await _load_artifact(artifact_id, ctx)
    filename = getattr(info, "filename", None) or info.name
    result: dict[str, Any] = {
        "artifact_id": info.id,
        "filename": filename,
        "content_type": info.content_type or "",
        "size": info.size,
        "content": None,
        "truncated": False,
        "total_chars": 0,
        "note": "",
    }
    if not _is_text(filename, info.content_type):
        result["note"] = (
            "二进制附件不直接返回内容；请使用对应的领域工具解析（例如审计 Excel 分析工具）。"
        )
        return result
    text = data.decode("utf-8", errors="replace")
    limit = int(arguments.get("max_chars") or DEFAULT_MAX_CHARS)
    result.update(
        content=text[:limit],
        truncated=len(text) > limit,
        total_chars=len(text),
    )
    return result


def _section_locator(section: Any) -> tuple[str, Any, str]:
    metadata = section.metadata or {}
    if "page" in metadata:
        page = metadata["page"]
        return "page", page, f"第 {page} 页"
    if "section" in metadata:
        title = metadata["section"]
        return "section", title, str(title)
    if "sheet" in metadata:
        sheet = metadata["sheet"]
        return "sheet", sheet, f"工作表 {sheet}"
    return "document", None, "全文"


async def parse_artifact_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Parse an uploaded document into bounded, locator-bearing sections."""

    artifact_id = str(arguments["artifact_id"]).strip()
    info, data = await _load_artifact(artifact_id, ctx)
    filename = getattr(info, "filename", None) or info.name
    content_type = info.content_type or ""
    limit = int(arguments.get("max_chars") or DEFAULT_PARSE_CHARS)
    limit = max(500, min(limit, MAX_PARSE_CHARS))
    start = max(1, int(arguments.get("section_start") or 1))
    offset = max(0, int(arguments.get("char_offset") or 0))

    try:
        parsed = parse_document(filename, data, content_type)
    except UnsupportedDocumentTypeError as exc:
        raise ToolError(f"不支持的文件类型：{exc}") from exc
    except DocumentParseError as exc:
        raise ToolError(f"文档解析失败：{exc}") from exc

    sections = parsed.sections
    total = len(sections)
    result: dict[str, Any] = {
        "artifact_id": artifact_id,
        "filename": filename,
        "content_type": content_type,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "parser": parsed.metadata.get("parser", ""),
        "metadata": parsed.metadata,
        "total_sections": total,
        "section_start": start,
        "char_offset": offset,
        "returned_sections": 0,
        "sections": [],
        "truncated": False,
        "next_section": None,
        "next_char_offset": 0,
        "status": "empty",
        "note": "",
    }
    if start > total:
        result["note"] = f"section_start 超出范围；本文档共 {total} 个可解析片段"
        return result

    remaining = limit
    for index in range(start - 1, total):
        section = sections[index]
        text = section.text or ""
        begin = offset if index == start - 1 else 0
        if begin >= len(text):
            offset = 0
            continue
        piece = text[begin:]
        if len(piece) > remaining:
            piece = piece[:remaining]
            locator_type, locator, label = _section_locator(section)
            result["sections"].append(
                {
                    "index": index + 1,
                    "locator_type": locator_type,
                    "locator": locator,
                    "label": label,
                    "text": piece,
                    "chars": len(piece),
                }
            )
            result["next_section"] = index + 1
            result["next_char_offset"] = begin + len(piece)
            result["truncated"] = True
            break
        locator_type, locator, label = _section_locator(section)
        result["sections"].append(
            {
                "index": index + 1,
                "locator_type": locator_type,
                "locator": locator,
                "label": label,
                "text": piece,
                "chars": len(piece),
            }
        )
        remaining -= len(piece)
        offset = 0
        if remaining <= 0:
            if index + 1 < total:
                result["next_section"] = index + 2
                result["next_char_offset"] = 0
                result["truncated"] = True
            break

    result["returned_sections"] = len(result["sections"])
    if result["sections"]:
        result["status"] = "ok"
    else:
        result["note"] = "文档没有可提取文本；扫描件可能需要 OCR，当前不支持 OCR"
    if result["truncated"] and not result["note"]:
        result["note"] = (
            "内容已截断；使用 section_start 与 char_offset 继续读取，"
            "或减小 max_chars 分批处理"
        )
    return result


def _is_text(filename: str, content_type: str | None) -> bool:
    normalized = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized in TEXT_CONTENT_TYPES or normalized.startswith(TEXT_CONTENT_PREFIXES):
        return True
    lowered = filename.lower()
    return any(lowered.endswith(suffix) for suffix in TEXT_SUFFIXES)


__all__ = ["parse_artifact_tool", "read_artifact_tool"]
