"""Durable-job handler for ``index_rebuild`` (owner: w42a).

Integration
-----------
Either add ``app.modules.retrieval.jobs`` to ``APP_JOBS_HANDLER_MODULES`` or
register the module from ``app/workers/job_handlers.py``; importing it runs the
decorator. The canonical registrar lives in the jobs module owned by another
wave, so this file does not edit it.

Payload::

    {"kind": "knowledge"|"memory", "generation_id": "...",
     "document_ids": ["..."],          # knowledge optional subset
     "user_id": "..."}                 # memory optional subset

Handlers open their own session, never hold a transaction across embedding/Qdrant
calls (the indexer commits per batch), and are idempotent through versioned point
IDs plus the generation's completion ledger.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ValidationError
from app.core.logging import get_logger
from app.modules.jobs.constants import TERMINAL_JOB_STATUSES
from app.modules.jobs.handlers import JobContext, JobError, register_job_handler
from app.modules.jobs.models import Job
from app.modules.jobs.outbox import build_job_key, enqueue_outbox_job
from app.modules.retrieval.generations import (
    COLLECTION_ALIASES,
    IndexGenerationService,
    kind_for_alias,
)
from app.modules.retrieval.indexer import KnowledgeIndexer, MemoryIndexer
from app.modules.retrieval.qdrant import build_qdrant_client

logger = get_logger(__name__)

INDEX_REBUILD_JOB = "index_rebuild"


async def enqueue_memory_index_rebuild(
    db: AsyncSession,
    *,
    generation_id: str | None = None,
    user_id: str | None = None,
    priority: int = 0,
) -> Job:
    """Queue an idempotent memory ``index_rebuild`` in the caller's transaction.

    Resolves the live memory generation when ``generation_id`` is omitted and
    reuses the in-flight backfill: the key includes the number of terminal runs
    for the generation, so repeated calls while one is pending/running return
    that row while a finished run can be repeated safely.
    """

    settings = get_settings()
    generations = IndexGenerationService(
        db, settings=settings, index=build_qdrant_client(settings)
    )
    generation = (
        await generations.get(generation_id)
        if generation_id
        else await generations.active_for_kind("memory")
    )
    if generation is None:
        raise ValidationError("No active memory index generation to backfill")
    kind = (generation.stats or {}).get("kind") or kind_for_alias(
        settings, generation.collection
    )
    if kind != "memory":
        raise ValidationError(
            f"Generation {generation.generation} is not a memory generation"
        )
    completed = int(
        await db.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.job_type == INDEX_REBUILD_JOB,
                Job.resource_id == generation.id,
                Job.status.in_(TERMINAL_JOB_STATUSES),
            )
        )
        or 0
    )
    payload: dict[str, Any] = {"kind": "memory", "generation_id": generation.id}
    if user_id:
        payload["user_id"] = user_id
    return await enqueue_outbox_job(
        db,
        user_id=user_id or "",
        job_type=INDEX_REBUILD_JOB,
        resource_id=generation.id,
        payload=payload,
        idempotency_key=build_job_key(
            INDEX_REBUILD_JOB, generation.id, "backfill", f"n{completed + 1}"
        ),
        priority=priority,
    )


async def handle_index_rebuild(ctx: JobContext) -> dict[str, Any]:
    payload = ctx.payload or {}
    kind = str(payload.get("kind") or "knowledge")
    generation_id = str(payload.get("generation_id") or "")
    if kind not in COLLECTION_ALIASES or not generation_id:
        raise JobError(
            "invalid_payload",
            "index_rebuild requires kind=knowledge|memory and generation_id",
            retryable=False,
        )
    settings = get_settings()
    index = build_qdrant_client(settings)
    async with ctx.session_factory() as db:
        if kind == "knowledge":
            document_ids = payload.get("document_ids")
            indexer = KnowledgeIndexer(db, settings=settings, index=index)
            stats = await indexer.rebuild(
                generation_id=generation_id,
                document_ids=[str(item) for item in document_ids]
                if isinstance(document_ids, list)
                else None,
                cancel_check=ctx.raise_if_stopped,
            )
        else:
            user_id = payload.get("user_id")
            indexer = MemoryIndexer(db, settings=settings, index=index)
            stats = await indexer.rebuild(
                generation_id=generation_id,
                user_id=str(user_id) if user_id else None,
                cancel_check=ctx.raise_if_stopped,
            )
    logger.info(
        "index rebuild job completed",
        extra={
            "event": "index_rebuild",
            "kind": kind,
            "generation_id": generation_id,
        },
    )
    return {"kind": kind, "generation_id": generation_id, "stats": stats}


def register_job_handlers() -> frozenset[str]:
    """Explicit hook for ``APP_JOBS_HANDLER_MODULES`` importers."""

    register_job_handler(INDEX_REBUILD_JOB, handle_index_rebuild)
    return frozenset({INDEX_REBUILD_JOB})


__all__ = [
    "INDEX_REBUILD_JOB",
    "enqueue_memory_index_rebuild",
    "handle_index_rebuild",
    "register_job_handlers",
]
