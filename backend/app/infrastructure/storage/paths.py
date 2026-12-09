"""Safe, per-user storage key layout.

Every key is relative to ``APP_STORAGE_DIR`` and is composed from server-side
identifiers. User supplied names (file names) are only used as a bounded,
sanitized suffix; they never form a parent directory. ``validate_key`` is the
single gate used by :class:`LocalFileStorage` before touching the filesystem.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_USER_SEGMENT = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_MAX_SEGMENT = 120
_MAX_KEY = 900


def safe_segment(value: str, *, fallback: str = "file", max_length: int = _MAX_SEGMENT) -> str:
    """Return one filesystem-safe path component.

    Strips any directory part, collapses unsafe characters, rejects ``.``/``..``
    and bounds the length while keeping a useful extension.
    """

    raw = (value or "").replace("\\", "/").split("/")[-1].strip()
    raw = raw.replace("\x00", "")
    cleaned = _UNSAFE.sub("_", raw).strip("._")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = fallback
    if len(cleaned) > max_length:
        suffix = PurePosixPath(cleaned).suffix[:16]
        stem = cleaned[: max(1, max_length - len(suffix))]
        cleaned = f"{stem}{suffix}"
    return cleaned


def safe_owner(owner_id: str) -> str:
    value = (owner_id or "").strip()
    if not _USER_SEGMENT.fullmatch(value):
        raise ValueError("invalid owner_id for storage layout")
    return value


def validate_key(key: str) -> str:
    """Validate a storage key and return its normalized POSIX form."""

    if not isinstance(key, str) or not key or "\x00" in key:
        raise ValueError("invalid storage key")
    if len(key) > _MAX_KEY:
        raise ValueError("storage key is too long")
    if "\\" in key or key.startswith("/") or re.match(r"^[A-Za-z]:", key):
        raise ValueError("storage key must be a relative POSIX path")
    parts = PurePosixPath(key).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("storage key contains an unsafe path segment")
    return PurePosixPath(*parts).as_posix()


def _join(*parts: str) -> str:
    return validate_key("/".join(part.strip("/") for part in parts if part))


def user_root_key(owner_id: str) -> str:
    return _join("users", safe_owner(owner_id))


def user_data_key(owner_id: str, *parts: str) -> str:
    return _join(user_root_key(owner_id), "data", *(safe_segment(p) for p in parts))


def user_profile_key(owner_id: str) -> str:
    return _join(user_root_key(owner_id), "profile")


def object_key(owner_id: str, sha256: str, extension: str = "") -> str:
    digest = (sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid content digest")
    raw_suffix = (extension or "").lstrip(".").lower()
    suffix = f".{_UNSAFE.sub('', raw_suffix)[:16]}" if raw_suffix else ""
    return _join(
        user_root_key(owner_id),
        "objects",
        digest[:2],
        f"{digest}{suffix}",
    )


def artifact_key(owner_id: str, artifact_id: str, filename: str) -> str:
    return _join(
        user_root_key(owner_id),
        "artifacts",
        safe_segment(artifact_id, fallback="artifact"),
        safe_segment(filename),
    )


def knowledge_original_key(owner_id: str, document_id: str, version: int, filename: str) -> str:
    return _join(
        user_root_key(owner_id),
        "knowledge",
        safe_segment(document_id, fallback="document"),
        "originals",
        f"{max(1, int(version))}_{safe_segment(filename)}",
    )


def knowledge_parsed_key(owner_id: str, document_id: str, version: int) -> str:
    return _join(
        user_root_key(owner_id),
        "knowledge",
        safe_segment(document_id, fallback="document"),
        "parsed",
        f"{max(1, int(version))}.md",
    )


def knowledge_output_key(owner_id: str, document_id: str, *parts: str) -> str:
    return _join(
        user_root_key(owner_id),
        "knowledge",
        safe_segment(document_id, fallback="document"),
        "outputs",
        *(safe_segment(part) for part in parts),
    )


def is_shared_object_key(key: str) -> bool:
    """True for ``users/<owner>/objects/...`` content-addressed blobs."""

    try:
        parts = PurePosixPath(validate_key(key)).parts
    except ValueError:
        return False
    return len(parts) >= 4 and parts[0] == "users" and parts[2] == "objects"


def is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def owner_from_key(key: str) -> str | None:
    """Return the ``users/<owner>`` component of a managed key, if any."""

    parts = PurePosixPath(validate_key(key)).parts
    if len(parts) >= 3 and parts[0] == "users":
        try:
            return safe_owner(parts[1])
        except ValueError:
            return None
    return None


def assert_no_symlink(root: Path, key: str, *, owner_id: str | None = None) -> Path:
    """Resolve ``key`` under ``root`` and reject symlinks and owner crossings.

    Symlinks are examined on the *original* path components before any
    resolution. Checking only the resolved path would accept a symlink inside
    the storage root that points at another user's directory, which is exactly
    the cross-owner escape this guard exists to stop.

    ``owner_id`` (or the ``users/<owner>`` prefix of ``key``) pins the resolved
    path to that owner's subtree.
    """

    root = root.resolve()
    normalized = validate_key(key)
    expected_owner = safe_owner(owner_id) if owner_id else owner_from_key(normalized)

    current = root
    for part in PurePosixPath(normalized).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("storage path traverses a symlink")
        if not current.exists():
            # Later components do not exist yet; they will be created by the
            # storage backend and cannot already be symlinks.
            break

    path = current.resolve() if current.exists() else (root / PurePosixPath(normalized).parent).resolve() / PurePosixPath(normalized).name
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise ValueError("storage key escapes the storage root") from exc
    if expected_owner is not None:
        parts = relative.parts
        if len(parts) < 3 or parts[0] != "users" or parts[1] != expected_owner:
            raise ValueError("storage key crosses a user boundary")
    return path


__all__ = [
    "artifact_key",
    "assert_no_symlink",
    "is_shared_object_key",
    "is_within",
    "knowledge_original_key",
    "knowledge_output_key",
    "knowledge_parsed_key",
    "object_key",
    "safe_owner",
    "safe_segment",
    "user_data_key",
    "user_profile_key",
    "user_root_key",
    "validate_key",
]
