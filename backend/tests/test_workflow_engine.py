from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any

import pytest

from app.core.config import get_settings
from app.core.contracts import (
    AgentSnapshot,
    ChatMessage,
    ChatResult,
    ModelConfigResolver,
    RetrievalChunk,
    ToolCall,
    ToolContext,
    ToolDescriptor,
    ToolExecutionResult,
    ToolInvocation,
    ToolSpec,
    Usage,
    UserContext,
)
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.context import ApprovalHandle, LLMCallRecord
from app.modules.workflow.deep_research import (
    parse_gap_plan,
    parse_query_plan,
    select_quality_sources,
)
from app.modules.workflow.engine import evaluate_condition, render_text
from app.modules.workflow.executor import WorkflowRuntime
from app.modules.workflow.schemas import (
    RetryPolicy,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowSnapshot,
    validate_definition,
)

USER = UserContext(
    user_id="11111111-1111-1111-1111-111111111111",
    username="tester",
    display_name="Tester",
    permissions={"workflows:read", "workflows:write", "executions:write"},
)


def make_snapshot(
    definition: WorkflowDefinition,
    *,
    workflow_id: str = "wf-11111111",
    version: int = 1,
) -> WorkflowSnapshot:
    return WorkflowSnapshot(
        workflow_id=workflow_id,
        workflow_name="Test Workflow",
        owner_id=USER.user_id,
        version_id=f"ver-{version}",
        version=version,
        definition=definition,
    )


def make_tool(name: str = "echo", risk_level: str = "low", **overrides: Any) -> ToolDescriptor:
    base: dict[str, Any] = {
        "name": name,
        "description": f"{name} tool",
        "input_schema": {"type": "object", "properties": {}},
        "risk_level": risk_level,
        "timeout_seconds": 5,
    }
    base.update(overrides)
    return ToolDescriptor(**base)


def make_agent(**overrides: Any) -> AgentSnapshot:
    base: dict[str, Any] = {
        "agent_id": "agent-1",
        "agent_name": "Helper",
        "version_id": "av-1",
        "version": 1,
        "owner_id": USER.user_id,
        "system_prompt": "You are a deterministic helper.",
        "tool_names": [],
        "max_iterations": 6,
        "timeout_seconds": 30,
    }
    base.update(overrides)
    return AgentSnapshot(**base)


class FakeSink:
    def __init__(self, approvals: dict[str, dict[str, Any]] | None = None) -> None:
        self.events: list[dict[str, Any]] = []
        self.llm_calls: list[LLMCallRecord] = []
        self.approvals: dict[str, dict[str, Any]] = approvals if approvals is not None else {}
        self.interrupt_ids: dict[str, str] = {}
        self._counter = 0

    async def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> int:
        self.events.append({"type": event_type, "payload": payload or {}})
        self._counter += 1
        return self._counter

    async def record_llm_call(self, record: LLMCallRecord) -> None:
        self.llm_calls.append(record)

    async def request_approval(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        risk_level: str,
        kind: str = "tool_call",
        title: str | None = None,
        approval_key: str | None = None,
    ) -> ApprovalHandle:
        for approval_id, row in self.approvals.items():
            if (row.get("approval_key") or row["tool_call_id"]) == (
                approval_key or tool_call_id
            ):
                return ApprovalHandle(id=approval_id, created=False)
        approval_id = f"approval-{len(self.approvals) + 1}"
        self.approvals[approval_id] = {
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "arguments": arguments,
            "risk_level": risk_level,
            "kind": kind,
            "title": title,
            "approval_key": approval_key,
            "status": "pending",
        }
        return ApprovalHandle(id=approval_id, created=True)

    async def attach_interrupt_ids(self, mapping: dict[str, str]) -> None:
        self.interrupt_ids.update(mapping)

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]

    def payloads(self, event_type: str) -> list[dict[str, Any]]:
        return [event["payload"] for event in self.events if event["type"] == event_type]


class FakeModel:
    def __init__(
        self,
        script: Sequence[dict[str, Any]] | None = None,
        *,
        failures: int = 0,
        cancel: bool = False,
    ) -> None:
        self.script = list(script or [])
        self.failures = failures
        self.cancel = cancel
        self.calls: list[dict[str, Any]] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        return ModelConfigResolver(
            config_id=model_config_id or "model-config-1",
            provider_type="mock",
            provider_name="fake-provider",
            model="fake-model",
        )

    async def chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> ChatResult:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [tool.name for tool in tools],
                "model_config_id": model_config_id,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "execution_id": execution_id,
            }
        )
        if self.cancel:
            raise asyncio.CancelledError
        if self.failures:
            self.failures -= 1
            raise RuntimeError("transient model failure")
        message = self._compose(messages)
        return ChatResult(
            message=message,
            usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )

    async def health(self, model_config_id: str) -> tuple[bool, str]:
        return True, "ok"

    def _compose(self, messages: Sequence[ChatMessage]) -> ChatMessage:
        assistant_count = sum(1 for message in messages if message.role == "assistant")
        if self.script:
            step = self.script[min(assistant_count, len(self.script) - 1)]
        else:
            last_user = next(
                (message.content for message in reversed(messages) if message.role == "user"),
                "",
            )
            step = {"content": f"echo:{last_user}"}
        calls = [
            ToolCall(
                id=raw.get("id") or f"call_{assistant_count}_{position}",
                name=raw["name"],
                arguments=raw.get("arguments") or {},
            )
            for position, raw in enumerate(step.get("tool_calls") or [])
        ]
        return ChatMessage(role="assistant", content=step.get("content", ""), tool_calls=calls)


class FakeTools:
    def __init__(
        self,
        descriptors: Sequence[ToolDescriptor] = (),
        *,
        failures: int = 0,
        output: Any = None,
    ) -> None:
        self.descriptors = {descriptor.name: descriptor for descriptor in descriptors}
        self.failures = failures
        self.output = output
        self.invocations: list[ToolInvocation] = []

    async def describe(self, names: Sequence[str], user: UserContext) -> list[ToolDescriptor]:
        return [self.descriptors[name] for name in names if name in self.descriptors]

    async def execute(self, invocation: ToolInvocation, user: UserContext) -> ToolExecutionResult:
        self.invocations.append(invocation)
        if self.failures:
            self.failures -= 1
            raise RuntimeError("transient tool failure")
        output = self.output
        if output is None:
            output = {"tool": invocation.tool_name, "arguments": invocation.arguments}
        return ToolExecutionResult(ok=True, status="success", output=output, duration_ms=1)


class FakeKnowledge:
    def __init__(self, chunks: Sequence[RetrievalChunk] = ()) -> None:
        self.chunks = list(chunks)
        self.queries: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int = 5,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]:
        self.queries.append(
            {
                "knowledge_base_ids": list(knowledge_base_ids),
                "query": query,
                "top_k": top_k,
                "metadata_filter": metadata_filter,
            }
        )
        return self.chunks[:top_k]


class FakeLoader:
    def __init__(self, snapshot: AgentSnapshot) -> None:
        self.snapshot = snapshot
        self.loaded: list[str] = []

    async def load_published(self, agent_id: str) -> AgentSnapshot:
        self.loaded.append(agent_id)
        return self.snapshot


@pytest.fixture
async def checkpointer(tmp_path):
    saver = await create_checkpointer(str(tmp_path / "workflow.db"))
    yield saver
    await close_checkpointer(saver)


def make_runtime(
    *,
    model: FakeModel | None = None,
    tools: FakeTools | None = None,
    knowledge: FakeKnowledge | None = None,
    loader: FakeLoader | None = None,
    sink: FakeSink | None = None,
    checkpointer: Any = None,
) -> WorkflowRuntime:
    return WorkflowRuntime(
        model_gateway=model or FakeModel(),
        tool_gateway=tools or FakeTools(),
        knowledge_gateway=knowledge,
        agent_loader=loader,
        sink=sink or FakeSink(),
        checkpointer=checkpointer,
    )


# ---------------------------------------------------------------------------
# Templates and conditions
# ---------------------------------------------------------------------------


def test_render_and_condition_helpers() -> None:
    variables = {"name": "Ada", "user": {"score": 12}, "tags": ["x", "y"], "flag": False}
    assert render_text("Hello {{ name }} / {{ user.score }}", variables) == "Hello Ada / 12"
    assert render_text("{{ missing }}", variables) == "{{ missing }}"
    assert render_text("{{ tags }}", variables) == '["x", "y"]'
    assert evaluate_condition("user.score >= 10", variables) is True
    assert evaluate_condition("not user.score < 10", variables) is True
    assert evaluate_condition("tags contains 'x'", variables) is True
    assert evaluate_condition("flag == false", variables) is True
    assert evaluate_condition("name == 'Grace'", variables) is False
    with pytest.raises(ValueError):
        evaluate_condition("no operator here", variables)


# ---------------------------------------------------------------------------
# Linear + condition
# ---------------------------------------------------------------------------


async def test_linear_start_llm_end(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="gen"),
            WorkflowNode(
                id="gen",
                type="llm",
                name="Generate",
                config={"prompt": "Hello {{ name }}", "output_key": "llm_output"},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ llm_output }}",
    )
    sink = FakeSink()
    model = FakeModel()
    runtime = make_runtime(model=model, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-linear",
        snapshot=make_snapshot(definition),
        user=USER,
        input_text="hi",
        variables={"name": "Ada"},
    )

    assert result.status == "completed"
    assert result.output_text == "echo:Hello Ada"
    assert result.usage == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    assert result.output_payload["workflow_id"] == "wf-11111111"
    assert result.output_payload["workflow_version"] == 1
    assert set(result.output_payload["node_outputs"]) == {"start", "gen", "end"}
    assert model.calls[0]["messages"][-1].content == "Hello Ada"
    types = sink.types()
    assert types.count("workflow_node_started") == 3
    assert types.count("workflow_node_completed") == 3
    assert "message_completed" in types
    assert sink.llm_calls[0].provider == "fake-provider"


async def _run_condition(branch: str, variables: dict[str, Any], checkpointer: Any) -> str:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="check"),
            WorkflowNode(
                id="check",
                type="condition",
                config={"expression": "user.score >= 10"},
                on_true="high",
                on_false="low",
            ),
            WorkflowNode(
                id="high",
                type="llm",
                config={"prompt": "HIGH", "output_key": "llm_output"},
                next="end",
            ),
            WorkflowNode(
                id="low",
                type="llm",
                config={"prompt": "LOW", "output_key": "llm_output"},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ llm_output }}",
    )
    sink = FakeSink()
    model = FakeModel([{"content": branch}])
    runtime = make_runtime(model=model, sink=sink, checkpointer=checkpointer)
    result = await runtime.run(
        execution_id=f"exec-condition-{branch}",
        snapshot=make_snapshot(definition, workflow_id=f"wf-{branch}"),
        user=USER,
        variables=variables,
    )
    assert result.status == "completed"
    run_nodes = [step["node_id"] for step in result.output_payload["steps"]]
    assert ("high" in run_nodes) is (branch == "HIGH")
    assert ("low" in run_nodes) is (branch == "LOW")
    return result.output_text or ""


async def test_condition_routes_true_and_false(checkpointer) -> None:
    assert await _run_condition("HIGH", {"user": {"score": 12}}, checkpointer) == "HIGH"
    assert await _run_condition("LOW", {"user": {"score": 3}}, checkpointer) == "LOW"


# ---------------------------------------------------------------------------
# Tool node
# ---------------------------------------------------------------------------


async def test_tool_node_executes_and_renders_arguments(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="call"),
            WorkflowNode(
                id="call",
                type="tool",
                config={
                    "tool_name": "echo",
                    "arguments": {"value": "{{ topic }}", "nested": {"count": 2}},
                    "output_key": "tool_output",
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ tool_output }}",
    )
    sink = FakeSink()
    tools = FakeTools([make_tool("echo")])
    runtime = make_runtime(tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-tool",
        snapshot=make_snapshot(definition),
        user=USER,
        variables={"topic": "alpha"},
    )

    assert result.status == "completed"
    assert len(tools.invocations) == 1
    assert tools.invocations[0].approved is True
    assert tools.invocations[0].arguments == {"value": "alpha", "nested": {"count": 2}}
    assert "alpha" in (result.output_text or "")
    types = sink.types()
    assert "tool_call_started" in types
    assert "tool_call_completed" in types
    assert sink.payloads("tool_call_completed")[0]["ok"] is True


async def test_high_risk_tool_pauses_for_approval_and_resumes(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="call"),
            WorkflowNode(
                id="call",
                type="tool",
                config={"tool_name": "wire_money", "arguments": {"amount": 1000}},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ tool_output }}",
    )
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high", requires_approval=True)])
    runtime = make_runtime(tools=tools, sink=sink, checkpointer=checkpointer)

    paused = await runtime.run(
        execution_id="exec-tool-approval",
        snapshot=make_snapshot(definition),
        user=USER,
    )
    assert paused.status == "waiting_approval"
    assert paused.approval_ids == ["approval-1"]
    assert "approval_required" in sink.types()
    assert tools.invocations == []
    interrupt_id = sink.interrupt_ids[paused.approval_ids[0]]

    resumed_sink = FakeSink(approvals=sink.approvals)
    resumed_runtime = make_runtime(tools=tools, sink=resumed_sink, checkpointer=checkpointer)
    resumed = await resumed_runtime.resume(
        execution_id="exec-tool-approval",
        snapshot=make_snapshot(definition),
        user=USER,
        decision={"approved": True, "comment": "ok"},
        interrupt_id=interrupt_id,
    )

    assert resumed.status == "completed"
    assert len(tools.invocations) == 1
    assert tools.invocations[0].approved is True
    assert "approval_resolved" in resumed_sink.types()
    assert resumed_sink.payloads("approval_resolved")[0]["approved"] is True


# ---------------------------------------------------------------------------
# Approval node
# ---------------------------------------------------------------------------


def _approval_definition(on_reject: str = "fail") -> WorkflowDefinition:
    return WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="approve"),
            WorkflowNode(
                id="approve",
                type="approval",
                name="Approve deploy",
                config={
                    "title": "Approve deploy",
                    "description": "Deploy to production",
                    "on_reject": on_reject,
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ approve }}",
    )


async def test_approval_node_pauses_and_approves(checkpointer) -> None:
    definition = _approval_definition()
    sink = FakeSink()
    runtime = make_runtime(sink=sink, checkpointer=checkpointer)

    paused = await runtime.run(
        execution_id="exec-approval-node",
        snapshot=make_snapshot(definition),
        user=USER,
    )
    assert paused.status == "waiting_approval"
    assert paused.approval_ids == ["approval-1"]
    assert sink.approvals["approval-1"]["kind"] == "workflow_node"
    interrupt_id = sink.interrupt_ids["approval-1"]

    resumed_sink = FakeSink(approvals=sink.approvals)
    resumed_runtime = make_runtime(sink=resumed_sink, checkpointer=checkpointer)
    resumed = await resumed_runtime.resume(
        execution_id="exec-approval-node",
        snapshot=make_snapshot(definition),
        user=USER,
        decision={"approved": True, "comment": "ship it"},
        interrupt_id=interrupt_id,
    )

    assert resumed.status == "completed"
    assert resumed.output_text is not None
    assert json.loads(resumed.output_text)["approved"] is True
    assert "approval_resolved" in resumed_sink.types()


async def test_approval_node_reject_fails(checkpointer) -> None:
    definition = _approval_definition("fail")
    sink = FakeSink()
    runtime = make_runtime(sink=sink, checkpointer=checkpointer)
    paused = await runtime.run(
        execution_id="exec-approval-fail",
        snapshot=make_snapshot(definition),
        user=USER,
    )
    assert paused.status == "waiting_approval"

    resumed = await runtime.resume(
        execution_id="exec-approval-fail",
        snapshot=make_snapshot(definition),
        user=USER,
        decision={"approved": False, "comment": "not now"},
        interrupt_id=sink.interrupt_ids["approval-1"],
    )

    assert resumed.status == "failed"
    assert resumed.error is not None
    assert "rejected" in resumed.error
    assert "workflow_node_failed" in sink.types()


async def test_approval_node_reject_continue(checkpointer) -> None:
    definition = _approval_definition("continue")
    sink = FakeSink()
    runtime = make_runtime(sink=sink, checkpointer=checkpointer)
    paused = await runtime.run(
        execution_id="exec-approval-continue",
        snapshot=make_snapshot(definition),
        user=USER,
    )
    assert paused.status == "waiting_approval"

    resumed = await runtime.resume(
        execution_id="exec-approval-continue",
        snapshot=make_snapshot(definition),
        user=USER,
        decision={"approved": False, "comment": "skip"},
        interrupt_id=sink.interrupt_ids["approval-1"],
    )

    assert resumed.status == "completed"
    assert resumed.output_text is not None
    assert json.loads(resumed.output_text)["approved"] is False
    step = next(item for item in resumed.output_payload["steps"] if item["node_id"] == "approve")
    assert step["status"] == "rejected"


# ---------------------------------------------------------------------------
# Knowledge node
# ---------------------------------------------------------------------------


async def test_knowledge_node_records_citations(checkpointer) -> None:
    chunks = [
        RetrievalChunk(
            chunk_id="c1",
            document_id="d1",
            document_title="Runbook",
            knowledge_base_id="kb-1",
            content="Restart the service.",
            score=0.9,
        ),
        RetrievalChunk(
            chunk_id="c2",
            document_id="d2",
            document_title="FAQ",
            knowledge_base_id="kb-1",
            content="Use the status page.",
            score=0.5,
        ),
    ]
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="lookup"),
            WorkflowNode(
                id="lookup",
                type="knowledge",
                config={
                    "knowledge_base_ids": ["kb-1"],
                    "query": "How do I fix {{ topic }}?",
                    "top_k": 2,
                    "output_key": "knowledge",
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ knowledge }}",
    )
    sink = FakeSink()
    knowledge = FakeKnowledge(chunks)
    runtime = make_runtime(knowledge=knowledge, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-knowledge",
        snapshot=make_snapshot(definition),
        user=USER,
        variables={"topic": "billing"},
    )

    assert result.status == "completed"
    assert knowledge.queries[0]["query"] == "How do I fix billing?"
    assert knowledge.queries[0]["top_k"] == 2
    assert len(result.output_payload["citations"]) == 2
    assert result.output_payload["citations"][0]["document_title"] == "Runbook"
    assert "Restart the service." in (result.output_text or "")
    event = sink.payloads("knowledge_retrieved")[0]
    assert event["count"] == 2


# ---------------------------------------------------------------------------
# Agent node
# ---------------------------------------------------------------------------


def _agent_definition(agent_id: str = "agent-1") -> WorkflowDefinition:
    return WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="delegate"),
            WorkflowNode(
                id="delegate",
                type="agent",
                config={
                    "agent_id": agent_id,
                    "input": "Handle {{ topic }}",
                    "output_key": "agent_output",
                    "max_iterations": 4,
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ agent_output }}",
    )


async def test_agent_node_runs_low_risk_tool_loop(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"value": "from-agent"}}]},
            {"content": "agent final"},
        ]
    )
    loader = FakeLoader(make_agent(tool_names=["echo"]))
    runtime = make_runtime(
        model=model, tools=tools, loader=loader, sink=sink, checkpointer=checkpointer
    )

    result = await runtime.run(
        execution_id="exec-agent",
        snapshot=make_snapshot(_agent_definition()),
        user=USER,
        variables={"topic": "billing"},
    )

    assert result.status == "completed"
    assert result.output_text == "agent final"
    assert loader.loaded == ["agent-1"]
    assert len(tools.invocations) == 1
    assert tools.invocations[0].approved is False
    assert tools.invocations[0].arguments == {"value": "from-agent"}
    assert model.calls[0]["tools"] == ["echo"]
    assert model.calls[0]["messages"][-1].content == "Handle billing"
    types = sink.types()
    assert types.count("message_completed") == 2
    assert "tool_call_started" in types and "tool_call_completed" in types
    assert len(sink.llm_calls) == 2


async def test_agent_node_rejects_high_risk_tools(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high")])
    loader = FakeLoader(make_agent(tool_names=["wire_money"]))
    runtime = make_runtime(tools=tools, loader=loader, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-agent-blocked",
        snapshot=make_snapshot(_agent_definition()),
        user=USER,
    )

    assert result.status == "failed"
    assert result.error is not None
    assert "require approval" in result.error
    assert tools.invocations == []


# ---------------------------------------------------------------------------
# Retry, validation, cancellation
# ---------------------------------------------------------------------------


async def test_retry_succeeds_after_transient_failure(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="gen"),
            WorkflowNode(
                id="gen",
                type="llm",
                config={"prompt": "retry me", "output_key": "llm_output"},
                next="end",
                retry=RetryPolicy(max_attempts=2, backoff_seconds=0),
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ llm_output }}",
    )
    sink = FakeSink()
    model = FakeModel([{"content": "recovered"}], failures=1)
    runtime = make_runtime(model=model, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-retry",
        snapshot=make_snapshot(definition),
        user=USER,
    )

    assert result.status == "completed"
    assert result.output_text == "recovered"
    assert len(model.calls) == 2
    assert [record.status for record in sink.llm_calls] == ["failed", "success"]


async def test_invalid_definition_rejected_before_graph(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start"),
            WorkflowNode(id="end", type="end"),
        ]
    )
    model = FakeModel()
    sink = FakeSink()
    runtime = make_runtime(model=model, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-invalid",
        snapshot=make_snapshot(definition),
        user=USER,
    )

    assert result.status == "failed"
    assert result.error is not None
    assert result.error.startswith("invalid workflow definition")
    assert model.calls == []
    assert sink.events == []


async def test_cancellation_propagates(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="gen"),
            WorkflowNode(
                id="gen",
                type="llm",
                config={"prompt": "cancel me", "output_key": "llm_output"},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ llm_output }}",
    )
    runtime = make_runtime(model=FakeModel(cancel=True), sink=FakeSink(), checkpointer=checkpointer)

    with pytest.raises(asyncio.CancelledError):
        await runtime.run(
            execution_id="exec-cancel",
            snapshot=make_snapshot(definition),
            user=USER,
        )


async def test_agent_node_enforces_agent_required_permissions(checkpointer) -> None:
    loader = FakeLoader(make_agent(required_permissions=["restricted:read"]))
    runtime = make_runtime(loader=loader, sink=FakeSink(), checkpointer=checkpointer)
    result = await runtime.run(
        execution_id="exec-agent-denied",
        snapshot=make_snapshot(_agent_definition()),
        user=USER,
    )
    assert result.status == "failed"
    assert "requires permissions" in (result.error or "")


async def test_agent_node_denies_tools_that_are_not_bound(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low"), make_tool("dangerous", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "dangerous", "arguments": {"value": "x"}}]},
            {"content": "agent final"},
        ]
    )
    loader = FakeLoader(make_agent(tool_names=["echo"]))
    runtime = make_runtime(
        model=model, tools=tools, loader=loader, sink=sink, checkpointer=checkpointer
    )

    result = await runtime.run(
        execution_id="exec-agent-unbound",
        snapshot=make_snapshot(_agent_definition()),
        user=USER,
        variables={"topic": "billing"},
    )

    assert result.status == "completed", result.error
    assert tools.invocations == []
    denied = [
        event["payload"]
        for event in sink.events
        if event["type"] == "tool_call_completed"
    ]
    assert denied and denied[-1]["error_code"] == "tool_not_bound"


# ---------------------------------------------------------------------------
# Deep research node
# ---------------------------------------------------------------------------


class DeepResearchTools:
    """Fake search/fetch gateway; no network is involved."""

    def __init__(
        self,
        search_results: dict[str, list[dict[str, str]]],
        pages: dict[str, dict[str, Any]],
    ) -> None:
        self.descriptors = {
            "platform_web_search": make_tool("platform_web_search"),
            "platform_web_fetch": make_tool("platform_web_fetch"),
        }
        self.search_results = search_results
        self.pages = pages
        self.invocations: list[ToolInvocation] = []
        self.searches: list[str] = []
        self.fetches: list[str] = []

    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]:
        return [self.descriptors[name] for name in names if name in self.descriptors]

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        if invocation.tool_name == "platform_web_search":
            query = str(invocation.arguments.get("query") or "")
            self.searches.append(query)
            results = self.search_results.get(query, [])
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"query": query, "count": len(results), "results": results},
                duration_ms=1,
            )
        url = str(invocation.arguments.get("url") or "")
        self.fetches.append(url)
        page = self.pages.get(url)
        if page is None:
            return ToolExecutionResult(
                ok=False, status="failed", error="fetch failed", duration_ms=1
            )
        return ToolExecutionResult(
            ok=True, status="success", output=dict(page), duration_ms=1
        )


class UnconfiguredSearchTools(DeepResearchTools):
    """Delegates search to the real tool so the APP_SEARCH_URL failure is real."""

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        if invocation.tool_name == "platform_web_search":
            from app.core.exceptions import ToolError
            from app.modules.tool.builtin.search import web_search_tool

            self.invocations.append(invocation)
            self.searches.append(str(invocation.arguments.get("query") or ""))
            try:
                output = await web_search_tool(
                    invocation.arguments,
                    ToolContext(user=user, tool_name=invocation.tool_name),
                )
            except ToolError as exc:
                return ToolExecutionResult(
                    ok=False, status="failed", error=str(exc), duration_ms=1
                )
            return ToolExecutionResult(
                ok=True, status="success", output=output, duration_ms=1
            )
        return await super().execute(invocation, user)


class SequentialModel(FakeModel):
    """Returns one canned reply per model call (planning, then synthesis)."""

    def __init__(self, replies: Sequence[str]) -> None:
        super().__init__()
        self.replies = list(replies)

    async def chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> ChatResult:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [tool.name for tool in tools],
                "model_config_id": model_config_id,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "execution_id": execution_id,
            }
        )
        reply = (
            self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
            if self.replies
            else ""
        )
        return ChatResult(
            message=ChatMessage(role="assistant", content=reply),
            usage=Usage(prompt_tokens=4, completion_tokens=2, total_tokens=6),
        )


def _deep_research_definition(
    config: dict[str, Any] | None = None,
) -> WorkflowDefinition:
    return WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="research"),
            WorkflowNode(
                id="research",
                type="deep_research",
                name="Deep research",
                config=config or {},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ research_report }}",
    )


async def test_deep_research_plans_searches_fetches_and_cites(checkpointer) -> None:
    search_results = {
        "q1": [
            {"title": "Alpha", "url": "https://a.test/alpha", "snippet": "alpha snippet"},
            {"title": "Beta", "url": "https://b.test/beta", "snippet": "beta snippet"},
        ],
        "q2": [
            {"title": "Beta", "url": "https://b.test/beta", "snippet": "beta snippet"},
            {"title": "Gamma", "url": "https://c.test/gamma", "snippet": "gamma snippet"},
        ],
        "q3": [
            {"title": "Delta", "url": "https://d.test/delta", "snippet": "delta snippet"}
        ],
    }
    pages = {
        "https://a.test/alpha": {
            "url": "https://a.test/alpha",
            "final_url": "https://a.test/alpha",
            "title": "Alpha page",
            "text": "Alpha evidence supports the first finding.",
        },
        "https://b.test/beta": {
            "url": "https://b.test/beta",
            "final_url": "https://b.test/beta?ref=research",
            "title": "Beta page",
            "text": "Beta evidence appears in two result sets.",
        },
        "https://c.test/gamma": {
            "url": "https://c.test/gamma",
            "final_url": "https://c.test/gamma",
            "title": "Gamma page",
            "text": "Gamma evidence is secondary.",
        },
        "https://d.test/delta": {
            "url": "https://d.test/delta",
            "final_url": "https://d.test/delta",
            "title": "Delta page",
            "text": "Delta evidence is a single result.",
        },
    }
    model = SequentialModel(
        [
            json.dumps({"queries": ["q1", "q2", "q3"]}),
            "# Findings\n\nAlpha [1], beta [2], delta [3] and gamma [4] agree.",
        ]
    )
    sink = FakeSink()
    tools = DeepResearchTools(search_results, pages)
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research",
        snapshot=make_snapshot(_deep_research_definition({"max_rounds": 1})),
        user=USER,
        input_text="What changed in the market?",
    )

    assert result.status == "completed", result.error
    assert result.error is None
    assert tools.searches == ["q1", "q2", "q3"]
    assert tools.fetches == [
        "https://b.test/beta",
        "https://a.test/alpha",
        "https://d.test/delta",
        "https://c.test/gamma",
    ]
    citations = result.output_payload["citations"]
    assert [item["url"] for item in citations] == [
        "https://b.test/beta?ref=research",
        "https://a.test/alpha",
        "https://d.test/delta",
        "https://c.test/gamma",
    ]
    assert [item["index"] for item in citations] == [1, 2, 3, 4]
    assert citations[0]["title"] == "Beta page"
    assert citations[0]["snippet"] == "beta snippet"
    assert result.output_text is not None
    assert result.output_text.startswith("# Findings")
    assert "## Sources" in result.output_text
    assert "https://b.test/beta?ref=research" in result.output_text
    assert result.output_payload["node_outputs"]["research"] == result.output_text
    assert result.usage == {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}
    assert len(model.calls) == 2
    assert "Sources:" in model.calls[1]["messages"][-1].content
    assert "[1] Beta page" in model.calls[1]["messages"][-1].content

    planned = sink.payloads("deep_research_planned")[0]
    assert planned["queries"] == ["q1", "q2", "q3"]
    assert sink.payloads("deep_research_sources_ready")[0]["count"] == 4
    assert sink.types().count("tool_call_started") == 7
    assert sink.types().count("tool_call_completed") == 7
    assert "message_completed" in sink.types()
    completed = sink.payloads("deep_research_completed")[0]
    assert completed["report_chars"] == len(result.output_text)
    assert len(sink.llm_calls) == 2


async def test_deep_research_surfaces_unconfigured_search(
    monkeypatch: pytest.MonkeyPatch, checkpointer
) -> None:
    monkeypatch.setattr(get_settings(), "search_url", "", raising=False)
    sink = FakeSink()
    tools = UnconfiguredSearchTools({}, {})
    model = SequentialModel([json.dumps({"queries": ["q1", "q2"]})])
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research-unconfigured",
        snapshot=make_snapshot(_deep_research_definition()),
        user=USER,
        input_text="What changed in the market?",
    )

    assert result.status == "failed"
    assert result.error is not None
    assert "APP_SEARCH_URL" in result.error
    assert tools.searches == ["q1", "q2"]
    assert tools.fetches == []
    assert len(model.calls) == 1
    assert result.output_payload["citations"] == []
    assert sink.payloads("deep_research_query_failed")
    assert "deep_research_completed" not in sink.types()
    failed = sink.payloads("workflow_node_failed")[0]
    assert "APP_SEARCH_URL" in failed["error"]


async def test_deep_research_without_results_fails_clearly(checkpointer) -> None:
    sink = FakeSink()
    tools = DeepResearchTools({"q1": [], "q2": []}, {})
    model = SequentialModel([json.dumps({"queries": ["q1", "q2"]})])
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research-empty",
        snapshot=make_snapshot(_deep_research_definition()),
        user=USER,
        input_text="An obscure question",
    )

    assert result.status == "failed"
    assert result.error is not None and "search failed" in result.error
    assert tools.fetches == []
    assert len(model.calls) == 1
    assert "deep_research_completed" not in sink.types()


def test_parse_query_plan_handles_json_and_plain_lists() -> None:
    assert parse_query_plan(
        '{"queries": ["alpha", "beta", "alpha"]}', question="topic", maximum=4
    ) == ["alpha", "beta"]
    assert parse_query_plan("1. alpha\n2. beta", question="topic", maximum=4) == [
        "alpha",
        "beta",
    ]
    assert parse_query_plan(
        '{"queries": ["alpha"]}', question="topic", maximum=4
    ) == ["alpha", "topic"]
    with pytest.raises(ValueError):
        parse_query_plan("", question="topic", maximum=4)


def test_deep_research_definition_validation() -> None:
    definition = _deep_research_definition(
        {
            "max_queries": 1,
            "max_rounds": 4,
            "followup_queries": 3,
            "max_sources": 99,
            "output_key": "bad key",
        }
    )
    result = validate_definition(definition)
    assert not result.valid
    errors = " ".join(result.errors)
    assert "max_queries" in errors
    assert "max_rounds" in errors
    assert "followup_queries" in errors
    assert "max_sources" in errors
    assert "output_key" in errors


# ---------------------------------------------------------------------------
# Deep research v2: rounds, gaps, quality ranking, citation verification
# ---------------------------------------------------------------------------


async def test_deep_research_two_rounds_gap_queries_and_dedupe(checkpointer) -> None:
    search_results = {
        "q1": [
            {"title": "Alpha", "url": "https://a.test/alpha", "snippet": "alpha snippet"},
            {"title": "Beta", "url": "https://b.test/beta", "snippet": "beta snippet"},
        ],
        "q2": [
            {"title": "Beta", "url": "https://b.test/beta", "snippet": "beta snippet"},
            {"title": "Gamma", "url": "https://c.test/gamma", "snippet": "gamma snippet"},
        ],
        "q3": [
            {"title": "Delta", "url": "https://d.test/delta", "snippet": "delta snippet"}
        ],
        "q4": [
            {"title": "Echo", "url": "https://e.test/echo", "snippet": "echo snippet"},
            {"title": "Beta", "url": "https://b.test/beta", "snippet": "beta snippet"},
        ],
        "q5": [
            {"title": "Echo", "url": "https://e.test/echo", "snippet": "echo snippet"},
            {
                "title": "Foxtrot",
                "url": "https://f.test/foxtrot",
                "snippet": "foxtrot snippet",
            },
        ],
    }
    pages = {
        "https://a.test/alpha": {
            "url": "https://a.test/alpha",
            "final_url": "https://a.test/alpha",
            "title": "Alpha page",
            "text": "Alpha evidence.",
        },
        "https://b.test/beta": {
            "url": "https://b.test/beta",
            "final_url": "https://b.test/beta?ref=research",
            "title": "Beta page",
            "text": "Beta evidence used by both rounds.",
        },
        "https://c.test/gamma": {
            "url": "https://c.test/gamma",
            "final_url": "https://c.test/gamma",
            "title": "Gamma page",
            "text": "Gamma evidence is weaker.",
        },
        "https://d.test/delta": {
            "url": "https://d.test/delta",
            "final_url": "https://d.test/delta",
            "title": "Delta page",
            "text": "Delta evidence.",
        },
        "https://e.test/echo": {
            "url": "https://e.test/echo",
            "final_url": "https://e.test/echo",
            "title": "Echo page",
            "text": "Echo evidence fills the missing funding gap.",
        },
        "https://f.test/foxtrot": {
            "url": "https://f.test/foxtrot",
            "final_url": "https://b.test/beta?ref=research",
            "title": "Beta mirror",
            "text": "A duplicate of the beta page.",
        },
    }
    model = SequentialModel(
        [
            json.dumps({"queries": ["q1", "q2", "q3"]}),
            json.dumps(
                {"missing": ["recent funding"], "queries": ["q4", "q5"]}
            ),
            "# Report\n\nBeta [1], Echo [2], Alpha [3] and Delta [4].",
        ]
    )
    sink = FakeSink()
    tools = DeepResearchTools(search_results, pages)
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research-v2",
        snapshot=make_snapshot(_deep_research_definition()),
        user=USER,
        input_text="What changed in the market?",
    )

    assert result.status == "completed", result.error
    assert tools.searches == ["q1", "q2", "q3", "q4", "q5"]
    assert tools.fetches == [
        "https://b.test/beta",
        "https://a.test/alpha",
        "https://d.test/delta",
        "https://c.test/gamma",
        "https://e.test/echo",
        "https://f.test/foxtrot",
    ]
    gap = sink.payloads("deep_research_gap_planned")[0]
    assert gap["round"] == 2
    assert gap["queries"] == ["q4", "q5"]
    assert gap["missing"] == ["recent funding"]
    rounds = [payload["round"] for payload in sink.payloads("deep_research_round_started")]
    assert rounds == [1, 2]

    citations = result.output_payload["citations"]
    assert [item["url"] for item in citations] == [
        "https://b.test/beta?ref=research",
        "https://e.test/echo",
        "https://a.test/alpha",
        "https://d.test/delta",
    ]
    assert len({item["url"] for item in citations}) == 4
    assert all("f.test" not in item["url"] for item in citations)
    ready = sink.payloads("deep_research_sources_ready")[0]
    assert ready["count"] == 4
    assert ready["rounds"] == 2
    assert ready["dropped"] == 1

    assert result.output_text is not None
    assert "## Sources" in result.output_text
    assert "https://e.test/echo" in result.output_text
    assert "https://c.test/gamma" not in result.output_text
    assert "https://f.test/foxtrot" not in result.output_text
    assert result.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "total_tokens": 18,
    }
    assert len(model.calls) == 3
    gap_prompt = model.calls[1]["messages"][-1].content
    assert "Current source summaries" in gap_prompt
    assert "Beta page" in gap_prompt
    synthesis_prompt = model.calls[2]["messages"][-1].content
    assert "Echo page" in synthesis_prompt

    check = result.output_payload["citation_check"]
    assert check["ok"] is True
    assert check["retried"] is False
    assert check["source_count"] == 4
    assert check["cited"] == [1, 2, 3, 4]
    assert check["coverage"] == 1.0
    assert sink.payloads("deep_research_citation_check")[0]["citation_check"] == check
    completed = sink.payloads("deep_research_completed")[0]
    assert completed["rounds"] == 2
    assert completed["citation_check"] == check


async def test_deep_research_citation_retry_succeeds(checkpointer) -> None:
    search_results = {
        "q1": [
            {"title": "Alpha", "url": "https://a.test/alpha", "snippet": "alpha"}
        ],
        "q2": [{"title": "Beta", "url": "https://b.test/beta", "snippet": "beta"}],
    }
    pages = {
        "https://a.test/alpha": {
            "url": "https://a.test/alpha",
            "final_url": "https://a.test/alpha",
            "title": "Alpha page",
            "text": "Alpha evidence.",
        },
        "https://b.test/beta": {
            "url": "https://b.test/beta",
            "final_url": "https://b.test/beta",
            "title": "Beta page",
            "text": "Beta evidence.",
        },
    }
    model = SequentialModel(
        [
            json.dumps({"queries": ["q1", "q2"]}),
            "# Draft\n\nThis draft has no citations.",
            "# Corrected\n\nAlpha supports the claim [1].",
        ]
    )
    sink = FakeSink()
    tools = DeepResearchTools(search_results, pages)
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research-cite-retry",
        snapshot=make_snapshot(_deep_research_definition({"max_rounds": 1})),
        user=USER,
        input_text="What changed in the market?",
    )

    assert result.status == "completed", result.error
    assert len(model.calls) == 3
    assert "did not contain any valid inline citations" in (
        model.calls[2]["messages"][-1].content
    )
    assert "This draft has no citations." in model.calls[2]["messages"][-2].content
    check = result.output_payload["citation_check"]
    assert check["ok"] is True
    assert check["valid"] is True
    assert check["retried"] is True
    assert check["cited"] == [1]
    assert check["coverage"] == 0.5
    assert result.output_text is not None
    assert "Alpha supports the claim [1]." in result.output_text
    assert "## Sources" in result.output_text
    assert result.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "total_tokens": 18,
    }


async def test_deep_research_citation_retry_can_still_fail(checkpointer) -> None:
    search_results = {
        "q1": [
            {"title": "Alpha", "url": "https://a.test/alpha", "snippet": "alpha"}
        ],
        "q2": [{"title": "Beta", "url": "https://b.test/beta", "snippet": "beta"}],
    }
    pages = {
        "https://a.test/alpha": {
            "url": "https://a.test/alpha",
            "final_url": "https://a.test/alpha",
            "title": "Alpha page",
            "text": "Alpha evidence.",
        },
        "https://b.test/beta": {
            "url": "https://b.test/beta",
            "final_url": "https://b.test/beta",
            "title": "Beta page",
            "text": "Beta evidence.",
        },
    }
    model = SequentialModel(
        [
            json.dumps({"queries": ["q1", "q2"]}),
            "# Draft\n\nNo citations here.",
            "# Retry\n\nStill no citations here.",
        ]
    )
    sink = FakeSink()
    tools = DeepResearchTools(search_results, pages)
    runtime = make_runtime(model=model, tools=tools, sink=sink, checkpointer=checkpointer)

    result = await runtime.run(
        execution_id="exec-deep-research-cite-fail",
        snapshot=make_snapshot(_deep_research_definition({"max_rounds": 1})),
        user=USER,
        input_text="What changed in the market?",
    )

    assert result.status == "completed", result.error
    check = result.output_payload["citation_check"]
    assert check["ok"] is False
    assert check["valid"] is False
    assert check["retried"] is True
    assert check["cited"] == []
    assert check["coverage"] == 0.0
    assert result.output_text is not None
    assert "Still no citations here." in result.output_text
    assert "## Sources" in result.output_text
    assert sink.payloads("deep_research_citation_check")[0]["citation_check"] == check


def test_deep_research_quality_ranking_uses_hits_domain_and_richness() -> None:
    entries = [
        {
            "url": "https://a.test/high",
            "title": "A high",
            "snippet": "s" * 400,
            "content": "c" * 1600,
            "hits": 3,
            "rank": 0,
            "order": 0,
            "fetch_ok": True,
        },
        {
            "url": "https://a.test/second",
            "title": "A second",
            "snippet": "s" * 400,
            "content": "c" * 1600,
            "hits": 2,
            "rank": 0,
            "order": 1,
            "fetch_ok": True,
        },
        {
            "url": "https://b.test/only",
            "title": "B only",
            "snippet": "s",
            "content": "c" * 100,
            "hits": 1,
            "rank": 0,
            "order": 2,
            "fetch_ok": True,
        },
        {
            "url": "https://c.test/failed",
            "title": "C failed",
            "snippet": "s" * 400,
            "content": "",
            "hits": 5,
            "rank": 0,
            "order": 3,
            "fetch_ok": False,
        },
    ]

    selected = select_quality_sources(entries, limit=3)

    assert [entry["url"] for entry in selected] == [
        "https://a.test/high",
        "https://b.test/only",
        "https://a.test/second",
    ]
    assert all(entry["fetch_ok"] for entry in selected)


def test_parse_gap_plan_filters_duplicates_and_garbage() -> None:
    queries, missing = parse_gap_plan(
        '{"missing": ["funding"], "queries": ["q3", "q4", "q3"]}',
        maximum=2,
        exclude={"q4"},
    )
    assert queries == ["q3"]
    assert missing == ["funding"]
    assert parse_gap_plan("not json", maximum=2) == ([], [])
