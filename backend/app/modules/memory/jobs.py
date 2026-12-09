"""Durable-job handlers and enqueue helpers for long-term memory.

The unified job system owns storage/leases/retries. This module only:

* enqueues memory jobs through the real transactional outbox
  (``app.modules.jobs.outbox.enqueue_outbox_job`` - never commits; the caller
  commits the business row and the job together);
* adapts handlers to ``app.modules.jobs.handlers.JobContext``;
* exposes :func:`register_memory_job_handlers` for the §10 startup loader.

Handler contract (``JobContext`` based):

* ``memory_index`` payload ``{memory_id, content_version, generation}`` -
  upserts one version and fences by ``status='active'`` + ``content_version``;
* ``memory_consolidate`` payload ``{run_id, user_id}`` - executes a pending
  consolidation run with a structured model plan;
* ``memory_extract`` payload is produced by ``extract_and_store`` when the
  relation planner or semantic recall is unavailable; the runtime worker
  re-runs extraction from the stored message ids (see report integration).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update

from app.core.ids import new_id
from app.modules.jobs.handlers import JobContext, JobError, register_job_handler
from app.modules.jobs.outbox import build_job_key, enqueue_outbox_job
from app.modules.memory.models import UserMemory
from app.modules.memory.semantic import get_default_memory_index

logger = logging.getLogger(__name__)

MEMORY_EXTRACT_JOB = "memory_extract"
MEMORY_RELATION_JOB = "memory_relation_retry"
MEMORY_INDEX_JOB = "memory_index"
MEMORY_CONSOLIDATE_JOB = "memory_consolidate"
MEMORY_SWEEP_KIND = "due_sweep"
MEMORY_SWEEP_INTERVAL_DAYS = 7

# Index generation is owned by §7; memories are versioned by content_version,
# and ``generation=0`` keeps the outbox key stable until retrieval exposes one.
_DEFAULT_GENERATION = "0"


async def enqueue_memory_index(
    db: Any,
    *,
    user_id: str,
    memory_id: str,
    content_version: int,
    generation: str | int = _DEFAULT_GENERATION,
    priority: int = 0,
) -> Any:
    """Enqueue the index/delete upsert in the caller's transaction."""

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type=MEMORY_INDEX_JOB,
        resource_id=memory_id,
        payload={
            "memory_id": memory_id,
            "content_version": content_version,
            "generation": generation,
        },
        idempotency_key=build_job_key(
            MEMORY_INDEX_JOB, memory_id, f"v{content_version}", f"g{generation}"
        ),
        priority=priority,
    )


async def enqueue_memory_consolidation(
    db: Any,
    *,
    run_id: str,
    user_id: str,
    priority: int = 200,
) -> Any:
    """Enqueue a pending consolidation run in the caller's transaction."""

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type=MEMORY_CONSOLIDATE_JOB,
        resource_id=run_id,
        payload={"run_id": run_id, "user_id": user_id},
        idempotency_key=build_job_key(MEMORY_CONSOLIDATE_JOB, run_id),
        priority=priority,
    )


async def enqueue_memory_extract_retry(
    db: Any,
    *,
    user_id: str,
    payload: dict[str, Any],
    dedupe: str,
    priority: int = 150,
) -> Any:
    """Defer one semantic write when relation planning is unavailable.

    ``memory_extract`` is owned by runtime conversation extraction (w43b), so
    deferred *semantic writes* use their own type; a later model/index recovery
    re-runs the structured plan instead of blindly appending.
    """

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type=MEMORY_RELATION_JOB,
        resource_id=str(payload.get("conversation_id") or "") or None,
        payload=payload,
        idempotency_key=build_job_key(MEMORY_RELATION_JOB, dedupe),
        priority=priority,
    )


async def ensure_memory_sweep_scheduled(
    session_factory: Any = None,
    *,
    days: int = MEMORY_SWEEP_INTERVAL_DAYS,
    exclude_job_id: str | None = None,
) -> Any:
    """Keep one durable 7-day consolidation sweep job in flight.

    The first memory write schedules the sweep; the handler schedules the next
    one after scanning due users, so periodic maintenance survives restarts.
    """

    from app.infrastructure.database.session import get_session_factory
    from app.modules.jobs.models import Job
    from app.modules.jobs.service import JobService

    factory = session_factory or get_session_factory()
    async with factory() as db:
        waiting = list(
            (
                await db.scalars(
                    select(Job).where(
                        Job.job_type == MEMORY_CONSOLIDATE_JOB,
                        Job.status.in_(("pending", "retry_waiting")),
                    )
                )
            ).all()
        )
        for job in waiting:
            if (
                (job.payload or {}).get("kind") == MEMORY_SWEEP_KIND
                and job.id != exclude_job_id
            ):
                return job
        target = datetime.now(UTC) + timedelta(days=max(1, days))
        job = await JobService(db).enqueue(
            user_id="",
            job_type=MEMORY_CONSOLIDATE_JOB,
            resource_id=None,
            payload={"kind": MEMORY_SWEEP_KIND},
            idempotency_key=build_job_key(
                MEMORY_CONSOLIDATE_JOB,
                "sweep",
                target.strftime("%Y%m%d%H%M"),
                new_id()[:8],
            ),
            available_at=target,
            commit=False,
        )
        await db.commit()
        return job


async def handle_memory_index_job(
    ctx: JobContext, *, index: Any = None
) -> dict[str, Any]:
    """Index one memory version unless the row was deleted or updated."""

    payload = dict(ctx.payload or {})
    memory_id = str(payload.get("memory_id") or "")
    user_id = str(payload.get("user_id") or ctx.user_id or "")
    expected_version = int(payload.get("content_version") or 0)
    if not memory_id or not user_id:
        return {"status": "failed", "error": "memory_id and user_id are required"}
    if user_id != ctx.user_id:
        return {"status": "skipped", "reason": "payload user mismatch"}
    resolved_index = index if index is not None else get_default_memory_index()
    if resolved_index is None:
        raise JobError(
            "memory_index_unavailable",
            "semantic index is not configured",
            retryable=True,
        )

    async with ctx.session_factory() as db:
        memory = await db.get(UserMemory, memory_id)
        if memory is None or memory.user_id != user_id:
            return {"status": "stale", "reason": "memory not found"}
        if memory.status == "deleted":
            await resolved_index.delete(memory_id=memory.id, user_id=user_id)
            return {"status": "deleted", "memory_id": memory_id}
        if memory.status != "active":
            return {"status": "stale", "reason": f"status={memory.status}"}
        if int(memory.content_version or 0) != expected_version:
            return {"status": "stale", "reason": "content version changed"}
        await resolved_index.upsert(
            memory_id=memory.id,
            user_id=memory.user_id,
            content=memory.content,
            content_version=int(memory.content_version or 1),
            scope=memory.scope,
            agent_id=memory.agent_id,
            workspace_id=memory.workspace_id,
        )
        result = await db.execute(
            update(UserMemory)
            .where(
                UserMemory.id == memory.id,
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
                UserMemory.content_version == expected_version,
            )
            .values(index_status="indexed")
        )
        await db.commit()
        if not result.rowcount:
            return {"status": "stale", "reason": "deleted during indexing"}
    return {"status": "succeeded", "memory_id": memory_id}


async def handle_memory_consolidate_job(
    ctx: JobContext,
    *,
    planner: Any = None,
    model_gateway: Any = None,
    model_config_id: str | None = None,
) -> dict[str, Any]:
    """Execute a pending consolidation run with a structured model plan."""

    payload = dict(ctx.payload or {})
    if payload.get("kind") == MEMORY_SWEEP_KIND:
        from app.modules.memory.consolidation import MemoryConsolidationService

        scheduled = await MemoryConsolidationService(
            ctx.session_factory
        ).schedule_due_users()
        await ensure_memory_sweep_scheduled(
            ctx.session_factory, exclude_job_id=ctx.job_id
        )
        return {"status": "succeeded", "scheduled": scheduled}
    run_id = str(payload.get("run_id") or "")
    user_id = str(payload.get("user_id") or ctx.user_id or "")
    if not run_id or not user_id:
        return {"status": "failed", "error": "run_id and user_id are required"}
    if user_id != ctx.user_id:
        return {"status": "skipped", "reason": "payload user mismatch"}
    from app.modules.memory.consolidation import MemoryConsolidationService

    gateway = model_gateway
    if gateway is None or model_config_id is None:
        from app.modules.memory.roles import require_memory_gateway

        resolved = await require_memory_gateway(ctx.session_factory)
        if resolved is None:
            raise JobError(
                "memory_role_unavailable",
                "memory model role is unavailable",
                retryable=True,
            )
        role_gateway, role_config_id = resolved
        gateway = gateway or role_gateway
        model_config_id = model_config_id or role_config_id
    service = MemoryConsolidationService(ctx.session_factory)
    outcome = await service.execute_run(
        run_id,
        user_id,
        planner=planner,
        model_gateway=gateway,
        model_config_id=model_config_id,
    )
    if outcome.get("status") == "deferred":
        raise JobError(
            "memory_consolidation_deferred",
            str(outcome.get("reason") or "consolidation deferred"),
            retryable=True,
        )
    return outcome


async def handle_memory_relation_retry_job(
    ctx: JobContext,
    *,
    planner: Any = None,
    model_gateway: Any = None,
    model_config_id: str | None = None,
) -> dict[str, Any]:
    """Retry a deferred semantic write once the memory role is available."""

    payload = dict(ctx.payload or {})
    fact = payload.get("fact")
    if not isinstance(fact, dict) or not str(fact.get("content") or "").strip():
        return {"status": "failed", "error": "fact is required"}
    scope = str(payload.get("scope") or "agent")
    agent_id = payload.get("agent_id")
    workspace_id = payload.get("workspace_id")
    source_ids = [
        str(item) for item in (payload.get("source_message_ids") or []) if item
    ]
    gateway = model_gateway
    if gateway is None or model_config_id is None:
        from app.modules.memory.roles import require_memory_gateway

        resolved = await require_memory_gateway(ctx.session_factory)
        if resolved is None:
            raise JobError(
                "memory_role_unavailable",
                "memory model role is unavailable",
                retryable=True,
            )
        role_gateway, role_config_id = resolved
        gateway = gateway or role_gateway
        model_config_id = model_config_id or role_config_id
    from app.modules.memory.lifecycle import MemoryLifecycleService

    lifecycle = MemoryLifecycleService(ctx.session_factory, planner=planner)
    outcome = await lifecycle.observe(
        user_id=ctx.user_id,
        agent_id=agent_id,
        fact=fact,
        scope=scope,
        workspace_id=workspace_id,
        conversation_id=payload.get("conversation_id"),
        source_message_ids=source_ids,
        source_type=str(payload.get("source_type") or "message"),
        verified=bool(payload.get("verified", True)),
        observed_at=None,
        model_gateway=gateway,
        model_config_id=model_config_id,
    )
    if outcome.deferred:
        raise JobError(
            "memory_relation_deferred",
            ",".join(outcome.reasons) or "relation plan unavailable",
            retryable=True,
        )
    return {
        "status": "succeeded",
        "added": outcome.added,
        "merged": outcome.merged,
        "updated": outcome.updated,
        "skipped": outcome.skipped,
    }


async def _handle_memory_index(ctx: JobContext) -> dict[str, Any]:
    return await handle_memory_index_job(ctx)


async def _handle_memory_relation_retry(ctx: JobContext) -> dict[str, Any]:
    return await handle_memory_relation_retry_job(ctx)


async def _handle_memory_consolidate(ctx: JobContext) -> dict[str, Any]:
    return await handle_memory_consolidate_job(ctx)


def register_memory_job_handlers() -> frozenset[str]:
    """Register memory job types; called by the §10 startup loader."""

    register_job_handler(MEMORY_INDEX_JOB, _handle_memory_index)
    register_job_handler(MEMORY_CONSOLIDATE_JOB, _handle_memory_consolidate)
    register_job_handler(MEMORY_RELATION_JOB, _handle_memory_relation_retry)
    return frozenset(
        {MEMORY_INDEX_JOB, MEMORY_CONSOLIDATE_JOB, MEMORY_RELATION_JOB}
    )


__all__ = [
    "MEMORY_CONSOLIDATE_JOB",
    "MEMORY_EXTRACT_JOB",
    "MEMORY_INDEX_JOB",
    "MEMORY_RELATION_JOB",
    "enqueue_memory_consolidation",
    "ensure_memory_sweep_scheduled",
    "enqueue_memory_extract_retry",
    "enqueue_memory_index",
    "handle_memory_consolidate_job",
    "handle_memory_index_job",
    "handle_memory_relation_retry_job",
    "register_memory_job_handlers",
]
