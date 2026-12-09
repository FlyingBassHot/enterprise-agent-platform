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

from app.core.config import get_settings
from app.core.logging import get_logger
from app.modules.jobs.handlers import JobContext, JobError, register_job_handler
from app.modules.retrieval.generations import COLLECTION_ALIASES
from app.modules.retrieval.indexer import KnowledgeIndexer, MemoryIndexer
from app.modules.retrieval.qdrant import build_qdrant_client

logger = get_logger(__name__)

INDEX_REBUILD_JOB = "index_rebuild"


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


__all__ = ["INDEX_REBUILD_JOB", "handle_index_rebuild", "register_job_handlers"]
