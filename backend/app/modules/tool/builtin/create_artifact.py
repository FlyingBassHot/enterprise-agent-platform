"""Platform built-in tool: generate a real, persisted artifact file."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.modules.execution.artifact_manager import STATUS_READY, ArtifactManager
from app.modules.execution.generators import SUPPORTED_FORMATS

_NAME = "create_artifact"
_MAX_SOURCE_BYTES = 2 * 1024 * 1024


def _text(value: Any) -> str:
    return str(value or "").strip()


def _source_file(ctx: ToolContext, raw: Any) -> Path:
    if not ctx.workspace_path:
        raise ToolError("当前执行未绑定工作区，不能读取 source_path")
    root = Path(ctx.workspace_path).resolve()
    value = str(raw or "").replace("\\", "/").strip()
    if not value or value.startswith("/"):
        raise ToolError("source_path 必须是当前工作区内的相对路径")
    relative = PurePosixPath(value)
    if any(part == ".." for part in relative.parts):
        raise ToolError("source_path 不能包含 ..")
    target = (root / Path(*relative.parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ToolError("source_path 不在当前工作区内") from exc
    if not target.is_file():
        raise ToolError(f"source_path 不是文件：{value}")
    if target.stat().st_size > _MAX_SOURCE_BYTES:
        raise ToolError(f"source_path 文件超过 {_MAX_SOURCE_BYTES} 字节上限")
    return target


def _content_from_source(format: str, raw: str) -> dict[str, Any]:
    if format == "md":
        return {"text": raw}
    if format == "html":
        return {"html": raw}
    if format == "json":
        try:
            return {"value": json.loads(raw)}
        except ValueError as exc:
            raise ToolError(f"source_path 不是合法 JSON：{exc}") from exc
    if format == "csv":
        rows = list(csv.reader(io.StringIO(raw)))
        if not rows:
            raise ToolError("source_path CSV 为空")
        return {"headers": rows[0], "rows": rows[1:]}
    raise ToolError("source_path 仅支持 md/html/csv/json；其他格式请使用 content")


async def create_artifact_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    filename = _text(arguments.get("filename"))
    format = _text(arguments.get("format")).lower().lstrip(".")
    content = arguments.get("content")
    source_path = _text(arguments.get("source_path"))
    if not filename:
        raise ToolError("filename is required")
    if format not in SUPPORTED_FORMATS:
        raise ToolError(
            f"format must be one of {', '.join(SUPPORTED_FORMATS)}; got {format!r}"
        )
    if source_path:
        target = _source_file(ctx, source_path)
        raw = await asyncio.to_thread(target.read_text, encoding="utf-8")
        content = _content_from_source(format, raw)
    if not isinstance(content, dict):
        raise ToolError("content must be an object matching the format schema")
    payload = await ArtifactManager().create_from_tool(
        ctx, filename=filename, format=format, content=content
    )
    if payload.get("status") == STATUS_READY:
        note = (
            "文件已真实生成并保存。回复中只能引用返回的 filename、preview_url "
            "与 download_url，不得虚构其他文件 ID 或路径。"
        )
    else:
        note = "文件仍在生成中；未变为 ready 前不要向用户声明文件已生成或可下载。"
    return {**payload, "note": note}


__all__ = ["_NAME", "create_artifact_tool"]
