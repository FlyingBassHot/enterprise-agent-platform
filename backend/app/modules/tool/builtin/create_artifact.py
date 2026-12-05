"""Platform built-in tool: generate a real, persisted artifact file."""

from __future__ import annotations

from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.modules.execution.artifact_manager import STATUS_READY, ArtifactManager
from app.modules.execution.generators import SUPPORTED_FORMATS

_NAME = "create_artifact"


def _text(value: Any) -> str:
    return str(value or "").strip()


async def create_artifact_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    filename = _text(arguments.get("filename"))
    format = _text(arguments.get("format")).lower().lstrip(".")
    content = arguments.get("content")
    if not filename:
        raise ToolError("filename is required")
    if format not in SUPPORTED_FORMATS:
        raise ToolError(
            f"format must be one of {', '.join(SUPPORTED_FORMATS)}; got {format!r}"
        )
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
