from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.contracts import UserContext
from app.core.exceptions import NotFoundError
from app.modules.agent.models import Agent
from app.modules.execution.metrics import AgentMetricsService
from app.modules.execution.models import AgentExecution, LLMCall
from app.modules.execution.scheduler import SchedulerStats, configure_scheduler


@pytest.fixture(autouse=True)
def _reset_scheduler():
    configure_scheduler(None)
    yield
    configure_scheduler(None)


def _superuser() -> UserContext:
    return UserContext(
        user_id="user-admin",
        username="admin",
        is_superuser=True,
        permissions={"executions:read"},
    )


async def _seed_agent(
    db,
    *,
    status: str = "published",
    current_version_id: str | None = "version-1",
) -> Agent:
    agent = Agent(
        id=str(uuid.uuid4()),
        name=f"agent-{uuid.uuid4().hex}",
        description="",
        status=status,
        owner_id="user-admin",
        draft_config={},
        current_version_id=current_version_id,
    )
    db.add(agent)
    await db.commit()
    return agent


async def _seed_execution(
    db,
    *,
    agent_id: str,
    status: str,
    created_at: datetime,
    started_at: datetime | None,
    finished_at: datetime | None,
) -> AgentExecution:
    execution = AgentExecution(
        id=str(uuid.uuid4()),
        agent_id=agent_id,
        agent_version_id="version-1",
        agent_version=1,
        user_id="user-1",
        mode="agent",
        status=status,
        input_text="hi",
        input_payload={},
        token_usage={},
        created_at=created_at,
        updated_at=created_at,
        started_at=started_at,
        finished_at=finished_at,
    )
    db.add(execution)
    await db.flush()
    return execution


async def _seed_call(
    db,
    *,
    execution_id: str,
    latency_ms: int,
    status: str,
    created_at: datetime,
) -> LLMCall:
    call = LLMCall(
        id=str(uuid.uuid4()),
        execution_id=execution_id,
        provider="fake",
        model="fake-model",
        latency_ms=latency_ms,
        status=status,
        created_at=created_at,
    )
    db.add(call)
    await db.flush()
    return call


async def test_returns_none_without_execution_data(client, db) -> None:
    agent = await _seed_agent(db)
    metrics = await AgentMetricsService(db).for_agent(agent.id, _superuser())
    assert metrics is None


async def test_missing_agent_raises_not_found(client, db) -> None:
    with pytest.raises(NotFoundError):
        await AgentMetricsService(db).for_agent(str(uuid.uuid4()), _superuser())


async def test_unpublished_agent_is_not_found_for_regular_user(client, db) -> None:
    agent = await _seed_agent(db, status="draft", current_version_id=None)
    actor = UserContext(
        user_id="user-1",
        username="user",
        is_superuser=False,
        roles=["user"],
        permissions={"executions:read"},
    )
    with pytest.raises(NotFoundError):
        await AgentMetricsService(db).for_agent(agent.id, actor)


async def test_metrics_are_computed_from_executions_and_llm_calls(
    client, db, monkeypatch
) -> None:
    agent = await _seed_agent(db)
    now = datetime.now(UTC)

    completed = await _seed_execution(
        db,
        agent_id=agent.id,
        status="completed",
        created_at=now - timedelta(minutes=10),
        started_at=now - timedelta(minutes=5),
        finished_at=now - timedelta(minutes=5) + timedelta(seconds=10),
    )
    failed = await _seed_execution(
        db,
        agent_id=agent.id,
        status="failed",
        created_at=now - timedelta(minutes=9),
        started_at=now - timedelta(minutes=4),
        finished_at=now - timedelta(minutes=4) + timedelta(seconds=20),
    )
    completed_late = await _seed_execution(
        db,
        agent_id=agent.id,
        status="completed",
        created_at=now - timedelta(minutes=8),
        started_at=now - timedelta(minutes=3),
        finished_at=now - timedelta(minutes=3) + timedelta(seconds=30),
    )

    await _seed_call(
        db,
        execution_id=completed.id,
        latency_ms=100,
        status="success",
        created_at=now - timedelta(minutes=5),
    )
    await _seed_call(
        db,
        execution_id=completed.id,
        latency_ms=500,
        status="success",
        created_at=now - timedelta(minutes=4),
    )
    await _seed_call(
        db,
        execution_id=failed.id,
        latency_ms=200,
        status="success",
        created_at=now - timedelta(minutes=4),
    )
    await _seed_call(
        db,
        execution_id=completed_late.id,
        latency_ms=300,
        status="success",
        created_at=now - timedelta(minutes=3),
    )
    await db.commit()

    class _FakeScheduler:
        def snapshot(self, agent_id: str) -> SchedulerStats:
            return SchedulerStats(
                agent_id=agent_id,
                running=2,
                queued=1,
                max_concurrency=4,
                max_queue_size=20,
                updated_at=now,
            )

    import app.modules.execution.metrics as metrics_module

    monkeypatch.setattr(metrics_module, "get_scheduler", lambda: _FakeScheduler())

    metrics = await AgentMetricsService(db).for_agent(agent.id, _superuser())

    assert metrics is not None
    assert metrics.agent_id == agent.id
    assert metrics.online is True
    assert metrics.running == 2
    assert metrics.queued == 1
    assert metrics.max_concurrency == 4
    assert metrics.max_queue_size == 20
    assert metrics.utilization == 0.5
    assert metrics.avg_first_token_latency_ms == 200
    assert metrics.avg_response_time_ms == 20_000
    assert metrics.success_rate == pytest.approx(2 / 3, abs=1e-4)
    assert metrics.sampled_at.tzinfo is not None


async def test_execution_outside_window_is_not_counted(client, db) -> None:
    agent = await _seed_agent(db)
    now = datetime.now(UTC)
    await _seed_execution(
        db,
        agent_id=agent.id,
        status="completed",
        created_at=now - timedelta(hours=3),
        started_at=now - timedelta(hours=3),
        finished_at=now - timedelta(hours=3) + timedelta(seconds=1),
    )
    await db.commit()

    metrics = await AgentMetricsService(db).for_agent(agent.id, _superuser())
    assert metrics is None


async def test_metrics_endpoint_returns_null_without_data(client, db, admin) -> None:
    agent = await _seed_agent(db)
    response = await client.get(f"/api/v1/agents/{agent.id}/metrics", headers=admin)
    assert response.status_code == 200, response.text
    assert response.json() is None
