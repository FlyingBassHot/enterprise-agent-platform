"""Workspace file tools.

Every handler is scoped to the file root bound to the current execution. The
root path is resolved by ``ToolService`` after checking the Agent grant and the
user's file-root ACL; these handlers never accept an absolute host path.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.infrastructure.database.session import get_session_factory
from app.modules.files.service import FilesService

MAX_READ_BYTES = 2 * 1024 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_ENTRIES = 500
DEFAULT_MAX_CHARS = 20_000

_WORKSPACE_ONLY = "只能操作当前会话绑定的工作区；其他工作区或非工作区路径不可访问"


def _workspace(ctx: ToolContext) -> Path:
    if not ctx.workspace_path:
        raise ToolError(f"当前会话未绑定工作区，无法操作文件；{_WORKSPACE_ONLY}")
    return Path(ctx.workspace_path).resolve()


def _personal_owner(ctx: ToolContext) -> str | None:
    """Owner id when the bound root is that owner's personal workspace."""

    if not ctx.workspace_personal:
        return None
    if ctx.workspace_owner_id and ctx.workspace_owner_id == ctx.user.user_id:
        return ctx.workspace_owner_id
    return None


async def _check_personal_quota(
    ctx: ToolContext, relative: PurePosixPath, *, new_size: int, old_size: int
) -> None:
    if _personal_owner(ctx) is None:
        return
    async with get_session_factory()() as db:
        await FilesService(db).assert_workspace_quota(
            ctx.user, relative.as_posix(), new_size, old_size
        )


def _adopt_ownership(target: Path, root: Path) -> None:
    """Container runs as root; keep host files editable by the mount owner."""

    if os.geteuid() != 0 or target == root:
        return
    try:
        stat = root.stat()
    except OSError:
        return
    if stat.st_uid == 0:
        return
    current = target
    while current != root:
        try:
            os.chown(current, stat.st_uid, stat.st_gid)
        except OSError:
            pass
        if root not in current.parents:
            break
        current = current.parent


def _relative(raw: Any) -> PurePosixPath:
    value = str(raw or "").replace("\\", "/").strip()
    if value.startswith("/"):
        raise ToolError(
            "只能使用当前工作区内的相对路径，不能操作其他工作区或非工作区绝对路径"
        )
    path = PurePosixPath(value)
    parts = [part for part in path.parts if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise ToolError("路径不能包含 ..；不能访问当前工作区之外的目录或文件")
    return PurePosixPath(*parts) if parts else PurePosixPath(".")


def _existing(root: Path, raw: Any) -> tuple[Path, Path]:
    relative = _relative(raw)
    target = root / Path(*relative.parts)
    resolved = target.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ToolError(
            "路径不在当前工作区内；不能操作其他工作区或非工作区文件"
        ) from exc
    return target, resolved


def _reject_nested_mounts(path: Path) -> None:
    """Refuse recursive deletion across a nested mount boundary."""

    for current, dirnames, _ in os.walk(path, followlinks=False):
        for name in dirnames:
            if (Path(current) / name).is_mount():
                raise ToolError("目录包含挂载点，已拒绝递归删除")


def _entry(root: Path, child: Path) -> dict[str, Any]:
    resolved = child.resolve()
    stat = resolved.stat()
    return {
        "name": child.name,
        "path": child.relative_to(root).as_posix(),
        "type": "directory" if resolved.is_dir() else "file",
        "size": 0 if resolved.is_dir() else stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
    }


async def list_files_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    root = _workspace(ctx)
    _, target = _existing(root, arguments.get("path", ""))
    if not target.is_dir():
        raise ToolError("目标不是目录")
    entries: list[dict[str, Any]] = []
    for child in sorted(target.iterdir(), key=lambda item: item.name):
        try:
            child.resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        entries.append(_entry(root, child))
        if len(entries) >= MAX_ENTRIES:
            break
    return {
        "path": target.relative_to(root).as_posix() if target != root else "",
        "writable": ctx.workspace_writable,
        "entries": entries,
        "truncated": len(entries) >= MAX_ENTRIES,
    }


async def read_file_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    root = _workspace(ctx)
    _, target = _existing(root, arguments.get("path", ""))
    if not target.is_file():
        raise ToolError("目标不是文件")
    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        raise ToolError(f"文件超过读取上限 {MAX_READ_BYTES} 字节")
    data = await asyncio.to_thread(target.read_bytes)
    if b"\x00" in data:
        raise ToolError("二进制文件不支持文本读取")
    text = data.decode("utf-8", errors="replace")
    max_chars = int(arguments.get("max_chars") or DEFAULT_MAX_CHARS)
    max_chars = max(1, min(max_chars, MAX_READ_BYTES))
    return {
        "path": target.relative_to(root).as_posix(),
        "size": size,
        "content": text[:max_chars],
        "truncated": len(text) > max_chars,
    }


def _prepare_write(root: Path, raw: Any) -> tuple[Path, PurePosixPath]:
    relative = _relative(raw)
    if relative == PurePosixPath("."):
        raise ToolError("必须提供文件路径")
    target = root / Path(*relative.parts)
    if target.is_symlink():
        raise ToolError("不允许写入符号链接")
    parent = target.parent.resolve()
    try:
        parent.relative_to(root)
    except ValueError as exc:
        raise ToolError(
            "路径不在当前工作区内；不能新增或修改其他工作区或非工作区文件"
        ) from exc
    if target.exists() and target.is_dir():
        raise ToolError("目标是目录；新增或修改只能操作文件")
    return target, relative


async def write_file_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    if not ctx.workspace_writable:
        raise ToolError("当前工作区是只读的，不能新增或修改文件")
    root = _workspace(ctx)
    target, relative = _prepare_write(root, arguments.get("path", ""))
    content = str(arguments.get("content") or "")
    data = content.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ToolError(f"内容超过写入上限 {MAX_WRITE_BYTES} 字节")
    append = bool(arguments.get("append", False))
    existed = target.exists()
    existing_size = target.stat().st_size if existed else 0
    if append and existed:
        if existing_size + len(data) > MAX_WRITE_BYTES:
            raise ToolError(f"追加后文件超过写入上限 {MAX_WRITE_BYTES} 字节")
    personal = _personal_owner(ctx) is not None
    if personal:
        new_size = (existing_size if append else 0) + len(data)
        await _check_personal_quota(
            ctx, relative, new_size=new_size, old_size=existing_size
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    if append:
        def _append_bytes() -> None:
            with target.open("ab") as handle:
                handle.write(data)

        await asyncio.to_thread(_append_bytes)
    else:
        await asyncio.to_thread(target.write_bytes, data)
    await asyncio.to_thread(_adopt_ownership, target, root)
    if personal:
        await FilesService.note_workspace_write(ctx.user)
    return {
        "path": relative.as_posix(),
        "size": target.stat().st_size,
        "created": not existed,
        "appended": append,
    }


async def delete_file_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    if not ctx.workspace_writable:
        raise ToolError("当前工作区是只读的，不能删除")
    root = _workspace(ctx)
    relative = _relative(arguments.get("path", ""))
    if relative == PurePosixPath("."):
        raise ToolError("不能删除工作区根目录；只能删除当前工作区内的文件或子目录")
    target, resolved = _existing(root, arguments.get("path", ""))
    if target.is_symlink():
        raise ToolError("不允许删除符号链接；不会跟随或删除链接目标")
    if resolved.is_mount():
        raise ToolError("不能删除挂载点")
    if resolved.is_file():
        size = resolved.stat().st_size
        await asyncio.to_thread(resolved.unlink)
        if _personal_owner(ctx) is not None:
            await FilesService.note_workspace_delete(ctx.user)
        return {
            "path": relative.as_posix(),
            "type": "file",
            "size": size,
            "deleted": True,
        }
    if resolved.is_dir():
        await asyncio.to_thread(_reject_nested_mounts, resolved)
        await asyncio.to_thread(shutil.rmtree, resolved)
        if _personal_owner(ctx) is not None:
            await FilesService.note_workspace_delete(ctx.user)
        return {
            "path": relative.as_posix(),
            "type": "directory",
            "recursive": True,
            "deleted": True,
        }
    raise ToolError("目标不是可删除的文件或目录")


async def replace_in_file_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    if not ctx.workspace_writable:
        raise ToolError("当前工作区是只读的，不能写入")
    root = _workspace(ctx)
    original, target = _existing(root, arguments.get("path", ""))
    if original.is_symlink():
        raise ToolError("不允许修改符号链接")
    if not target.is_file():
        raise ToolError("目标不是文件")
    old = str(arguments.get("old") or "")
    new = str(arguments.get("new") or "")
    if not old:
        raise ToolError("old 不能为空")
    old_size = target.stat().st_size
    text = await asyncio.to_thread(target.read_text, encoding="utf-8")
    count = text.count(old)
    if count == 0:
        raise ToolError("未找到要替换的内容")
    limit = int(arguments.get("count") or 1)
    replaced = text.replace(old, new, limit if limit > 0 else -1)
    data = replaced.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ToolError(f"内容超过写入上限 {MAX_WRITE_BYTES} 字节")
    personal = _personal_owner(ctx) is not None
    if personal:
        await _check_personal_quota(
            ctx,
            PurePosixPath(target.relative_to(root).as_posix()),
            new_size=len(data),
            old_size=old_size,
        )
    await asyncio.to_thread(target.write_bytes, data)
    await asyncio.to_thread(_adopt_ownership, target, root)
    if personal:
        await FilesService.note_workspace_write(ctx.user)
    return {
        "path": target.relative_to(root).as_posix(),
        "replacements": min(count, limit) if limit > 0 else count,
        "size": len(data),
    }
