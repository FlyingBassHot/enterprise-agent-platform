"""§9 runtime/loop, workflow scope and durable memory-extraction contracts."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import count_tokens
from app.core.contracts import RetrievalChunk
from app.core.exceptions import PermissionDeniedError
from app.infrastructure.database.session import get_session_factory, init_db
from app.modules.execution.models import AgentExecution, Conversation
from app.modules.execution.service import (
    ExecutionService,
    _personal_knowledge_scope_resolver,
    _require_workflow_read,
)
from app.modules.jobs import JobContext
from app.modules.jobs.models import Job
from app.modules.runtime import memory_jobs
from app.modules.runtime.checkpoint import close_checkpointer, create_checkpointer
from app.modules.runtime.memory_jobs import handle_conversation_memory_extract
from app.modules.runtime.retrieval import (
    DEFAULT_EXTRA_RETRIEVAL_SECONDS,
    DEFAULT_EXTRA_RETRIEVALS,
    DEFAULT_RETRIEVAL_TIMEOUT_SECONDS,
    RetrievalPlanner,
    resolve_retrieval_generation,
)
from app.modules.runtime.service import RuntimeResult, RuntimeService
from app.modules.workflow.executor import WorkflowRuntime
from app.modules.workflow.schemas import WorkflowDefinition, WorkflowNode
from tests.test_runtime import USER, FakeModel, FakeSink, FakeTools, make_snapshot
from tests.test_workflow_engine import (
    FakeKnowledge as WorkflowFakeKnowledge,
)
from tests.test_workflow_engine import (
    make_snapshot as make_workflow_snapshot,
)


@pytest.fixture
async def checkpointer(tmp_path):
    saver = await create_checkpointer(str(tmp_path / "rag-runtime.db"))
    yield saver
    await close_checkpointer(saver)


class QueryKnowledge:
    """Gateway double: records calls and returns per-query chunks."""

    def __init__(
        self,
        by_query: dict[str, list[RetrievalChunk]] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.by_query = by_query or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user,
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
        if self.error is not None:
            raise self.error
        return list(self.by_query.get(query, []))


class PlanGateway:
    def __init__(self, steps: list[dict[str, str]]) -> None:
        self.steps = steps

    async def steps_for_execution(self, execution_id: str) -> list[dict[str, str]]:
        return list(self.steps)


def _chunk(chunk_id: str, content: str) -> RetrievalChunk:
    return RetrievalChunk(
        chunk_id=chunk_id,
        document_id=f"doc-{chunk_id}",
        document_title=f"Doc {chunk_id}",
        knowledge_base_id="kb-personal",
        content=content,
        score=0.9,
    )


async def _resolver(base_ids: list[str]):
    async def resolve(_user) -> list[str]:
        return base_ids

    return resolve


async def test_runtime_uses_personal_scope_not_stale_snapshot(checkpointer) -> None:
    knowledge = QueryKnowledge(
        {"报销标准": [_chunk("c-personal", "个人库中的报销标准")]}
    )
    model = FakeModel([{"content": "answer"}])
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=FakeSink(),
        knowledge_gateway=knowledge,
        checkpointer=checkpointer,
        knowledge_scope_resolver=await _resolver(["kb-personal"]),
    )
    result = await runtime.run(
        execution_id="rag-personal-scope",
        snapshot=make_snapshot(
            knowledge_base_ids=["kb-other-user"],
            retrieval_enabled=True,
            retrieval_top_k=4,
        ),
        user=USER,
        user_text="报销标准",
    )

    assert result.status == "completed"
    assert knowledge.calls[0]["knowledge_base_ids"] == ["kb-personal"]
    assert "kb-other-user" not in str(knowledge.calls)
    assert result.output_payload["knowledge_citations"][0]["chunk_id"] == "c-personal"


async def test_runtime_retrieval_failure_degrades_instead_of_failing(checkpointer) -> None:
    sink = FakeSink()
    knowledge = QueryKnowledge(error=RuntimeError("embedding provider down"))
    runtime = RuntimeService(
        model_gateway=FakeModel([{"content": "answer without evidence"}]),
        tool_gateway=FakeTools(),
        sink=sink,
        knowledge_gateway=knowledge,
        checkpointer=checkpointer,
        knowledge_scope_resolver=await _resolver(["kb-personal"]),
    )
    result = await runtime.run(
        execution_id="rag-degraded",
        snapshot=make_snapshot(retrieval_enabled=True),
        user=USER,
        user_text="查询政策",
    )

    assert result.status == "completed"
    assert result.output_payload["knowledge_citations"] == []
    failure = next(e for e in sink.events if e["type"] == "knowledge_retrieval_failed")
    assert failure["payload"]["phase"] == "initial"
    report = next(
        e["payload"]["report"]
        for e in sink.events
        if e["type"] == "context_budget_report"
        and e["payload"]["phase"] == "initial"
    )
    assert report["retrieval_degraded"]
    assert "knowledge_retrieved" not in sink.types()


async def test_supplemental_retrieval_follows_plan_and_reuses_cache(checkpointer) -> None:
    initial = _chunk("c-initial", "初始检索到的制度")
    planned = _chunk("c-plan", "差旅报销标准：住宿 500 元")
    knowledge = QueryKnowledge(
        {
            "帮我处理报销": [initial],
            "查询差旅报销标准": [planned],
        }
    )
    model = FakeModel(
        [
            {"tool_calls": [{"id": "call-1", "name": "echo", "arguments": {"x": 1}}]},
            {"content": "done"},
        ]
    )
    sink = FakeSink()
    runtime = RuntimeService(
        model_gateway=model,
        tool_gateway=FakeTools(),
        sink=sink,
        knowledge_gateway=knowledge,
        checkpointer=checkpointer,
        task_gateway=PlanGateway(
            [{"id": "1", "title": "查询差旅报销标准", "status": "in_progress"}]
        ),
        knowledge_scope_resolver=await _resolver(["kb-personal"]),
    )
    result = await runtime.run(
        execution_id="rag-supplemental",
        snapshot=make_snapshot(
            retrieval_enabled=True,
            tool_names=["echo"],
            max_iterations=4,
        ),
        user=USER,
        user_text="帮我处理报销",
    )

    assert result.status == "completed"
    assert [call["query"] for call in knowledge.calls] == [
        "帮我处理报销",
        "查询差旅报销标准",
    ]
    supplemental = next(
        event
        for event in sink.events
        if event["type"] == "knowledge_retrieved"
        and event["payload"].get("phase") == "supplemental"
    )
    assert supplemental["payload"]["reason"] == "plan_step"
    assert supplemental["payload"]["citations"][0]["label"] == "K2"
    citations = result.output_payload["knowledge_citations"]
    assert [item["label"] for item in citations] == ["K1", "K2"]
    assert result.output_payload["retrieval"]["extra_calls"] == 1
    assert result.output_payload["retrieval"]["cache_hits"] >= 1


async def test_workflow_agent_uses_personal_scope(checkpointer) -> None:
    chunks = [_chunk("c-wf", "工作流个人库资料")]
    knowledge = WorkflowFakeKnowledge(chunks)
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="delegate"),
            WorkflowNode(
                id="delegate",
                type="agent",
                config={"agent_id": "agent-1", "input": "{{ input }}"},
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ delegate_output }}",
    )
    loader = SimpleNamespace()
    from tests.test_workflow_engine import FakeLoader, make_agent

    loader = FakeLoader(
        make_agent(knowledge_base_ids=["kb-stale"], retrieval_enabled=True)
    )

    async def resolve(_user):
        return ["kb-personal"]

    runtime = WorkflowRuntime(
        model_gateway=FakeModel([{"content": "workflow answer"}]),
        tool_gateway=FakeTools(),
        knowledge_gateway=knowledge,
        agent_loader=loader,
        sink=FakeSink(),
        checkpointer=checkpointer,
        knowledge_scope_resolver=resolve,
    )
    result = await runtime.run(
        execution_id="rag-workflow-agent",
        snapshot=make_workflow_snapshot(definition),
        user=USER,
        input_text="找政策",
    )

    assert result.status == "completed"
    assert knowledge.queries[0]["knowledge_base_ids"] == ["kb-personal"]


async def test_workflow_knowledge_node_degrades_on_search_failure(checkpointer) -> None:
    definition = WorkflowDefinition(
        nodes=[
            WorkflowNode(id="start", type="start", next="lookup"),
            WorkflowNode(
                id="lookup",
                type="knowledge",
                config={
                    "knowledge_base_ids": ["kb-1"],
                    "query": "policy",
                    "output_key": "knowledge",
                },
                next="end",
            ),
            WorkflowNode(id="end", type="end"),
        ],
        output="{{ knowledge }}",
    )
    knowledge = WorkflowFakeKnowledge()
    knowledge.search = _raising_search  # type: ignore[method-assign]
    sink = FakeSink()
    runtime = WorkflowRuntime(
        model_gateway=FakeModel([{"content": "fallback"}]),
        tool_gateway=FakeTools(),
        knowledge_gateway=knowledge,
        sink=sink,
        checkpointer=checkpointer,
    )
    result = await runtime.run(
        execution_id="rag-workflow-degraded",
        snapshot=make_workflow_snapshot(definition),
        user=USER,
    )

    assert result.status == "completed"
    assert "知识检索不可用" in (result.output_text or "")
    assert "knowledge_retrieval_failed" in sink.types()


async def _raising_search(**_kwargs):
    raise RuntimeError("vector store offline")


class DiagnosticsGateway:
    def __init__(self, generation: str = "g1") -> None:
        self.current = generation
        self.calls: list[str] = []

    async def index_generation(self, kind: str = "knowledge") -> str:
        assert kind == "knowledge"
        return self.current

    async def search_with_diagnostics(self, *, knowledge_base_ids, query, user, top_k=5, metadata_filter=None):
        self.calls.append(query)
        return SimpleNamespace(
            chunks=[_chunk(f"gen-{self.current}", f"generation {self.current}")],
            diagnostics=SimpleNamespace(
                generation=self.current,
                mode="hybrid",
                degraded=False,
                error_code=None,
                detail={},
            ),
        )


async def test_retrieval_cache_rebinds_to_actual_generation() -> None:
    gateway = DiagnosticsGateway("g1")
    planner = RetrievalPlanner(
        gateway=gateway,
        user=USER,
        knowledge_base_ids=["kb-personal"],
        generation=await resolve_retrieval_generation(gateway),
    )
    first = await planner.retrieve("same query", reason="initial")
    cached = await planner.retrieve("same query", reason="plan_step")
    assert first is not None and cached is not None
    assert cached.cache_hit is True
    assert gateway.calls == ["same query"]

    gateway.current = "g2"
    switched = await planner.retrieve("same query", reason="plan_step")
    assert switched is not None
    assert switched.cache_hit is False
    assert switched.generation == "g2"
    assert planner.generation == "g2"
    assert gateway.calls == ["same query", "same query"]


def test_retrieval_budget_settings_defaults_and_zero_values() -> None:
    settings = get_settings()
    assert settings.retrieval_extra_calls == DEFAULT_EXTRA_RETRIEVALS == 3
    assert settings.retrieval_extra_total_seconds == DEFAULT_EXTRA_RETRIEVAL_SECONDS
    assert settings.retrieval_single_timeout_seconds == DEFAULT_RETRIEVAL_TIMEOUT_SECONDS
    assert settings.retrieval_candidate_max_tokens == 3000

    zeroed = Settings(
        retrieval_extra_calls=0,
        retrieval_extra_total_seconds=0,
        retrieval_single_timeout_seconds=0,
        retrieval_candidate_max_tokens=0,
    )
    assert zeroed.retrieval_extra_calls == 0
    assert zeroed.retrieval_extra_total_seconds == 0
    assert zeroed.retrieval_single_timeout_seconds == 0
    assert zeroed.retrieval_candidate_max_tokens == 0


async def test_planner_budget_reads_settings_and_caps_candidates(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "retrieval_extra_calls", 0)
    monkeypatch.setattr(settings, "retrieval_extra_total_seconds", 0.0)
    monkeypatch.setattr(settings, "retrieval_single_timeout_seconds", 0.0)
    monkeypatch.setattr(settings, "retrieval_candidate_max_tokens", 5)
    gateway = QueryKnowledge(
        {
            "query": [
                RetrievalChunk(
                    chunk_id="long-1",
                    document_id="doc-long",
                    document_title="Long",
                    knowledge_base_id="kb-personal",
                    content="这是一段非常长的候选知识内容，需要被候选 token 上限截断。" * 4,
                    score=0.9,
                )
            ]
        }
    )
    runtime = RuntimeService(
        model_gateway=FakeModel([{"content": "ok"}]),
        tool_gateway=FakeTools(),
        sink=FakeSink(),
        knowledge_gateway=gateway,
        knowledge_scope_resolver=await _resolver(["kb-personal"]),
    )
    planner, error = await runtime._build_retrieval_planner(
        make_snapshot(retrieval_enabled=True), USER
    )
    assert error is None and planner is not None
    assert planner.max_extra_calls == 0
    assert planner.time_budget_seconds == 0
    assert planner.timeout_seconds == 0
    assert planner.candidate_max_tokens == 5
    outcome = await planner.retrieve("query", reason="initial")
    assert outcome is not None
    assert outcome.chunks
    assert count_tokens(outcome.chunks[0].content) <= 5
    assert await planner.retrieve("new query", reason="plan_step") is None


async def test_runtime_dynamic_retrieval_end_to_end(db: AsyncSession, checkpointer) -> None:
    await init_db()
    from app.modules.knowledge.models import Document, DocumentChunk
    from app.modules.knowledge.retrieval import create_retrieval_service
    from app.modules.knowledge.service import ensure_personal_base

    base = await ensure_personal_base(
        db, user_id=USER.user_id, username=USER.username
    )
    document = Document(
        id="rag-e2e-document",
        knowledge_base_id=base.id,
        owner_id=USER.user_id,
        tenant_id=USER.tenant_id,
        filename="差旅制度.md",
        content_type="text/markdown",
        storage_key="rag-e2e.md",
        status="ready",
        version=1,
        doc_metadata={},
        access_scope="private",
    )
    chunk = DocumentChunk(
        id="rag-e2e-chunk",
        document_id=document.id,
        knowledge_base_id=base.id,
        version=1,
        chunk_index=0,
        content="差旅报销标准：住宿每晚 500 元。",
        char_count=20,
        chunk_metadata={},
    )
    db.add_all([document, chunk])
    await db.commit()

    retrieval = create_retrieval_service(db, index=None)

    async def resolve(_user):
        return [base.id]

    sink = FakeSink()
    result = await RuntimeService(
        model_gateway=FakeModel([{"content": "住宿标准是 500 元 [K1]"}]),
        tool_gateway=FakeTools(),
        sink=sink,
        knowledge_gateway=retrieval,
        checkpointer=checkpointer,
        knowledge_scope_resolver=resolve,
    ).run(
        execution_id="rag-e2e-dynamic",
        snapshot=make_snapshot(retrieval_enabled=True),
        user=USER,
        user_text="差旅报销标准",
    )

    assert result.status == "completed"
    citations = result.output_payload["knowledge_citations"]
    assert citations and citations[0]["document_title"] == "差旅制度.md"
    retrieved = next(e for e in sink.events if e["type"] == "knowledge_retrieved")
    assert retrieved["payload"]["citations"][0]["label"] == "K1"
    assert "差旅报销标准" in retrieved["payload"]["citations"][0]["content"]
    report = next(
        e["payload"]["report"]
        for e in sink.events
        if e["type"] == "context_budget_report" and e["payload"]["phase"] == "initial"
    )
    assert report["retrieval_attempts"] == 1


async def test_personal_scope_resolver_provisions_real_base(db: AsyncSession) -> None:
    await init_db()
    from app.modules.knowledge.service import ensure_personal_base

    base = await ensure_personal_base(
        db,
        user_id=USER.user_id,
        username=USER.username,
        display_name=USER.display_name,
    )
    resolver = _personal_knowledge_scope_resolver(db)
    assert await resolver(USER) == [base.id]


async def test_workflow_owner_scope_checked_for_agent_mode(db: AsyncSession) -> None:
    class _Deny:
        async def require_resource_access(self, *_args, **_kwargs):
            raise PermissionDeniedError("denied")

    class _Allow:
        async def require_resource_access(self, *_args, **_kwargs):
            raise AssertionError("owner must not hit the ACL check")

    other = SimpleNamespace(workflow_id="wf-other", owner_id="someone-else")
    import app.modules.execution.service as execution_service

    original = execution_service.PermissionService
    try:
        execution_service.PermissionService = lambda _db: _Deny()  # type: ignore[assignment]
        with pytest.raises(PermissionDeniedError):
            await _require_workflow_read(db, USER, other)
        execution_service.PermissionService = lambda _db: _Allow()  # type: ignore[assignment]
        await _require_workflow_read(
            db, USER, SimpleNamespace(workflow_id="wf", owner_id=USER.user_id)
        )
    finally:
        execution_service.PermissionService = original  # type: ignore[assignment]


def _completed_execution(
    execution_id: str,
    *,
    input_text: str = "用户的问题，足够长用于提取。",
    output_text: str = "助手的回答，足够长用于提取。",
    input_payload: dict[str, Any] | None = None,
) -> AgentExecution:
    return AgentExecution(
        id=execution_id,
        agent_id="",
        agent_version_id="",
        agent_version=0,
        user_id=USER.user_id,
        conversation_id=f"{execution_id}-conv",
        mode="workflow",
        status="completed",
        input_text=input_text,
        output_text=output_text,
        input_payload=input_payload or {},
        output_payload={},
        token_usage={},
    )


@pytest.fixture
def capture_extraction(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, Any] = {}

    async def fake_extract(_self, **kwargs):
        captured.update(kwargs)
        return 1

    class _Workspace:
        def __init__(self, _db):
            pass

        async def resolve_execution_workspace(self, _actor, _execution_id):
            return SimpleNamespace(workspace_id=None)

    class _Permission:
        def __init__(self, _db):
            pass

        async def load_context(self, _user_id):
            return USER

    monkeypatch.setattr(memory_jobs.MemoryService, "extract_and_store", fake_extract)
    monkeypatch.setattr(memory_jobs, "WorkspaceService", _Workspace)
    monkeypatch.setattr(memory_jobs, "PermissionService", _Permission)
    return captured


async def _run_extract_job(execution_id: str, *, attachments_temporary: bool) -> dict[str, Any]:
    ctx = JobContext(
        job_id="job-1",
        user_id=USER.user_id,
        job_type="memory_extract",
        resource_id=execution_id,
        payload={
            "kind": "conversation_extract",
            "execution_id": execution_id,
            "conversation_id": f"{execution_id}-conv",
            "model_config_id": None,
            "attachments_temporary": attachments_temporary,
        },
        attempt=1,
        max_attempts=3,
        worker_id="test-worker",
        lease_token="lease",
        session_factory=get_session_factory(),
    )
    return await handle_conversation_memory_extract(ctx)


async def test_temporary_attachment_excluded_from_memory(
    db: AsyncSession, capture_extraction: Any
) -> None:
    await init_db()
    conversation = Conversation(
        id="rag-temp-attachment-execution-conv",
        agent_id="agent-1",
        user_id=USER.user_id,
        title="temp",
    )
    db.add(conversation)
    await db.flush()
    execution = _completed_execution(
        "rag-temp-attachment-execution",
        input_text="请总结这个文件\n[附件] secret.pdf artifact_id=artifact-secret",
        output_text="文件内容包含机密预算 12345。",
    )
    db.add(execution)
    await db.commit()

    outcome = await _run_extract_job(
        "rag-temp-attachment-execution", attachments_temporary=True
    )

    assert outcome["status"] == "succeeded"
    assert capture_extraction["assistant_text"] == ""
    assert "artifact-secret" not in capture_extraction["user_text"]
    assert "secret.pdf" not in capture_extraction["user_text"]
    assert capture_extraction["agent_id"] is None


async def test_opted_in_attachment_keeps_answer_but_strips_markers(
    db: AsyncSession, capture_extraction: Any
) -> None:
    await init_db()
    conversation = Conversation(
        id="rag-optin-attachment-execution-conv",
        agent_id="agent-1",
        user_id=USER.user_id,
        title="optin",
    )
    db.add(conversation)
    await db.flush()
    execution = _completed_execution(
        "rag-optin-attachment-execution",
        input_text="请记住这个文件\n[附件] saved.pdf artifact_id=artifact-saved",
        output_text="文件说明用户偏好 A4 纸。",
    )
    db.add(execution)
    await db.commit()

    outcome = await _run_extract_job(
        "rag-optin-attachment-execution", attachments_temporary=False
    )

    assert outcome["status"] == "succeeded"
    assert capture_extraction["assistant_text"] == "文件说明用户偏好 A4 纸。"
    assert "artifact-saved" not in capture_extraction["user_text"]


async def test_completion_commits_extract_job_in_same_transaction(
    db: AsyncSession,
) -> None:
    await init_db()
    conversation = Conversation(
        id="rag-outbox-conversation",
        agent_id="agent-1",
        user_id=USER.user_id,
        title="outbox",
    )
    db.add(conversation)
    await db.flush()
    execution = AgentExecution(
        id="rag-outbox-execution",
        agent_id="agent-1",
        agent_version_id="v1",
        agent_version=1,
        user_id=USER.user_id,
        conversation_id=conversation.id,
        mode="agent",
        status="running",
        input_text="问题\n[附件] temp.pdf artifact_id=artifact-temp",
        input_payload={
            "attachments": [{"id": "artifact-temp", "filename": "temp.pdf"}],
            "metadata": {},
            "user_message_id": "rag-user-message",
        },
        token_usage={},
    )
    db.add(execution)
    await db.commit()

    service = ExecutionService(db)
    await service._apply_result_locked(
        execution.id,
        RuntimeResult(status="completed", output_text="答案", output_payload={}),
        FakeSink(),  # type: ignore[arg-type]
    )

    jobs = list(
        (
            await db.scalars(
                select(Job).where(
                    Job.user_id == USER.user_id,
                    Job.job_type == "memory_extract",
                )
            )
        ).all()
    )
    assert len(jobs) == 1
    assert jobs[0].payload["kind"] == "conversation_extract"
    assert jobs[0].payload["attachments_temporary"] is True
    assert jobs[0].payload["source_message_ids"] == ["rag-user-message"]
    assert jobs[0].payload["source_verified"] is True
    assert jobs[0].idempotency_key == f"memory_extract:{execution.id}:v1"
    refreshed = await db.get(AgentExecution, execution.id)
    assert refreshed is not None and refreshed.status == "completed"

    # Re-applying the same completed result must not enqueue a second job.
    await service._apply_result_locked(
        execution.id,
        RuntimeResult(status="completed", output_text="答案", output_payload={}),
        FakeSink(),  # type: ignore[arg-type]
    )
    count = len(
        list(
            (
                await db.scalars(
                    select(Job).where(Job.idempotency_key == jobs[0].idempotency_key)
                )
            ).all()
        )
    )
    assert count == 1


async def test_extract_method_normalizes_blank_agent_namespace(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_extract(_self, **kwargs):
        captured.update(kwargs)
        return 1

    class _Workspace:
        def __init__(self, _db):
            pass

        async def resolve_execution_workspace(self, _actor, _execution_id):
            return SimpleNamespace(workspace_id=None)

    captured_service = object.__new__(ExecutionService)
    captured_service.session_factory = get_session_factory()  # type: ignore[assignment]
    monkeypatch.setattr("app.modules.workspace.service.WorkspaceService", _Workspace)
    monkeypatch.setattr(memory_jobs.MemoryService, "extract_and_store", fake_extract)

    await captured_service._extract_conversation_memory(
        execution_id="rag-blank-agent",
        conversation_id="rag-conversation",
        user_id=USER.user_id,
        agent_id="",
        user_text="用户事实",
        assistant_text="助手回答，足够长用于提取。",
        model_gateway=object(),  # type: ignore[arg-type]
        model_config_id=None,
        actor=USER,
        workspace_id=None,
    )
    assert captured["agent_id"] is None


async def test_dynamic_retrieval_api_end_to_end(
    client, admin: dict[str, str]
) -> None:
    """Published Agent with no static ids retrieves the admin personal library."""

    from fastapi import Depends

    from app.infrastructure.database.session import get_db
    from app.main import app
    from app.modules.execution.router import get_execution_service
    from tests.test_agents import create_agent, create_model_config, create_prompt
    from tests.test_executions import _wait_for_status
    from tests.test_personal_knowledge import wait_ready

    upload = await client.post(
        "/api/v1/user/knowledge/documents",
        headers=admin,
        files={
            "file": (
                "差旅制度.md",
                "差旅报销标准：住宿每晚 500 元。交通按实际报销。".encode(),
                "text/markdown",
            )
        },
    )
    assert upload.status_code == 201, upload.text
    document = await wait_ready(client, admin, upload.json()["id"])
    assert document["status"] == "ready"

    config_id = await create_model_config(client, admin)
    prompt = await create_prompt(client, admin)
    agent = await create_agent(
        client, admin, config_id=config_id, prompt_id=prompt["prompt"]["id"]
    )
    published = await client.post(
        f"/api/v1/agents/{agent['id']}/publish", headers=admin
    )
    assert published.status_code == 200, published.text

    async def _service(db=Depends(get_db)):
        return ExecutionService(
            db,
            model_gateway=FakeModel([{"content": "住宿标准 500 元 [K1]"}]),
        )

    previous = app.dependency_overrides.get(get_execution_service)
    app.dependency_overrides[get_execution_service] = _service
    try:
        response = await client.post(
            "/api/v1/executions",
            headers=admin,
            json={"agent_id": agent["id"], "input": "差旅报销标准"},
        )
        assert response.status_code == 201, response.text
        finished = await _wait_for_status(
            client, admin, response.json()["id"], {"completed"}
        )
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_execution_service, None)
        else:
            app.dependency_overrides[get_execution_service] = previous

    citations = (finished.get("output_payload") or {}).get("knowledge_citations") or []
    assert citations, finished
    assert citations[0]["document_title"] == "差旅制度.md"
