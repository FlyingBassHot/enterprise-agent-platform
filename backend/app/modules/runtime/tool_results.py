"""Persist oversized tool results inside the execution workspace."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from app.modules.runtime.context import MAX_TOOL_RESULT_CHARS

_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")
_SPILL_DIR = ".platform/tool-results"


def _safe(value: str) -> str:
    cleaned = _SAFE_ID.sub("_", value).strip("._")[:64]
    digest = hashlib.sha256(value.encode()).hexdigest()[:10]
    return f"{cleaned or 'id'}-{digest}"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


async def spill_tool_output(
    *,
    workspace_path: str | None,
    workspace_writable: bool,
    execution_id: str,
    call_id: str,
    output: Any,
) -> dict[str, Any] | None:
    """Spill one large result and return the small model-facing envelope."""

    if not workspace_path or not workspace_writable:
        return None
    try:
        text = json.dumps(output, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(output)
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return None
    root = Path(workspace_path).resolve()
    relative = Path(_SPILL_DIR) / _safe(execution_id) / f"{_safe(call_id)}.json"
    target = (root / relative).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    try:
        await asyncio.to_thread(_write, target, text)
    except OSError:
        return None
    return {
        "spilled": True,
        "path": relative.as_posix(),
        "original_chars": len(text),
        "preview": text[:4000],
        "note": (
            "完整工具结果已写入工作区。需要更多内容时用 platform_read_file "
            "读取 path；不要要求用户复制。"
        ),
    }


__all__ = ["spill_tool_output"]
