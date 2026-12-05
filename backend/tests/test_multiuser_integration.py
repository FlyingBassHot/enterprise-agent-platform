from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import Depends
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import get_db
from app.main import app
from app.modules.execution.router import get_execution_service
from app.modules.execution.scheduler import get_scheduler
from app.modules.execution.service import ExecutionService
from app.modules.memory.service import MemoryService
from app.modules.runtime.checkpoint import close_checkpointer
from tests.test_agents import agent_config, create_model_config, create_prompt, unique_name
from tests.test_runtime import FakeModel, FakeTools

API = "/api/v1"
AGENTS = f"{API}/agents"
PASSWORD = "member-pass-123"


@pytest.fixture(autouse=True)
async def _cleanup_runtime_state():
    yield
    app.dependency_overrides.pop(get_execution_service, None)
    await close_checkpointer()


def install_runtime(*, model: FakeModel | None = None, tools: FakeTools | None = None) -> None:
    """Real AgentService authorization with a deterministic model gateway."""

    model = model or FakeModel([{"content": "done"}])
    tools = tools or FakeTools()

    async def _dependency(db: AsyncSession = Depends(get_db)) -> ExecutionService:
        return ExecutionService(db, tool_gateway=tools, model_gateway=model)

    app.dependency_overrides[get_execution_service] = _dependency


async def _create_member(
    client: AsyncClient, admin: dict[str, str]
) -> tuple[str, dict[str, str], str]:
    username = f"member-{uuid.uuid4().hex[:8]}"
    created = await client.post(
        f"{API}/users",
        headers=admin,
        json={"username": username, "password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return username, headers, created.json()["id"]


async def _published_selected_agent(client: AsyncClient, admin: dict[str, str]) -> str:
    config_id = await create_model_config(client, admin)
    bundle = await create_prompt(client, admin)
    config = agent_config(config_id=config_id, prompt_id=bundle["prompt"]["id"])
    config["permissions"] = {"required_permissions": [], "allowed_roles": []}
    created = await client.post(
        AGENTS,
        headers=admin,
        json={"name": unique_name("multiuser-agent"), "config": config},
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    published = await client.post(
        f"{AGENTS}/{agent_id}/publish",
        headers=admin,
        json={"visibility": "selected", "max_concurrency": 1, "max_queue_size": 1},
    )
    assert published.status_code == 200, published.text
    return agent_id


async def _grant(client: AsyncClient, admin: dict[str, str], agent_id: str, user_id: str) -> None:
    response = await client.put(
        f"{AGENTS}/{agent_id}/access/{user_id}", headers=admin
    )
    assert response.status_code == 200, response.text


async def _wait_status(
    client: AsyncClient,
    headers: dict[str, str],
    execution_id: str,
    statuses: set[str],
    *,
    timeout: float = 10.0,
) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    seen: dict = {}
    while loop.time() < deadline:
        response = await client.get(f"{API}/executions/{execution_id}", headers=headers)
        assert response.status_code == 200, response.text
        seen = response.json()
        if seen["status"] in statuses:
            return seen
        await asyncio.sleep(0.02)
    raise AssertionError(f"execution never reached {statuses}; last={seen}")


async def _submit(
    client: AsyncClient, headers: dict[str, str], agent_id: str, text: str = "hello"
):
    return await client.post(
        f"{API}/executions",
        headers=headers,
        json={"agent_id": agent_id, "input": text},
    )


async def test_selected_agent_requires_grant_then_runs(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    install_runtime()
    agent_id = await _published_selected_agent(client, admin)
    _, member, member_id = await _create_member(client, admin)

    denied = await _submit(client, member, agent_id)
    assert denied.status_code == 403, denied.text
    available = await client.get(f"{AGENTS}/available", headers=member)
    assert available.status_code == 200, available.text
    assert all(item["id"] != agent_id for item in available.json())

    await _grant(client, admin, agent_id, member_id)
    allowed = await _submit(client, member, agent_id)
    assert allowed.status_code == 201, allowed.text
    finished = await _wait_status(client, member, allowed.json()["id"], {"completed"})
    assert finished["output_text"] == "done"


async def test_queue_full_returns_409_and_cancel_frees_slot(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    agent_id = await _published_selected_agent(client, admin)
    _, member, member_id = await _create_member(client, admin)
    await _grant(client, admin, agent_id, member_id)
    install_runtime(model=FakeModel([{"content": "slow"}], delay=5.0))

    first = await _submit(client, member, agent_id, "hold the only slot")
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    await _wait_status(client, member, first_id, {"running"})

    queued = await _submit(client, member, agent_id, "queued work")
    assert queued.status_code == 201, queued.text
    queued_id = queued.json()["id"]
    await _wait_status(client, member, queued_id, {"queued"})

    rejected = await _submit(client, member, agent_id, "over capacity")
    assert rejected.status_code == 409, rejected.text
    assert "队列已满" in rejected.json()["message"]

    cancelled = await client.post(
        f"{API}/executions/{queued_id}/cancel", headers=member
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert queued_id not in get_scheduler().queued_ids()

    admitted = await _submit(client, member, agent_id, "after cancel")
    assert admitted.status_code == 201, admitted.text

    for execution_id in (admitted.json()["id"], first_id):
        response = await client.post(
            f"{API}/executions/{execution_id}/cancel", headers=member
        )
        assert response.status_code == 200, response.text


async def test_queued_execution_times_out(
    client: AsyncClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "execution_queue_timeout_seconds", 0.05)
    agent_id = await _published_selected_agent(client, admin)
    _, member, member_id = await _create_member(client, admin)
    await _grant(client, admin, agent_id, member_id)
    install_runtime(model=FakeModel([{"content": "slow"}], delay=5.0))

    first = await _submit(client, member, agent_id, "hold the slot")
    assert first.status_code == 201, first.text
    await _wait_status(client, member, first.json()["id"], {"running"})

    queued = await _submit(client, member, agent_id, "will time out")
    assert queued.status_code == 201, queued.text
    timed_out = await _wait_status(
        client, member, queued.json()["id"], {"timed_out"}, timeout=5
    )
    assert timed_out["finished_at"]
    events = await client.get(
        f"{API}/executions/{queued.json()['id']}/events", headers=member
    )
    assert any(
        event["type"] == "execution_timed_out" for event in events.json()
    )

    cancelled = await client.post(
        f"{API}/executions/{first.json()['id']}/cancel", headers=member
    )
    assert cancelled.status_code == 200, cancelled.text


async def test_memory_is_isolated_per_user_and_agent(db: AsyncSession) -> None:
    await db.rollback()
    service = MemoryService()
    user_id = f"mem-user-{uuid.uuid4().hex[:8]}"
    other_id = f"mem-user-{uuid.uuid4().hex[:8]}"

    assert await service.add_fact(
        user_id, "agent-alpha", "用户负责阿尔法预算", kind="fact", confidence=0.8
    )
    assert await service.add_fact(
        user_id, "agent-beta", "用户负责贝塔招聘", kind="fact", confidence=0.8
    )
    assert await service.add_fact(
        other_id, "agent-alpha", "另一个用户的阿尔法秘密", kind="fact", confidence=0.8
    )

    alpha = await service.context_for(user_id, "agent-alpha", "预算")
    assert "阿尔法预算" in alpha
    assert "贝塔" not in alpha
    assert "另一个用户" not in alpha

    beta = await service.context_for(user_id, "agent-beta", "招聘")
    assert "贝塔招聘" in beta
    assert "阿尔法" not in beta

    other = await service.context_for(other_id, "agent-alpha", "秘密")
    assert "另一个用户" in other
    assert "用户负责阿尔法预算" not in other


async def test_artifact_quota_uses_user_storage_quota(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, member, member_id = await _create_member(client, admin)
    payload = {"storage_quota_bytes": 16}
    updated = await client.patch(
        f"{API}/users/{member_id}", headers=admin, json=payload
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["storage_quota_bytes"] == 16

    rejected = await client.post(
        f"{API}/artifacts",
        headers=member,
        files={"file": ("quota.txt", b"x" * 64, "text/plain")},
    )
    assert rejected.status_code == 413, rejected.text

    raised = await client.patch(
        f"{API}/users/{member_id}",
        headers=admin,
        json={"storage_quota_bytes": 1024},
    )
    assert raised.status_code == 200, raised.text
    accepted = await client.post(
        f"{API}/artifacts",
        headers=member,
        files={"file": ("quota.txt", b"x" * 64, "text/plain")},
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["size"] == 64

