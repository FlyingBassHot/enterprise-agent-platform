from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import Depends
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import ChatMessage, ChatResult, Usage
from app.infrastructure.database.session import get_db, get_session_factory
from app.main import app
from app.modules.execution.models import CompactionEntry
from app.modules.execution.router import get_execution_service
from app.modules.execution.service import (
    _TASKS,
    _TITLE_TASKS,
    ExecutionService,
)
from app.modules.runtime.checkpoint import close_checkpointer
from tests.rag_test_helpers import wait_for_durable_jobs
from tests.test_agents import create_agent, create_model_config, create_prompt
from tests.test_runtime import (
    FakeLoader,
    FakeModel,
    FakeTools,
    make_snapshot,
    make_tool,
)

API = "/api/v1"


async def published_agent_id(
    client: AsyncClient, admin: dict[str, str], **config_overrides
) -> str:
    config_id = await create_model_config(client, admin)
    bundle = await create_prompt(client, admin)
    agent = await create_agent(
        client,
        admin,
        config_id=config_id,
        prompt_id=bundle["prompt"]["id"],
        **config_overrides,
    )
    published = await client.post(f"{API}/agents/{agent['id']}/publish", headers=admin)
    assert published.status_code == 200, published.text
    return agent["id"]


@pytest.fixture(autouse=True)
async def _cleanup_runtime_state():
    yield
    tasks = [task for task in _TASKS.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    title_tasks = [task for task in _TITLE_TASKS if not task.done()]
    for task in title_tasks:
        task.cancel()
    if title_tasks:
        await asyncio.gather(*title_tasks, return_exceptions=True)
    # Completion extraction is a durable job row now; wait on the real job
    # state instead of an in-process task set.
    await wait_for_durable_jobs("memory_extract")
    app.dependency_overrides.pop(get_execution_service, None)
    await close_checkpointer()


@pytest.fixture
def install_runtime():
    def _install(*, model=None, tools=None, loader=None):
        loader = loader or FakeLoader(make_snapshot())
        tools = tools or FakeTools()
        model = model or FakeModel([{"content": "hello from fake model"}])

        async def _dependency(db: AsyncSession = Depends(get_db)) -> ExecutionService:
            return ExecutionService(
                db, agent_loader=loader, tool_gateway=tools, model_gateway=model
            )

        app.dependency_overrides[get_execution_service] = _dependency
        return model, tools, loader

    return _install


class TitleFakeModel(FakeModel):
    """Execution model that also answers title-summary chat calls."""

    def __init__(
        self,
        script,
        *,
        title: str = "",
        error: bool = False,
    ) -> None:
        super().__init__(script)
        self.title = title
        self.error = error
        self.title_calls: list[dict] = []
        self.title_attempted = asyncio.Event()

    async def chat(
        self,
        *,
        model_config_id,
        messages,
        tools=(),
        temperature=None,
        max_tokens=None,
        execution_id=None,
    ) -> ChatResult:
        self.title_attempted.set()
        self.title_calls.append(
            {
                "model_config_id": model_config_id,
                "messages": list(messages),
                "tools": list(tools),
                "max_tokens": max_tokens,
                "execution_id": execution_id,
            }
        )
        if self.error:
            raise RuntimeError("title model failed")
        return ChatResult(
            message=ChatMessage(role="assistant", content=self.title),
            usage=Usage(),
        )


async def _wait_for_conversation_title(
    client: AsyncClient,
    headers: dict[str, str],
    conversation_id: str,
    expected: str,
    *,
    timeout: float = 5.0,
) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    seen = ""
    while loop.time() < deadline:
        response = await client.get(
            f"{API}/conversations/{conversation_id}", headers=headers
        )
        assert response.status_code == 200, response.text
        seen = response.json()["title"]
        if seen == expected:
            return seen
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"conversation title never became {expected!r}; last={seen!r}"
    )


async def _wait_for_title_tasks(execution_id: str) -> None:
    """Wait until the execution worker has scheduled and finished its title task."""

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while loop.time() < deadline:
        worker = _TASKS.get(execution_id)
        if worker is None or worker.done():
            break
        await asyncio.sleep(0)
    tasks = [task for task in _TITLE_TASKS if not task.done()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _wait_for_status(
    client: AsyncClient,
    headers: dict[str, str],
    execution_id: str,
    statuses: set[str],
    *,
    timeout: float = 10.0,
) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    seen = None
    while loop.time() < deadline:
        response = await client.get(f"{API}/executions/{execution_id}", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        seen = body
        if body["status"] in statuses:
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"execution never reached {statuses}; last={seen}")


async def _create_execution(
    client: AsyncClient, headers: dict[str, str], **overrides
) -> dict:
    payload = {"agent_id": "agent-1", "input": "hello", **overrides}
    response = await client.post(f"{API}/executions", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _create_member(client: AsyncClient, admin: dict[str, str]) -> dict[str, str]:
    username = f"member_{uuid.uuid4().hex[:8]}"
    response = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": "member-pass-123",
            "role_names": ["user"],
        },
    )
    assert response.status_code == 201, response.text
    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": "member-pass-123"}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_execution_completes_and_streams_events(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    execution = await _create_execution(client, admin, input="say hello")
    assert execution["status"] == "pending"
    assert execution["conversation_id"]

    finished = await _wait_for_status(client, admin, execution["id"], {"completed"})
    assert finished["output_text"] == "hello from fake model"
    assert finished["token_usage"]["total_tokens"] == 10
    assert finished["error"] is None
    assert finished["llm_calls"] and finished["llm_calls"][0]["provider"] == "fake-provider"
    assert finished["events_count"] >= 4
    assert finished["approvals"] == []

    events_response = await client.get(
        f"{API}/executions/{execution['id']}/events", headers=admin
    )
    assert events_response.status_code == 200, events_response.text
    events = events_response.json()
    types = [event["type"] for event in events]
    assert types[0] == "execution_started"
    assert types[-1] == "execution_completed"
    assert "message_delta" in types
    assert "message_completed" in types
    assert [event["seq"] for event in events] == sorted(event["seq"] for event in events)

    after_response = await client.get(
        f"{API}/executions/{execution['id']}/events?after_seq=1", headers=admin
    )
    assert all(event["seq"] > 1 for event in after_response.json())

    messages_response = await client.get(
        f"{API}/conversations/{execution['conversation_id']}/messages", headers=admin
    )
    assert messages_response.status_code == 200, messages_response.text
    messages = messages_response.json()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "hello from fake model"
    assert messages[0]["execution_id"] == execution["id"]

    async with client.stream(
        "GET", f"{API}/executions/{execution['id']}/stream", headers=admin
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = ""
        async for chunk in response.aiter_text():
            body += chunk
    assert f"id: {events[0]['seq']}" in body
    assert "event: execution_started" in body
    assert "event: execution_completed" in body

    resume_after = events[1]["seq"]
    async with client.stream(
        "GET",
        f"{API}/executions/{execution['id']}/stream",
        headers={**admin, "Last-Event-ID": str(resume_after)},
    ) as response:
        resumed_body = ""
        async for chunk in response.aiter_text():
            resumed_body += chunk
    assert f"id: {events[0]['seq']}\n" not in resumed_body
    assert f"id: {resume_after}\n" not in resumed_body
    assert f"id: {events[2]['seq']}" in resumed_body
    assert "event: execution_completed" in resumed_body


async def test_execution_compactions_are_persisted_and_scoped(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    execution = await _create_execution(client, admin, input="compact me")
    await _wait_for_status(client, admin, execution["id"], {"completed"})
    async with get_session_factory()() as session:
        session.add(
            CompactionEntry(
                execution_id=execution["id"],
                summary="## Goal\ncontinue",
                first_kept_entry_id="index:3",
                boundary_index=3,
                tokens_before=1200,
                tokens_after=300,
                usage={"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            )
        )
        await session.commit()

    response = await client.get(
        f"{API}/executions/{execution['id']}/compactions", headers=admin
    )
    assert response.status_code == 200, response.text
    entries = response.json()
    assert len(entries) == 1
    assert entries[0]["summary"].startswith("## Goal")
    assert entries[0]["boundary_index"] == 3
    assert entries[0]["tokens_after"] < entries[0]["tokens_before"]

    member = await _create_member(client, admin)
    denied = await client.get(
        f"{API}/executions/{execution['id']}/compactions", headers=member
    )
    assert denied.status_code == 403


async def test_tool_call_events_and_final_answer(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    tools = FakeTools([make_tool("echo", "low")])
    model = FakeModel(
        [
            {"tool_calls": [{"name": "echo", "arguments": {"value": 7}}]},
            {"content": "tool finished"},
        ]
    )
    install_runtime(
        model=model,
        tools=tools,
        loader=FakeLoader(make_snapshot(tool_names=["echo"])),
    )

    execution = await _create_execution(client, admin, input="use echo")
    finished = await _wait_for_status(client, admin, execution["id"], {"completed"})
    assert finished["output_text"] == "tool finished"
    assert len(finished["llm_calls"]) == 2
    assert len(tools.invocations) == 1
    assert tools.invocations[0].arguments == {"value": 7}

    events = (
        await client.get(f"{API}/executions/{execution['id']}/events", headers=admin)
    ).json()
    types = [event["type"] for event in events]
    assert "tool_call_started" in types
    assert "tool_call_completed" in types
    completed = next(event for event in events if event["type"] == "tool_call_completed")
    assert completed["payload"]["ok"] is True


async def test_cancel_running_execution(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime(model=FakeModel([{"content": "never delivered"}], delay=2.0))
    execution = await _create_execution(client, admin, input="slow")
    await _wait_for_status(client, admin, execution["id"], {"running"})

    response = await client.post(
        f"{API}/executions/{execution['id']}/cancel", headers=admin
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"

    await asyncio.sleep(0.2)
    detail = (
        await client.get(f"{API}/executions/{execution['id']}", headers=admin)
    ).json()
    assert detail["status"] == "cancelled"
    events = (
        await client.get(f"{API}/executions/{execution['id']}/events", headers=admin)
    ).json()
    types = [event["type"] for event in events]
    assert "execution_completed" not in types
    assert types[-1] == "execution_cancelled"


async def test_conversation_endpoints(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    agent_id = await published_agent_id(client, admin)
    created = await client.post(
        f"{API}/conversations",
        headers=admin,
        json={"agent_id": agent_id, "title": "Audit chat"},
    )
    assert created.status_code == 201, created.text
    conversation = created.json()
    assert conversation["title"] == "Audit chat"

    listed = await client.get(f"{API}/conversations", headers=admin)
    assert listed.status_code == 200
    assert any(item["id"] == conversation["id"] for item in listed.json())

    fetched = await client.get(
        f"{API}/conversations/{conversation['id']}", headers=admin
    )
    assert fetched.status_code == 200
    messages = await client.get(
        f"{API}/conversations/{conversation['id']}/messages", headers=admin
    )
    assert messages.status_code == 200
    assert messages.json() == []


async def test_artifact_upload_meta_and_download(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("transactions.txt", b"amount,rule\n10,test\n", "text/plain")},
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()
    assert artifact["filename"] == "transactions.txt"
    assert artifact["size"] == len(b"amount,rule\n10,test\n")

    meta = await client.get(f"{API}/artifacts/{artifact['id']}/meta", headers=admin)
    assert meta.status_code == 200
    assert meta.json()["storage_key"].startswith(f"users/{artifact['owner_id']}/objects/")

    download = await client.get(f"{API}/artifacts/{artifact['id']}", headers=admin)
    assert download.status_code == 200
    assert download.content == b"amount,rule\n10,test\n"

    rejected = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("payload.exe", b"nope", "application/octet-stream")},
    )
    assert rejected.status_code == 422, rejected.text

    member = await _create_member(client, admin)
    forbidden = await client.get(
        f"{API}/artifacts/{artifact['id']}/meta", headers=member
    )
    assert forbidden.status_code == 403, forbidden.text


async def test_non_owner_cannot_read_execution(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    execution = await _create_execution(client, admin, input="owned by admin")
    await _wait_for_status(client, admin, execution["id"], {"completed"})

    member = await _create_member(client, admin)
    denied = await client.get(f"{API}/executions/{execution['id']}", headers=member)
    assert denied.status_code == 403, denied.text

    listed = await client.get(f"{API}/executions", headers=member)
    assert listed.status_code == 200
    assert all(item["id"] != execution["id"] for item in listed.json())

    events = await client.get(
        f"{API}/executions/{execution['id']}/events", headers=member
    )
    assert events.status_code == 403


async def test_permission_checks_are_enforced(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    # A published agent requiring a permission the user role lacks is rejected
    # for a plain user, even though the user holds executions:write.
    agent_id = await published_agent_id(client, admin)
    member = await _create_member(client, admin)
    response = await client.post(
        f"{API}/executions",
        headers=member,
        json={"agent_id": agent_id, "input": "nope"},
    )
    assert response.status_code == 403, response.text


async def test_conversation_messages_return_newest_window(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    from app.modules.execution.repository import ExecutionRepository

    agent_id = await published_agent_id(client, admin)
    created = await client.post(
        "/api/v1/conversations",
        headers=admin,
        json={"agent_id": agent_id, "title": "history"},
    )
    assert created.status_code in (200, 201), created.text
    conversation_id = created.json()["id"]
    repo = ExecutionRepository(db)
    for index in range(600):
        await repo.add_message(
            conversation_id=conversation_id,
            role="user",
            content=f"message-{index:03d}",
            execution_id=None,
        )
    await db.commit()

    response = await client.get(
        f"/api/v1/conversations/{conversation_id}/messages", headers=admin
    )
    assert response.status_code == 200, response.text
    contents = [row["content"] for row in response.json()]
    assert len(contents) == 500
    assert contents[-1] == "message-599"
    assert contents[0] == "message-100"
    assert "message-000" not in contents


async def test_budget_exhaustion_is_resumable(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    snapshot = make_snapshot(max_iterations=1, tool_names=["echo"])
    model = FakeModel(
        [
            {
                "content": "partial answer",
                "tool_calls": [{"name": "echo", "arguments": {"value": 1}}],
            },
            {"tool_calls": [{"name": "echo", "arguments": {"value": 2}}]},
            {"content": "final answer"},
        ]
    )
    tools = FakeTools([make_tool("echo", "low")])
    install_runtime(model=model, tools=tools, loader=FakeLoader(snapshot))

    execution = await _create_execution(client, admin, input="do the job")
    body = await _wait_for_status(client, admin, execution["id"], {"incomplete"})
    assert body["output_text"] is None
    assert body["output_payload"]["stop_reason"] == "empty_response"
    assert body["output_payload"]["partial"] is False
    assert body["error"] is not None

    events = await client.get(f"{API}/executions/{execution['id']}/events", headers=admin)
    assert events.status_code == 200, events.text
    incomplete_events = [
        item for item in events.json() if item["type"] == "execution_incomplete"
    ]
    assert incomplete_events
    assert "error" in incomplete_events[0]["payload"]

    resumed = await client.post(
        f"{API}/executions/{execution['id']}/resume",
        headers=admin,
        json={"extra_iterations": 2},
    )
    assert resumed.status_code == 200, resumed.text

    finished = await _wait_for_status(client, admin, execution["id"], {"completed"})
    assert finished["output_text"] == "final answer"
    assert finished["output_payload"].get("partial") is not True


async def test_token_budget_is_resumable(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    snapshot = make_snapshot(token_budget=10)
    model = FakeModel([{"content": "partial answer"}])
    install_runtime(model=model, tools=FakeTools(), loader=FakeLoader(snapshot))

    execution = await _create_execution(client, admin, input="do the job")
    body = await _wait_for_status(client, admin, execution["id"], {"incomplete"})
    assert body["output_text"] == "partial answer"
    assert body["output_payload"]["stop_reason"] == "token_budget"
    assert body["output_payload"]["token_budget"] == 10

    resumed = await client.post(
        f"{API}/executions/{execution['id']}/resume",
        headers=admin,
        json={"extra_tokens": 100},
    )
    assert resumed.status_code == 200, resumed.text

    finished = await _wait_for_status(client, admin, execution["id"], {"completed"})
    assert finished["output_text"] == "partial answer"


async def test_shutdown_is_bounded_for_stubborn_tasks(client: AsyncClient) -> None:
    from app.modules.execution.service import (
        _TASKS,
        shutdown_executions,
        start_executions,
    )

    async def stubborn() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.3)

    task = asyncio.create_task(stubborn())
    _TASKS["stubborn-test"] = task

    loop = asyncio.get_running_loop()
    started = loop.time()
    await shutdown_executions(timeout=0.1)
    elapsed = loop.time() - started

    assert elapsed < 1.0
    start_executions()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    _TASKS.pop("stubborn-test", None)


async def test_resolve_before_pause_commit_resumes(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_apply_locked = ExecutionService._apply_result_locked
    pause_blocked = asyncio.Event()
    release_pause = asyncio.Event()
    blocked = False

    async def blocking_apply_locked(self, execution_id, result, sink):
        nonlocal blocked
        if result.status == "waiting_approval" and not blocked:
            blocked = True
            pause_blocked.set()
            await release_pause.wait()
        return await real_apply_locked(self, execution_id, result, sink)

    monkeypatch.setattr(
        ExecutionService, "_apply_result_locked", blocking_apply_locked
    )

    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire", "arguments": {"amount": 1}}]},
            {"content": "resumed after approval"},
        ]
    )
    install_runtime(
        model=model,
        tools=FakeTools([make_tool("wire", "high", requires_approval=True)]),
        loader=FakeLoader(make_snapshot(tool_names=["wire"])),
    )

    execution = await _create_execution(client, admin, input="needs approval")
    await asyncio.wait_for(pause_blocked.wait(), 5)

    # The worker has created the approval but has not committed the pause yet.
    detail = (
        await client.get(f"{API}/executions/{execution['id']}", headers=admin)
    ).json()
    assert detail["status"] == "running"
    approval = next(
        item for item in detail["approvals"] if item["status"] == "pending"
    )
    approved = await client.post(
        f"{API}/approvals/{approval['id']}/approve",
        headers=admin,
        json={"comment": "ok"},
    )
    assert approved.status_code == 200, approved.text

    release_pause.set()
    finished = await _wait_for_status(
        client, admin, execution["id"], {"completed"}, timeout=10
    )
    assert finished["output_text"] == "resumed after approval"
    assert len(model.calls) == 2


async def test_resolve_while_task_running_resumes(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_apply = ExecutionService._apply_result
    pause_committed = asyncio.Event()
    release_task = asyncio.Event()
    held = False

    async def blocking_apply(self, execution_id, result, sink):
        nonlocal held
        await real_apply(self, execution_id, result, sink)
        if result.status == "waiting_approval" and not held:
            held = True
            pause_committed.set()
            await release_task.wait()

    monkeypatch.setattr(ExecutionService, "_apply_result", blocking_apply)

    model = FakeModel(
        [
            {"tool_calls": [{"name": "wire", "arguments": {"amount": 1}}]},
            {"content": "resumed after approval"},
        ]
    )
    install_runtime(
        model=model,
        tools=FakeTools([make_tool("wire", "high", requires_approval=True)]),
        loader=FakeLoader(make_snapshot(tool_names=["wire"])),
    )

    execution = await _create_execution(client, admin, input="needs approval")
    await asyncio.wait_for(pause_committed.wait(), 5)

    # The pause is committed but the worker task is still running.
    detail = (
        await client.get(f"{API}/executions/{execution['id']}", headers=admin)
    ).json()
    assert detail["status"] == "waiting_approval"
    approval = next(
        item for item in detail["approvals"] if item["status"] == "pending"
    )
    approved = await client.post(
        f"{API}/approvals/{approval['id']}/approve",
        headers=admin,
        json={"comment": "ok"},
    )
    assert approved.status_code == 200, approved.text

    release_task.set()
    finished = await _wait_for_status(
        client, admin, execution["id"], {"completed"}, timeout=10
    )
    assert finished["output_text"] == "resumed after approval"
    assert len(model.calls) == 2


async def test_shutdown_cancel_during_result_apply_preserves_output(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.execution.service import shutdown_executions, start_executions

    real_apply = ExecutionService._apply_result
    applying = asyncio.Event()
    calls = 0

    async def blocking_apply(self, execution_id, result, sink):
        nonlocal calls
        calls += 1
        if calls == 1:
            applying.set()
            # Shutdown cancels this await; the result already exists.
            await asyncio.Event().wait()
        return await real_apply(self, execution_id, result, sink)

    monkeypatch.setattr(ExecutionService, "_apply_result", blocking_apply)

    install_runtime(
        model=FakeModel([{"content": "preserve me"}]), tools=FakeTools()
    )
    execution = await _create_execution(client, admin, input="finish")
    await asyncio.wait_for(applying.wait(), 5)

    try:
        await shutdown_executions(timeout=2)
    finally:
        start_executions()

    assert calls == 2
    finished = await _wait_for_status(
        client, admin, execution["id"], {"completed"}, timeout=5
    )
    assert finished["output_text"] == "preserve me"
    events = (
        await client.get(f"{API}/executions/{execution['id']}/events", headers=admin)
    ).json()
    types = [event["type"] for event in events]
    assert "execution_completed" in types
    assert "execution_cancelled" not in types


async def test_completed_exchange_generates_summary_title(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
) -> None:
    model = TitleFakeModel(
        [{"content": "这是回答"}],
        title="“预算讨论”。",
    )
    install_runtime(model=model, loader=FakeLoader(make_snapshot()))

    execution = await _create_execution(
        client, admin, input="帮我分析预算\n详细一点"
    )
    finished = await _wait_for_status(
        client, admin, execution["id"], {"completed"}
    )
    assert finished["output_text"] == "这是回答"

    title = await _wait_for_conversation_title(
        client, admin, execution["conversation_id"], "预算讨论"
    )
    assert title == "预算讨论"
    assert len(title) <= 20
    title_calls = [
        item
        for item in model.title_calls
        if "标题" in item["messages"][0].content
    ]
    assert title_calls
    call = title_calls[0]
    assert call["tools"] == []
    assert call["max_tokens"] is not None and call["max_tokens"] <= 512
    assert call["messages"][0].role == "system"
    assert "标题" in call["messages"][0].content
    assert call["messages"][1].role == "user"


@pytest.mark.parametrize("error,title", [(True, ""), (False, "")])
async def test_title_failure_keeps_first_line_fallback(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
    error: bool,
    title: str,
) -> None:
    model = TitleFakeModel(
        [{"content": "answer"}],
        title=title,
        error=error,
    )
    install_runtime(model=model, loader=FakeLoader(make_snapshot()))

    execution = await _create_execution(client, admin, input="失败标题\n细节")
    await _wait_for_status(client, admin, execution["id"], {"completed"})
    await asyncio.wait_for(model.title_attempted.wait(), 5)
    await _wait_for_title_tasks(execution["id"])

    conversation = await client.get(
        f"{API}/conversations/{execution['conversation_id']}", headers=admin
    )
    assert conversation.status_code == 200, conversation.text
    assert conversation.json()["title"] == "失败标题"


async def test_custom_conversation_title_is_not_overwritten(
    client: AsyncClient,
    admin: dict[str, str],
    install_runtime,
    db: AsyncSession,
) -> None:
    from app.modules.execution.repository import ExecutionRepository

    snapshot = make_snapshot()
    owner = (await client.get(f"{API}/auth/me", headers=admin)).json()
    conversation = await ExecutionRepository(db).create_conversation(
        agent_id=snapshot.agent_id,
        user_id=owner["id"],
        title="自定义标题",
    )
    await db.commit()

    model = TitleFakeModel([{"content": "answer"}], title="不应出现")
    install_runtime(model=model, loader=FakeLoader(snapshot))

    execution = await _create_execution(
        client,
        admin,
        conversation_id=conversation.id,
        input="新问题",
    )
    await _wait_for_status(client, admin, execution["id"], {"completed"})
    await _wait_for_title_tasks(execution["id"])

    fetched = await client.get(
        f"{API}/conversations/{conversation.id}", headers=admin
    )
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["title"] == "自定义标题"
    assert model.title_calls == []


async def test_uploaded_artifact_binds_to_user_message(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={
            "file": (
                "clipboard.png",
                b"\x89PNG\r\n\x1a\nattachment-bytes",
                "image/png",
            )
        },
    )
    assert upload.status_code == 201, upload.text
    artifact = upload.json()

    execution = await _create_execution(
        client, admin, input="what is in this image?", artifact_ids=[artifact["id"]]
    )
    await _wait_for_status(client, admin, execution["id"], {"completed"})
    messages = (
        await client.get(
            f"{API}/conversations/{execution['conversation_id']}/messages", headers=admin
        )
    ).json()
    user_message = next(message for message in messages if message["role"] == "user")

    listed = await client.get(
        f"{API}/conversations/{execution['conversation_id']}/artifacts", headers=admin
    )
    assert listed.status_code == 200, listed.text
    [bound] = listed.json()
    assert bound["id"] == artifact["id"]
    assert bound["message_id"] == user_message["id"]
    assert bound["execution_id"] == execution["id"]


async def test_artifact_version_creates_new_row_and_rejects_non_editable(
    client: AsyncClient, admin: dict[str, str], install_runtime
) -> None:
    install_runtime()
    upload = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={"file": ("report.md", b"# draft", "text/markdown")},
    )
    assert upload.status_code == 201, upload.text
    original = upload.json()

    created = await client.post(
        f"{API}/artifacts/{original['id']}/versions",
        headers=admin,
        json={"content": "# final\n"},
    )
    assert created.status_code == 201, created.text
    version = created.json()
    assert version["id"] != original["id"]
    assert version["version"] == original["version"] + 1
    assert version["filename"] == original["filename"]
    assert version["size"] == len(b"# final\n")

    original_body = await client.get(f"{API}/artifacts/{original['id']}", headers=admin)
    assert original_body.content == b"# draft"
    version_body = await client.get(f"{API}/artifacts/{version['id']}", headers=admin)
    assert version_body.content == b"# final\n"

    import io

    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active.append(["value"])
    xlsx_buffer = io.BytesIO()
    workbook.save(xlsx_buffer)
    binary = await client.post(
        f"{API}/artifacts",
        headers=admin,
        files={
            "file": (
                "data.xlsx",
                xlsx_buffer.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    rejected = await client.post(
        f"{API}/artifacts/{binary.json()['id']}/versions",
        headers=admin,
        json={"content": "nope"},
    )
    assert rejected.status_code == 422, rejected.text
