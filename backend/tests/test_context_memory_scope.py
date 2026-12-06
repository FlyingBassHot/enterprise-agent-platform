"""Scoped long-term memory: workspace id propagation and the 600-token block."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.context import count_tokens
from app.core.contracts import UserContext
from app.modules.execution.service import ExecutionService
from app.modules.memory.service import MemoryService
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.context import (
    MEMORY_BLOCK_TITLE,
    MEMORY_CONTEXT_TOKENS,
    build_context_items,
    render_memory_block,
)
from app.modules.runtime.service import RuntimeService
from app.modules.workspace.service import WorkspaceFacts, WorkspaceService
from tests.test_runtime import USER, FakeModel, FakeSink, FakeTools, make_snapshot


@dataclass(slots=True)
class FakeHit:
    id: str
    scope: str = "agent"
    content: str = "偏好简洁回答"
    kind: str = "fact"
    confidence: float = 0.8
    importance: float = 0.5
    updated_at: Any = None
    source_agent_id: str | None = "agent-1"
    source_session_id: str | None = "session-1"
    relevance: float = 0.5


class ScopedFakeMemory:
    def __init__(self, hits: list[FakeHit]) -> None:
        self.hits = list(hits)
        self.calls: list[dict[str, Any]] = []

    async def retrieve_items(
        self,
        user_id: str,
        agent_id: str | None,
        query: str,
        *,
        workspace_id: str | None = None,
        limit: int = 24,
    ) -> list[FakeHit]:
        self.calls.append(
            {
                "user_id": user_id,
                "agent_id": agent_id,
                "query": query,
                "workspace_id": workspace_id,
                "limit": limit,
            }
        )
        return self.hits[:limit]


@pytest.fixture
async def checkpointer(tmp_path):
    saver = await create_checkpointer(str(tmp_path / "context-memory.db"))
    yield saver
    await close_checkpointer(saver)


def test_per_hit_items_carry_scope_kind_and_priority() -> None:
    hits = [
        FakeHit(id="m-1", scope="workspace", kind="preference", content="项目预算保密"),
        FakeHit(id="m-2", scope="user", kind="goal", content="下季度发布", relevance=0.7),
    ]

    items = build_context_items(memory_hits=hits)
    memory = [item for item in items if item.source == "memory"]

    assert [item.id for item in memory] == ["memory:m-1", "memory:m-2"]
    assert all(item.priority == 80 for item in memory)
    assert [item.relevance for item in memory] == [0.5, 0.7]
    assert "[workspace/preference] 项目预算保密" in memory[0].content
    assert memory[0].metadata["memory_id"] == "m-1"
    assert MEMORY_BLOCK_TITLE not in memory[0].content

    rendered = render_memory_block(memory)
    assert rendered.count(MEMORY_BLOCK_TITLE) == 1
    assert rendered.count("- ") == 2
    assert count_tokens(rendered) <= MEMORY_CONTEXT_TOKENS


async def test_runtime_passes_workspace_id_and_merges_one_memory_block(checkpointer) -> None:
    hits = [
        FakeHit(id="m-1", scope="agent", content="偏好简洁回答", relevance=0.9),
        FakeHit(id="m-2", scope="workspace", content="工作区约定中文输出", relevance=0.4),
    ]
    memory = ScopedFakeMemory(hits)
    model = FakeModel([{"content": "ok"}])
    sink = FakeSink()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        memory_gateway=memory,  # type: ignore[arg-type]
        checkpointer=checkpointer,
    )
    snapshot = make_snapshot()

    result = await runtime.run(
        execution_id="exec-memory-scope",
        snapshot=snapshot,
        user=USER,
        user_text="go",
        workspace_id="root-1",
    )

    assert result.status == "completed"
    assert memory.calls[0]["workspace_id"] == "root-1"
    assert memory.calls[0]["limit"] == 24

    messages = model.calls[0]["messages"]
    platform = [
        message.content
        for message in messages
        if message.role == "system" and "平台上下文" in (message.content or "")
    ]
    assert len(platform) == 1
    assert platform[0].count(MEMORY_BLOCK_TITLE) == 1
    assert "[agent/fact] 偏好简洁回答" in platform[0]
    assert "[workspace/fact] 工作区约定中文输出" in platform[0]

    graph = runtime._graph(snapshot, USER, checkpointer, [])
    saved = await graph.aget_state(
        {"configurable": {"thread_id": "exec-memory-scope"}}
    )
    memory_context = saved.values["memory_context"]
    assert memory_context.startswith(MEMORY_BLOCK_TITLE)
    assert count_tokens(memory_context) <= MEMORY_CONTEXT_TOKENS
    report = saved.values["context_budget_report"]["memory"]
    assert report["candidates"] == 2
    assert report["accepted"] == 2
    assert report["tokens"] == count_tokens(memory_context)
    assert report["max_tokens"] == MEMORY_CONTEXT_TOKENS
    assert set(report["tokens_by_scope"]) == {"agent", "workspace"}
    assert sum(report["tokens_by_scope"].values()) <= report["tokens"]


async def test_over_budget_memory_drops_lowest_priority_and_rerenders(checkpointer) -> None:
    hits = [
        FakeHit(
            id=f"m-{index}",
            scope="agent" if index % 2 == 0 else "workspace",
            content="预算" * 40,
            relevance=1.0 - index / 100,
        )
        for index in range(10)
    ]
    memory = ScopedFakeMemory(hits)
    model = FakeModel([{"content": "ok"}])
    sink = FakeSink()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        memory_gateway=memory,  # type: ignore[arg-type]
        checkpointer=checkpointer,
    )
    snapshot = make_snapshot()

    result = await runtime.run(
        execution_id="exec-memory-trim",
        snapshot=snapshot,
        user=USER,
        user_text="go",
    )

    assert result.status == "completed"
    graph = runtime._graph(snapshot, USER, checkpointer, [])
    saved = await graph.aget_state({"configurable": {"thread_id": "exec-memory-trim"}})
    memory_context = saved.values["memory_context"]
    report = saved.values["context_budget_report"]["memory"]

    assert count_tokens(memory_context) <= MEMORY_CONTEXT_TOKENS
    assert report["tokens"] == count_tokens(memory_context)
    assert report["candidates"] == 10
    assert 0 < report["accepted"] < report["candidates"]
    assert any(
        reason["reason"] == "memory_token_limit" for reason in report["dropped"]
    )
    assert memory_context.count(MEMORY_BLOCK_TITLE) == 1
    assert memory_context.count("- [") == report["accepted"]


def _workspace_service(*, grant: Any = True, acl: bool = True) -> WorkspaceService:
    execution = SimpleNamespace(
        conversation_id="conversation-1", user_id="user-1", agent_id="agent-1"
    )
    conversation = SimpleNamespace(
        root_id="root-1", user_id="user-1", agent_id="agent-1"
    )
    root = SimpleNamespace(id="root-1", owner_id="user-1", storage_path="roots/root-1")
    grant_row = SimpleNamespace(permission="write") if grant else None

    class _Db:
        async def get(self, _model, _ident):
            return None

    class _Repo:
        async def get_root(self, _root_id):
            return root

        async def get_agent_root(self, _agent_id, _root_id):
            return grant_row

    class _Permissions:
        def __init__(self, _db):
            pass

        async def can_access_resource(
            self, _actor, *, resource_type, resource_id, action, owner_id
        ):
            return acl

    service = WorkspaceService(_Db())  # type: ignore[arg-type]
    service.repo = _Repo()  # type: ignore[assignment]
    service.root_path = lambda _root: f"/authorized/{_root.id}"  # type: ignore[method-assign]

    async def get(_model, _ident):
        if _model.__name__ == "AgentExecution":
            return execution
        return conversation

    service.db.get = get  # type: ignore[method-assign]
    return service


async def test_workspace_facts_expose_root_id_only_after_all_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.modules.permission.service as permission_service

    class _Permissions:
        allow = True

        def __init__(self, _db):
            pass

        async def can_access_resource(
            self, _actor, *, resource_type, resource_id, action, owner_id
        ):
            return _Permissions.allow

    monkeypatch.setattr(permission_service, "PermissionService", _Permissions)
    actor = UserContext(user_id="user-1", username="u", is_superuser=True)

    facts = await _workspace_service().resolve_execution_workspace(
        actor, "execution-1"
    )
    assert facts == WorkspaceFacts(
        path="/authorized/root-1", writable=True, workspace_id="root-1"
    )

    _Permissions.allow = False
    denied = await _workspace_service(acl=False).resolve_execution_workspace(
        actor, "execution-1"
    )
    assert denied.workspace_id is None
    assert denied.path is None

    revoked = await _workspace_service(grant=None).resolve_execution_workspace(
        actor, "execution-1"
    )
    assert revoked.workspace_id is None
    assert revoked.path is None


class _Session:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *_exc):
        return False


class _SessionFactory:
    def __call__(self):
        return _Session()


async def test_extraction_re_resolves_workspace_before_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    current: dict[str, str | None] = {"workspace_id": "root-new"}

    class _WorkspaceService:
        def __init__(self, _db):
            pass

        async def resolve_execution_workspace(self, _actor, _execution_id):
            return SimpleNamespace(workspace_id=current["workspace_id"])

    async def fake_extract(_self, **kwargs):
        captured.update(kwargs)
        return 1

    monkeypatch.setattr(
        "app.modules.workspace.service.WorkspaceService", _WorkspaceService
    )
    monkeypatch.setattr(MemoryService, "extract_and_store", fake_extract)

    service = object.__new__(ExecutionService)
    service.session_factory = _SessionFactory()  # type: ignore[assignment]

    await service._extract_conversation_memory(
        execution_id="execution-1",
        conversation_id="conversation-1",
        user_id="user-1",
        agent_id="agent-1",
        user_text="用户的问题",
        assistant_text="助手的回答，足够长用于提取。",
        model_gateway=object(),  # type: ignore[arg-type]
        model_config_id=None,
        actor=USER,
        workspace_id="root-old",
    )

    assert captured["workspace_id"] == "root-new"
    assert captured["workspace_authorized"] is True
    assert captured["agent_id"] == "agent-1"
    assert captured["conversation_id"] == "conversation-1"

    current["workspace_id"] = None
    captured.clear()
    await service._extract_conversation_memory(
        execution_id="execution-1",
        conversation_id="conversation-1",
        user_id="user-1",
        agent_id="agent-1",
        user_text="用户的问题",
        assistant_text="助手的回答，足够长用于提取。",
        model_gateway=object(),  # type: ignore[arg-type]
        model_config_id=None,
        actor=USER,
        workspace_id="root-old",
    )
    assert captured["workspace_id"] is None
    assert captured["workspace_authorized"] is False
