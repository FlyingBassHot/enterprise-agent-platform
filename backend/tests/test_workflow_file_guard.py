from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.core.contracts import (
    ToolDescriptor,
    ToolExecutionResult,
    ToolInvocation,
    UserContext,
)
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.file_guard import GuardedToolGateway
from app.modules.workflow.executor import WorkflowRuntime
from app.modules.workflow.schemas import WorkflowDefinition, WorkflowNode
from tests.test_workflow_engine import (
    USER,
    FakeModel,
    FakeSink,
    make_snapshot,
    make_tool,
)


class LocalFileTools:
    """Minimal file-tool gateway that really reads/writes a temp workspace."""

    def __init__(
        self,
        root: Path,
        *,
        write_risk: str = "low",
        requires_approval: bool = False,
    ) -> None:
        self.root = root
        self.invocations: list[ToolInvocation] = []
        self.descriptors = {
            "platform_read_file": make_tool("platform_read_file"),
            "platform_write_file": make_tool(
                "platform_write_file",
                write_risk,
                requires_approval=requires_approval,
            ),
            "platform_replace_in_file": make_tool(
                "platform_replace_in_file", write_risk
            ),
            "platform_delete_file": make_tool(
                "platform_delete_file", write_risk, requires_approval=True
            ),
            "mutate": make_tool("mutate"),
        }

    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]:
        return [self.descriptors[name] for name in names if name in self.descriptors]

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        relative = str(invocation.arguments.get("path") or "")
        target = self.root / relative
        if invocation.tool_name == "platform_read_file":
            text = target.read_text(encoding="utf-8")
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"path": relative, "content": text, "truncated": False},
            )
        if invocation.tool_name == "platform_write_file":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(invocation.arguments.get("content") or ""), encoding="utf-8")
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"path": relative, "created": True},
            )
        if invocation.tool_name == "platform_replace_in_file":
            text = target.read_text(encoding="utf-8")
            old = str(invocation.arguments.get("old") or "")
            new = str(invocation.arguments.get("new") or "")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"path": relative},
            )
        if invocation.tool_name == "platform_delete_file":
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"path": relative, "deleted": True},
            )
        if invocation.tool_name == "mutate":
            target.write_text("changed externally", encoding="utf-8")
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"path": relative, "mutated": True},
            )
        raise AssertionError(f"unexpected tool {invocation.tool_name}")


def _tool_workflow(*nodes: WorkflowNode) -> WorkflowDefinition:
    return WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next=nodes[0].id),
            *nodes,
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ tool_output }}",
    )


def _write_node(path: str = "notes.txt", content: str = "two") -> WorkflowNode:
    return WorkflowNode(
        id="write",
        type="tool",
        config={
            "tool_name": "platform_write_file",
            "arguments": {"path": path, "content": content},
            "output_key": "tool_output",
        },
        next="end",
    )


def _read_node(path: str = "notes.txt") -> WorkflowNode:
    return WorkflowNode(
        id="read",
        type="tool",
        config={
            "tool_name": "platform_read_file",
            "arguments": {"path": path},
            "output_key": "tool_output",
        },
        next="write",
    )


async def _run_workflow(
    *,
    execution_id: str,
    definition: WorkflowDefinition,
    root: Path,
    tools: LocalFileTools,
    checkpointer: Any,
    sink: FakeSink | None = None,
) -> tuple[Any, FakeSink, LocalFileTools]:
    sink = sink or FakeSink()
    runtime = WorkflowRuntime(
        model_gateway=FakeModel(),
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
        workspace_path=str(root),
    )
    result = await runtime.run(
        execution_id=execution_id,
        snapshot=make_snapshot(definition),
        user=USER,
    )
    return result, sink, tools


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture
async def checkpointer(tmp_path: Path):
    saver = await create_checkpointer(str(tmp_path / "workflow.db"))
    yield saver
    await close_checkpointer(saver)


async def test_workflow_write_without_read_is_blocked(
    workspace: Path, checkpointer: Any
) -> None:
    target = workspace / "notes.txt"
    target.write_text("one", encoding="utf-8")
    tools = LocalFileTools(workspace)

    result, sink, tools = await _run_workflow(
        execution_id="exec-workflow-write-blocked",
        definition=_tool_workflow(_write_node()),
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )

    assert result.status == "failed"
    assert [item.tool_name for item in tools.invocations] == []
    blocked = sink.payloads("file_write_blocked")
    assert len(blocked) == 1
    assert blocked[0]["path"] == "notes.txt"
    assert "not been read" in blocked[0]["reason"]
    assert "content" not in blocked[0]


async def test_workflow_read_then_write_is_allowed(
    workspace: Path, checkpointer: Any
) -> None:
    target = workspace / "notes.txt"
    target.write_text("one", encoding="utf-8")
    tools = LocalFileTools(workspace)

    result, sink, tools = await _run_workflow(
        execution_id="exec-workflow-read-write",
        definition=_tool_workflow(_read_node(), _write_node()),
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )

    assert result.status == "completed"
    assert target.read_text(encoding="utf-8") == "two"
    assert [item.tool_name for item in tools.invocations] == [
        "platform_read_file",
        "platform_write_file",
    ]
    assert sink.payloads("file_write_blocked") == []


async def test_workflow_external_modification_blocks_write(
    workspace: Path,
    checkpointer: Any,
) -> None:
    target = workspace / "notes.txt"
    target.write_text("one", encoding="utf-8")

    blocked: list[dict[str, Any]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "file_write_blocked":
            blocked.append(payload)

    gateway = GuardedToolGateway(
        LocalFileTools(workspace),
        workspace_path=str(workspace),
        emit=emit,
    )
    read = await gateway.execute(
        ToolInvocation(
            tool_name="platform_read_file",
            arguments={"path": "notes.txt"},
            user_id=USER.user_id,
        ),
        USER,
    )
    assert read.ok
    target.write_text("changed externally", encoding="utf-8")
    write = await gateway.execute(
        ToolInvocation(
            tool_name="platform_write_file",
            arguments={"path": "notes.txt", "content": "two"},
            user_id=USER.user_id,
        ),
        USER,
    )

    assert write.ok is False
    assert write.status == "denied"
    assert blocked and blocked[0]["path"] == "notes.txt"
    assert "changed since it was read" in blocked[0]["reason"]


async def test_workflow_new_file_is_allowed_without_read(
    workspace: Path, checkpointer: Any
) -> None:
    tools = LocalFileTools(workspace)

    result, sink, tools = await _run_workflow(
        execution_id="exec-workflow-new-file",
        definition=_tool_workflow(_write_node(path="new.txt", content="hello")),
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )

    assert result.status == "completed"
    assert (workspace / "new.txt").read_text(encoding="utf-8") == "hello"
    assert sink.payloads("file_write_blocked") == []


async def test_workflow_read_versions_survive_approval_resume(
    workspace: Path, checkpointer: Any
) -> None:
    target = workspace / "notes.txt"
    target.write_text("one", encoding="utf-8")
    tools = LocalFileTools(workspace, write_risk="high", requires_approval=True)

    paused, first_sink, tools = await _run_workflow(
        execution_id="exec-workflow-resume-guard",
        definition=_tool_workflow(_read_node(), _write_node()),
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )
    assert paused.status == "waiting_approval"
    assert [item.tool_name for item in tools.invocations] == ["platform_read_file"]

    resumed_sink = FakeSink(approvals=first_sink.approvals)
    resumed_runtime = WorkflowRuntime(
        model_gateway=FakeModel(),
        tool_gateway=tools,
        sink=resumed_sink,
        checkpointer=checkpointer,
        workspace_path=str(workspace),
    )
    resumed = await resumed_runtime.resume(
        execution_id="exec-workflow-resume-guard",
        snapshot=make_snapshot(_tool_workflow(_read_node(), _write_node())),
        user=USER,
        decision={"approved": True, "comment": "ok"},
        interrupt_id=first_sink.interrupt_ids[paused.approval_ids[0]],
    )

    assert resumed.status == "completed"
    assert target.read_text(encoding="utf-8") == "two"
    assert [item.tool_name for item in tools.invocations] == [
        "platform_read_file",
        "platform_write_file",
    ]


async def test_workflow_directory_delete_still_pauses_for_approval(
    workspace: Path, checkpointer: Any
) -> None:
    directory = workspace / "folder"
    directory.mkdir()
    (directory / "file.txt").write_text("keep", encoding="utf-8")
    tools = LocalFileTools(workspace, write_risk="high")

    result, sink, tools = await _run_workflow(
        execution_id="exec-workflow-delete-approval",
        definition=_tool_workflow(
            WorkflowNode(
                id="delete",
                type="tool",
                config={
                    "tool_name": "platform_delete_file",
                    "arguments": {"path": "folder"},
                },
                next="end",
            )
        ),
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )

    assert result.status == "waiting_approval"
    assert tools.invocations == []
    assert directory.exists()
    assert sink.payloads("approval_required")


async def test_workflow_external_modification_blocks_later_write(
    workspace: Path, checkpointer: Any
) -> None:
    target = workspace / "notes.txt"
    target.write_text("one", encoding="utf-8")
    tools = LocalFileTools(workspace)
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="read"),
            WorkflowNode(
                id="read",
                type="tool",
                config={
                    "tool_name": "platform_read_file",
                    "arguments": {"path": "notes.txt"},
                    "output_key": "read_output",
                },
                next="mutate",
            ),
            WorkflowNode(
                id="mutate",
                type="tool",
                config={
                    "tool_name": "mutate",
                    "arguments": {"path": "notes.txt"},
                    "output_key": "mutate_output",
                },
                next="write",
            ),
            WorkflowNode(
                id="write",
                type="tool",
                config={
                    "tool_name": "platform_write_file",
                    "arguments": {"path": "notes.txt", "content": "two"},
                    "output_key": "write_output",
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ write_output }}",
    )

    result, sink, _tools = await _run_workflow(
        execution_id="exec-workflow-external-change",
        definition=definition,
        root=workspace,
        tools=tools,
        checkpointer=checkpointer,
    )

    assert result.status == "failed"
    assert target.read_text(encoding="utf-8") == "changed externally"
    assert sink.payloads("file_write_blocked")[0]["reason"] == (
        "file changed since it was read; read it again before writing"
    )


async def test_workflow_write_event_contains_no_file_content(
    workspace: Path, checkpointer: Any
) -> None:
    target = workspace / "notes.txt"
    target.write_text("secret body", encoding="utf-8")

    result, sink, _tools = await _run_workflow(
        execution_id="exec-workflow-event-shape",
        definition=_tool_workflow(_write_node(content="replacement")),
        root=workspace,
        tools=LocalFileTools(workspace),
        checkpointer=checkpointer,
    )

    assert result.status == "failed"
    event = sink.payloads("file_write_blocked")[0]
    assert event["path"] == "notes.txt"
    assert event["reason"]
    assert "secret body" not in str(event)
    assert "replacement" not in str(event)
