"""Async worker for the durable job table.

The worker is single-process and DB-backed: capacity is enforced before
claiming, leases are renewed while handlers run, and an expired lease is
recovered on startup and periodically.  It never runs a handler inside the
claim transaction.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.infrastructure.database.session import get_session_factory
from app.modules.jobs.handlers import (
    JobCancelled,
    JobContext,
    JobError,
    JobHandler,
    get_job_handler,
    registered_job_types,
)
from app.modules.jobs.models import Job
from app.modules.jobs.resources import model_resource_keys
from app.modules.jobs.service import JobService
from app.modules.jobs.settings import JobRuntimeSettings, get_job_settings
from app.modules.jobs.wakeup import wait_for_jobs, wake_jobs

logger = get_logger(__name__)


class DurableJobWorker:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        handlers: Mapping[str, JobHandler] | None = None,
        settings: JobRuntimeSettings | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.session_factory = session_factory or get_session_factory()
        self.settings = (settings or get_job_settings()).validated()
        self._handlers = dict(handlers) if handlers is not None else None
        self.worker_id = worker_id or (
            f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        )
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._meta: dict[str, tuple[str, str]] = {}
        self._resources: dict[str, frozenset[str]] = {}
        self._tokens: dict[str, str] = {}
        self._loop_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._last_recovery = 0.0

    # ----------------------------------------------------------------- runtime

    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    @property
    def active_count(self) -> int:
        return sum(1 for task in self._tasks.values() if not task.done())

    def handler_types(self) -> frozenset[str]:
        if self._handlers is not None:
            return frozenset(self._handlers)
        return registered_job_types()

    async def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._last_recovery = 0.0
        self._loop_task = asyncio.create_task(self._run(), name="job-worker")
        logger.info(
            "job worker started",
            extra={"event": "job_worker_started", "worker_id": self.worker_id},
        )

    async def stop(self, timeout: float | None = None) -> None:
        """Stop the loop and in-flight handlers within a bounded budget.

        The loop's own ``finally`` also cancels handlers, but it can be
        interrupted while awaiting them.  ``stop`` repeats the cancellation
        and waits here so no cancelled handler task is left detached with an
        open database session (which would block the next startup/interface on
        SQLite's write lock).
        """

        limit = self.settings.shutdown_timeout_seconds if timeout is None else timeout
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit
        self._stop.set()
        wake_jobs()
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            # Let the loop observe the stop event and leave on its own first.
            # Cancelling it runs handler cleanup inside a cancelled task, which
            # can interrupt aiosqlite's connection close.
            natural = min(1.0, max(0.0, deadline - loop.time()))
            await self._wait_tasks({task}, timeout=natural)
            if not task.done():
                if not task.cancelling():
                    task.cancel()
                await self._wait_tasks(
                    {task}, timeout=max(0.0, deadline - loop.time())
                )
        # Release leases while handlers are still running but not cancelled:
        # doing this inside a cancelled task can interrupt aiosqlite's
        # connection close and leave a write transaction behind.
        await self._release_active()
        # Released jobs are fenced, so a short cooperative grace lets handlers
        # that are already finishing close their aiosqlite sessions cleanly.
        active = {t for t in self._tasks.values() if not t.done()}
        if active:
            await self._wait_tasks(
                active, timeout=min(0.75, max(0.0, deadline - loop.time()))
            )
        await self._cancel_running(timeout=max(0.0, deadline - loop.time()))
        remaining = [t for t in self._tasks.values() if not t.done()]
        if remaining:
            await self._wait_tasks(
                set(remaining), timeout=max(0.0, deadline - loop.time())
            )
            remaining = [t for t in self._tasks.values() if not t.done()]
        if remaining:
            logger.error(
                "job handlers ignored shutdown cancellation",
                extra={
                    "event": "job_shutdown_pending",
                    "pending": len(remaining),
                    "worker_id": self.worker_id,
                },
            )
            for item in remaining:
                if not item.cancelling():
                    item.cancel()
        logger.info(
            "job worker stopped",
            extra={
                "event": "job_worker_stopped",
                "worker_id": self.worker_id,
                "pending_handlers": len(remaining),
            },
        )

    @staticmethod
    async def _wait_tasks(tasks: set[asyncio.Task[None]], *, timeout: float) -> None:
        if not tasks or timeout <= 0:
            return
        try:
            await asyncio.wait(tasks, timeout=timeout)
        except asyncio.CancelledError:
            # A second shutdown cancellation must not leave the caller hung;
            # the tasks were already cancelled by the caller.
            pass

    async def drain(self, timeout: float = 10.0) -> None:
        """Wait for in-flight handlers (used by tests and graceful shutdown)."""

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            pending = [task for task in self._tasks.values() if not task.done()]
            if not pending:
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.warning(
                    "job worker drain timed out",
                    extra={"event": "job_drain_timeout", "pending": len(pending)},
                )
                return
            await asyncio.wait(pending, timeout=remaining)

    async def run_once(self, *, recover: bool = False) -> int:
        """One tick plus a drain; deterministic helper for tests/CLI."""

        if recover:
            await self._recover()
        claimed = await self.tick()
        await self.drain(timeout=self.settings.lease_seconds + 1)
        return claimed

    # -------------------------------------------------------------- main loop

    async def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    await self._maybe_recover()
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the worker must survive DB blips
                    logger.exception("job worker tick failed", extra={"event": "job_tick_error"})
                if self._stop.is_set():
                    break
                timeout = self.settings.poll_interval_seconds
                if self.settings.recovery_interval_seconds > 0:
                    remaining = self.settings.recovery_interval_seconds - (
                        time.monotonic() - self._last_recovery
                    )
                    timeout = max(0.02, min(timeout, remaining))
                await wait_for_jobs(timeout)
        except asyncio.CancelledError:
            pass
        finally:
            # Ownership of handler cancellation/release lives in stop(); doing
            # it here would cancel handlers before their leases are released.
            logger.debug(
                "job worker loop exited",
                extra={"event": "job_worker_loop_exit", "worker_id": self.worker_id},
            )

    async def tick(self) -> int:
        """Claim eligible jobs up to capacity; returns the number claimed."""

        self._reap()
        claimed = 0
        while claimed < self.settings.batch_size:
            active = self.active_count
            if active >= self.settings.global_max_concurrency:
                break
            types = self.handler_types()
            if not types:
                break
            exclude_users, exclude_types, blocked_resources = self._at_capacity()
            job = await self._claim_one(
                types,
                exclude_users=exclude_users,
                exclude_types=exclude_types,
                blocked_resources=blocked_resources,
            )
            if job is None:
                break
            handler = self._handler_for(job.job_type)
            if handler is None:
                # Registry changed between the claim and dispatch; do not
                # silently succeed work that nobody implemented.
                await self._fail_claimed(
                    job,
                    "handler_unavailable",
                    f"No handler registered for {job.job_type}",
                    retryable=False,
                )
                continue
            task = asyncio.create_task(
                self._run_job(job, handler), name=f"job:{job.job_type}:{job.id}"
            )
            self._tasks[job.id] = task
            self._meta[job.id] = (job.user_id, job.job_type)
            keys = model_resource_keys(job.job_type, job.payload)
            if keys:
                self._resources[job.id] = keys
            self._tokens[job.id] = job.lease_token or ""
            task.add_done_callback(lambda done, job_id=job.id: self._on_done(job_id, done))
            claimed += 1
        return claimed

    async def _claim_one(
        self,
        types: frozenset[str],
        *,
        exclude_users: set[str],
        exclude_types: set[str],
        blocked_resources: set[str],
    ) -> Job | None:
        """Pick a candidate whose model/role resource is not at capacity.

        Candidate selection is read-only; the following claim updates one id
        set atomically and commits immediately, so no transaction waits on a
        handler or an external model call.
        """

        async with self.session_factory() as db:
            service = JobService(db, settings=self.settings)
            candidates = await service.pending_candidates(
                job_types=types,
                exclude_users=exclude_users,
                exclude_types=exclude_types,
                limit=max(50, self.settings.batch_size * 20),
            )
            allowed: list[str] = []
            for candidate in candidates:
                keys = model_resource_keys(candidate.job_type, candidate.payload or {})
                if keys & blocked_resources:
                    continue
                allowed.append(candidate.id)
            if not allowed:
                return None
            return await service.claim(
                worker_id=self.worker_id,
                job_types=types,
                exclude_users=exclude_users,
                exclude_types=exclude_types,
                job_ids=allowed,
            )

    # -------------------------------------------------------------- dispatch

    async def _run_job(self, job: Job, handler: JobHandler) -> None:
        ctx = JobContext(
            job_id=job.id,
            user_id=job.user_id,
            job_type=job.job_type,
            resource_id=job.resource_id,
            payload=dict(job.payload or {}),
            attempt=job.attempts,
            max_attempts=job.max_attempts,
            worker_id=self.worker_id,
            lease_token=job.lease_token or "",
            session_factory=self.session_factory,
            settings=self.settings,
        )
        current = asyncio.current_task()
        assert current is not None
        heartbeat = asyncio.create_task(
            self._heartbeat(ctx, current), name=f"job-heartbeat:{job.id}"
        )
        try:
            outcome = await handler(ctx)
            if ctx.cancelled:
                return
            result = dict(outcome or {})
            async with self.session_factory() as db:
                completed = await JobService(db, settings=self.settings).complete(
                    job.id, ctx.lease_token, result
                )
            if completed:
                logger.info(
                    "job succeeded",
                    extra={"event": "job_succeeded", "job_type": job.job_type},
                )
            else:
                logger.warning(
                    "job result fenced; lease lost",
                    extra={"event": "job_fenced", "job_type": job.job_type},
                )
        except asyncio.CancelledError:
            # No database work in a cancelled task: a cancelled session close
            # can leak the aiosqlite connection and its SQLite write lock.
            # stop() released the lease before cancelling, or recovery does it.
            ctx.mark_abandoned()
            raise
        except JobCancelled:
            logger.info("job cancelled during handler", extra={"event": "job_cancelled"})
        except JobError as exc:
            await self._fail_safely(ctx, exc.code, f"{exc.code}: {exc.message}", exc.retryable)
        except Exception as exc:  # noqa: BLE001 - failures are recorded, never lost
            logger.exception(
                "job handler failed",
                extra={"event": "job_failed", "job_type": job.job_type},
            )
            await self._fail_safely(
                ctx, "handler_error", f"{type(exc).__name__}: {exc}", retryable=True
            )
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(
        self, ctx: JobContext, handler_task: asyncio.Task[None]
    ) -> None:
        while True:
            await asyncio.sleep(self.settings.heartbeat_seconds)
            try:
                async with self.session_factory() as db:
                    service = JobService(db, settings=self.settings)
                    still_owned = await service.heartbeat(ctx.job_id, ctx.lease_token)
                    status = await db.scalar(select(Job.status).where(Job.id == ctx.job_id))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - retry until the lease really expires
                logger.exception(
                    "job heartbeat failed", extra={"event": "job_heartbeat_error"}
                )
                continue
            if still_owned and status == "running":
                continue
            if status == "cancelled":
                ctx.mark_cancelled()
            else:
                ctx.mark_abandoned()
            handler_task.cancel()
            return

    def _handler_for(self, job_type: str) -> JobHandler | None:
        if self._handlers is not None:
            return self._handlers.get(job_type)
        return get_job_handler(job_type)

    # --------------------------------------------------------------- capacity

    def _at_capacity(self) -> tuple[set[str], set[str], set[str]]:
        users: dict[str, int] = {}
        types: dict[str, int] = {}
        resources: dict[str, int] = {}
        for job_id, (user_id, job_type) in self._meta.items():
            task = self._tasks.get(job_id)
            if task is None or task.done():
                continue
            users[user_id] = users.get(user_id, 0) + 1
            types[job_type] = types.get(job_type, 0) + 1
            for key in self._resources.get(job_id, frozenset()):
                resources[key] = resources.get(key, 0) + 1
        blocked_users = {
            user_id
            for user_id, count in users.items()
            if count >= self.settings.user_max_concurrency
        }
        blocked_types = {
            job_type
            for job_type, count in types.items()
            if self.settings.type_max_concurrency.get(job_type, 0)
            and count >= self.settings.type_max_concurrency[job_type]
        }
        limit = self.settings.model_max_concurrency
        blocked_resources = (
            {key for key, count in resources.items() if count >= limit} if limit > 0 else set()
        )
        return blocked_users, blocked_types, blocked_resources

    def _reap(self) -> None:
        for job_id, task in list(self._tasks.items()):
            if task.done():
                self._on_done(job_id, task)

    def _on_done(self, job_id: str, task: asyncio.Task[None]) -> None:
        self._tasks.pop(job_id, None)
        self._meta.pop(job_id, None)
        self._resources.pop(job_id, None)
        self._tokens.pop(job_id, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "job task crashed",
                extra={"event": "job_task_crash", "error": str(exc)},
            )

    # --------------------------------------------------------------- recovery

    async def _maybe_recover(self) -> None:
        interval = self.settings.recovery_interval_seconds
        if interval <= 0:
            return
        if time.monotonic() - self._last_recovery < interval:
            return
        await self._recover()

    async def _recover(self) -> None:
        self._last_recovery = time.monotonic()
        try:
            async with self.session_factory() as db:
                recovered = await JobService(db, settings=self.settings).recover_expired()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("job lease recovery failed", extra={"event": "job_recovery_error"})
            return
        if recovered:
            logger.warning(
                "recovered expired job leases",
                extra={"event": "job_recovered", "count": recovered},
            )

    # ---------------------------------------------------------------- helpers

    async def _fail_safely(
        self, ctx: JobContext, code: str, message: str, retryable: bool
    ) -> None:
        if ctx.cancelled:
            return
        try:
            async with self.session_factory() as db:
                await JobService(db, settings=self.settings).fail(
                    ctx.job_id,
                    ctx.lease_token,
                    error_code=code,
                    error_message=message,
                    retryable=retryable,
                )
        except Exception:  # noqa: BLE001 - lease recovery is the fallback
            logger.exception("job failure could not be recorded", extra={"event": "job_fail_error"})

    async def _release_active(self) -> None:
        """Requeue running jobs before handlers are cancelled.

        Runs in ``stop``'s own task, not in a cancelled handler, so the
        aiosqlite connection always closes cleanly.  A lease that cannot be
        released still expires and is recovered by the next worker.
        """

        for job_id, token in list(self._tokens.items()):
            if not token:
                continue
            task = self._tasks.get(job_id)
            if task is None or task.done():
                continue
            try:
                async with self.session_factory() as db:
                    released = await JobService(db, settings=self.settings).release(
                        job_id, token
                    )
                if released:
                    logger.info(
                        "released running job for shutdown",
                        extra={"event": "job_released", "job_id": job_id},
                    )
            except Exception:  # noqa: BLE001 - recovery is the fallback
                logger.exception(
                    "job lease release failed",
                    extra={"event": "job_release_failed", "job_id": job_id},
                )

    async def _fail_claimed(
        self, job: Job, code: str, message: str, *, retryable: bool
    ) -> None:
        async with self.session_factory() as db:
            await JobService(db, settings=self.settings).fail(
                job.id,
                job.lease_token or "",
                error_code=code,
                error_message=message,
                retryable=retryable,
            )

    async def _cancel_running(self, timeout: float | None = None) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        if tasks:
            limit = (
                self.settings.shutdown_timeout_seconds if timeout is None else timeout
            )
            await self._wait_tasks(set(tasks), timeout=limit)


def utcnow() -> datetime:
    return datetime.now(UTC)


__all__ = ["DurableJobWorker", "utcnow"]
