"""Shared helpers for tests that exercise durable RAG background work."""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from app.infrastructure.database.session import get_session_factory
from app.modules.jobs.models import Job
from app.workers.job_worker import get_job_worker

ACTIVE_JOB_STATUSES = ("pending", "running", "retry_waiting")


async def wait_for_durable_jobs(
    job_type: str = "memory_extract",
    *,
    timeout: float = 10.0,
) -> None:
    """Wait until no active row of ``job_type`` remains.

    Execution completion now enqueues a durable ``jobs`` row instead of an
    in-process task.  When the process-wide worker is not running (unit tests
    that never start the lifespan worker), the row stays parked by design, so
    there is no handler task to cancel or wait for.
    """

    worker = get_job_worker()
    if worker is None or not worker.running:
        return
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        async with get_session_factory()() as db:
            active = int(
                await db.scalar(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.job_type == job_type,
                        Job.status.in_(ACTIVE_JOB_STATUSES),
                    )
                )
                or 0
            )
        if active == 0:
            return
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError(f"{active} {job_type} job(s) still active")
        await worker.drain(timeout=min(0.25, remaining))
        await asyncio.sleep(0.05)


__all__ = ["ACTIVE_JOB_STATUSES", "wait_for_durable_jobs"]
