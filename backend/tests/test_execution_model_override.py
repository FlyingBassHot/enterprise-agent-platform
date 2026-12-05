"""Per-execution model config override contract."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence

import pytest
from fastapi import Depends
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import ChatMessage, ModelStreamEvent, ToolSpec
from app.infrastructure.database.session import get_db
from app.main import app
from app.modules.execution.router import get_execution_service
from app.modules.execution.service import (
    _MEMORY_TASKS,
    _TASKS,
    _TITLE_TASKS,
    ExecutionService,
)
from app.modules.runtime.checkpoint import close_checkpointer
from tests.test_agents import create_model_config
from tests.test_executions import published_agent_id
from tests.test_runtime import FakeLoader, FakeModel, make_snapshot

API = "/api/v1"


class RecordingModel(FakeModel):
    """FakeModel that records the config id passed to the streaming gateway."""

    def __init__(self, script: Sequence[dict]) -> None:
        super().__init__(script)
        self.stream_config_ids: list[str | None] = []

    def stream_chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        self.stream_config_ids.append(model_config_id)
        return super().stream_chat(
            model_config_id=model_config_id,
            messages=messages,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            execution_id=execution_id,
        )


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
    memory_tasks = [task for task in _MEMORY_TASKS if not task.done()]
    for task in memory_tasks:
        task.cancel()
    if memory_tasks:
        await asyncio.gather(*memory_tasks, return_exceptions=True)
    app.dependency_overrides.pop(get_execution_service, None)
    await close_checkpointer()


@pytest.fixture
def install_model():
    def _install(model: RecordingModel, *, loader=None) -> RecordingModel:
        async def _dependency(db: AsyncSession = Depends(get_db)) -> ExecutionService:
            return ExecutionService(db, model_gateway=model, agent_loader=loader)

        app.dependency_overrides[get_execution_service] = _dependency
        return model

    return _install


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
        seen = response.json()
        if seen["status"] in statuses:
            return seen
        await asyncio.sleep(0.02)
    raise AssertionError(f"execution never reached {statuses}; last={seen}")


async def _agent_versions(
    client: AsyncClient, headers: dict[str, str], agent_id: str
) -> list[dict]:
    response = await client.get(f"{API}/agents/{agent_id}/versions", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _disable_config(
    client: AsyncClient, headers: dict[str, str], config_id: str
) -> None:
    response = await client.patch(
        f"{API}/model-configs/{config_id}", headers=headers, json={"enabled": False}
    )
    assert response.status_code == 200, response.text


async def test_override_reaches_gateway_without_mutating_agent_version(
    client: AsyncClient, admin: dict[str, str], install_model
) -> None:
    agent_id = await published_agent_id(client, admin)
    published = (await _agent_versions(client, admin, agent_id))[0]
    base_config_id = published["snapshot"]["model"]["config_id"]
    override_id = await create_model_config(client, admin)
    assert override_id != base_config_id

    model = install_model(RecordingModel([{"content": "override answer"}]))
    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent_id, "input": "hello", "model_config_id": override_id},
    )
    assert response.status_code == 201, response.text

    finished = await _wait_for_status(
        client, admin, response.json()["id"], {"completed"}
    )
    assert finished["output_text"] == "override answer"
    assert model.stream_config_ids == [override_id]
    assert finished["llm_calls"][0]["model_config_id"] == override_id
    assert finished["input_payload"]["model_config_id"] == override_id
    assert finished["agent_version_id"] == published["id"]
    assert finished["agent_version"] == published["version"]

    # The published AgentVersion row is immutable; only the runtime copy changed.
    versions = await _agent_versions(client, admin, agent_id)
    assert len(versions) == 1
    assert versions[0]["snapshot"] == published["snapshot"]
    assert versions[0]["snapshot"]["model"]["config_id"] == base_config_id


async def test_execution_without_override_uses_published_model(
    client: AsyncClient, admin: dict[str, str], install_model
) -> None:
    agent_id = await published_agent_id(client, admin)
    published = (await _agent_versions(client, admin, agent_id))[0]
    base_config_id = published["snapshot"]["model"]["config_id"]

    model = install_model(RecordingModel([{"content": "normal answer"}]))
    response = await client.post(
        f"{API}/executions", headers=admin, json={"agent_id": agent_id, "input": "hi"}
    )
    assert response.status_code == 201, response.text

    finished = await _wait_for_status(
        client, admin, response.json()["id"], {"completed"}
    )
    assert finished["output_text"] == "normal answer"
    assert model.stream_config_ids == [base_config_id]
    assert finished["input_payload"]["model_config_id"] is None


async def test_disabled_model_config_override_is_rejected(
    client: AsyncClient, admin: dict[str, str], install_model
) -> None:
    agent_id = await published_agent_id(client, admin)
    override_id = await create_model_config(client, admin)
    await _disable_config(client, admin, override_id)
    model = install_model(RecordingModel([{"content": "never reached"}]))

    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={"agent_id": agent_id, "input": "hello", "model_config_id": override_id},
    )
    assert response.status_code == 422, response.text
    assert "disabled" in response.text
    assert model.stream_config_ids == []


async def test_nonexistent_model_config_override_is_rejected(
    client: AsyncClient, admin: dict[str, str], install_model
) -> None:
    agent_id = await published_agent_id(client, admin)
    model = install_model(RecordingModel([{"content": "never reached"}]))

    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": agent_id,
            "input": "hello",
            "model_config_id": str(uuid.uuid4()),
        },
    )
    assert response.status_code == 404, response.text
    assert "not found" in response.text.lower()
    assert model.stream_config_ids == []


async def test_workflow_only_execution_rejects_override(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    override_id = await create_model_config(client, admin)
    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "workflow_id": str(uuid.uuid4()),
            "input": "hello",
            "model_config_id": override_id,
        },
    )
    assert response.status_code == 422, response.text
    assert "only allowed for agent executions" in response.text


@pytest.mark.parametrize("mode", ["workflow", "hybrid"])
async def test_non_agent_mode_snapshot_rejects_override(
    client: AsyncClient, admin: dict[str, str], install_model, mode: str
) -> None:
    override_id = await create_model_config(client, admin)
    loader = FakeLoader(
        make_snapshot(mode=mode, workflow_id=str(uuid.uuid4()))
    )
    install_model(RecordingModel([{"content": "never reached"}]), loader=loader)

    response = await client.post(
        f"{API}/executions",
        headers=admin,
        json={
            "agent_id": "agent-1",
            "input": "hello",
            "model_config_id": override_id,
        },
    )
    assert response.status_code == 422, response.text
    assert "agent-mode executions" in response.text
