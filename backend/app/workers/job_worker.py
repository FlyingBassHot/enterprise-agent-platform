"""Process lifecycle for the durable job worker.

Started by the FastAPI lifespan when ``APP_JOBS_ENABLED`` is true and the
process is running inline workers (``APP_WORKER_INLINE``).  One worker per
process; it shares the execution database but no scheduler slots with Agent
executions, so job backlog cannot consume Agent concurrency.
"""

from __future__ import annotations

import asyncio
import weakref

from app.core.config import get_settings
from app.core.logging import get_logger
from app.modules.jobs.settings import get_job_settings
from app.modules.jobs.worker import DurableJobWorker
from app.workers.job_handlers import register_default_job_handlers

logger = get_logger(__name__)

_WORKER: DurableJobWorker | None = None
# One lock per running loop: module import happens before any loop exists, and
# tests create a new loop per case.  A single asyncio.Lock would bind to the
# first loop and fail on the next lifespan start.
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[loop] = lock
    return lock


def get_job_worker() -> DurableJobWorker | None:
    return _WORKER


async def start_jobs() -> DurableJobWorker | None:
    """Register handlers and start the process-wide worker (idempotent)."""

    global _WORKER
    settings = get_job_settings()
    if not settings.enabled:
        logger.info("durable job worker disabled", extra={"event": "job_worker_disabled"})
        return None
    if not get_settings().worker_inline:
        logger.info(
            "durable job worker skipped for external worker mode",
            extra={"event": "job_worker_external"},
        )
        return None
    async with _lock():
        if _WORKER is not None and _WORKER.running:
            return _WORKER
        register_default_job_handlers(strict=True)
        worker = DurableJobWorker(settings=settings)
        await worker.start()
        _WORKER = worker
        return worker


async def shutdown_jobs(timeout: float | None = None) -> None:
    global _WORKER
    async with _lock():
        worker = _WORKER
        _WORKER = None
    if worker is None:
        return
    await worker.stop(timeout=timeout)
    logger.info("durable job worker shutdown complete", extra={"event": "job_worker_shutdown"})


__all__ = ["get_job_worker", "shutdown_jobs", "start_jobs"]
