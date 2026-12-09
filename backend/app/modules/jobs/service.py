"""Durable job state machine over SQLite.

All transitions are conditional updates (status + lease token) so a worker
whose lease expired cannot overwrite a newer owner's result.  Handlers never
run inside the claiming transaction: ``claim`` commits before returning.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.ids import new_id
from app.modules.jobs.constants import (
    TERMINAL_JOB_STATUSES,
    WAITING_JOB_STATUSES,
    validate_job_type,
    validate_status,
)
from app.modules.jobs.models import Job
from app.modules.jobs.settings import JobRuntimeSettings, get_job_settings
from app.modules.jobs.wakeup import wake_jobs


def utcnow() -> datetime:
    return datetime.now(UTC)


def retry_delay_seconds(attempts: int, settings: JobRuntimeSettings) -> float:
    """Exponential backoff after the given failed attempt (1-based)."""

    if settings.backoff_base_seconds <= 0:
        return 0.0
    delay = settings.backoff_base_seconds * (2 ** max(0, attempts - 1))
    return min(delay, settings.backoff_max_seconds)


class JobService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: JobRuntimeSettings | None = None,
    ) -> None:
        self.db = db
        self.settings = (settings or get_job_settings()).validated()

    # ------------------------------------------------------------------ enqueue

    async def enqueue(
        self,
        *,
        user_id: str,
        job_type: str,
        resource_id: str | None = None,
        payload: dict[str, Any] | None = None,
        priority: int = 0,
        max_attempts: int | None = None,
        idempotency_key: str | None = None,
        available_at: datetime | None = None,
        commit: bool = True,
    ) -> Job:
        """Insert a job, or return the existing row for the same key.

        ``commit=False`` is the transactional-outbox form: the job row is
        flushed and becomes durable atomically with the caller's transaction.
        """

        validate_job_type(job_type)
        key = idempotency_key or None
        if key is not None and len(key) > 200:
            raise ValidationError("idempotency_key must be at most 200 characters")
        attempts_limit = max(1, int(max_attempts or self.settings.max_attempts))
        now = utcnow()

        if key is not None:
            existing = await self._by_key(user_id, key)
            if existing is not None:
                return existing

        job = await self._insert(
            job_id=new_id(),
            user_id=user_id,
            job_type=job_type,
            resource_id=resource_id,
            payload=dict(payload or {}),
            priority=int(priority),
            max_attempts=attempts_limit,
            idempotency_key=key,
            available_at=available_at or now,
        )
        if commit:
            await self.db.commit()
            wake_jobs()
        return job

    async def _insert(
        self,
        *,
        job_id: str,
        user_id: str,
        job_type: str,
        resource_id: str | None,
        payload: dict[str, Any],
        priority: int,
        max_attempts: int,
        idempotency_key: str | None,
        available_at: datetime,
    ) -> Job:
        """Core INSERT ... ON CONFLICT DO NOTHING.

        No SAVEPOINT is used: under SQLite's legacy transaction mode a
        ``RELEASE`` of the first savepoint can commit an outer transaction
        that has not issued DML yet, which would make a later caller rollback
        lose the "not committed" property of ``commit=False``.  The INSERT
        itself starts a real transaction, so the caller's rollback discards
        the outbox row as expected.
        """

        values: dict[str, Any] = {
            "id": job_id,
            "user_id": user_id,
            "job_type": job_type,
            "resource_id": resource_id,
            "status": "pending",
            "payload": payload,
            "result": {},
            "priority": priority,
            "attempts": 0,
            "max_attempts": max_attempts,
            "idempotency_key": idempotency_key,
            "available_at": available_at,
            "error_code": "",
            "error_message": "",
        }
        dialect = self.db.get_bind().dialect.name
        if idempotency_key is None or dialect not in {"sqlite", "postgresql"}:
            stmt = insert(Job).values(**values)
        else:
            factory = sqlite_insert if dialect == "sqlite" else postgres_insert
            stmt = factory(Job).values(**values).on_conflict_do_nothing(
                index_elements=["user_id", "idempotency_key"]
            )
        inserted = (await self.db.execute(stmt.returning(Job.id))).scalar_one_or_none()
        if inserted is None:
            existing = await self._by_key(user_id, idempotency_key or "")
            if existing is None:
                raise ConflictError("Job enqueue conflicted without a visible existing row")
            return existing
        job = await self.db.get(Job, inserted)
        if job is None:  # pragma: no cover - the row was just written
            raise ConflictError("Job insert did not return a readable row")
        return job

    async def _by_key(self, user_id: str, key: str) -> Job | None:
        return await self.db.scalar(
            select(Job).where(Job.user_id == user_id, Job.idempotency_key == key)
        )

    # --------------------------------------------------------------------- read

    async def get(self, job_id: str) -> Job | None:
        return await self.db.get(Job, job_id, populate_existing=True)

    async def require_own(self, job_id: str, actor: UserContext) -> Job:
        """Normal endpoints only ever see the actor's own jobs.

        Cross-user reads are the separate audited ``/admin/jobs`` surface.
        """

        job = await self.get(job_id)
        if job is None or not job.user_id or job.user_id != actor.user_id:
            raise NotFoundError(f"Job {job_id} not found")
        return job

    async def admin_get(self, job_id: str) -> Job:
        job = await self.get(job_id)
        if job is None:
            raise NotFoundError(f"Job {job_id} not found")
        return job

    async def list_own(
        self,
        *,
        actor: UserContext,
        status: str | None = None,
        job_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Job]:
        return await self._list(
            user_id=actor.user_id,
            status=status,
            job_type=job_type,
            limit=limit,
            offset=offset,
        )

    async def admin_list(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        job_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Job]:
        return await self._list(
            user_id=user_id, status=status, job_type=job_type, limit=limit, offset=offset
        )

    async def _list(
        self,
        *,
        user_id: str | None,
        status: str | None,
        job_type: str | None,
        limit: int,
        offset: int,
    ) -> list[Job]:
        if status is not None:
            validate_status(status)
        if job_type is not None:
            validate_job_type(job_type)
        conditions = []
        if user_id is not None:
            conditions.append(Job.user_id == user_id)
        if status is not None:
            conditions.append(Job.status == status)
        if job_type is not None:
            conditions.append(Job.job_type == job_type)
        stmt = (
            select(Job)
            .where(*conditions)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(max(1, min(int(limit), 200)))
            .offset(max(0, int(offset)))
        )
        return list((await self.db.scalars(stmt)).all())

    async def stats_own(self, *, actor: UserContext) -> dict[str, Any]:
        return await self._stats(user_id=actor.user_id)

    async def admin_stats(self, *, user_id: str | None = None) -> dict[str, Any]:
        return await self._stats(user_id=user_id)

    async def _stats(self, *, user_id: str | None) -> dict[str, Any]:
        conditions = [] if user_id is None else [Job.user_id == user_id]
        by_status = {
            row[0]: row[1]
            for row in (
                await self.db.execute(
                    select(Job.status, func.count()).where(*conditions).group_by(Job.status)
                )
            ).all()
        }
        by_type = {
            row[0]: row[1]
            for row in (
                await self.db.execute(
                    select(Job.job_type, func.count())
                    .where(*conditions)
                    .group_by(Job.job_type)
                )
            ).all()
        }
        return {
            "total": sum(by_status.values()),
            "by_status": by_status,
            "by_type": by_type,
        }

    # -------------------------------------------------------------------- claim

    async def pending_candidates(
        self,
        *,
        job_types: Collection[str],
        exclude_users: Collection[str] = (),
        exclude_types: Collection[str] = (),
        limit: int = 200,
        now: datetime | None = None,
    ) -> list[Job]:
        """Read-only eligible jobs for resource-aware selection.

        The worker filters these by a shared model/role key and then claims a
        specific id set atomically; this keeps the claim transaction short.
        """

        types = tuple(job_types)
        if not types:
            return []
        current = now or utcnow()
        conditions = [
            Job.status.in_(WAITING_JOB_STATUSES),
            Job.available_at <= current,
            Job.job_type.in_(types),
        ]
        if exclude_users:
            conditions.append(Job.user_id.not_in(tuple(exclude_users)))
        if exclude_types:
            conditions.append(Job.job_type.not_in(tuple(exclude_types)))
        stmt = (
            select(Job)
            .where(*conditions)
            .order_by(Job.priority.desc(), Job.available_at.asc(), Job.created_at.asc())
            .limit(max(1, min(int(limit), 500)))
        )
        return list((await self.db.scalars(stmt)).all())

    async def claim(
        self,
        *,
        worker_id: str,
        job_types: Collection[str],
        exclude_users: Collection[str] = (),
        exclude_types: Collection[str] = (),
        job_ids: Collection[str] | None = None,
        now: datetime | None = None,
    ) -> Job | None:
        """Atomically move one eligible waiting job to ``running``.

        The conditional UPDATE is the single winner across processes; the
        nested SELECT only chooses the candidate.  Returns the claimed job or
        ``None``.  The claim transaction commits before the caller runs a
        handler.
        """

        types = tuple(job_types)
        if not types:
            return None
        current = now or utcnow()
        token = new_id()
        lease_until = current + timedelta(seconds=self.settings.lease_seconds)
        conditions = [
            Job.status.in_(WAITING_JOB_STATUSES),
            Job.available_at <= current,
            Job.job_type.in_(types),
        ]
        if exclude_users:
            conditions.append(Job.user_id.not_in(tuple(exclude_users)))
        if exclude_types:
            conditions.append(Job.job_type.not_in(tuple(exclude_types)))
        if job_ids is not None:
            ids = tuple(job_ids)
            if not ids:
                return None
            conditions.append(Job.id.in_(ids))
        candidate = (
            select(Job.id)
            .where(*conditions)
            .order_by(Job.priority.desc(), Job.available_at.asc(), Job.created_at.asc())
            .limit(1)
            .scalar_subquery()
        )
        stmt = (
            update(Job).execution_options(synchronize_session=False)
            .where(Job.id == candidate, Job.status.in_(WAITING_JOB_STATUSES))
            .values(
                status="running",
                attempts=Job.attempts + 1,
                worker_id=worker_id,
                lease_token=token,
                lease_until=lease_until,
                started_at=func.coalesce(Job.started_at, current),
                error_code="",
                error_message="",
                updated_at=current,
            )
            .returning(Job.id)
        )
        job_id = (await self.db.execute(stmt)).scalar_one_or_none()
        await self.db.commit()
        if job_id is None:
            return None
        return await self.db.get(Job, job_id, populate_existing=True)

    async def heartbeat(
        self, job_id: str, lease_token: str, *, now: datetime | None = None
    ) -> bool:
        """Extend a lease.

        False means the token/status no longer owns it or the lease already
        expired.  An expired lease must never be renewed: recovery or a new
        owner may already be responsible for the job.
        """

        current = now or utcnow()
        result = await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_token == lease_token,
                Job.lease_until.is_not(None),
                Job.lease_until > current,
            )
            .values(
                lease_until=current + timedelta(seconds=self.settings.lease_seconds),
                updated_at=current,
            )
        )
        await self.db.commit()
        return result.rowcount == 1

    async def complete(
        self,
        job_id: str,
        lease_token: str,
        result: dict[str, Any] | None = None,
    ) -> bool:
        now = utcnow()
        outcome = await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_token == lease_token,
                Job.lease_until.is_not(None),
                Job.lease_until > now,
            )
            .values(
                status="succeeded",
                result=dict(result or {}),
                error_code="",
                error_message="",
                lease_until=None,
                lease_token=None,
                finished_at=now,
                updated_at=now,
            )
        )
        await self.db.commit()
        return outcome.rowcount == 1

    async def fail(
        self,
        job_id: str,
        lease_token: str,
        *,
        error_code: str,
        error_message: str,
        retryable: bool = True,
    ) -> bool:
        """Record a handler failure; retry with backoff or fail terminally."""

        now = utcnow()
        job = await self.db.scalar(
            select(Job).where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_token == lease_token,
                Job.lease_until.is_not(None),
                Job.lease_until > now,
            )
        )
        if job is None:
            return False
        attempts = job.attempts
        will_retry = retryable and attempts < job.max_attempts
        values: dict[str, Any] = {
            "status": "retry_waiting" if will_retry else "failed",
            "error_code": (error_code or "handler_error")[:64],
            "error_message": (error_message or "")[:4000],
            "lease_until": None,
            "lease_token": None,
            "updated_at": now,
        }
        if will_retry:
            values["available_at"] = now + timedelta(
                seconds=retry_delay_seconds(attempts, self.settings)
            )
        else:
            values["finished_at"] = now
        outcome = await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_token == lease_token,
                Job.lease_until.is_not(None),
                Job.lease_until > now,
            )
            .values(**values)
        )
        await self.db.commit()
        return outcome.rowcount == 1

    async def release(
        self, job_id: str, lease_token: str, *, reason: str = "worker_stopped"
    ) -> bool:
        """Return a running job to ``pending`` (graceful worker shutdown)."""

        now = utcnow()
        outcome = await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(
                Job.id == job_id,
                Job.status == "running",
                Job.lease_token == lease_token,
                Job.lease_until.is_not(None),
                Job.lease_until > now,
            )
            .values(
                status="pending",
                available_at=now,
                worker_id=None,
                lease_until=None,
                lease_token=None,
                error_code=reason[:64],
                error_message="requeued after worker shutdown",
                updated_at=now,
            )
        )
        await self.db.commit()
        return outcome.rowcount == 1

    # ------------------------------------------------------------------ actions

    async def cancel_own(self, job_id: str, *, actor: UserContext) -> Job:
        return await self._cancel(await self.require_own(job_id, actor))

    async def admin_cancel(self, job_id: str) -> Job:
        return await self._cancel(await self.admin_get(job_id))

    async def _cancel(self, job: Job) -> Job:
        if job.status in TERMINAL_JOB_STATUSES:
            return job
        now = utcnow()
        # Clearing the token fences a running handler: its complete/fail call
        # will match no row, and its heartbeat observes the cancellation.
        await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(Job.id == job.id, Job.status.not_in(tuple(TERMINAL_JOB_STATUSES)))
            .values(
                status="cancelled",
                finished_at=now,
                lease_until=None,
                lease_token=None,
                error_code="cancelled",
                error_message="cancelled by user",
                updated_at=now,
            )
        )
        await self.db.commit()
        wake_jobs()
        await self.db.refresh(job)
        return job

    async def retry_own(self, job_id: str, *, actor: UserContext) -> Job:
        return await self._retry(await self.require_own(job_id, actor))

    async def admin_retry(self, job_id: str) -> Job:
        return await self._retry(await self.admin_get(job_id))

    async def _retry(self, job: Job) -> Job:
        """Manually requeue a failed/cancelled job.  Resets the attempt count."""

        if job.status not in {"failed", "cancelled"}:
            raise ConflictError(
                f"Job {job.id} is {job.status}; only failed or cancelled jobs can be retried"
            )
        now = utcnow()
        outcome = await self.db.execute(
            update(Job).execution_options(synchronize_session=False)
            .where(Job.id == job.id, Job.status.in_(("failed", "cancelled")))
            .values(
                status="pending",
                attempts=0,
                available_at=now,
                worker_id=None,
                lease_until=None,
                lease_token=None,
                error_code="",
                error_message="",
                result={},
                started_at=None,
                finished_at=None,
                updated_at=now,
            )
        )
        if outcome.rowcount != 1:
            raise ConflictError(f"Job {job.id} changed while retrying")
        await self.db.commit()
        wake_jobs()
        await self.db.refresh(job)
        return job

    # ----------------------------------------------------------------- recovery

    async def recover_expired(self, *, limit: int = 100) -> int:
        """Requeue or fail jobs whose lease expired (crash/restart recovery)."""

        now = utcnow()
        rows = list(
            (
                await self.db.scalars(
                    select(Job)
                    .where(
                        Job.status == "running",
                        or_(Job.lease_until.is_(None), Job.lease_until <= now),
                    )
                    .order_by(Job.lease_until.asc())
                    .limit(limit)
                )
            ).all()
        )
        recovered = 0
        for job in rows:
            final = job.attempts >= job.max_attempts
            values: dict[str, Any] = {
                "status": "failed" if final else "retry_waiting",
                "worker_id": None,
                "lease_until": None,
                "lease_token": None,
                "error_code": "lease_expired",
                "error_message": "lease expired; recovered by worker",
                "updated_at": now,
            }
            if final:
                values["finished_at"] = now
            else:
                values["available_at"] = now + timedelta(
                    seconds=retry_delay_seconds(job.attempts, self.settings)
                )
            outcome = await self.db.execute(
                update(Job).execution_options(synchronize_session=False)
                .where(
                    Job.id == job.id,
                    Job.status == "running",
                    or_(Job.lease_until.is_(None), Job.lease_until <= now),
                )
                .values(**values)
            )
            recovered += outcome.rowcount
        if rows:
            await self.db.commit()
        else:
            await self.db.rollback()
        if recovered:
            wake_jobs()
        return recovered


__all__ = ["JobService", "retry_delay_seconds", "utcnow"]
