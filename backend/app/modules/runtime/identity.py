"""Lightweight identity and environment facts for a single execution.

The snapshot is derived from data the runtime already holds. It never queries
the database, never resolves capabilities and never assumes a workspace: the
workspace fields are supplied by the caller when (and only when) facts exist.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.core.config import get_settings
from app.core.contracts import AgentSnapshot, UserContext

PLATFORM_VERSION = "0.1.0"
ENVIRONMENT_SOURCE = "runtime"


class PlatformIdentity(BaseModel):
    name: str
    version: str


class RuntimeIdentity(BaseModel):
    execution_id: str
    conversation_id: str | None = None
    user_id: str
    agent_id: str
    agent_name: str
    agent_version: int
    mode: str


class EnvironmentSnapshot(BaseModel):
    platform: PlatformIdentity
    runtime: RuntimeIdentity
    workspace_path: str | None = None
    workspace_writable: bool = False
    captured_at: datetime


def build_platform_identity() -> PlatformIdentity:
    return PlatformIdentity(name=get_settings().name, version=PLATFORM_VERSION)


def build_runtime_identity(
    *,
    execution_id: str,
    user: UserContext,
    snapshot: AgentSnapshot,
    conversation_id: str | None = None,
) -> RuntimeIdentity:
    return RuntimeIdentity(
        execution_id=execution_id,
        conversation_id=conversation_id,
        user_id=user.user_id,
        agent_id=snapshot.agent_id,
        agent_name=snapshot.agent_name,
        agent_version=snapshot.version,
        mode=snapshot.mode,
    )


def build_environment_snapshot(
    *,
    execution_id: str,
    user: UserContext,
    snapshot: AgentSnapshot,
    conversation_id: str | None = None,
    workspace_path: str | None = None,
    workspace_writable: bool = False,
    now: datetime | None = None,
) -> EnvironmentSnapshot:
    """Compose the per-run facts without touching the database or capabilities."""
    return EnvironmentSnapshot(
        platform=build_platform_identity(),
        runtime=build_runtime_identity(
            execution_id=execution_id,
            user=user,
            snapshot=snapshot,
            conversation_id=conversation_id,
        ),
        workspace_path=workspace_path,
        workspace_writable=workspace_writable,
        captured_at=now or datetime.now().astimezone(),
    )


def render_environment_line(environment: EnvironmentSnapshot) -> str:
    """Compact one-line rendering for the L0 platform context."""
    workspace = environment.workspace_path or "未采集"
    writable = "是" if environment.workspace_writable else "否"
    return (
        f"- 环境: 工作区={workspace}, 可写={writable}, "
        f"来源={ENVIRONMENT_SOURCE}, "
        f"采集={environment.captured_at.isoformat(timespec='seconds')}"
    )


__all__ = [
    "ENVIRONMENT_SOURCE",
    "PLATFORM_VERSION",
    "EnvironmentSnapshot",
    "PlatformIdentity",
    "RuntimeIdentity",
    "build_environment_snapshot",
    "build_platform_identity",
    "build_runtime_identity",
    "render_environment_line",
]
