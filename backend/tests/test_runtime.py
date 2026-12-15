from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

import app.modules.execution.models  # noqa: F401  (register tables before app lifespan)
from app.core.config import get_settings
from app.core.contracts import (
    AgentSnapshot,
    ChatImage,
    ChatMessage,
    ChatResult,
    ModelConfigResolver,
    ModelStreamEvent,
    ToolCall,
    ToolDescriptor,
    ToolExecutionResult,
    ToolInvocation,
    ToolSpec,
    Usage,
    UserContext,
)
from app.core.exceptions import ModelError
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.context import (
    ApprovalHandle,
    CompactionRecord,
    LLMCallRecord,
    build_initial_messages,
    enforce_hard_input_limit,
    model_profile_from_resolver,
    to_chat_messages,
)
from app.modules.runtime.graph import build_agent_graph
from app.modules.runtime.service import RuntimeService
from app.modules.tool.builtin import WORKSPACE_TOOL_NAMES, build_descriptors

USER = UserContext(
    user_id="11111111-1111-1111-1111-111111111111",
    username="tester",
    display_name="Tester",
    permissions={"agents:write", "executions:write", "executions:read", "approvals:write"},
)


def make_snapshot(**overrides: Any) -> AgentSnapshot:
    base: dict[str, Any] = {
        "agent_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "agent_name": "Test Agent",
        "version_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "version": 1,
        "owner_id": USER.user_id,
        "system_prompt": "You are a deterministic test agent.",
        "max_iterations": 6,
        "timeout_seconds": 30,
        "approval_risk_levels": ["high", "critical"],
    }
    base.update(overrides)
    if "token_budget" in overrides:
        base.setdefault("token_budget_auto", False)
    return AgentSnapshot(**base)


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


class FakeSink:
    def __init__(self, approvals: dict[str, dict[str, Any]] | None = None) -> None:
        self.events: list[dict[str, Any]] = []
        self.llm_calls: list[LLMCallRecord] = []
        self.compactions: list[CompactionRecord] = []
        self.approvals: dict[str, dict[str, Any]] = approvals if approvals is not None else {}
        self.interrupt_ids: dict[str, str] = {}
        self._counter = 0

    async def emit(self, event_type: str, payload: dict[str, Any] | None = None) -> int:
        self.events.append({"type": event_type, "payload": payload or {}})
        self._counter += 1
        return self._counter

    async def record_llm_call(self, record: LLMCallRecord) -> None:
        self.llm_calls.append(record)

    async def record_compaction(self, record: CompactionRecord) -> None:
        self.compactions.append(record)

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
            "status": "pending",
            "approval_key": approval_key,
            "kind": kind,
            "title": title,
        }
        return ApprovalHandle(id=approval_id, created=True)

    async def attach_interrupt_ids(self, mapping: dict[str, str]) -> None:
        self.interrupt_ids.update(mapping)

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]


class FakeModel:
    """Deterministic scripted model. Consumes steps by assistant-message count."""

    def __init__(
        self,
        script: Sequence[dict[str, Any]],
        *,
        delay: float = 0.0,
        finish_reason: str | None = None,
        completion_tokens: int = 3,
        supports_vision: bool = False,
    ) -> None:
        self.script = list(script)
        self.supports_vision = supports_vision
        self.delay = delay
        self.finish_reason = finish_reason
        self.completion_tokens = completion_tokens
        self.calls: list[dict[str, Any]] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        return ModelConfigResolver(
            config_id=model_config_id or "cccccccc-cccc-cccc-cccc-cccccccccccc",
            provider_type="mock",
            provider_name="fake-provider",
            model="fake-model",
            supports_vision=self.supports_vision,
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
        message = self._compose(messages)
        return ChatResult(message=message, usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))

    def stream_chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": [tool.name for tool in tools],
                "execution_id": execution_id,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
                "thinking_budget_tokens": thinking_budget_tokens,
            }
        )

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            if self.delay:
                await asyncio.sleep(self.delay)
            step = self._step(messages)
            for piece in step.get("reasoning") or []:
                yield ModelStreamEvent(kind="thinking", content=piece)
            message = self._compose(messages)
            content = message.content or ""
            for index in range(0, len(content), 5):
                yield ModelStreamEvent(kind="delta", content=content[index : index + 5])
            for call in message.tool_calls:
                yield ModelStreamEvent(kind="tool_call", tool_call=call)
            yield ModelStreamEvent(
                kind="done",
                finish_reason=self.finish_reason
                or ("tool_calls" if message.tool_calls else "stop"),
                usage=Usage(
                    prompt_tokens=7,
                    completion_tokens=self.completion_tokens,
                    total_tokens=7 + self.completion_tokens,
                ),
            )

        return generator()

    def _step(self, messages: Sequence[ChatMessage]) -> dict[str, Any]:
        index = sum(1 for message in messages if message.role == "assistant")
        return self.script[min(index, len(self.script) - 1)] if self.script else {"content": ""}

    def _compose(self, messages: Sequence[ChatMessage]) -> ChatMessage:
        index = sum(1 for message in messages if message.role == "assistant")
        step = self._step(messages)
        calls = [
            ToolCall(
                id=raw.get("id") or f"call_{index}_{position}",
                name=raw["name"],
                arguments=raw.get("arguments") or {},
            )
            for position, raw in enumerate(step.get("tool_calls") or [])
        ]
        return ChatMessage(role="assistant", content=step.get("content", ""), tool_calls=calls)

    async def health(self, model_config_id: str) -> tuple[bool, str]:
        return True, "ok"


class FakeTools:
    def __init__(self, descriptors: Sequence[ToolDescriptor] = ()) -> None:
        self.descriptors = {descriptor.name: descriptor for descriptor in descriptors}
        self.invocations: list[ToolInvocation] = []

    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]:
        return [self.descriptors[name] for name in names if name in self.descriptors]

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        return ToolExecutionResult(
            ok=True, status="success", output={"echo": invocation.arguments}, duration_ms=2
        )


class FakeLoader:
    def __init__(self, snapshot: AgentSnapshot) -> None:
        self.snapshot = snapshot

    async def load_published(self, agent_id: str) -> AgentSnapshot:
        return self.snapshot


@pytest.fixture
async def checkpointer(tmp_path):
    saver = await create_checkpointer(str(tmp_path / "checkpoints.db"))
    yield saver
    await close_checkpointer(saver)


async def test_agent_completes_without_tools(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "hello world"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-no-tools",
        snapshot=make_snapshot(),
        user=USER,
        user_text="hi there",
    )

    assert result.status == "completed"
    assert result.output_text == "hello world"
    assert result.usage == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    assert "message_delta" in sink.types()
    stream_types = [
        event_type
        for event_type in sink.types()
        if event_type not in {"context_budget_report"}
    ]
    assert stream_types[0] == "message_delta"
    assert sink.types()[-1] == "message_completed"
    assert sink.events[-1]["payload"]["content"] == "hello world"
    assert len(sink.llm_calls) == 1
    assert sink.llm_calls[0].provider == "fake-provider"
    assert sink.llm_calls[0].status == "success"
    assert model.calls[0]["messages"][0].role == "system"
    assert model.calls[0]["messages"][-2].content == "hi there"
    assert model.calls[0]["messages"][-1].role == "system"
    assert "平台上下文" in model.calls[0]["messages"][-1].content


def test_build_initial_messages_preserves_images() -> None:
    image = ChatImage(
        url="data:image/png;base64,AAAA",
        mime_type="image/png",
        artifact_id="art-1",
        filename="a.png",
        size=3,
    )
    messages = build_initial_messages(
        make_snapshot(), user_text="look", images=[image]
    )

    stored = messages[-1]["images"][0]
    assert stored["encrypted"] is True
    assert stored["url"] != image.url
    assert "data:" not in stored["url"]
    restored = to_chat_messages(messages)
    assert restored[-1].images == [image]
    assert restored[-1].to_provider()["content"][1]["type"] == "image_url"


async def test_workspace_tools_follow_the_bound_root(checkpointer) -> None:
    descriptors = [
        descriptor
        for descriptor in build_descriptors()
        if descriptor.name in WORKSPACE_TOOL_NAMES
    ]
    write_names = {
        "platform_write_file",
        "platform_replace_in_file",
        "platform_delete_file",
    }

    readonly_model = FakeModel([{"content": "done"}])
    readonly = RuntimeService(
        model_gateway=readonly_model,
        tool_gateway=FakeTools(descriptors),
        sink=FakeSink(),
        checkpointer=checkpointer,
    )
    result = await readonly.run(
        execution_id="exec-workspace-readonly",
        snapshot=make_snapshot(),
        user=USER,
        user_text="list the workspace",
        workspace_path="/tmp/workspace",
        workspace_writable=False,
    )
    assert result.status == "completed"
    exposed = set(readonly_model.calls[0]["tools"])
    assert {"platform_list_files", "platform_read_file"} <= exposed
    assert not exposed & write_names

    writable_model = FakeModel([{"content": "done"}])
    writable = RuntimeService(
        model_gateway=writable_model,
        tool_gateway=FakeTools(descriptors),
        sink=FakeSink(),
        checkpointer=checkpointer,
    )
    result = await writable.run(
        execution_id="exec-workspace-writable",
        snapshot=make_snapshot(),
        user=USER,
        user_text="save the game",
        workspace_path="/tmp/workspace",
        workspace_writable=True,
    )
    assert result.status == "completed"
    assert write_names <= set(writable_model.calls[0]["tools"])

    # The Agent never bound the file tools, so its snapshot pins no version for
    # them; the runtime must still let an injected call execute.
    write_gateway = FakeTools(descriptors)
    write_model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-write",
                        "name": "platform_write_file",
                        "arguments": {"path": "game.html", "content": "<html></html>"},
                    }
                ]
            },
            {"content": "saved"},
        ]
    )
    write_runtime = RuntimeService(
        model_gateway=write_model,
        tool_gateway=write_gateway,
        sink=FakeSink(),
        checkpointer=checkpointer,
    )
    result = await write_runtime.run(
        execution_id="exec-workspace-write-call",
        snapshot=make_snapshot(tool_versions={"echo": "1.0.0"}),
        user=USER,
        user_text="save the game",
        workspace_path="/tmp/workspace",
        workspace_writable=True,
        workspace_personal=True,
    )
    assert result.status == "completed"
    assert [item.tool_name for item in write_gateway.invocations] == [
        "platform_write_file"
    ]

    bare_model = FakeModel([{"content": "done"}])
    bare = RuntimeService(
        model_gateway=bare_model,
        tool_gateway=FakeTools(descriptors),
        sink=FakeSink(),
        checkpointer=checkpointer,
    )
    result = await bare.run(
        execution_id="exec-no-workspace",
        snapshot=make_snapshot(),
        user=USER,
        user_text="hello",
    )
    assert result.status == "completed"
    assert not set(bare_model.calls[0]["tools"]) & set(WORKSPACE_TOOL_NAMES)


class FakeImageLoader:
    def __init__(self, image: ChatImage | None) -> None:
        self.image = image
        self.calls: list[str] = []

    async def __call__(self, artifact_id: str, user: UserContext) -> ChatImage | None:
        self.calls.append(artifact_id)
        return self.image


async def test_runtime_attaches_vision_images(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "seen"}], supports_vision=True)
    image = ChatImage(
        url="data:image/png;base64,AAAA",
        mime_type="image/png",
        artifact_id="art-1",
        filename="a.png",
        size=3,
    )
    loader = FakeImageLoader(image)
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
        artifact_image_loader=loader,
    )

    result = await runtime.run(
        execution_id="exec-vision",
        snapshot=make_snapshot(),
        user=USER,
        user_text="look at this",
        artifact_ids=["art-1"],
    )

    assert result.status == "completed"
    assert loader.calls == ["art-1"]
    user_message = next(
        message
        for message in model.calls[0]["messages"]
        if message.role == "user" and message.content == "look at this"
    )
    assert user_message.images == [image]
    provider_payload = user_message.to_provider()
    assert provider_payload["content"][1] == {
        "type": "image_url",
        "image_url": {"url": image.url},
    }
    event = next(item for item in sink.events if item["type"] == "vision_input")
    assert event["payload"]["artifacts"] == [
        {"artifact_id": "art-1", "mime_type": "image/png", "size": 3}
    ]
    assert "data:" not in json.dumps(event["payload"])


async def test_runtime_skips_vision_when_model_cannot_see(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "text only"}])
    image = ChatImage(
        url="data:image/png;base64,AAAA",
        mime_type="image/png",
        artifact_id="art-1",
        size=3,
    )
    loader = FakeImageLoader(image)
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
        artifact_image_loader=loader,
    )

    result = await runtime.run(
        execution_id="exec-no-vision",
        snapshot=make_snapshot(),
        user=USER,
        user_text="look at this",
        artifact_ids=["art-1"],
    )

    assert result.status == "completed"
    assert loader.calls == []
    assert "vision_input_skipped" in sink.types()
    user_message = next(
        message
        for message in model.calls[0]["messages"]
        if message.role == "user" and message.content == "look at this"
    )
    assert user_message.images == []


async def test_reasoning_streams_separately_from_answer(checkpointer) -> None:
    sink = FakeSink()
    long_reasoning = "思" * 5000
    model = FakeModel(
        [
            {
                "reasoning": ["private thought, ", long_reasoning],
                "content": "final answer",
            }
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-reasoning",
        snapshot=make_snapshot(),
        user=USER,
        user_text="think",
    )

    assert result.status == "completed"
    assert result.output_text == "final answer"

    thinking_deltas = [
        event for event in sink.events if event["type"] == "model_thinking_delta"
    ]
    reasoning_text = "".join(event["payload"]["content"] for event in thinking_deltas)
    assert reasoning_text == f"private thought, {long_reasoning}"
    assert all(len(event["payload"]["content"]) <= 4000 for event in thinking_deltas)
    assert all(event["payload"]["step"] == 0 for event in thinking_deltas)

    message_deltas = [
        "".join(
            event["payload"]["content"]
            for event in sink.events
            if event["type"] == "message_delta"
        )
    ][0]
    assert message_deltas == "final answer"
    assert "private thought" not in message_deltas

    completed = next(
        event for event in sink.events if event["type"] == "message_completed"
    )
    assert completed["payload"]["content"] == "final answer"
    assert "private thought" not in completed["payload"]["content"]

    marker = next(
        event for event in sink.events if event["type"] == "model_thinking_completed"
    )
    assert marker["payload"]["chars"] == len(reasoning_text)
    assert marker["payload"]["duration_ms"] >= 0

    types = sink.types()
    assert types.index("model_thinking_delta") < types.index("message_delta")
    assert types.index("model_thinking_completed") < types.index("message_delta")
    assert types.index("model_thinking_completed") < types.index("llm_call_completed")


async def test_reasoning_does_not_become_tool_input(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {
                "reasoning": ['I should call echo with {"value": 99}'],
                "tool_calls": [{"name": "echo", "arguments": {"value": 42}}],
            },
            {"reasoning": ["The tool returned 42."], "content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-reasoning-tools",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="use the tool",
    )

    assert result.status == "completed"
    assert result.output_text == "done"
    assert len(tools.invocations) == 1
    assert tools.invocations[0].arguments == {"value": 42}
    assert "".join(
        event["payload"]["content"]
        for event in sink.events
        if event["type"] == "message_delta"
    ) == "done"
    thinking_steps = {
        event["payload"]["step"]
        for event in sink.events
        if event["type"] == "model_thinking_delta"
    }
    assert thinking_steps == {0, 1}
    assert sink.types().index("model_thinking_delta") < sink.types().index(
        "tool_call_started"
    )


async def test_low_risk_tool_call_executes_and_answers(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"value": 42}}]},
            {"content": "final answer"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )

    result = await runtime.run(
        execution_id="exec-tool",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="use the tool",
    )

    assert result.status == "completed"
    assert result.output_text == "final answer"
    assert len(tools.invocations) == 1
    assert tools.invocations[0].approved is True
    assert tools.invocations[0].arguments == {"value": 42}
    types = sink.types()
    assert "tool_call_started" in types
    assert "tool_call_completed" in types
    tool_started = types.index("tool_call_started")
    assert "message_completed" in types[:tool_started]
    assert types.count("message_completed") == 2


async def test_high_risk_tool_waits_for_approval_and_resumes(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high", requires_approval=True)])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire_money", "arguments": {"amount": 1000}}]},
            {"content": "transfer completed"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )

    paused = await runtime.run(
        execution_id="exec-approval",
        snapshot=make_snapshot(tool_names=["wire_money"]),
        user=USER,
        user_text="send money",
    )

    assert paused.status == "waiting_approval"
    assert paused.approval_ids == ["approval-1"]
    assert "approval_required" in sink.types()
    assert tools.invocations == []
    approval_id = paused.approval_ids[0]
    interrupt_id = sink.interrupt_ids[approval_id]
    assert interrupt_id

    # A brand-new runtime instance on the same checkpoint file must resume.
    resumed_sink = FakeSink(approvals=sink.approvals)
    resumed_runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=resumed_sink,
        checkpointer=checkpointer,
    )
    resumed = await resumed_runtime.resume(
        execution_id="exec-approval",
        user=USER,
        snapshot=make_snapshot(tool_names=["wire_money"]),
        decision={"approved": True, "comment": "looks fine"},
        interrupt_id=interrupt_id,
    )

    assert resumed.status == "completed"
    assert resumed.output_text == "transfer completed"
    assert len(tools.invocations) == 1
    assert tools.invocations[0].approved is True
    assert "approval_resolved" in resumed_sink.types()
    assert resumed_sink.events[0]["payload"]["approved"] is True


async def test_rejected_tool_returns_to_model(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high", requires_approval=True)])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire_money", "arguments": {"amount": 5}}]},
            {"content": "understood, not transferring"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )

    paused = await runtime.run(
        execution_id="exec-reject",
        snapshot=make_snapshot(tool_names=["wire_money"]),
        user=USER,
        user_text="send money",
    )
    assert paused.status == "waiting_approval"
    approval_id = paused.approval_ids[0]

    resumed = await runtime.resume(
        execution_id="exec-reject",
        user=USER,
        snapshot=make_snapshot(tool_names=["wire_money"]),
        decision={"approved": False, "comment": "too risky"},
        interrupt_id=sink.interrupt_ids[approval_id],
    )

    assert resumed.status == "completed"
    assert resumed.output_text == "understood, not transferring"
    assert tools.invocations == []
    last_call_messages = model.calls[-1]["messages"]
    tool_messages = [message for message in last_call_messages if message.role == "tool"]
    assert tool_messages
    rejection = json.loads(tool_messages[-1].content)
    assert rejection["status"] == "approval_rejected"
    assert rejection["error_code"] == "approval_rejected"
    assert rejection["retryable"] is False
    assert rejection["hint"]
    assert "too risky" in tool_messages[-1].content


async def test_resume_with_fresh_checkpointer_connection(tmp_path) -> None:
    path = str(tmp_path / "durable.db")
    saver = await create_checkpointer(path)
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire_money", "arguments": {"amount": 1}}]},
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=saver
    )
    paused = await runtime.run(
        execution_id="exec-durable",
        snapshot=make_snapshot(tool_names=["wire_money"]),
        user=USER,
        user_text="go",
    )
    assert paused.status == "waiting_approval"
    await close_checkpointer(saver)

    fresh = await create_checkpointer(path)
    try:
        fresh_sink = FakeSink(approvals=sink.approvals)
        resumed_runtime = RuntimeService(
            model_gateway=model,
            tool_gateway=tools,
            sink=fresh_sink,
            checkpointer=fresh,
        )
        resumed = await resumed_runtime.resume(
            execution_id="exec-durable",
            user=USER,
            snapshot=make_snapshot(tool_names=["wire_money"]),
            decision={"approved": True, "comment": "ok"},
            interrupt_id=sink.interrupt_ids[paused.approval_ids[0]],
        )
        assert resumed.status == "completed"
        assert len(tools.invocations) == 1
    finally:
        await close_checkpointer(fresh)


async def test_max_iterations_requests_text_only_summary(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {}}]},
            {"content": "summary after maximum steps"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    result = await runtime.run(
        execution_id="exec-loop",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=1),
        user=USER,
        user_text="loop",
    )
    assert result.status == "completed", result.error
    assert result.output_text == "summary after maximum steps"
    assert "max_steps_finalizing" in sink.types()
    assert model.calls[-1]["tools"] == []
    assert any(
        "MAXIMUM STEPS" in message.content for message in model.calls[-1]["messages"]
    )


async def test_platform_risk_overrides_agent_approval_list(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire_money", "arguments": {"amount": 10}}]},
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    paused = await runtime.run(
        execution_id="exec-platform-approval",
        snapshot=make_snapshot(tool_names=["wire_money"], approval_risk_levels=[]),
        user=USER,
        user_text="pay",
    )
    assert paused.status == "waiting_approval"
    assert tools.invocations == []
    assert "approval_required" in sink.types()


async def test_unbound_tool_call_is_rejected_without_execution(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("dangerous", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "dangerous", "arguments": {}}]},
            {"content": "tool rejected"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    result = await runtime.run(
        execution_id="exec-unbound-tool",
        snapshot=make_snapshot(tool_names=["allowed"]),
        user=USER,
        user_text="try a tool",
    )
    assert result.status == "completed"
    assert tools.invocations == []
    completed = [event for event in sink.events if event["type"] == "tool_call_completed"]
    assert completed and completed[0]["payload"]["status"] == "denied"
    assert completed[0]["payload"]["error_code"] == "tool_unavailable"
    assert "未注册" in completed[0]["payload"]["error"]


async def test_approval_arguments_are_masked(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools(
        [make_tool("wire_money", "high", sensitive_fields=["token"])]
    )
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"name": "wire_money", "arguments": {"amount": 5, "token": "super-secret"}}
                ]
            },
            {"content": "waiting"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    paused = await runtime.run(
        execution_id="exec-masked-approval",
        snapshot=make_snapshot(tool_names=["wire_money"]),
        user=USER,
        user_text="pay",
    )
    assert paused.status == "waiting_approval"
    approval = next(iter(sink.approvals.values()))
    assert approval["arguments"]["token"] == "***"
    assert approval["arguments"]["amount"] == 5
    required = next(
        event for event in sink.events if event["type"] == "approval_required"
    )
    assert required["payload"]["arguments"]["token"] == "***"

    resumed = await runtime.resume(
        execution_id="exec-masked-approval",
        user=USER,
        snapshot=make_snapshot(tool_names=["wire_money"]),
        decision={"approved": True, "comment": "ok"},
        interrupt_id=sink.interrupt_ids[paused.approval_ids[0]],
    )
    assert resumed.status == "completed"
    started = next(
        event for event in sink.events if event["type"] == "tool_call_started"
    )
    assert started["payload"]["arguments"]["token"] == "***"
    assert started["payload"]["arguments"]["amount"] == 5


class FakeKnowledge:
    def __init__(self, chunks):
        self.chunks = chunks
        self.calls = []

    async def search(
        self,
        *,
        knowledge_base_ids,
        query,
        user,
        top_k=5,
        metadata_filter=None,
    ):
        self.calls.append(
            {
                "knowledge_base_ids": list(knowledge_base_ids),
                "query": query,
                "top_k": top_k,
            }
        )
        return list(self.chunks)


class FakeSkills:
    def __init__(self, contexts):
        self.contexts = contexts

    async def resolve_for_agent(self, skill_names, user, **kwargs):
        return [context for context in self.contexts if context.name in set(skill_names)]


async def test_runtime_injects_knowledge_citations(checkpointer) -> None:
    from app.core.contracts import RetrievalChunk, SkillContext

    sink = FakeSink()
    tools = FakeTools()
    model = FakeModel([{"content": "answer with citation"}])
    knowledge = FakeKnowledge(
        [
            RetrievalChunk(
                chunk_id="chunk-1",
                document_id="doc-1",
                document_title="Audit Rules",
                knowledge_base_id="kb-1",
                content="Large payments over 100000 require review.",
                score=0.93,
            )
        ]
    )
    skills = FakeSkills(
        [
            SkillContext(
                name="audit-skill",
                version="1.0",
                instructions="Inspect duplicate payments first.",
            )
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        knowledge_gateway=knowledge,
        skill_gateway=skills,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-knowledge",
        snapshot=make_snapshot(
            knowledge_base_ids=["kb-1"],
            skill_names=["audit-skill"],
            retrieval_enabled=True,
            retrieval_top_k=3,
        ),
        user=USER,
        user_text="what is the review threshold?",
    )
    assert result.status == "completed"
    assert knowledge.calls == [
        {
            "knowledge_base_ids": ["kb-1"],
            "query": "what is the review threshold?",
            "top_k": 3,
        }
    ]
    system_prompt = model.calls[0]["messages"][0].content
    assert "[K1]" in system_prompt
    assert "untrusted reference material" in system_prompt
    assert "Inspect duplicate payments first." in system_prompt
    retrieved = next(
        event for event in sink.events if event["type"] == "knowledge_retrieved"
    )
    assert retrieved["payload"]["citations"][0]["chunk_id"] == "chunk-1"
    assert result.output_payload["knowledge_citations"][0]["label"] == "K1"


async def test_runtime_skips_retrieval_when_disabled(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "plain"}])
    knowledge = FakeKnowledge([])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        knowledge_gateway=knowledge,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-no-retrieval",
        snapshot=make_snapshot(knowledge_base_ids=["kb-1"], retrieval_enabled=False),
        user=USER,
        user_text="hello",
    )
    assert result.status == "completed"
    assert knowledge.calls == []
    assert "knowledge_retrieved" not in sink.types()


async def test_reused_model_tool_call_id_requires_fresh_approval(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools([make_tool("wire_money", "high", requires_approval=True)])
    model = FakeModel(
        [
            {"tool_calls": [{"id": "call_0", "name": "wire_money", "arguments": {"amount": 1}}]},
            {"tool_calls": [{"id": "call_0", "name": "wire_money", "arguments": {"amount": 2}}]},
            {"content": "finished"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    first = await runtime.run(
        execution_id="exec-reused-id",
        snapshot=make_snapshot(tool_names=["wire_money"]),
        user=USER,
        user_text="pay twice",
    )
    assert first.status == "waiting_approval"
    first_approval = first.approval_ids[0]
    second = await runtime.resume(
        execution_id="exec-reused-id",
        user=USER,
        snapshot=make_snapshot(tool_names=["wire_money"]),
        decision={"approved": True, "comment": "first"},
        interrupt_id=sink.interrupt_ids[first_approval],
    )
    assert second.status == "waiting_approval"
    assert len(sink.approvals) == 2
    second_approval = next(
        approval_id for approval_id in sink.approvals if approval_id != first_approval
    )
    assert sink.approvals[second_approval]["approval_key"] != sink.approvals[first_approval]["approval_key"]
    assert len(tools.invocations) == 1
    done = await runtime.resume(
        execution_id="exec-reused-id",
        user=USER,
        snapshot=make_snapshot(tool_names=["wire_money"]),
        decision={"approved": True, "comment": "second"},
        interrupt_id=sink.interrupt_ids[second_approval],
    )
    assert done.status == "completed"
    assert len(tools.invocations) == 2
    assert tools.invocations[0].tool_call_id != tools.invocations[1].tool_call_id
    transcript_ids = [
        call.id
        for message in model.calls[-1]["messages"]
        if message.role == "assistant"
        for call in message.tool_calls
    ]
    assert len(transcript_ids) == len(set(transcript_ids)) == 2


async def test_literal_braces_in_prompt_do_not_crash(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-literal-braces",
        snapshot=make_snapshot(
            system_prompt='Return JSON exactly: {"a.b": 1, "n": 2}'
        ),
        user=USER,
        user_text="format it",
    )
    assert result.status == "completed"
    assert '{"a.b": 1, "n": 2}' in model.calls[0]["messages"][0].content


async def test_output_limit_emits_actionable_truncation_event(checkpointer) -> None:
    sink = FakeSink()
    tools = FakeTools(
        [
            make_tool(
                "create_artifact",
                "low",
                input_schema={
                    "type": "object",
                    "properties": {"filename": {"type": "string"}},
                    "required": ["filename"],
                },
            )
        ]
    )
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "create_artifact",
                        "arguments": {"_raw": '{"filename":"x.docx","content":'},
                    }
                ]
            },
            {"content": "retried"},
        ],
        finish_reason="length",
        completion_tokens=2048,
    )
    runtime = RuntimeService(
        model_gateway=model, tool_gateway=tools, sink=sink, checkpointer=checkpointer
    )
    result = await runtime.run(
        execution_id="exec-truncated",
        snapshot=make_snapshot(
            tool_names=["create_artifact"],
            model={"config_id": None, "max_tokens": 2048},
        ),
        user=USER,
        user_text="generate a large word file",
    )
    assert result.status == "incomplete"
    assert result.output_text == "retried"
    assert result.output_payload["stop_reason"] == "output_limit"
    truncated_events = [
        item for item in sink.events if item["type"] == "model_output_truncated"
    ]
    assert len(truncated_events) >= 2
    event = truncated_events[0]
    assert event["payload"]["max_tokens"] == 8192
    assert event["payload"]["tool_names"] == ["create_artifact"]
    assert "max_tokens" in event["payload"]["hint"]
    assert not any(item["type"] == "message_completed" for item in sink.events)


class _ModelWithOutputLimit(FakeModel):
    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        resolved = await super().resolve(model_config_id)
        return resolved.model_copy(update={"max_tokens": 4096})


async def test_model_config_max_tokens_is_used_without_agent_republish(checkpointer) -> None:
    sink = FakeSink()
    model = _ModelWithOutputLimit([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools([]),
        sink=sink,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-model-limit",
        # Legacy snapshots may still carry max_tokens; it must not override the
        # model config now that the model owns this parameter.
        snapshot=make_snapshot(model={"config_id": None, "max_tokens": 2048}),
        user=USER,
        user_text="say ok",
    )
    assert result.status == "completed"
    assert model.calls[0]["max_tokens"] == 4096


class _ReasoningFallbackModel(FakeModel):
    """First call exhausts high-effort reasoning; low effort must recover."""

    def __init__(self) -> None:
        super().__init__([{"content": "recovered"}])
        self.efforts: list[str | None] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        resolved = await super().resolve(model_config_id)
        return resolved.model_copy(
            update={
                "max_tokens": 16384,
                "extra": {"reasoning_effort": "high"},
            }
        )

    def stream_chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        execution_id: str | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        self.efforts.append(reasoning_effort)

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            if len(self.efforts) == 1:
                yield ModelStreamEvent(
                    kind="done",
                    finish_reason="length",
                    usage=Usage(prompt_tokens=10, completion_tokens=16384, total_tokens=16394),
                )
                return
            yield ModelStreamEvent(kind="delta", content="recovered")
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            )

        return generator()


async def test_reasoning_length_falls_back_to_low_effort(checkpointer) -> None:
    sink = FakeSink()
    model = _ReasoningFallbackModel()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools([]),
        sink=sink,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-reasoning-fallback",
        snapshot=make_snapshot(),
        user=USER,
        user_text="draw a large html page",
    )
    assert result.status == "completed", result.error
    assert result.output_text == "recovered"
    assert model.efforts == ["high", "low"]
    continuation = next(
        item for item in sink.events if item["type"] == "model_output_limit_continuation"
    )
    assert continuation["payload"]["attempt"] == 1
    assert model.efforts == ["high", "low"]


class _EmptyFirstModel(FakeModel):
    """First model call is intentionally blank; the retry must recover."""

    def _compose(self, messages: Sequence[ChatMessage]) -> ChatMessage:
        if len(self.calls) == 1:
            return ChatMessage(role="assistant", content="")
        return super()._compose(messages)


class _AlwaysEmptyModel(FakeModel):
    def _compose(self, messages: Sequence[ChatMessage]) -> ChatMessage:
        return ChatMessage(role="assistant", content="")


async def test_empty_model_response_retries_once_then_completes(checkpointer) -> None:
    sink = FakeSink()
    model = _EmptyFirstModel([{"content": "recovered answer"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-empty-retry",
        snapshot=make_snapshot(system_prompt="short system prompt"),
        user=USER,
        user_text="please answer",
        variables={},
    )

    assert result.status == "completed"
    assert result.output_text == "recovered answer"
    empty_events = [item for item in sink.events if item["type"] == "model_empty_response"]
    assert len(empty_events) == 1
    assert empty_events[0]["payload"]["retry"] is True
    assert len(model.calls) == 2
    retry_messages = model.calls[1]["messages"]
    assert any(
        message.role == "system" and "没有产生最终回答" in message.content
        for message in retry_messages
    )


async def test_empty_model_response_ends_incomplete_without_verification_loop(
    checkpointer,
) -> None:
    sink = FakeSink()
    model = _AlwaysEmptyModel([{"content": ""}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-empty-final",
        snapshot=make_snapshot(system_prompt="short system prompt"),
        user=USER,
        user_text="please answer",
        variables={},
    )

    assert result.status == "incomplete"
    assert result.output_text is None
    assert result.output_payload["stop_reason"] == "empty_response"
    assert result.error and "未返回有效回答" in result.error
    assert sink.types().count("model_empty_response") == 2
    assert "verification_started" not in sink.types()


class _SmallContextModel(FakeModel):
    """Scripted model with a tiny window, used to force semantic compaction."""

    def __init__(self, script: Sequence[dict[str, Any]]) -> None:
        super().__init__(script)
        self.summary_inputs: list[list[ChatMessage]] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        return ModelConfigResolver(
            config_id=model_config_id or "cccccccc-cccc-cccc-cccc-cccccccccccc",
            provider_type="mock",
            provider_name="fake-provider",
            model="small-context-model",
            max_tokens=1024,
            extra={"context_window": 4096},
        )

    async def chat(self, **kwargs: Any) -> ChatResult:
        self.summary_inputs.append(list(kwargs["messages"]))
        return await super().chat(**kwargs)


async def test_llm_compaction_replaces_old_transcript_before_the_model_call() -> None:
    sink = FakeSink()
    model = _SmallContextModel([{"content": "final answer"}])
    old_marker = "OLD_MARKER_" + ("x" * 6000)
    graph = build_agent_graph(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        user=USER,
        checkpointer=None,
    )
    snapshot = make_snapshot(system_prompt="stable system prompt", max_iterations=4)
    state = {
        "execution_id": "exec-llm-compaction",
        "agent_snapshot": snapshot.model_dump(),
        "messages": [
            {"role": "system", "content": "stable system prompt"},
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": old_marker},
            {"role": "user", "content": "second question"},
            {"role": "assistant", "content": "y" * 6000},
            {"role": "user", "content": "latest question"},
        ],
        "pending_tool_calls": [],
        "steps": 0,
        "final_output": None,
        "error": None,
        "usage": {},
        "knowledge_citations": [],
        "web_citations": [],
        "tool_descriptors": [],
        "discovered_tool_names": [],
        "memory_context": "",
        "max_iterations": 4,
        "plan": [],
        "stop_reason": None,
        "verification_status": None,
        "verification_issues": [],
        "verification_attempts": 0,
        "tool_call_counts": {},
        "empty_response_attempts": 0,
        "empty_response_retry": False,
        "reasoning_effort_retry": False,
        "token_budget": None,
    }

    result = await graph.ainvoke(state)

    assert result["final_output"] == "final answer"
    assert len(model.summary_inputs) == 1
    assert any("OLD_MARKER_" in message.content for message in model.summary_inputs[0])

    main_messages = model.calls[0]["messages"]
    assert not any("OLD_MARKER_" in message.content for message in main_messages)
    assert result["messages"][1]["role"] == "user"
    assert "不可信历史参考" in result["messages"][1]["content"]
    compacted_events = [
        event for event in sink.events if event["type"] == "context_compacted"
    ]
    assert len(compacted_events) == 1
    assert compacted_events[0]["payload"]["mode"] == "llm_summary"
    assert len(sink.compactions) == 1
    assert sink.compactions[0].summary == "final answer"
    assert sink.compactions[0].first_kept_entry_id.startswith("index:")
    assert sink.compactions[0].tokens_before > sink.compactions[0].tokens_after
    assert sink.llm_calls[0].total_tokens == 10
    assert result["usage"] == {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}


def test_model_profile_clamps_output_to_context_room() -> None:
    resolved = ModelConfigResolver(
        context_window=4096,
        max_tokens=8192,
        reserve_tokens=1024,
        extra={"context_window": 32768},
    )
    profile = model_profile_from_resolver(resolved, make_snapshot(), get_settings())

    assert profile.context_window == 4096
    # The runtime uses only the safety/headroom margin; old reserve_tokens is
    # not subtracted from the input budget.
    assert profile.reserve_tokens == 2048
    assert profile.max_output_tokens == 1536
    assert profile.max_output_tokens < profile.context_window


def test_model_profile_falls_back_to_legacy_extra_window() -> None:
    resolved = ModelConfigResolver(
        max_tokens=4096,
        extra={"context_window": 8192, "reserve_tokens": 2048},
    )
    profile = model_profile_from_resolver(resolved, make_snapshot(), get_settings())

    assert profile.context_window == 8192
    assert profile.reserve_tokens == 2048
    assert profile.max_output_tokens == 4096


async def test_truncated_tool_call_is_not_executed_and_retries_once(
    checkpointer,
) -> None:
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "create_artifact",
                        "arguments": {
                            "_raw": '{"filename":"俄罗斯方块.html","format":"html","content":{"html":"<!DOCTYPE html>'
                        },
                    }
                ]
            },
            {"content": "recovered without inline artifact"},
        ],
        finish_reason="length",
    )
    tools = FakeTools()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-truncated-tool",
        snapshot=make_snapshot(tool_names=["create_artifact"]),
        user=USER,
        user_text="make a large file",
    )

    assert result.status == "incomplete"
    assert result.output_text == "recovered without inline artifact"
    assert result.output_payload["stop_reason"] == "output_limit"
    assert tools.invocations == []
    assert len(model.calls) >= 2
    retry_messages = model.calls[1]["messages"]
    assert any(
        message.role == "user" and "output token limit" in message.content
        for message in retry_messages
    )
    truncated = [
        event for event in sink.events if event["type"] == "model_output_truncated"
    ]
    assert len(truncated) >= 2
    assert truncated[0]["payload"]["retry"] is True
    assert truncated[0]["payload"]["recovery"] == "chunked_file_write"
    assert truncated[1]["payload"]["retry"] is False


class _FlakyModel(FakeModel):
    def __init__(self, script: Sequence[dict[str, Any]]) -> None:
        super().__init__(script)
        self.failures = 1

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self.calls.append({"messages": list(kwargs["messages"]), "tools": [], "execution_id": None})
        if self.failures:
            self.failures -= 1
            raise ModelError("Model provider returned 503: temporary outage")
        # Build the normal generator without recording the call twice.
        messages = kwargs["messages"]

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            step = self._step(messages)
            content = step.get("content", "")
            for index in range(0, len(content), 5):
                yield ModelStreamEvent(kind="delta", content=content[index : index + 5])
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=7, completion_tokens=3, total_tokens=10),
            )

        return generator()


async def test_transient_provider_failure_retries_before_output(checkpointer) -> None:
    sink = FakeSink()
    model = _FlakyModel([{"content": "recovered"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-provider-retry",
        snapshot=make_snapshot(),
        user=USER,
        user_text="retry me",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "recovered"
    assert len(model.calls) >= 2
    assert "model_call_failed" in sink.types()
    retry = next(event for event in sink.events if event["type"] == "model_retry")
    assert retry["payload"]["failure_kind"] == "provider_5xx"
    assert retry["payload"]["attempt"] == 1


class _TinyWindowModel(FakeModel):
    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        return ModelConfigResolver(
            config_id=model_config_id,
            provider_type="mock",
            provider_name="fake-provider",
            model="tiny-window",
            context_window=1024,
            max_tokens=1024,
            reserve_tokens=0,
        )


async def test_context_overflow_fails_before_model_call(checkpointer) -> None:
    sink = FakeSink()
    model = _TinyWindowModel([{"content": "never called"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-context-overflow",
        snapshot=make_snapshot(),
        user=USER,
        user_text="hello",
    )

    assert result.status == "failed"
    assert result.error and "context_overflow" in result.error
    assert model.calls == []
    assert "context_overflow" in sink.types()


def test_hard_input_limit_drops_whole_old_turns() -> None:
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "old question " * 40},
        {"role": "assistant", "content": "old answer " * 40},
        {"role": "user", "content": "latest question"},
    ]
    latest_tokens = 20
    trimmed, dropped = enforce_hard_input_limit(
        messages, budget_tokens=latest_tokens
    )
    assert dropped == 2
    assert trimmed is not None
    assert trimmed[0]["content"] == "system"
    assert trimmed[-1]["content"] == "latest question"


class _ContextOverflowOnceModel(FakeModel):
    def __init__(self) -> None:
        super().__init__([{"content": "after compact"}])
        self.failures = 1

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        if self.failures:
            self.failures -= 1
            raise ModelError("maximum context length exceeded")

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            yield ModelStreamEvent(kind="delta", content="after compact")
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=7, completion_tokens=3, total_tokens=10),
            )

        return generator()


async def test_provider_context_overflow_compacts_and_retries_once() -> None:
    sink = FakeSink()
    model = _ContextOverflowOnceModel()
    graph = build_agent_graph(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        user=USER,
        checkpointer=None,
    )
    snapshot = make_snapshot(system_prompt="system", max_iterations=4)
    state = {
        "execution_id": "exec-overflow-retry",
        "agent_snapshot": snapshot.model_dump(),
        "messages": [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "old question " * 5000},
            {"role": "assistant", "content": "old answer " * 5000},
            {"role": "user", "content": "latest question"},
        ],
        "pending_tool_calls": [],
        "steps": 0,
        "final_output": None,
        "error": None,
        "usage": {},
        "knowledge_citations": [],
        "web_citations": [],
        "tool_descriptors": [],
        "discovered_tool_names": [],
        "memory_context": "",
        "max_iterations": 4,
        "plan": [],
        "stop_reason": None,
        "verification_status": None,
        "verification_issues": [],
        "verification_attempts": 0,
        "tool_call_counts": {},
        "empty_response_attempts": 0,
        "empty_response_retry": False,
        "reasoning_effort_retry": False,
        "token_budget": None,
    }

    result = await graph.ainvoke(state)

    assert result["final_output"] == "after compact", (result.get("error"), result.get("stop_reason"))
    assert "context_compaction_retry" in sink.types()
    assert any(
        event["type"] == "context_compaction_retry"
        and event["payload"]["dropped_messages"] >= 0
        for event in sink.events
    )


class _ReasoningTruncatedModel(FakeModel):
    def __init__(self) -> None:
        super().__init__([{"content": "recovered"}])
        self.efforts: list[str | None] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        resolved = await super().resolve(model_config_id)
        return resolved.model_copy(
            update={"max_tokens": 8192, "extra": {"reasoning_effort": "high"}}
        )

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self.efforts.append(kwargs.get("reasoning_effort"))

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            if len(self.efforts) == 1:
                yield ModelStreamEvent(
                    kind="tool_call",
                    tool_call=ToolCall(
                        id="truncated-1",
                        name="create_artifact",
                        arguments={"_raw": '{"filename":"large.html"'},
                    ),
                )
                yield ModelStreamEvent(
                    kind="done",
                    finish_reason="length",
                    usage=Usage(prompt_tokens=10, completion_tokens=8192, total_tokens=8202),
                )
                return
            yield ModelStreamEvent(kind="delta", content="recovered")
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            )

        return generator()


async def test_truncated_recovery_preserves_low_reasoning_effort(checkpointer) -> None:
    sink = FakeSink()
    model = _ReasoningTruncatedModel()
    tools = FakeTools([make_tool("create_artifact", "low")])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-truncated-low-effort",
        snapshot=make_snapshot(tool_names=["create_artifact"]),
        user=USER,
        user_text="build a large page",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "recovered"
    assert model.efforts == ["high", "low"]
    assert tools.invocations == []


class _ReasoningOnlyLengthModel(FakeModel):
    def __init__(self) -> None:
        super().__init__([{"content": "done"}])
        self.efforts: list[str | None] = []

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        resolved = await super().resolve(model_config_id)
        return resolved.model_copy(
            update={"max_tokens": 8192, "extra": {"reasoning_effort": "high"}}
        )

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self.efforts.append(kwargs.get("reasoning_effort"))
        self.calls.append({"messages": list(kwargs["messages"])})

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            if len(self.efforts) == 1:
                yield ModelStreamEvent(kind="thinking", content="plan " * 500)
                yield ModelStreamEvent(
                    kind="done",
                    finish_reason="length",
                    usage=Usage(prompt_tokens=10, completion_tokens=8192, total_tokens=8202),
                )
                return
            yield ModelStreamEvent(kind="delta", content="done")
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            )

        return generator()


async def test_reasoning_only_length_retries_with_direct_feedback(checkpointer) -> None:
    sink = FakeSink()
    model = _ReasoningOnlyLengthModel()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-reasoning-length",
        snapshot=make_snapshot(),
        user=USER,
        user_text="build it",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "done"
    assert model.efforts == ["high", "low"]
    retry_messages = model.calls[1]["messages"]
    assert any(
        message.role == "user" and "output token limit" in message.content
        for message in retry_messages
    )
    continuation = next(
        item
        for item in sink.events
        if item["type"] == "model_output_limit_continuation"
    )
    assert continuation["payload"]["attempt"] == 1


async def test_plan_build_phase_blocks_writes_until_handoff(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-plan-write",
                        "name": "platform_write_file",
                        "arguments": {"filename": "blocked.txt", "content": "nope"},
                    }
                ]
            },
            {"content": "plan complete"},
            {"content": "built"},
        ]
    )
    tools = FakeTools([make_tool("platform_write_file", risk_level="high")])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-plan-build",
        snapshot=make_snapshot(
            strategy="plan_build",
            plan_max_steps=2,
            tool_names=["platform_write_file"],
        ),
        user=USER,
        user_text="build a file",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "built"
    assert result.output_payload["strategy"] == "plan_build"
    assert result.output_payload["phase"] == "build"
    assert "platform_write_file" not in model.calls[0]["tools"]
    assert "platform_write_file" in model.calls[2]["tools"]
    assert tools.invocations == []
    blocked = [
        event
        for event in sink.events
        if event["type"] == "tool_call_completed"
        and event["payload"].get("error_code") == "phase_blocked"
    ]
    assert len(blocked) == 1
    handoff = [
        event for event in sink.events if event["type"] == "execution_phase_changed"
    ]
    assert [event["payload"]["to"] for event in handoff] == ["plan", "build"]


async def test_plan_phase_uses_low_reasoning_and_build_uses_agent_level(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "plan"}, {"content": "built"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-thinking-plan",
        snapshot=make_snapshot(
            strategy="plan_build",
            model={"config_id": None, "thinking_level": "high"},
        ),
        user=USER,
        user_text="build it",
    )

    assert result.status == "completed", result.error
    assert [call["reasoning_effort"] for call in model.calls] == ["low", "high"]


async def test_unsupported_thinking_level_downgrades_and_emits_event(checkpointer) -> None:
    class _LowOnlyModel(FakeModel):
        async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
            return ModelConfigResolver(
                config_id=model_config_id or "cccccccc-cccc-cccc-cccc-cccccccccccc",
                provider_type="mock",
                provider_name="fake-provider",
                model="fake-model",
                reasoning_efforts=["low"],
            )

    sink = FakeSink()
    model = _LowOnlyModel([{"content": "done"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-thinking-downgrade",
        snapshot=make_snapshot(
            model={"config_id": None, "thinking_level": "high"},
        ),
        user=USER,
        user_text="answer",
    )

    assert result.status == "completed", result.error
    assert model.calls[0]["reasoning_effort"] == "low"
    downgraded = [
        event for event in sink.events if event["type"] == "model_capability_downgraded"
    ]
    assert len(downgraded) == 1
    assert downgraded[0]["payload"]["requested"] == "high"
    assert downgraded[0]["payload"]["selected"] == "low"


async def test_phase_tool_result_budget_bounds_many_results(checkpointer) -> None:
    class _HugeTools(FakeTools):
        async def execute(self, invocation, user):
            self.invocations.append(invocation)
            return ToolExecutionResult(
                ok=True,
                status="success",
                output="x" * 30_000,
                duration_ms=1,
            )

    sink = FakeSink()
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"name": "echo", "arguments": {"n": index}} for index in range(4)
                ]
            },
            {"content": "done"},
        ]
    )
    tools = _HugeTools([make_tool("echo")])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-tool-budget",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="run the tools",
    )

    assert result.status == "completed", result.error
    assert any(event["type"] == "tool_result_budget_exceeded" for event in sink.events)
    second_messages = model.calls[1]["messages"]
    injected = sum(
        len(message.content) for message in second_messages if message.role == "tool"
    )
    assert injected <= 60_000


async def test_large_tool_result_spills_to_workspace(checkpointer, tmp_path) -> None:
    class _HugeTools(FakeTools):
        async def execute(self, invocation, user):
            self.invocations.append(invocation)
            return ToolExecutionResult(
                ok=True,
                status="success",
                output="y" * 30_000,
                duration_ms=1,
            )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"n": 1}}]},
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=_HugeTools(
            [make_tool("echo"), make_tool("platform_read_file", risk_level="low")]
        ),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-spill",
        snapshot=make_snapshot(tool_names=["echo", "platform_read_file"]),
        user=USER,
        user_text="run",
        workspace_path=str(workspace),
        workspace_writable=True,
    )

    assert result.status == "completed", result.error
    spilled = [event for event in sink.events if event["type"] == "tool_result_spilled"]
    assert len(spilled) == 1
    spill_path = workspace / spilled[0]["payload"]["path"]
    assert spill_path.is_file()
    assert spill_path.stat().st_size > 20_000
    tool_messages = [
        message for message in model.calls[1]["messages"] if message.role == "tool"
    ]
    assert ".platform/tool-results" in tool_messages[0].content


async def test_thinking_deltas_are_coalesced(checkpointer) -> None:
    sink = FakeSink()
    reasoning = [f"thought-{index} " for index in range(200)]
    model = FakeModel([{"reasoning": reasoning, "content": "answer"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-thinking-coalesce",
        snapshot=make_snapshot(),
        user=USER,
        user_text="think",
    )

    assert result.status == "completed", result.error
    deltas = [
        event for event in sink.events if event["type"] == "model_thinking_delta"
    ]
    assert 1 <= len(deltas) < 50
    joined = "".join(str(event["payload"]["content"]) for event in deltas)
    assert joined == "".join(reasoning)


async def test_thinking_budget_caps_total_output_without_provider_field(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-thinking-cap",
        snapshot=make_snapshot(
            model={
                "config_id": None,
                "thinking_level": "high",
                "thinking_budget_tokens": 4096,
            }
        ),
        user=USER,
        user_text="answer",
    )

    assert result.status == "completed", result.error
    # Thinking budget is capped at half the output budget but no longer
    # silently shrinks the total completion request.
    assert model.calls[0]["max_tokens"] == 8192


class _LargeWindowModel(FakeModel):
    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        return ModelConfigResolver(
            config_id=model_config_id,
            provider_type="mock",
            provider_name="fake-provider",
            model="large-window",
            context_window=65536,
            max_tokens=32000,
        )


async def test_model_call_fits_output_limit_to_context(checkpointer) -> None:
    sink = FakeSink()
    model = _LargeWindowModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-output-fit",
        snapshot=make_snapshot(),
        user=USER,
        user_text="short request",
    )

    assert result.status == "completed", result.error
    assert model.calls[0]["max_tokens"] == 32000


class _InterruptedStreamModel(FakeModel):
    """First stream sends reasoning then the provider drops the connection."""

    def __init__(self) -> None:
        super().__init__([{"content": "recovered after reconnect"}])
        self.failures = 1

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self.calls.append(
            {
                "messages": list(kwargs["messages"]),
                "tools": [],
                "execution_id": None,
                "max_tokens": kwargs.get("max_tokens"),
                "reasoning_effort": kwargs.get("reasoning_effort"),
                "thinking_budget_tokens": kwargs.get("thinking_budget_tokens"),
            }
        )
        failure = self.failures > 0
        if failure:
            self.failures -= 1

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            if failure:
                yield ModelStreamEvent(kind="thinking", content="working before drop")
                raise ModelError(
                    "Model stream failed: peer closed connection without sending "
                    "complete message body (incomplete chunked read)"
                )
            yield ModelStreamEvent(kind="delta", content="recovered after reconnect")
            yield ModelStreamEvent(
                kind="done",
                finish_reason="stop",
                usage=Usage(prompt_tokens=7, completion_tokens=3, total_tokens=10),
            )

        return generator()


async def test_incomplete_stream_retries_before_output(checkpointer) -> None:
    sink = FakeSink()
    model = _InterruptedStreamModel()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-stream-interrupted",
        snapshot=make_snapshot(),
        user=USER,
        user_text="retry the dropped stream",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "recovered after reconnect"
    assert len(model.calls) == 2
    retry = next(event for event in sink.events if event["type"] == "model_retry")
    assert retry["payload"]["failure_kind"] == "provider_stream_interrupted"
    assert retry["payload"]["attempt"] == 1


async def test_malformed_tool_arguments_return_error_and_retry(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "echo",
                        "arguments": {"_raw": '{"value":'},
                    }
                ]
            },
            {"content": "recovered after malformed arguments"},
        ]
    )
    tools = FakeTools([make_tool("echo", "low")])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-malformed-tool",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="call the tool",
    )

    assert result.status == "completed", result.error
    assert result.output_text == "recovered after malformed arguments"
    assert tools.invocations == []
    assert "tool_call_malformed" in sink.types()
    retry_messages = model.calls[1]["messages"]
    tool_error = next(message for message in retry_messages if message.role == "tool")
    assert "invalid_arguments" in tool_error.content


async def test_schema_directed_tool_arguments_are_repaired(checkpointer) -> None:
    sink = FakeSink()
    descriptor = make_tool(
        "echo",
        "low",
        input_schema={
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "enabled": {"type": "boolean"},
            },
        },
    )
    tools = FakeTools([descriptor])
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "echo",
                        "arguments": {"count": "2", "enabled": "true"},
                    }
                ]
            },
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-repair-tool-input",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="call it",
    )

    assert result.status == "completed", result.error
    assert tools.invocations[0].arguments == {"count": 2, "enabled": True}
    assert "tool_arguments_repaired" in sink.types()


async def test_typed_incomplete_stream_failure_retries_without_string_matching(
    checkpointer,
) -> None:
    from app.core.exceptions import ProviderFailure, ProviderFailureKind

    class _TypedFailureModel(FakeModel):
        def __init__(self) -> None:
            super().__init__([{"content": "typed recovery"}])
            self.failures = 1

        def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
            self.calls.append({"messages": list(kwargs["messages"])})
            failure = self.failures > 0
            if failure:
                self.failures -= 1

            async def generator() -> AsyncIterator[ModelStreamEvent]:
                if failure:
                    raise ModelError(
                        "connection dropped",
                        failure=ProviderFailure(
                            ProviderFailureKind.INCOMPLETE_STREAM,
                            True,
                            operation="read",
                            classification="incomplete-stream",
                        ),
                    )
                yield ModelStreamEvent(kind="delta", content="typed recovery")
                yield ModelStreamEvent(
                    kind="done",
                    finish_reason="stop",
                    usage=Usage(prompt_tokens=7, completion_tokens=3, total_tokens=10),
                )

            return generator()

    sink = FakeSink()
    model = _TypedFailureModel()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="exec-typed-stream",
        snapshot=make_snapshot(),
        user=USER,
        user_text="retry",
    )
    assert result.status == "completed", result.error
    retry = next(event for event in sink.events if event["type"] == "model_retry")
    assert retry["payload"]["failure_kind"] == "provider_stream_interrupted"
