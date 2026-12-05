"""Agent load and performance metrics derived from real execution data.

All values come from ``AgentExecution`` / ``LLMCall`` rows and the live
scheduler snapshot.  When there is no data the service returns ``None``;
latency/success fields stay ``None`` instead of inventing placeholders.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import fmean

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.enums import TERMINAL_EXECUTION_STATUSES, ExecutionStatus
from app.core.exceptions import NotFoundError
from app.modules.agent.repository import AgentRepository
from app.modules.agent.service import AgentService
from app.modules.execution.models import AgentExecution, LLMCall
from app.modules.execution.scheduler import get_scheduler
from app.modules.execution.schemas import AgentMetricsOut

_TERMINAL = {status.value for status in TERMINAL_EXECUTION_STATUSES}


class AgentMetricsService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def for_agent(
        self, agent_id: str, actor: UserContext
    ) -> AgentMetricsOut | None:
        agent = await self._load_agent(agent_id, actor)

        now = datetime.now(UTC)
        settings = get_settings()
        window_start = now - timedelta(minutes=settings.execution_metrics_window_minutes)

        executions = list(
            (
                await self.db.scalars(
                    select(AgentExecution)
                    .where(
                        AgentExecution.agent_id == agent_id,
                        AgentExecution.created_at >= window_start,
                    )
                    .order_by(AgentExecution.created_at.asc())
                )
            ).all()
        )
        snapshot = get_scheduler().snapshot(agent_id)
        if not executions and snapshot.running == 0 and snapshot.queued == 0:
            return None

        execution_ids = [row.id for row in executions]
        calls: list[LLMCall] = []
        if execution_ids:
            calls = list(
                (
                    await self.db.scalars(
                        select(LLMCall)
                        .where(LLMCall.execution_id.in_(execution_ids))
                        .order_by(LLMCall.created_at.asc(), LLMCall.id.asc())
                    )
                ).all()
            )

        first_call_latencies: dict[str, float] = {}
        for call in calls:
            if call.status != "success" or call.latency_ms <= 0:
                continue
            first_call_latencies.setdefault(call.execution_id, float(call.latency_ms))

        response_times = [
            duration
            for row in executions
            if (duration := _duration_ms(row.started_at, row.finished_at)) is not None
        ]
        terminal = [row for row in executions if row.status in _TERMINAL]
        succeeded = sum(1 for row in terminal if row.status == ExecutionStatus.COMPLETED.value)

        max_concurrency = snapshot.max_concurrency
        utilization = (
            round(snapshot.running / max_concurrency, 4) if max_concurrency > 0 else 0.0
        )

        return AgentMetricsOut(
            agent_id=agent_id,
            online=bool(getattr(agent, "status", None) == "published"
                        and getattr(agent, "current_version_id", None)),
            running=snapshot.running,
            queued=snapshot.queued,
            max_concurrency=max_concurrency,
            max_queue_size=snapshot.max_queue_size,
            utilization=utilization,
            avg_first_token_latency_ms=(
                round(fmean(first_call_latencies.values()), 2)
                if first_call_latencies
                else None
            ),
            avg_response_time_ms=(
                round(fmean(response_times), 2) if response_times else None
            ),
            success_rate=(
                round(succeeded / len(terminal), 4) if terminal else None
            ),
            sampled_at=now,
        )

    async def _load_agent(self, agent_id: str, actor: UserContext):
        if actor.is_superuser:
            agent = await AgentRepository(self.db).get_agent(agent_id)
            if agent is None:
                raise NotFoundError("Agent not found")
            return agent
        try:
            agent, _ = await AgentService(self.db).load_usable_agent(agent_id, actor)
        except Exception as exc:  # noqa: BLE001 - do not leak unpublished/invalid agents
            # Do not leak whether an agent exists but is unpublished.
            raise NotFoundError("Agent not found") from exc
        return agent


def _duration_ms(start: datetime | None, finish: datetime | None) -> float | None:
    if start is None or finish is None:
        return None
    milliseconds = (finish - start).total_seconds() * 1000
    return milliseconds if milliseconds >= 0 else None


__all__ = ["AgentMetricsService"]
