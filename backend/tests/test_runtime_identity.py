from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from app.modules.runtime.context import render_platform_context
from app.modules.runtime.identity import (
    ENVIRONMENT_SOURCE,
    PLATFORM_VERSION,
    build_environment_snapshot,
    build_runtime_identity,
    render_environment_line,
)
from tests.test_runtime import USER, make_snapshot

NOW = datetime(2026, 12, 4, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_runtime_identity_maps_snapshot_and_user() -> None:
    snapshot = make_snapshot(agent_name="Finance Agent", version=7, mode="workflow")

    identity = build_runtime_identity(
        execution_id="exec-1",
        user=USER,
        snapshot=snapshot,
        conversation_id="conv-1",
    )

    assert identity.execution_id == "exec-1"
    assert identity.conversation_id == "conv-1"
    assert identity.user_id == USER.user_id
    assert identity.agent_id == snapshot.agent_id
    assert identity.agent_name == "Finance Agent"
    assert identity.agent_version == 7
    assert identity.mode == "workflow"


def test_environment_snapshot_without_workspace() -> None:
    environment = build_environment_snapshot(
        execution_id="exec-1",
        user=USER,
        snapshot=make_snapshot(),
        now=NOW,
    )

    assert environment.platform.version == PLATFORM_VERSION
    assert environment.platform.name
    assert environment.workspace_path is None
    assert environment.workspace_writable is False
    assert environment.captured_at == NOW
    line = render_environment_line(environment)
    assert "工作区=未采集" in line
    assert "可写=否" in line
    assert f"来源={ENVIRONMENT_SOURCE}" in line
    assert NOW.isoformat(timespec="seconds") in line


def test_environment_snapshot_with_workspace() -> None:
    environment = build_environment_snapshot(
        execution_id="exec-1",
        user=USER,
        snapshot=make_snapshot(),
        workspace_path="/data/workspace/exec-1",
        workspace_writable=True,
        now=NOW,
    )

    assert environment.workspace_path == "/data/workspace/exec-1"
    assert environment.workspace_writable is True
    line = render_environment_line(environment)
    assert "/data/workspace/exec-1" in line
    assert "可写=是" in line


def test_environment_snapshot_has_no_capability_facts() -> None:
    environment = build_environment_snapshot(
        execution_id="exec-1",
        user=USER,
        snapshot=make_snapshot(),
        workspace_path="/tmp/ws",
        workspace_writable=True,
        now=NOW,
    )

    rendered = render_environment_line(environment)
    serialized = json.dumps(environment.model_dump(mode="json"))
    for text in (rendered, serialized):
        lowered = text.lower()
        assert "capabilit" not in lowered
        assert "platform_capabilities" not in lowered
        assert "tool" not in lowered


def test_platform_context_renders_identity_and_environment() -> None:
    text = render_platform_context(
        user=USER,
        execution_id="exec-context",
        snapshot=make_snapshot(agent_name="Finance Agent", version=4, mode="agent"),
        now=NOW,
        conversation_id="conv-context",
        workspace_path="/tmp/ws",
        workspace_writable=True,
    )

    assert "平台:" in text
    assert f"v{PLATFORM_VERSION}" in text
    assert "Finance Agent v4" in text
    assert "id=aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" in text
    assert "mode=agent" in text
    assert "会话: conv-context" in text
    assert "工作区=/tmp/ws" in text
    assert "来源=runtime" in text
    assert "2026-12-04T09:30:00+08:00" in text
