"""Runtime integration of the unified context engine.

Covers the initial budget allocation (memory/knowledge filtering), the per-call
token budget and reports, the inspector surface, and the protocol invariant
that compression never breaks tool-call pairing.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from app.core.context import (
    ContextEngine,
    ContextItem,
    ContextRequest,
    ModelProfile,
)
from app.core.context.registry import get_context_inspector, reset_context_inspector
from app.core.contracts import ModelConfigResolver, RetrievalChunk, UserContext
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.context import enforce_token_budget
from app.modules.runtime.service import RuntimeService
from tests.test_agents import create_user
from tests.test_runtime import (
    USER,
    FakeModel,
    FakeSink,
    FakeTools,
    make_snapshot,
)

API = "/api/v1/context-inspector"


class FakeKnowledge:
    def __init__(self, chunks: Sequence[RetrievalChunk] = ()) -> None:
        self.chunks = list(chunks)
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int = 5,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]:
        self.calls.append(
            {
                "knowledge_base_ids": list(knowledge_base_ids),
                "query": query,
                "top_k": top_k,
            }
        )
        return self.chunks[:top_k]


class FakeMemory:
    def __init__(self, content: str) -> None:
        self.content = content

    async def context_for(
        self,
        user_id: str,
        agent_id: str | None = None,
        query: str | None = None,
        *,
        max_chars: int = 1800,
    ) -> str:
        return self.content


class SmallWindowModel(FakeModel):
    """Fake model whose provider declares a small context window."""

    def __init__(self, script: Sequence[dict[str, Any]], *, context_window: int) -> None:
        super().__init__(script)
        self.context_window = context_window

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver:
        resolved = await super().resolve(model_config_id)
        return resolved.model_copy(
            update={
                "max_tokens": 2048,
                "extra": {**resolved.extra, "context_window": self.context_window},
            }
        )


@pytest.fixture(autouse=True)
def _isolate_context_inspector():
    reset_context_inspector()
    yield
    reset_context_inspector()


@pytest.fixture
async def checkpointer(tmp_path):
    saver = await create_checkpointer(str(tmp_path / "context-integration.db"))
    yield saver
    await close_checkpointer(saver)


def make_chunk(chunk_id: str, content: str, *, score: float = 0.9) -> RetrievalChunk:
    return RetrievalChunk(
        chunk_id=chunk_id,
        document_id=f"doc-{chunk_id}",
        document_title=f"Document {chunk_id}",
        knowledge_base_id="kb-1",
        content=content,
        score=score,
    )


async def test_initial_budget_filters_knowledge_but_keeps_memory(
    checkpointer,
) -> None:
    memory = "用户偏好：简洁回答"
    # 4000 ASCII characters are ~1000 estimated tokens, far beyond what remains
    # after the mandatory prompt inside a 1400-token input target.
    chunks = [make_chunk("chunk-1", "K" * 4000)]
    sink = FakeSink()
    model = SmallWindowModel([{"content": "ok"}], context_window=6200)
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        knowledge_gateway=FakeKnowledge(chunks),
        memory_gateway=FakeMemory(memory),
        checkpointer=checkpointer,
    )
    snapshot = make_snapshot(knowledge_base_ids=["kb-1"], retrieval_top_k=3)

    result = await runtime.run(
        execution_id="exec-initial-filter",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )

    assert result.status == "completed", result.error
    reports = [
        event["payload"]
        for event in sink.events
        if event["type"] == "context_budget_report"
    ]
    initial = next(report for report in reports if report["phase"] == "initial")["report"]
    assert initial["injected"].get("memory", 0) > 0
    assert initial["dropped"].get("knowledge", 0) > 0

    retrieved = [
        event["payload"]
        for event in sink.events
        if event["type"] == "knowledge_retrieved"
    ]
    assert retrieved and retrieved[0]["count"] == 0
    assert result.output_payload["knowledge_citations"] == []
    assert "memory" in initial["injected"]

    messages = model.calls[0]["messages"]
    assert all("[K1]" not in (message.content or "") for message in messages)
    platform = [
        message.content
        for message in messages
        if message.role == "system" and "平台上下文" in message.content
    ]
    assert platform and memory in platform[0]

    graph = runtime._graph(snapshot, USER, checkpointer, [])
    saved = await graph.aget_state({"configurable": {"thread_id": "exec-initial-filter"}})
    assert saved.values["context_budget_report"]["dropped"].get("knowledge", 0) > 0


async def test_context_budget_reports_and_inspector(checkpointer) -> None:
    sink = FakeSink()
    model = FakeModel([{"content": "ok"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        checkpointer=checkpointer,
    )

    result = await runtime.run(
        execution_id="exec-inspector",
        snapshot=make_snapshot(),
        user=USER,
        user_text="SENSITIVE-QUERY",
    )

    assert result.status == "completed"
    reports = [
        event["payload"]
        for event in sink.events
        if event["type"] == "context_budget_report"
    ]
    assert {"initial", "model_call"} <= {report["phase"] for report in reports}
    model_call = next(report for report in reports if report["phase"] == "model_call")
    assert model_call["step"] == 0
    assert model_call["report"]["model"] == "fake-model"

    inspector = get_context_inspector()
    summary = inspector.summary()
    assert summary["executions"] >= 2
    assert summary["total_input_tokens"] > 0
    recent = inspector.recent(10)
    assert recent
    detail = inspector.get("exec-inspector")
    assert detail is not None
    # Detail reports carry aggregates only; prompt text never reaches the API.
    assert detail.items == []
    assert "SENSITIVE-QUERY" not in json.dumps(detail.model_dump(), ensure_ascii=False)


def test_enforce_token_budget_preserves_system_user_and_tool_pairs() -> None:
    system = {"role": "system", "content": "S" * 5000}
    user = {"role": "user", "content": "U" * 1000}
    assistant = {
        "role": "assistant",
        "content": "A" * 2000,
        "tool_calls": [{"id": "call-1", "name": "echo", "arguments": {}}],
    }
    tool = {
        "role": "tool",
        "tool_call_id": "call-1",
        "name": "echo",
        "content": "x" * 4000,
    }
    recent = {"role": "assistant", "content": "done"}

    fitted, saved = enforce_token_budget(
        [system, user, assistant, tool, recent],
        budget_tokens=600,
        keep_recent=1,
    )

    assert saved > 0
    assert fitted[0] == system
    assert fitted[1] == user
    assert fitted[4] == recent
    assert fitted[2]["tool_calls"][0]["id"] == "call-1"
    assert fitted[3]["tool_call_id"] == "call-1"
    assert json.loads(fitted[3]["content"])["compacted"] is True
    call_ids = {
        call["id"]
        for message in fitted
        for call in message.get("tool_calls", [])
    }
    tool_ids = {
        message["tool_call_id"]
        for message in fitted
        if message.get("role") == "tool"
    }
    assert tool_ids <= call_ids


def test_tiny_budget_keeps_pinned_items_and_mandatory_system() -> None:
    system = {"role": "system", "content": "S" * 4000}
    user = {"role": "user", "content": "u"}
    pinned = ContextItem(
        id="pinned-memory",
        source="memory",
        content="critical instruction",
        pinned=True,
        priority=99,
    )
    unpinned = ContextItem(
        id="huge-knowledge",
        source="knowledge",
        content="K" * 4000,
        priority=70,
        reference_id="chunk-huge",
    )
    bundle = ContextEngine().build(
        ContextRequest(
            model=ModelProfile(
                model="tiny",
                context_window=100,
                max_output_tokens=80,
                safety_margin=10,
            ),
            mandatory_messages=[system, user],
            candidates=[pinned, unpinned],
        )
    )

    assert bundle.report.hard_input_limit == 10
    assert bundle.messages[0] == system
    assert [item.id for item in bundle.items] == ["pinned-memory"]
    assert bundle.report.warnings


async def test_context_inspector_api_requires_superuser(client, admin) -> None:
    response = await client.get(f"{API}/summary", headers=admin)
    assert response.status_code == 200, response.text
    recent = await client.get(f"{API}/recent", params={"limit": 5}, headers=admin)
    assert recent.status_code == 200, recent.text
    missing = await client.get(f"{API}/missing-execution", headers=admin)
    assert missing.status_code == 404, missing.text

    _, headers, _ = await create_user(client, admin, role="developer")
    denied = await client.get(f"{API}/summary", headers=headers)
    assert denied.status_code == 403, denied.text
