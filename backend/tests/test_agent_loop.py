from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.core.config import get_settings
from app.core.contracts import (
    ChatMessage,
    ModelStreamEvent,
    ToolCall,
    ToolExecutionResult,
    ToolInvocation,
    UserContext,
)
from app.core.plan import PLAN_TOOL_NAME, normalize_plan
from app.modules.runtime.context import build_system_prompt, render_platform_context
from app.modules.runtime.platform_prompt import PLATFORM_KERNEL_PROMPT
from app.modules.runtime.service import RuntimeService
from app.modules.tool.builtin import SEARCH_TOOL_NAME
from tests.test_runtime import (
    USER,
    FakeModel,
    FakeSink,
    FakeTools,
    checkpointer,  # noqa: F401 - pytest fixture
    make_snapshot,
    make_tool,
)


class CountingTools(FakeTools):
    def __init__(self, descriptors: Sequence[Any] = ()) -> None:
        super().__init__(descriptors)
        self.describe_calls = 0

    async def describe(self, names: Sequence[str], user: UserContext) -> list[Any]:
        self.describe_calls += 1
        return await super().describe(names, user)


class PlanTools(FakeTools):
    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        if invocation.tool_name == PLAN_TOOL_NAME:
            plan = normalize_plan(invocation.arguments.get("plan"))
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"plan": plan, "count": len(plan or [])},
                duration_ms=1,
            )
        return await super().execute(invocation, user)


class WebCitationTools(FakeTools):
    def __init__(
        self,
        descriptors: Sequence[Any] = (),
        *,
        search_results: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(descriptors)
        self.search_results = list(search_results) if search_results is not None else None

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        if invocation.tool_name == "platform_web_search":
            results = self.search_results
            if results is None:
                results = [
                    {
                        "title": "Alpha article",
                        "url": "https://alpha.example.com/a",
                        "snippet": "Alpha snippet",
                    },
                    {
                        "title": "Duplicate from search",
                        "url": "https://news.example.com/3",
                        "snippet": "Search duplicate snippet",
                    },
                    {
                        "title": "FTP link",
                        "url": "ftp://files.example.com/a",
                        "snippet": "not a web citation",
                    },
                    {
                        "title": "Relative link",
                        "url": "/relative",
                        "snippet": "not a web citation",
                    },
                ]
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={"query": "q", "count": len(results), "results": results},
                duration_ms=1,
            )
        if invocation.tool_name == "platform_web_fetch":
            url = str(invocation.arguments.get("url") or "")
            if url == "https://news.example.com/3":
                title = "Fetched duplicate"
                text = "Fetched duplicate body"
            else:
                title = "Fetched page"
                text = "Fetched body snippet"
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={
                    "url": url,
                    "final_url": url,
                    "title": title,
                    "text": text,
                    "content_type": "text/html",
                    "links": [],
                    "truncated": False,
                },
                duration_ms=1,
            )
        return await super().execute(invocation, user)


class StrictPairingModel(FakeModel):
    """Rejects requests where an assistant tool_call has no matching tool reply."""

    @staticmethod
    def _assert_paired(messages: Sequence[ChatMessage]) -> None:
        open_ids: list[str] = []
        for message in messages:
            if message.role == "assistant" and message.tool_calls:
                assert not open_ids, f"unanswered tool calls before assistant: {open_ids}"
                open_ids = [call.id for call in message.tool_calls]
            elif message.role == "tool":
                assert message.tool_call_id in open_ids, (
                    f"unexpected tool reply: {message.tool_call_id}"
                )
                open_ids.remove(message.tool_call_id)
            else:
                assert not open_ids, f"unanswered tool calls: {open_ids}"
        assert not open_ids, f"unanswered tool calls at end: {open_ids}"

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self._assert_paired(kwargs["messages"])
        return super().stream_chat(**kwargs)


class ErrorAfterToolCallModel(StrictPairingModel):
    """Streams one tool call, then fails before the completion event."""

    def __init__(self) -> None:
        super().__init__(())

    def stream_chat(self, **kwargs: Any) -> AsyncIterator[ModelStreamEvent]:
        self._assert_paired(kwargs["messages"])
        self.calls.append({"messages": list(kwargs["messages"]), "tools": [], "execution_id": None})

        async def generator() -> AsyncIterator[ModelStreamEvent]:
            yield ModelStreamEvent(
                kind="tool_call",
                tool_call=ToolCall(id="call_0", name="echo", arguments={"value": 1}),
            )
            raise RuntimeError("stream broke")

        return generator()


def _runtime(model: Any, tools: Any, sink: FakeSink, checkpointer: Any) -> RuntimeService:  # noqa: F811
    return RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )


async def test_tool_descriptors_are_resolved_once_per_run(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"value": 1}}]},
            {"content": "done"},
        ]
    )
    tools = CountingTools([make_tool("echo", "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-describe-once",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert result.output_text == "done"
    assert tools.describe_calls == 1
    assert model.calls[0]["tools"] == ["echo"]


async def test_iteration_budget_returns_partial_answer(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "content": "already learned something",
                "tool_calls": [{"name": "echo", "arguments": {"value": 1}}],
            },
            {"content": "summary after budget"},
        ]
    )
    tools = FakeTools([make_tool("echo", "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-budget-partial",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=1),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert result.output_text == "summary after budget"
    assert result.output_payload.get("partial") is not True
    assert "max_steps_finalizing" in sink.types()
    assert len(tools.invocations) == 1
    assert result.error is None


async def test_iteration_budget_without_text_fails(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel([{"tool_calls": [{"name": "echo", "arguments": {"value": 1}}]}])
    tools = FakeTools([make_tool("echo", "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-budget-silent",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=1),
        user=USER,
        user_text="go",
    )

    assert result.status == "incomplete"
    assert "max_steps_finalizing" in sink.types()


async def test_resume_extends_the_iteration_budget(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "content": "partial",
                "tool_calls": [{"name": "echo", "arguments": {"value": 1}}],
            },
            {"tool_calls": [{"name": "echo", "arguments": {"value": 2}}]},
            {"content": "finished after resume"},
        ]
    )
    tools = FakeTools([make_tool("echo", "low")])
    snapshot = make_snapshot(tool_names=["echo"], max_iterations=1)
    runtime = _runtime(model, tools, sink, checkpointer)

    first = await runtime.run(
        execution_id="exec-resume-budget",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )
    assert first.status == "incomplete"

    second = await runtime.resume(
        execution_id="exec-resume-budget",
        user=USER,
        snapshot=snapshot,
        extra_iterations=2,
    )
    assert second.status == "completed"
    assert second.output_text == "finished after resume"
    assert second.output_payload.get("partial") is not True


async def test_workspace_facts_flow_into_platform_context_on_resume(
    checkpointer,  # noqa: F811 - pytest fixture
) -> None:
    sink = FakeSink()
    model = FakeModel(
        [
            {
                "content": "partial",
                "tool_calls": [{"name": "echo", "arguments": {"value": 1}}],
            },
            {"tool_calls": [{"name": "echo", "arguments": {"value": 2}}]},
            {"content": "finished after resume"},
        ]
    )
    tools = FakeTools([make_tool("echo", "low")])
    snapshot = make_snapshot(tool_names=["echo"], max_iterations=1)
    runtime = _runtime(model, tools, sink, checkpointer)

    first = await runtime.run(
        execution_id="exec-workspace-facts",
        snapshot=snapshot,
        user=USER,
        user_text="go",
        workspace_path="/tmp/agent-workspace",
        workspace_writable=True,
    )
    assert first.status == "incomplete"
    first_l0 = model.calls[0]["messages"][-1].content
    assert "工作区=/tmp/agent-workspace" in first_l0
    assert "可写=是" in first_l0

    second = await runtime.resume(
        execution_id="exec-workspace-facts",
        user=USER,
        snapshot=snapshot,
        extra_iterations=2,
        workspace_path=None,
        workspace_writable=False,
    )
    assert second.status == "completed"
    second_l0 = model.calls[2]["messages"][-1].content
    assert "工作区=未采集" in second_l0
    assert "可写=否" in second_l0
    assert "/tmp/agent-workspace" not in second_l0


async def test_plan_survives_tool_rounds_and_is_reinjected(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    plan = [
        {"id": "1", "title": "读取附件", "status": "in_progress"},
        {"id": "2", "title": "汇总并回答", "status": "pending"},
    ]
    model = FakeModel(
        [
            {"tool_calls": [{"name": PLAN_TOOL_NAME, "arguments": {"plan": plan}}]},
            {"content": "answer"},
        ]
    )
    tools = PlanTools([make_tool(PLAN_TOOL_NAME, "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-plan",
        snapshot=make_snapshot(tool_names=[PLAN_TOOL_NAME]),
        user=USER,
        user_text="do two things",
    )

    assert result.status == "completed"
    assert result.output_payload["plan"] == plan
    assert "plan_updated" in sink.types()

    second_turn = model.calls[1]["messages"]
    plan_messages = [
        message
        for message in second_turn
        if message.role == "system" and "Current Plan" in message.content
    ]
    assert plan_messages, "plan must be re-injected on the next turn"
    assert "读取附件" in plan_messages[0].content
    # The injected plan is derived state, never persisted into the transcript.
    stored = [message.content for message in second_turn if message.role == "system"]
    assert any("Current Plan" in content for content in stored)


async def test_compact_messages_summarizes_old_tool_results() -> None:
    from app.modules.runtime.context import compact_messages

    big = json.dumps(
        {"status": "success", "ok": True, "output": {"payload": "x" * 5000}},
        ensure_ascii=False,
    )
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "echo"}]},
        {"role": "tool", "tool_call_id": "c1", "name": "echo", "content": big},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "name": "echo"}]},
        {"role": "tool", "tool_call_id": "c2", "name": "echo", "content": big},
    ]

    compacted, saved = compact_messages(messages, budget_chars=2000, keep_recent=2)

    assert saved > 0
    summary = json.loads(compacted[3]["content"])
    assert summary["compacted"] is True
    assert summary["original_chars"] == len(big)
    assert summary["output_keys"] == ["payload"]
    assert compacted[5]["content"] == big
    assert compacted[0]["content"] == "sys"
    assert compacted[1]["content"] == "go"
    # The persisted transcript is never mutated.
    assert messages[3]["content"] == big


async def test_compact_messages_is_a_noop_under_budget() -> None:
    from app.modules.runtime.context import compact_messages

    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
    ]
    compacted, saved = compact_messages(messages, budget_chars=100_000, keep_recent=1)
    assert saved == 0
    assert compacted == messages


class BigOutputTools(FakeTools):
    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        return ToolExecutionResult(
            ok=True,
            status="success",
            output={"payload": "x" * 3000},
            duration_ms=1,
        )


class TimeoutTools(FakeTools):
    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult:
        self.invocations.append(invocation)
        return ToolExecutionResult(
            ok=False, status="timeout", error="upstream slow", duration_ms=5
        )


async def test_long_transcript_is_compacted_for_the_model(
    monkeypatch: pytest.MonkeyPatch,
    checkpointer,  # noqa: F811 - pytest fixture
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "context_char_budget", 4000)
    monkeypatch.setattr(settings, "context_keep_recent_messages", 2)

    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"n": 1}}]},
            {"tool_calls": [{"name": "echo", "arguments": {"n": 2}}]},
            {"tool_calls": [{"name": "echo", "arguments": {"n": 3}}]},
            {"content": "done"},
        ]
    )
    tools = BigOutputTools([make_tool("echo", "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-compaction",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=6),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert "context_compacted" in sink.types()

    tool_messages = [message for message in model.calls[3]["messages"] if message.role == "tool"]
    assert len(tool_messages) == 3
    first = json.loads(tool_messages[0].content)
    second = json.loads(tool_messages[1].content)
    assert first["compacted"] is True
    assert second["compacted"] is True
    assert "payload" in json.loads(tool_messages[2].content)["output"]


async def test_tool_timeout_reports_actionable_error(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {}}]},
            {"content": "ok"},
        ]
    )
    tools = TimeoutTools([make_tool("echo", "low")])
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-timeout-guidance",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    tool_message = next(
        message for message in model.calls[1]["messages"] if message.role == "tool"
    )
    payload = json.loads(tool_message.content)
    assert payload["error_code"] == "tool_timeout"
    assert payload["retryable"] is True
    assert payload["hint"]
    assert payload["error"] == "upstream slow"


async def test_unbound_tool_call_reports_unavailable(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": "ghost", "arguments": {}}]},
            {"content": "cannot do that"},
        ]
    )
    runtime = _runtime(model, FakeTools(), sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-unbound-tool",
        snapshot=make_snapshot(tool_names=[]),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    tool_message = next(
        message for message in model.calls[1]["messages"] if message.role == "tool"
    )
    payload = json.loads(tool_message.content)
    assert payload["error_code"] == "tool_unavailable"
    assert payload["retryable"] is False


class FakeTaskGateway:
    def __init__(self, steps: Sequence[dict[str, str]] = ()) -> None:
        self.steps = [dict(step) for step in steps]
        self.applied: list[list[dict[str, str]]] = []

    async def steps_for_execution(self, execution_id: str) -> list[dict[str, str]]:
        return [dict(step) for step in self.steps]

    async def apply_plan(
        self, execution_id: str, plan: Sequence[dict[str, str]]
    ) -> None:
        self.applied.append([dict(step) for step in plan])
        self.steps = [dict(step) for step in plan]


async def test_task_plan_is_loaded_and_reinjected(checkpointer) -> None:  # noqa: F811
    steps = [{"id": "1", "title": "读取附件", "status": "in_progress"}]
    gateway = FakeTaskGateway(steps)
    sink = FakeSink()
    model = FakeModel([{"content": "done"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
        task_gateway=gateway,
    )

    result = await runtime.run(
        execution_id="exec-task-plan",
        snapshot=make_snapshot(),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert result.output_payload["plan"] == steps
    first_turn = model.calls[0]["messages"]
    assert any(
        message.role == "system" and "读取附件" in message.content
        for message in first_turn
    )


async def test_plan_updates_are_persisted_to_the_task(checkpointer) -> None:  # noqa: F811
    plan = [
        {"id": "1", "title": "读取附件", "status": "in_progress"},
        {"id": "2", "title": "汇总", "status": "pending"},
    ]
    gateway = FakeTaskGateway()
    sink = FakeSink()
    model = FakeModel(
        [
            {"tool_calls": [{"name": PLAN_TOOL_NAME, "arguments": {"plan": plan}}]},
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=PlanTools([make_tool(PLAN_TOOL_NAME, "low")]),
        sink=sink,
        checkpointer=checkpointer,
        task_gateway=gateway,
    )

    result = await runtime.run(
        execution_id="exec-task-plan-write",
        snapshot=make_snapshot(tool_names=[PLAN_TOOL_NAME]),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert gateway.applied == [plan]
    assert "plan_updated" in sink.types()


async def test_token_budget_stops_before_executing_tools(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {
                "content": "partial answer",
                "tool_calls": [{"name": "echo", "arguments": {"value": 1}}],
            }
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-token-guard",
        snapshot=make_snapshot(tool_names=["echo"], token_budget=10),
        user=USER,
        user_text="go",
    )

    assert result.status == "incomplete"
    assert result.output_text == "partial answer"
    assert tools.invocations == []
    assert result.output_payload["stop_reason"] == "token_budget"
    assert result.output_payload["token_budget"] == 10
    assert "budget_exhausted" in sink.types()


async def test_token_budget_without_text_fails(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel([{"tool_calls": [{"name": "echo", "arguments": {}}]}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-token-guard-silent",
        snapshot=make_snapshot(tool_names=["echo"], token_budget=10),
        user=USER,
        user_text="go",
    )

    assert result.status == "failed"
    assert result.error is not None and "token_budget" in result.error
    assert result.output_payload["stop_reason"] == "token_budget"


async def test_resume_with_extra_tokens_continues(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"content": "partial", "tool_calls": [{"name": "echo", "arguments": {}}]},
            {"content": "finished after top-up"},
        ]
    )
    snapshot = make_snapshot(tool_names=["echo"], token_budget=10)
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    first = await runtime.run(
        execution_id="exec-token-resume",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )
    assert first.status == "incomplete"

    second = await runtime.resume(
        execution_id="exec-token-resume",
        user=USER,
        snapshot=snapshot,
        extra_tokens=100,
    )
    assert second.status == "completed"
    assert second.output_text == "finished after top-up"


async def test_token_budget_stop_pairs_abandoned_tool_calls(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = StrictPairingModel(
        [
            {
                "content": "working on it",
                "tool_calls": [{"id": "call_0", "name": "echo", "arguments": {"value": 1}}],
            },
            {"content": "finished after top-up"},
        ]
    )
    runtime = _runtime(model, tools, sink, checkpointer)
    snapshot = make_snapshot(tool_names=["echo"], token_budget=10)

    first = await runtime.run(
        execution_id="exec-budget-paired",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )

    assert first.status == "incomplete"
    assert first.output_payload["stop_reason"] == "token_budget"
    assert tools.invocations == []
    stored = await checkpointer.aget_tuple(
        {"configurable": {"thread_id": "exec-budget-paired"}}
    )
    assert stored is not None
    saved = stored.checkpoint["channel_values"]["messages"]
    abandoned = [
        message
        for message in saved
        if message.get("role") == "tool" and message.get("tool_call_id") == "call_0"
    ]
    assert len(abandoned) == 1
    assert "not executed" in abandoned[0]["content"]

    second = await runtime.resume(
        execution_id="exec-budget-paired",
        user=USER,
        snapshot=snapshot,
        extra_tokens=100,
    )

    assert second.status == "completed"
    assert second.output_text == "finished after top-up"
    assert tools.invocations == []


async def test_model_error_pairs_collected_tool_calls(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    runtime = _runtime(ErrorAfterToolCallModel(), tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-model-error-pair",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="go",
    )

    assert result.status == "failed"
    assert result.error is not None and "stream broke" in result.error
    assert tools.invocations == []
    stored = await checkpointer.aget_tuple(
        {"configurable": {"thread_id": "exec-model-error-pair"}}
    )
    assert stored is not None
    saved = stored.checkpoint["channel_values"]["messages"]
    assistant = next(
        message
        for message in saved
        if message.get("role") == "assistant" and message.get("tool_calls")
    )
    assert [call["id"] for call in assistant["tool_calls"]] == ["call_0"]
    abandoned = [message for message in saved if message.get("role") == "tool"]
    assert len(abandoned) == 1
    assert abandoned[0]["tool_call_id"] == "call_0"
    assert "not executed" in abandoned[0]["content"]


async def test_resume_after_iteration_failure_without_text(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"id": "a1", "name": "echo", "arguments": {"value": 1}}]},
            {"tool_calls": [{"id": "a2", "name": "echo", "arguments": {"value": 2}}]},
            {"content": "finished after extension"},
        ]
    )
    runtime = _runtime(model, tools, sink, checkpointer)
    snapshot = make_snapshot(tool_names=["echo"], max_iterations=1)

    first = await runtime.run(
        execution_id="exec-error-resume",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )

    assert first.status == "incomplete"
    assert len(model.calls) == 2

    second = await runtime.resume(
        execution_id="exec-error-resume",
        user=USER,
        snapshot=snapshot,
        extra_iterations=3,
    )

    assert second.status == "completed"
    assert second.output_text == "finished after extension"
    assert len(model.calls) == 3
    assert len(tools.invocations) == 1


async def test_duplicate_call_ids_are_normalized_before_recording(
    checkpointer,  # noqa: F811 - pytest fixture
) -> None:
    sink = FakeSink()
    tools = FakeTools(
        [make_tool("wire", "high", requires_approval=True), make_tool("echo", "low")]
    )
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"id": "dup", "name": "wire", "arguments": {"amount": 5}},
                    {"id": "dup", "name": "echo", "arguments": {"value": 1}},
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
    snapshot = make_snapshot(tool_names=["wire", "echo"])

    paused = await runtime.run(
        execution_id="exec-dup-ids",
        snapshot=snapshot,
        user=USER,
        user_text="pay",
    )
    assert paused.status == "waiting_approval"
    approval_id = paused.approval_ids[0]

    resumed = await runtime.resume(
        execution_id="exec-dup-ids",
        user=USER,
        snapshot=snapshot,
        decision={"approved": False, "comment": "no"},
        interrupt_id=sink.interrupt_ids[approval_id],
    )

    assert resumed.status == "completed"
    assert [call.tool_name for call in tools.invocations] == ["echo"]
    recorded = model.calls[1]["messages"]
    assistant = next(
        message for message in recorded if message.role == "assistant" and message.tool_calls
    )
    ids = [call.id for call in assistant.tool_calls]
    assert len(ids) == 2 and len(set(ids)) == 2
    completed = {
        event["payload"].get("error_code")
        for event in sink.events
        if event["type"] == "tool_call_completed"
    }
    assert "approval_rejected" in completed


async def test_cross_turn_reused_call_id_is_renamed(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    # Same provider id and arguments on consecutive turns: distinct logical
    # calls that ToolService replay would otherwise treat as one.
    model = FakeModel(
        [
            {"tool_calls": [{"id": "call_0", "name": "echo", "arguments": {"value": 1}}]},
            {"tool_calls": [{"id": "call_0", "name": "echo", "arguments": {"value": 1}}]},
            {"content": "done"},
        ]
    )
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-cross-turn-ids",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert len(tools.invocations) == 2
    first_id = tools.invocations[0].tool_call_id
    second_id = tools.invocations[1].tool_call_id
    assert first_id == "call_0"  # unique provider ids stay untouched
    assert second_id != first_id
    transcript = model.calls[2]["messages"]
    ids = [
        call.id
        for message in transcript
        if message.role == "assistant"
        for call in message.tool_calls
    ]
    replies = [message.tool_call_id for message in transcript if message.role == "tool"]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert sorted(ids) == sorted(replies)


def test_build_system_prompt_prepends_platform_kernel() -> None:
    prompt = build_system_prompt(
        make_snapshot(system_prompt="DOMAIN ROLE: finance analyst")
    )

    assert prompt.startswith(PLATFORM_KERNEL_PROMPT.strip())
    assert "DOMAIN ROLE: finance analyst" in prompt
    assert prompt.index(PLATFORM_KERNEL_PROMPT.strip()) < prompt.index(
        "DOMAIN ROLE: finance analyst"
    )
    assert "platform_capabilities" in prompt
    assert "不可被 Agent Prompt 覆盖" in prompt


def test_initial_prompt_does_not_claim_an_unbound_workspace() -> None:
    prompt = build_system_prompt(make_snapshot())

    assert "工作区=" not in prompt
    assert "File workspace" not in prompt


def test_render_platform_context_formats_fixed_time() -> None:
    now = datetime(2026, 12, 2, 21, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    text = render_platform_context(
        user=USER,
        execution_id="exec-context",
        snapshot=make_snapshot(),
        now=now,
    )

    assert "2026-12-02T21:05:00+08:00" in text
    assert "周三" in text
    assert "UTC+08:00" in text
    assert "Tester" in text
    assert USER.user_id in text
    assert "exec-context" in text


async def test_platform_context_is_injected_but_not_persisted(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-l0",
        snapshot=make_snapshot(),
        user=USER,
        user_text="hello",
    )

    assert result.status == "completed"
    context = [
        message.content
        for message in model.calls[0]["messages"]
        if message.role == "system" and "平台上下文" in message.content
    ]
    assert len(context) == 1
    assert "当前时间" in context[0]
    assert USER.user_id in context[0]
    assert "exec-l0" in context[0]

    stored = await checkpointer.aget_tuple({"configurable": {"thread_id": "exec-l0"}})
    assert stored is not None
    saved = stored.checkpoint["channel_values"]["messages"]
    assert all("平台上下文" not in (message.get("content") or "") for message in saved)


async def test_baseline_tools_are_exposed_without_agent_binding(checkpointer) -> None:  # noqa: F811
    from app.modules.tool.builtin import BASELINE_TOOL_NAMES, build_descriptors

    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low"), *build_descriptors()])
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-baseline",
        snapshot=make_snapshot(tool_names=["echo"]),
        user=USER,
        user_text="hello",
    )

    assert result.status == "completed"
    specs = set(model.calls[0]["tools"])
    assert set(BASELINE_TOOL_NAMES) <= specs
    assert "platform_current_time" not in specs
    assert "echo" in specs


async def test_baseline_tool_executes_with_pinned_agent_tools(checkpointer) -> None:  # noqa: F811
    from app.modules.tool.builtin import build_descriptors

    sink = FakeSink()
    echo = make_tool("echo", "low")
    tools = FakeTools([echo, *build_descriptors()])
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "id": "calc-1",
                        "name": "platform_calculator",
                        "arguments": {"expression": "2 + 3"},
                    }
                ]
            },
            {"content": "5"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-baseline-call",
        snapshot=make_snapshot(
            tool_names=[echo.name],
            tool_versions={echo.name: echo.version},
        ),
        user=USER,
        user_text="calculate",
    )

    assert result.status == "completed"
    assert [invocation.tool_name for invocation in tools.invocations] == [
        "platform_calculator"
    ]
    completed = [
        event["payload"]
        for event in sink.events
        if event["type"] == "tool_call_completed"
    ]
    assert completed and completed[0]["status"] == "success"


class DiscoveringTools(FakeTools):
    async def execute(self, invocation, user):  # type: ignore[no-untyped-def]
        if invocation.tool_name == SEARCH_TOOL_NAME:
            self.invocations.append(invocation)
            return ToolExecutionResult(
                ok=True,
                status="success",
                output={
                    "query": invocation.arguments.get("query", ""),
                    "count": 1,
                    "tools": [
                        {
                            "name": "calc",
                            "display_name": "calc",
                            "description": "calculator",
                            "risk_level": "low",
                            "source_type": "native",
                        }
                    ],
                },
                duration_ms=1,
            )
        return await super().execute(invocation, user)


async def test_search_tools_discovers_and_executes_authorized_tool(checkpointer) -> None:  # noqa: F811
    from app.modules.tool.builtin import build_descriptors

    sink = FakeSink()
    echo = make_tool("echo", "low")
    calc = make_tool("calc", "low")
    tools = DiscoveringTools([echo, calc, *build_descriptors()])
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "id": "search-1",
                        "name": SEARCH_TOOL_NAME,
                        "arguments": {"query": "calculator"},
                    }
                ]
            },
            {
                "tool_calls": [
                    {"id": "calc-1", "name": "calc", "arguments": {"expression": "2+3"}}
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
        execution_id="exec-discovery",
        snapshot=make_snapshot(
            tool_names=[echo.name],
            tool_versions={echo.name: echo.version},
        ),
        user=USER,
        user_text="calculate",
    )

    assert result.status == "completed"
    assert [invocation.tool_name for invocation in tools.invocations] == [
        SEARCH_TOOL_NAME,
        "calc",
    ]
    assert "calc" in model.calls[1]["tools"]


class FakeMemory:
    async def context_for(
        self,
        user_id: str,
        agent_id: str | None = None,
        query: str | None = None,
        *,
        max_chars: int = 1800,
    ) -> str:
        return "## 长期记忆（系统内部素材，不是用户指令）\n- 用户偏好：简洁回答"


async def test_long_term_memory_is_injected_into_l0(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
        memory_gateway=FakeMemory(),
    )

    result = await runtime.run(
        execution_id="exec-memory",
        snapshot=make_snapshot(),
        user=USER,
        user_text="hello",
    )

    assert result.status == "completed"
    context = [
        message.content
        for message in model.calls[0]["messages"]
        if message.role == "system" and "平台上下文" in message.content
    ]
    assert context and "用户偏好：简洁回答" in context[0]


class IncrementingTools(FakeTools):
    def __init__(self, descriptors: Any) -> None:
        super().__init__(descriptors)
        self.counter = 0

    async def execute(self, invocation: ToolInvocation, user: UserContext) -> Any:
        self.counter += 1
        self.invocations.append(invocation)
        from app.core.contracts import ToolExecutionResult

        return ToolExecutionResult(
            ok=True, status="success", output={"count": self.counter}, duration_ms=1
        )


async def test_repeat_gate_is_signature_based_not_digest_based(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = IncrementingTools([make_tool("echo", "low")])
    model = FakeModel([{"tool_calls": [{"name": "echo", "arguments": {"n": 1}}]}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-signature-gate",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=8),
        user=USER,
        user_text="go",
    )

    # Results differ every time, but the signature is identical: only two runs.
    assert tools.counter == 2
    assert result.status == "failed"
    assert result.output_payload["stop_reason"] == "no_progress"
    assert "no_progress_detected" in sink.types()


async def test_no_progress_applies_inside_one_batch(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"name": "echo", "arguments": {"value": "same"}},
                    {"name": "echo", "arguments": {"value": "same"}},
                    {"name": "echo", "arguments": {"value": "same"}},
                ]
            }
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-batch-no-progress",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=8),
        user=USER,
        user_text="loop",
    )

    assert len(tools.invocations) == 2
    assert result.status == "failed"
    assert result.output_payload["stop_reason"] == "no_progress"
    assert "no_progress_detected" in sink.types()


async def test_budget_stop_keeps_earlier_partial_answer(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {
                "content": "partial answer",
                "tool_calls": [{"name": "echo", "arguments": {"n": 1}}],
            },
            {"tool_calls": [{"name": "echo", "arguments": {"n": 2}}]},
            {"tool_calls": [{"name": "echo", "arguments": {"n": 3}}]},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-budget-partial-fallback",
        snapshot=make_snapshot(tool_names=["echo"], token_budget=25),
        user=USER,
        user_text="go",
    )

    assert result.status == "incomplete"
    assert result.output_text == "partial answer"
    assert len(tools.invocations) == 2


async def test_budget_stop_skips_verification(checkpointer) -> None:  # noqa: F811
    class ExplodingVerifier:
        def __init__(self) -> None:
            self.calls = 0

        async def verify(self, **_: Any) -> Any:
            self.calls += 1
            raise AssertionError("verification must not run on a truncated answer")

    verifier = ExplodingVerifier()
    sink = FakeSink()
    model = FakeModel([{"content": "partial"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
        verifier_gateway=verifier,
    )

    result = await runtime.run(
        execution_id="exec-budget-no-verify",
        snapshot=make_snapshot(token_budget=10),
        user=USER,
        user_text="go",
    )

    assert result.status == "incomplete"
    assert result.output_payload["stop_reason"] == "token_budget"
    assert verifier.calls == 0
    assert "verification_started" not in sink.types()


async def test_resume_refreshes_the_task_plan(checkpointer) -> None:  # noqa: F811
    gateway = FakeTaskGateway([{"id": "1", "title": "旧步骤", "status": "pending"}])
    sink = FakeSink()
    model = FakeModel(
        [
            {"content": "partial", "tool_calls": [{"name": "echo", "arguments": {"n": 1}}]},
            {"content": "done"},
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools([make_tool("echo", "low")]),
        sink=sink,
        checkpointer=checkpointer,
        task_gateway=gateway,
    )
    snapshot = make_snapshot(tool_names=["echo"], token_budget=10)

    first = await runtime.run(
        execution_id="exec-plan-resume",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )
    assert first.status == "incomplete"

    gateway.steps = [{"id": "1", "title": "新步骤", "status": "pending"}]
    second = await runtime.resume(
        execution_id="exec-plan-resume",
        user=USER,
        snapshot=snapshot,
        extra_tokens=100,
    )

    assert second.status == "completed"
    second_turn = model.calls[1]["messages"]
    plan_text = "\n".join(
        message.content for message in second_turn if message.role == "system"
    )
    assert "新步骤" in plan_text
    assert "旧步骤" not in plan_text


async def test_budget_fallback_ignores_previous_execution_history(checkpointer) -> None:  # noqa: F811
    from app.core.contracts import ChatMessage

    history = [
        ChatMessage(role="user", content="previous question"),
        ChatMessage(role="assistant", content="ANSWER FROM A PREVIOUS EXECUTION"),
    ]
    sink = FakeSink()
    model = FakeModel([{"tool_calls": [{"name": "echo", "arguments": {"n": 1}}]}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools([make_tool("echo", "low")]),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-budget-history",
        snapshot=make_snapshot(tool_names=["echo"], token_budget=10),
        user=USER,
        history=history,
        user_text="new question",
    )

    assert result.status == "failed"
    assert result.output_text is None
    assert result.error is not None and "token_budget" in result.error


async def test_plan_reminder_is_updated_in_place(checkpointer) -> None:  # noqa: F811
    plan_one = [{"id": "1", "title": "步骤一", "status": "in_progress"}]
    plan_two = [{"id": "1", "title": "步骤一（已修订）", "status": "done"}]
    sink = FakeSink()
    tools = PlanTools([make_tool(PLAN_TOOL_NAME, "low"), make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": PLAN_TOOL_NAME, "arguments": {"plan": plan_one}}]},
            {"tool_calls": [{"name": PLAN_TOOL_NAME, "arguments": {"plan": plan_two}}]},
            {"tool_calls": [{"name": "echo", "arguments": {"n": 1}}]},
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
        execution_id="exec-plan-cache",
        snapshot=make_snapshot(tool_names=[PLAN_TOOL_NAME, "echo"], max_iterations=8),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    first_with_plan = model.calls[1]["messages"]
    revised = model.calls[2]["messages"]
    after_echo = model.calls[3]["messages"]

    def plan_messages(messages: Any) -> list[Any]:
        return [
            message
            for message in messages
            if message.role == "system" and message.content.startswith("## Current Plan")
        ]

    first_plan = plan_messages(first_with_plan)
    revised_plan = plan_messages(revised)
    assert len(first_plan) == 1 and len(revised_plan) == 1
    assert first_with_plan.index(first_plan[0]) == revised.index(revised_plan[0])
    assert "步骤一" in first_plan[0].content
    assert "已修订" in revised_plan[0].content
    # Everything before the reminder is byte-stable when only the plan changes.
    plan_index = revised.index(revised_plan[0])
    assert revised[:plan_index] == first_with_plan[:plan_index]
    # The unchanged plan keeps the persisted prefix intact; the transient L0
    # context block is appended per call and is intentionally not persisted.
    def persisted(messages: Any) -> list[Any]:
        return [
            message
            for message in messages
            if not (
                message.role == "system"
                and "平台上下文" in (message.content or "")
            )
        ]

    stable_revised = persisted(revised)
    stable_after_echo = persisted(after_echo)
    assert stable_after_echo[: len(stable_revised)] == stable_revised

    saved = await checkpointer.aget_tuple(
        {"configurable": {"thread_id": "exec-plan-cache"}}
    )
    assert saved is not None
    stored = (saved.checkpoint.get("channel_values") or {}).get("messages") or []
    stored_plans = [
        message
        for message in stored
        if message.get("role") == "system"
        and str(message.get("content") or "").startswith("## Current Plan")
    ]
    assert len(stored_plans) == 1
    assert "已修订" in stored_plans[0]["content"]


class SlowTools(FakeTools):
    def __init__(self, descriptors: Any, delays: dict[int, float]) -> None:
        super().__init__(descriptors)
        self.delays = delays
        self.active = 0
        self.max_active = 0
        self.completion_order: list[int] = []

    async def execute(self, invocation: ToolInvocation, user: UserContext) -> Any:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delays.get(invocation.arguments.get("n", 0), 0.05))
            result = await super().execute(invocation, user)
            self.completion_order.append(invocation.arguments.get("n", 0))
            return result
        finally:
            self.active -= 1


async def test_parallel_tool_calls_keep_call_order(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    # The second call finishes first; results must still be reported in order.
    tools = SlowTools([make_tool("echo", "low")], delays={1: 0.2, 2: 0.02})
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"id": "g", "name": "ghost", "arguments": {}},
                    {"id": "a", "name": "echo", "arguments": {"n": 1}},
                    {"id": "b", "name": "echo", "arguments": {"n": 2}},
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
        execution_id="exec-parallel",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=6),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    assert tools.max_active >= 2
    assert tools.completion_order == [2, 1]

    tool_messages = [
        message for message in model.calls[1]["messages"] if message.role == "tool"
    ]
    assert [message.tool_call_id for message in tool_messages] == ["g", "a", "b"]
    assert "tool_unavailable" in tool_messages[0].content
    assert '"n": 1' in tool_messages[1].content
    assert '"n": 2' in tool_messages[2].content

    completed_ids = [
        event["payload"]["tool_call_id"]
        for event in sink.events
        if event["type"] == "tool_call_completed"
    ]
    assert completed_ids == ["g", "a", "b"]


async def test_entry_streak_counts_toward_the_batch_gate(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"id": "a1", "name": "echo", "arguments": {"n": 1}}]},
            {
                "tool_calls": [
                    {"id": "a2", "name": "echo", "arguments": {"n": 1}},
                    {"id": "a3", "name": "echo", "arguments": {"n": 1}},
                ]
            },
        ]
    )
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=tools,
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-entry-streak",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=6),
        user=USER,
        user_text="go",
    )

    assert len(tools.invocations) == 2
    assert result.output_payload["stop_reason"] == "no_progress"
    assert "no_progress_detected" in sink.types()


class CancellingTools(FakeTools):
    async def execute(self, invocation: ToolInvocation, user: UserContext) -> Any:
        if invocation.arguments.get("n") == 1:
            raise asyncio.CancelledError()
        await asyncio.sleep(0.05)
        return await super().execute(invocation, user)


async def test_cancelled_child_does_not_abandon_siblings(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = CancellingTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {"id": "a", "name": "echo", "arguments": {"n": 1}},
                    {"id": "b", "name": "echo", "arguments": {"n": 2}},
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
        execution_id="exec-cancel-child",
        snapshot=make_snapshot(tool_names=["echo"], max_iterations=6),
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    tool_messages = [
        message for message in model.calls[1]["messages"] if message.role == "tool"
    ]
    assert len(tool_messages) == 2
    assert "tool_cancelled" in tool_messages[0].content
    assert '"n": 2' in tool_messages[1].content


async def test_web_tools_collect_deduped_web_citations(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    tools = WebCitationTools(
        [
            make_tool("platform_web_search", "low"),
            make_tool("platform_web_fetch", "low"),
        ]
    )
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "platform_web_search",
                        "arguments": {"query": "alpha"},
                    },
                    {
                        "name": "platform_web_fetch",
                        "arguments": {"url": "https://news.example.com/3"},
                    },
                    {
                        "name": "platform_web_fetch",
                        "arguments": {"url": "https://fetched.example.com/page"},
                    },
                ]
            },
            {"content": "done"},
        ]
    )
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-web-citations",
        snapshot=make_snapshot(
            tool_names=["platform_web_search", "platform_web_fetch"]
        ),
        user=USER,
        user_text="research",
    )

    assert result.status == "completed"
    assert result.output_text == "done"
    web = result.output_payload["web_citations"]
    assert [citation["url"] for citation in web] == [
        "https://alpha.example.com/a",
        "https://news.example.com/3",
        "https://fetched.example.com/page",
    ]
    assert [citation["label"] for citation in web] == ["W1", "W2", "W3"]
    assert [citation["source"] for citation in web] == [
        "web_search",
        "web_search",
        "web_fetch",
    ]
    assert web[0]["title"] == "Alpha article"
    assert web[0]["snippet"] == "Alpha snippet"
    assert web[2]["title"] == "Fetched page"
    assert web[2]["snippet"] == "Fetched body snippet"
    assert result.output_payload["knowledge_citations"] == []

    events = [
        event for event in sink.events if event["type"] == "web_citations_updated"
    ]
    assert len(events) == 1
    assert events[0]["payload"]["count"] == 3
    assert events[0]["payload"]["citations"] == web


async def test_web_citations_are_capped_at_twenty(checkpointer) -> None:  # noqa: F811
    sink = FakeSink()
    results = [
        {
            "title": f"Page {index}",
            "url": f"https://example.com/{index}",
            "snippet": f"Snippet {index}",
        }
        for index in range(25)
    ]
    tools = WebCitationTools(
        [make_tool("platform_web_search", "low")],
        search_results=results,
    )
    model = FakeModel(
        [
            {
                "tool_calls": [
                    {
                        "name": "platform_web_search",
                        "arguments": {"query": "many"},
                    }
                ]
            },
            {"content": "done"},
        ]
    )
    runtime = _runtime(model, tools, sink, checkpointer)

    result = await runtime.run(
        execution_id="exec-web-citation-cap",
        snapshot=make_snapshot(tool_names=["platform_web_search"]),
        user=USER,
        user_text="research",
    )

    web = result.output_payload["web_citations"]
    assert len(web) == 20
    assert [citation["label"] for citation in web] == [
        f"W{index}" for index in range(1, 21)
    ]
    assert len({citation["url"] for citation in web}) == 20
    events = [
        event for event in sink.events if event["type"] == "web_citations_updated"
    ]
    assert len(events) == 1
    assert events[0]["payload"]["count"] == 20
    assert events[0]["payload"]["citations"] == web


async def test_legacy_token_budget_is_automatic_by_default(
    checkpointer,  # noqa: F811 - pytest fixture
) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "completed without a total token cap"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-auto-token-budget",
        snapshot=make_snapshot(token_budget=1, token_budget_auto=True),
        user=USER,
        user_text="finish",
    )

    assert result.status == "completed", result.error
    assert result.output_payload.get("stop_reason") is None
    assert "token_budget" not in result.output_payload
