"""Read-before-write guard for workspace file tools.

The guard is state-based and platform-owned: it tracks the hash observed by the
runtime after a successful read/write. It intentionally sits in front of tool
execution so a write cannot be approved or dispatched before the transcript has
seen the current file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.contracts import (
    ToolDescriptor,
    ToolExecutionResult,
    ToolGateway,
    ToolInvocation,
    UserContext,
)
from app.core.enums import ToolExecutionStatus

READ_TOOL = "platform_read_file"
WRITE_TOOLS = frozenset(
    {
        "platform_write_file",
        "platform_replace_in_file",
        "platform_delete_file",
    }
)


def relative_workspace_path(raw: Any) -> str | None:
    value = str(raw or "").replace("\\", "/").strip()
    if not value or value.startswith("/"):
        return None
    path = PurePosixPath(value)
    parts = [part for part in path.parts if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        return None
    return PurePosixPath(*parts).as_posix()


def file_digest(root: Path, relative: str) -> str | None:
    target = root / Path(*PurePosixPath(relative).parts)
    try:
        resolved = target.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    try:
        return hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError:
        return None


def check_write(
    *,
    workspace_path: str | None,
    tool_name: str,
    arguments: dict[str, Any],
    versions: dict[str, str],
) -> tuple[str | None, str | None]:
    """Return ``(relative_path, reason)``; reason is set when write is blocked."""

    if not workspace_path or tool_name not in WRITE_TOOLS:
        return None, None
    relative = relative_workspace_path(arguments.get("path"))
    if relative is None:
        return None, "path must be a relative path inside the workspace"
    root = Path(workspace_path).resolve()
    target = root / Path(*PurePosixPath(relative).parts)
    try:
        target.resolve().relative_to(root)
    except (OSError, ValueError):
        return relative, "path is outside the workspace"
    if not target.exists():
        return relative, None
    if target.is_dir() and tool_name == "platform_delete_file":
        # Directory deletion is covered by the approval floor; a file read
        # cannot observe a directory tree's version.
        return relative, None
    observed = versions.get(relative)
    current = file_digest(root, relative)
    if observed is None:
        return relative, "file exists but has not been read; call platform_read_file first"
    if current is None:
        return relative, "file disappeared or is not a regular file"
    if current != observed:
        return relative, "file changed since it was read; read it again before writing"
    return relative, None


def record_success(
    *,
    workspace_path: str | None,
    tool_name: str,
    arguments: dict[str, Any],
    versions: dict[str, str],
    truncated: bool = False,
) -> dict[str, str]:
    """Update the observed-version map after a successful file tool call."""

    if not workspace_path:
        return versions
    relative = relative_workspace_path(arguments.get("path"))
    if relative is None:
        return versions
    if truncated:
        # A partial read did not observe the tail; a whole-file write must
        # still be rejected until the full file is read.
        return versions
    if tool_name == READ_TOOL or tool_name in WRITE_TOOLS:
        digest = file_digest(Path(workspace_path).resolve(), relative)
        updated = dict(versions)
        if digest is None:
            updated.pop(relative, None)
        else:
            updated[relative] = digest
        return updated
    return versions


EventEmitter = Callable[[str, dict[str, Any]], Awaitable[Any]]


class GuardedToolGateway:
    """ToolGateway wrapper that enforces read-before-write for one execution.

    The wrapper is deliberately transport-agnostic: workflow tool nodes, Agent
    nodes inside a workflow, and any other caller that already goes through a
    ``ToolGateway`` get the same guard.  It does not replace the tool layer's
    ACL checks; ``inner.execute`` still resolves the workspace and authorizes
    the user.  This class only decides whether an observed file version permits
    a write.

    ``versions`` is a plain mapping so the workflow graph can checkpoint it in
    ``WorkflowState.file_versions`` and restore it when a paused graph resumes.
    """

    def __init__(
        self,
        inner: ToolGateway,
        *,
        workspace_path: str | None,
        emit: EventEmitter | None = None,
        versions: dict[str, str] | None = None,
    ) -> None:
        self.inner = inner
        self.workspace_path = workspace_path
        self._emit = emit
        self._versions = dict(versions or {})

    def set_versions(self, versions: dict[str, str] | None) -> None:
        self._versions = dict(versions or {})

    def export_versions(self) -> dict[str, str]:
        return dict(self._versions)

    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]:
        return await self.inner.describe(names, user)

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        arguments = dict(invocation.arguments or {})
        relative, reason = check_write(
            workspace_path=self.workspace_path,
            tool_name=invocation.tool_name,
            arguments=arguments,
            versions=self._versions,
        )
        if reason:
            path = relative or str(arguments.get("path") or "")[:1024]
            if self._emit is not None:
                await self._emit(
                    "file_write_blocked",
                    {
                        "tool_call_id": invocation.tool_call_id,
                        "tool_name": invocation.tool_name,
                        "path": path,
                        "reason": reason,
                    },
                )
            return ToolExecutionResult(
                ok=False,
                status=ToolExecutionStatus.DENIED.value,
                error=reason,
                output={
                    "code": "file_write_blocked",
                    "path": path,
                    "reason": reason,
                },
            )

        result = await self.inner.execute(invocation, user)
        if result.ok:
            output = result.output if isinstance(result.output, dict) else {}
            self._versions = record_success(
                workspace_path=self.workspace_path,
                tool_name=invocation.tool_name,
                arguments=arguments,
                versions=self._versions,
                truncated=bool(output.get("truncated")),
            )
        return result


__all__ = [
    "GuardedToolGateway",
    "READ_TOOL",
    "WRITE_TOOLS",
    "check_write",
    "file_digest",
    "record_success",
    "relative_workspace_path",
]
