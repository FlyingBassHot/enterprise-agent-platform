"""Path handling shared by the personal file space and agent workspaces."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from app.core.exceptions import ValidationError

MAX_PATH_LENGTH = 4096


def normalize_relative(raw: str | None) -> PurePosixPath:
    """Return a normalized relative POSIX path; reject absolute and ``..`` input."""

    value = (raw or "").strip()
    if "\x00" in value:
        raise ValidationError("无效的路径")
    value = value.replace("\\", "/")
    if value.startswith("/"):
        raise ValidationError("不允许使用绝对路径")
    path = PurePosixPath(value)
    if path.is_absolute():
        raise ValidationError("不允许使用绝对路径")
    parts = [part for part in path.parts if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise ValidationError("不允许路径穿越")
    normalized = PurePosixPath(*parts) if parts else PurePosixPath(".")
    if len(normalized.as_posix()) > MAX_PATH_LENGTH:
        raise ValidationError("路径过长")
    return normalized


def safe_target(root_path: Path, relative: PurePosixPath) -> Path:
    """Resolve ``relative`` under ``root_path`` and reject any escape.

    Symlinks are followed, but the final target must stay inside the root.
    """

    try:
        target = (root_path / Path(*relative.parts)).resolve()
        target.relative_to(root_path)
    except (OSError, ValueError) as exc:
        raise ValidationError("路径超出文件根目录范围") from exc
    return target


def safe_entry(root_path: Path, relative: PurePosixPath) -> Path:
    """Containment-checked path that still refers to the directory entry.

    Unlike :func:`safe_target` this does not follow a final symlink, so
    deleting a link removes the link instead of its resolved target.
    """

    entry = root_path / Path(*relative.parts)
    try:
        entry.resolve().relative_to(root_path)
    except (OSError, ValueError) as exc:
        raise ValidationError("路径超出文件根目录范围") from exc
    return entry


__all__ = ["MAX_PATH_LENGTH", "normalize_relative", "safe_entry", "safe_target"]
