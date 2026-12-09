"""Transactional outbox helpers for index/memory synchronization.

Contract
--------
Call :func:`enqueue_outbox_job` (or a typed helper below) inside the same
database transaction as the business write, then commit once.  The job row and
the business row therefore become durable together; there is no second store
to lose.  A worker may execute the job before the caller's request returns.

Delivery is at-least-once.  Handlers must be idempotent; the idempotency key
and payload carry the content version and index generation so a stale run
cannot overwrite a newer one (versioned point IDs or an equivalent fence).

Key convention: ``<job_type>:<resource_id>:v<version>:g<generation>``.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.jobs.models import Job
from app.modules.jobs.service import JobService


def build_job_key(
    job_type: str,
    resource_id: str | None,
    *parts: str | int,
    limit: int = 200,
) -> str:
    """Stable outbox key, hashed when the readable form exceeds the column."""

    readable = ":".join([job_type, resource_id or "-", *(str(part) for part in parts)])
    if len(readable) <= limit:
        return readable
    digest = hashlib.sha256(readable.encode("utf-8")).hexdigest()
    return f"{job_type}:{digest}"[:limit]


async def enqueue_outbox_job(
    db: AsyncSession,
    *,
    user_id: str,
    job_type: str,
    resource_id: str | None = None,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    priority: int = 0,
    max_attempts: int | None = None,
) -> Job:
    """Enqueue in the caller's transaction; this function never commits.

    Call ``wake_jobs()`` after the outer commit if immediate dispatch matters;
    the worker poll interval is the fallback.
    """

    return await JobService(db).enqueue(
        user_id=user_id,
        job_type=job_type,
        resource_id=resource_id,
        payload=payload,
        priority=priority,
        max_attempts=max_attempts,
        idempotency_key=idempotency_key,
        commit=False,
    )


async def enqueue_document_parse(
    db: AsyncSession,
    *,
    user_id: str,
    document_id: str,
    version: int,
    priority: int = 0,
) -> Job:
    """Payload: ``{document_id, version}``; keyed by document version."""

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type="document_parse",
        resource_id=document_id,
        payload={"document_id": document_id, "version": version},
        idempotency_key=build_job_key("document_parse", document_id, f"v{version}"),
        priority=priority,
    )


async def enqueue_document_index(
    db: AsyncSession,
    *,
    user_id: str,
    document_id: str,
    version: int,
    generation: str | int,
    priority: int = 0,
) -> Job:
    """Payload: ``{document_id, version, generation}``; versioned point IDs."""

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type="document_index",
        resource_id=document_id,
        payload={
            "document_id": document_id,
            "version": version,
            "generation": generation,
        },
        idempotency_key=build_job_key(
            "document_index", document_id, f"v{version}", f"g{generation}"
        ),
        priority=priority,
    )


async def enqueue_memory_index(
    db: AsyncSession,
    *,
    user_id: str,
    memory_id: str,
    content_version: int,
    generation: str | int,
    priority: int = 0,
) -> Job:
    """Payload: ``{memory_id, content_version, generation}``."""

    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type="memory_index",
        resource_id=memory_id,
        payload={
            "memory_id": memory_id,
            "content_version": content_version,
            "generation": generation,
        },
        idempotency_key=build_job_key(
            "memory_index", memory_id, f"v{content_version}", f"g{generation}"
        ),
        priority=priority,
    )


__all__ = [
    "build_job_key",
    "enqueue_document_index",
    "enqueue_document_parse",
    "enqueue_memory_index",
    "enqueue_outbox_job",
]
