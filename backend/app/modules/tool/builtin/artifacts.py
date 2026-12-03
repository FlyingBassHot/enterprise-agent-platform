"""Read an uploaded artifact through the execution module boundary.

Chat uploads become artifacts; a generic Agent reads them with this tool.
Plain text is inlined as-is, supported office/PDF documents are parsed into
text plus section metadata, and unsupported binaries return metadata only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError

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
    ".markdown",
    ".md",
    ".toml",
    ".tsv",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
DOCUMENT_KINDS = {
    "pdf",
    "doc",
    "docx",
    "xls",
    "xlsx",
    "ppt",
    "pptx",
    "odt",
    "ods",
    "odp",
    "rtf",
}
DEFAULT_MAX_CHARS = 8000


async def read_artifact_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    artifact_id = str(arguments["artifact_id"]).strip()
    if ctx.execution_id:
        # Inside a run, reads go through the workspace so only resources that
        # belong to this execution's environment are reachable.
        from app.modules.execution.environments import read_workspace_resource

        resource, data = await read_workspace_resource(
            ctx.execution_id, artifact_id, ctx.user
        )
        info = resource
    else:
        from app.modules.execution.artifacts import read_artifact_for_tool

        info, data = await read_artifact_for_tool(artifact_id, ctx.user)
    filename = getattr(info, "filename", None) or info.name
    limit = int(arguments.get("max_chars") or DEFAULT_MAX_CHARS)
    result: dict[str, Any] = {
        "artifact_id": info.id,
        "filename": filename,
        "content_type": info.content_type or "",
        "size": info.size,
        "content": None,
        "truncated": False,
        "total_chars": 0,
        "sections": [],
        "metadata": {},
        "note": "",
    }
    kind = _document_kind(filename, info.content_type)
    if kind is not None:
        from app.modules.knowledge.exceptions import DocumentParseError
        from app.modules.knowledge.parsers import parse_document

        try:
            parsed = await asyncio.to_thread(
                parse_document, filename, data, info.content_type
            )
        except DocumentParseError as exc:
            raise ToolError(f"Failed to parse {filename}: {exc}") from exc
        text = parsed.text
        result.update(
            content=text[:limit],
            truncated=len(text) > limit,
            total_chars=len(text),
            sections=_bounded_sections(parsed.sections, limit),
            metadata=dict(parsed.metadata),
        )
        return result
    if not _is_text(filename, info.content_type):
        result["note"] = (
            "该二进制附件属于不支持的格式；请转换为 PDF、DOCX、XLSX 或 PPTX 后重试。"
        )
        return result
    text = data.decode("utf-8", errors="replace")
    result.update(
        content=text[:limit],
        truncated=len(text) > limit,
        total_chars=len(text),
    )
    return result


def _document_kind(filename: str, content_type: str | None) -> str | None:
    from app.modules.knowledge.exceptions import UnsupportedDocumentTypeError
    from app.modules.knowledge.parsers import detect_kind

    try:
        kind = detect_kind(filename, content_type)
    except UnsupportedDocumentTypeError:
        return None
    return kind if kind in DOCUMENT_KINDS else None


def _bounded_sections(sections: Any, limit: int) -> list[dict[str, Any]]:
    """Section metadata for every section; section text shares one max_chars budget."""

    remaining = max(0, limit)
    payload: list[dict[str, Any]] = []
    for index, section in enumerate(sections):
        excerpt = section.text[:remaining]
        remaining -= len(excerpt)
        payload.append(
            {
                "index": index,
                "text": excerpt,
                "truncated": len(section.text) > len(excerpt),
                "metadata": dict(section.metadata),
            }
        )
    return payload


def _is_text(filename: str, content_type: str | None) -> bool:
    normalized = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized in TEXT_CONTENT_TYPES or normalized.startswith(TEXT_CONTENT_PREFIXES):
        return True
    lowered = filename.lower()
    return any(lowered.endswith(suffix) for suffix in TEXT_SUFFIXES)


__all__ = ["read_artifact_tool"]
