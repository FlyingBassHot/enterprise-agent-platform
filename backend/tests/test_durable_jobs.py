from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from asgi_lifespan import LifespanManager
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.core.contracts import UserContext
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory, init_db
from app.main import app
from app.modules.audit_log.models import AuditLog
from app.modules.jobs.handlers import (
    JobContext,
    JobError,
    JobHandlerConfigurationError,
    clear_job_handlers,
    register_job_handler,
    registered_job_types,
)
from app.modules.jobs.models import Job
from app.modules.jobs.outbox import build_job_key, enqueue_outbox_job
from app.modules.jobs.service import JobService
from app.modules.jobs.settings import JobRuntimeSettings
from app.modules.jobs.worker import DurableJobWorker
from app.workers.job_worker import get_job_worker

API = "/api/v1"


def unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def actor(user_id: str | None = None, *, superuser: bool = False) -> UserContext:
    return UserContext(
        user_id=user_id or unique("user"),
        username="tester",
        is_superuser=superuser,
    )


async def wait_for(predicate, timeout: float = 5.0, interval: float = 0.02):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        value = predicate()
        if hasattr(value, "__await__"):
            value = await value
        if value:
            return
        await asyncio.sleep(interval)
    raise AssertionError("condition was not met before the timeout")


async def status_in(job_id: str, statuses: set[str]) -> bool:
    return await job_status(job_id) in statuses


async def all_succeeded(job_ids: list[str]) -> bool:
    return all([await job_status(job_id) == "succeeded" for job_id in job_ids])


async def read_job(job_id: str) -> Job | None:
    async with get_session_factory()() as db:
        return await db.get(Job, job_id)


async def job_status(job_id: str) -> str | None:
    job = await read_job(job_id)
    return job.status if job is not None else None


async def force_available(job_id: str) -> None:
    async with get_session_factory()() as db:
        await db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()


async def force_expired(job_id: str) -> None:
    async with get_session_factory()() as db:
        await db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()


@pytest.fixture(autouse=True)
async def _schema():
    await init_db()


# --------------------------------------------------------------------------- queue


async def test_enqueue_idempotent_per_user_and_concurrently() -> None:
    job_type = unique("probe_job")
    key = unique("idem")
    owner = unique("user")
    factory = get_session_factory()
    async with factory() as db:
        service = JobService(db)
        first = await service.enqueue(user_id=owner, job_type=job_type, idempotency_key=key)
        second = await service.enqueue(user_id=owner, job_type=job_type, idempotency_key=key)
        assert first.id == second.id

        other = await service.enqueue(
            user_id=unique("user"), job_type=job_type, idempotency_key=key
        )
        assert other.id != first.id

        async def enqueue_once():
            async with factory() as session:
                return await JobService(session).enqueue(
                    user_id=owner + "_race", job_type=job_type, idempotency_key=key + "_race"
                )

        results = await asyncio.gather(*[enqueue_once() for _ in range(4)])
        assert len({job.id for job in results}) == 1
        assert await db.scalar(
            select(func.count()).select_from(Job).where(Job.idempotency_key == key + "_race")
        ) == 1


async def test_outbox_rollback_is_invisible_and_commit_is_visible() -> None:
    job_type = unique("probe_job")
    key = unique("outbox")
    owner = unique("user")
    factory = get_session_factory()

    async with factory() as db:
        # Legacy SQLite transaction mode: a SELECT alone does not open a write
        # transaction.  The outbox insert must still be discarded by rollback.
        await db.execute(select(Job.id).limit(1))
        await enqueue_outbox_job(
            db,
            user_id=owner,
            job_type=job_type,
            resource_id="doc-1",
            payload={"document_id": "doc-1", "version": 1},
            idempotency_key=key,
        )
        await db.rollback()

    async with factory() as db:
        persisted = await db.scalar(select(Job).where(Job.idempotency_key == key))
        assert persisted is None

    async with factory() as db:
        await db.execute(select(Job.id).limit(1))
        queued = await enqueue_outbox_job(
            db,
            user_id=owner,
            job_type=job_type,
            resource_id="doc-1",
            payload={"document_id": "doc-1", "version": 1},
            idempotency_key=key,
        )
        duplicate = await enqueue_outbox_job(
            db,
            user_id=owner,
            job_type=job_type,
            resource_id="doc-1",
            payload={"document_id": "doc-1", "version": 1},
            idempotency_key=key,
        )
        assert duplicate.id == queued.id
        await db.commit()

    async with factory() as db:
        rows = list(
            (await db.scalars(select(Job).where(Job.idempotency_key == key))).all()
        )
        assert len(rows) == 1
        assert rows[0].status == "pending"


async def test_build_job_key_is_bounded() -> None:
    key = build_job_key("document_index", "d" * 500, "v1", "g1")
    assert len(key) <= 200
    assert key == build_job_key("document_index", "d" * 500, "v1", "g1")


async def test_atomic_claim_has_one_winner() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(user_id=owner, job_type=job_type)
    factory = get_session_factory()

    async def claim(worker: str):
        async with factory() as db:
            return await JobService(db).claim(worker_id=worker, job_types=(job_type,))

    claims = await asyncio.gather(claim("w1"), claim("w2"))
    winners = [item for item in claims if item is not None]
    assert len(winners) == 1
    winner = winners[0]
    assert winner.id == job.id
    assert winner.status == "running"
    assert winner.attempts == 1
    assert winner.lease_token
    stored = await read_job(job.id)
    assert stored.status == "running"
    assert stored.lease_token == winner.lease_token


async def test_expired_lease_cannot_heartbeat_commit_or_be_released() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    settings = JobRuntimeSettings(lease_seconds=30, heartbeat_seconds=5)
    async with get_session_factory()() as db:
        service = JobService(db, settings=settings)
        job = await service.enqueue(user_id=owner, job_type=job_type, max_attempts=2)
        claimed = await service.claim(worker_id="w", job_types=(job_type,))
    token = claimed.lease_token

    await force_expired(job.id)
    stored = await read_job(job.id)
    expired_at = stored.lease_until

    async with get_session_factory()() as db:
        service = JobService(db, settings=settings)
        assert await service.heartbeat(job.id, token) is False
        assert await service.complete(job.id, token, {"should": "not persist"}) is False
        assert (
            await service.fail(job.id, token, error_code="x", error_message="y") is False
        )
        assert await service.release(job.id, token) is False
        assert await service.recover_expired() == 1

    stored = await read_job(job.id)
    assert stored.status == "retry_waiting"
    assert stored.attempts == 1
    assert stored.lease_until is None
    assert stored.lease_token is None
    assert stored.error_code == "lease_expired"
    assert stored.finished_at is None
    before = await read_job(job.id)
    assert before.lease_until is None
    # The heartbeat above must not have extended the stale lease.
    assert expired_at is not None

    await force_available(job.id)
    async with get_session_factory()() as db:
        service = JobService(db, settings=settings)
        second = await service.claim(worker_id="w2", job_types=(job_type,))
    assert second is not None and second.attempts == 2
    await force_expired(job.id)
    async with get_session_factory()() as db:
        assert await JobService(db, settings=settings).recover_expired() == 1
    stored = await read_job(job.id)
    assert stored.status == "failed"
    assert stored.attempts == 2
    assert stored.finished_at is not None


async def test_claim_filters_users_and_types_at_capacity() -> None:
    job_type = unique("probe_job")
    first_owner = unique("user")
    second_owner = unique("user")
    async with get_session_factory()() as db:
        service = JobService(db)
        await service.enqueue(user_id=first_owner, job_type=job_type, priority=10)
        await service.enqueue(user_id=second_owner, job_type=job_type)
        claimed = await service.claim(
            worker_id="w", job_types=(job_type,), exclude_users={first_owner}
        )
    assert claimed is not None
    assert claimed.user_id == second_owner

    async with get_session_factory()() as db:
        service = JobService(db)
        assert (
            await service.claim(worker_id="w", job_types=(job_type,), exclude_types={job_type})
            is None
        )


# -------------------------------------------------------------------------- worker


async def test_worker_runs_handler_and_records_result() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    seen: list[JobContext] = []

    async def handler(ctx: JobContext):
        seen.append(ctx)
        return {"echo": ctx.payload, "attempt": ctx.attempt}

    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(
            user_id=owner, job_type=job_type, payload={"value": 7}
        )
    worker = DurableJobWorker(
        handlers={job_type: handler},
        settings=JobRuntimeSettings(
            poll_interval_seconds=0.02, lease_seconds=2, heartbeat_seconds=0.2
        ),
        worker_id="worker-test",
    )
    await worker.start()
    try:
        await wait_for(lambda: status_in(job.id, {"succeeded", "failed"}))
    finally:
        await worker.stop()

    stored = await read_job(job.id)
    assert stored.status == "succeeded"
    assert stored.result == {"echo": {"value": 7}, "attempt": 1}
    assert stored.attempts == 1
    assert stored.lease_token is None and stored.lease_until is None
    assert seen and seen[0].job_id == job.id and seen[0].user_id == owner


async def test_worker_retries_with_backoff_then_succeeds() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    settings = JobRuntimeSettings(
        lease_seconds=5,
        heartbeat_seconds=0.5,
        max_attempts=3,
        backoff_base_seconds=60,
        backoff_max_seconds=60,
    )

    async def failing(ctx: JobContext):
        raise RuntimeError("transient failure")

    async with get_session_factory()() as db:
        job = await JobService(db, settings=settings).enqueue(
            user_id=owner, job_type=job_type
        )
    worker = DurableJobWorker(handlers={job_type: failing}, settings=settings)
    assert await worker.run_once() == 1
    stored = await read_job(job.id)
    assert stored.status == "retry_waiting"
    assert stored.attempts == 1
    assert stored.error_code == "handler_error"
    assert "transient failure" in stored.error_message
    assert as_utc(stored.available_at) > datetime.now(UTC)
    # Backoff has not elapsed: the next tick must not claim it.
    assert await worker.run_once() == 0

    await force_available(job.id)

    async def succeeding(ctx: JobContext):
        return {"ok": True}

    second = DurableJobWorker(handlers={job_type: succeeding}, settings=settings)
    assert await second.run_once() == 1
    stored = await read_job(job.id)
    assert stored.status == "succeeded"
    assert stored.attempts == 2


async def test_worker_job_error_and_manual_retry() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    settings = JobRuntimeSettings(lease_seconds=5, heartbeat_seconds=0.5, max_attempts=3)

    async def invalid(ctx: JobContext):
        raise JobError("bad_input", "missing document", retryable=False)

    async with get_session_factory()() as db:
        job = await JobService(db, settings=settings).enqueue(
            user_id=owner, job_type=job_type
        )
    worker = DurableJobWorker(handlers={job_type: invalid}, settings=settings)
    assert await worker.run_once() == 1
    stored = await read_job(job.id)
    assert stored.status == "failed"
    assert stored.error_code == "bad_input"
    assert stored.attempts == 1

    async with get_session_factory()() as db:
        retried = await JobService(db, settings=settings).retry_own(job.id, actor=actor(owner))
    assert retried.status == "pending"
    assert retried.attempts == 0
    assert retried.error_code == ""

    async def succeeding(ctx: JobContext):
        return {"retried": True}

    second = DurableJobWorker(handlers={job_type: succeeding}, settings=settings)
    assert await second.run_once() == 1
    stored = await read_job(job.id)
    assert stored.status == "succeeded"
    assert stored.result == {"retried": True}
    assert stored.attempts == 1


async def test_worker_only_claims_registered_types() -> None:
    job_type = unique("probe_job")
    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(
            user_id=unique("user"), job_type=job_type
        )

    async def other(ctx: JobContext):
        return {}

    worker = DurableJobWorker(
        handlers={"another_job_type": other},
        settings=JobRuntimeSettings(poll_interval_seconds=0.02),
    )
    assert await worker.run_once() == 0
    stored = await read_job(job.id)
    assert stored.status == "pending"
    assert stored.attempts == 0


async def test_cancelling_running_job_fences_handler() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    started = asyncio.Event()

    async def blocking(ctx: JobContext):
        started.set()
        await asyncio.sleep(30)
        return {"late": True}  # pragma: no cover - cancelled first

    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(user_id=owner, job_type=job_type)
    settings = JobRuntimeSettings(
        poll_interval_seconds=0.02, lease_seconds=1, heartbeat_seconds=0.05
    )
    worker = DurableJobWorker(handlers={job_type: blocking}, settings=settings)
    await worker.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        async with get_session_factory()() as db:
            running = await JobService(db).get(job.id)
        old_token = running.lease_token
        assert running.status == "running"

        async with get_session_factory()() as db:
            cancelled = await JobService(db).cancel_own(job.id, actor=actor(owner))
        assert cancelled.status == "cancelled"
        await wait_for(lambda: worker.active_count == 0, timeout=5)

        async with get_session_factory()() as db:
            service = JobService(db)
            assert await service.complete(job.id, old_token, {"late": True}) is False
            assert (
                await service.fail(
                    job.id, old_token, error_code="late", error_message="late handler"
                )
                is False
            )
    finally:
        await worker.stop()

    stored = await read_job(job.id)
    assert stored.status == "cancelled"
    assert stored.result == {}
    assert stored.error_code == "cancelled"
    assert stored.lease_token is None


async def test_worker_stop_requeues_running_job() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    started = asyncio.Event()

    async def blocking(ctx: JobContext):
        started.set()
        await asyncio.sleep(30)
        return {}  # pragma: no cover

    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(user_id=owner, job_type=job_type)
    settings = JobRuntimeSettings(
        poll_interval_seconds=0.02,
        lease_seconds=5,
        heartbeat_seconds=0.2,
        shutdown_timeout_seconds=2,
    )
    worker = DurableJobWorker(handlers={job_type: blocking}, settings=settings)
    await worker.start()
    await asyncio.wait_for(started.wait(), timeout=5)
    await worker.stop()

    stored = await read_job(job.id)
    assert stored.status == "pending"
    assert stored.attempts == 1
    assert stored.lease_token is None
    assert stored.error_code == "worker_stopped"

    async def succeeding(ctx: JobContext):
        return {"restarted": True}

    second = DurableJobWorker(handlers={job_type: succeeding}, settings=settings)
    assert await second.run_once() == 1
    stored = await read_job(job.id)
    assert stored.status == "succeeded"
    assert stored.attempts == 2


async def test_worker_startup_recovers_expired_lease() -> None:
    job_type = unique("probe_job")
    owner = unique("user")
    async with get_session_factory()() as db:
        service = JobService(db)
        job = await service.enqueue(user_id=owner, job_type=job_type)
        claimed = await service.claim(worker_id="crashed", job_types=(job_type,))
    assert claimed is not None
    await force_expired(job.id)

    async def handler(ctx: JobContext):
        return {"recovered": True}

    worker = DurableJobWorker(
        handlers={job_type: handler},
        settings=JobRuntimeSettings(
            poll_interval_seconds=0.02,
            lease_seconds=5,
            heartbeat_seconds=0.2,
            recovery_interval_seconds=0.05,
            backoff_base_seconds=0.05,
        ),
    )
    await worker.start()
    try:
        await wait_for(lambda: status_in(job.id, {"succeeded"}))
    finally:
        await worker.stop()
    stored = await read_job(job.id)
    assert stored.status == "succeeded"
    assert stored.attempts == 2
    assert stored.worker_id == worker.worker_id


async def test_concurrency_limits_global_and_per_user() -> None:
    job_type = unique("probe_job")
    user_a = unique("user")
    user_b = unique("user")
    gate = asyncio.Event()
    active = 0
    max_active = 0
    per_user: dict[str, int] = {}
    max_per_user = 0

    async def handler(ctx: JobContext):
        nonlocal active, max_active, max_per_user
        active += 1
        max_active = max(max_active, active)
        per_user[ctx.user_id] = per_user.get(ctx.user_id, 0) + 1
        max_per_user = max(max_per_user, per_user[ctx.user_id])
        try:
            await gate.wait()
            return {"ok": True}
        finally:
            active -= 1
            per_user[ctx.user_id] -= 1

    async with get_session_factory()() as db:
        service = JobService(db)
        jobs = [
            await service.enqueue(user_id=user_a, job_type=job_type),
            await service.enqueue(user_id=user_a, job_type=job_type),
            await service.enqueue(user_id=user_b, job_type=job_type),
        ]
    settings = JobRuntimeSettings(
        poll_interval_seconds=0.02,
        lease_seconds=5,
        heartbeat_seconds=0.2,
        global_max_concurrency=2,
        user_max_concurrency=1,
        recovery_interval_seconds=0,
    )
    worker = DurableJobWorker(handlers={job_type: handler}, settings=settings)
    await worker.start()
    try:
        await wait_for(lambda: worker.active_count == 2)
        async with get_session_factory()() as db:
            running = await db.scalar(
                select(func.count()).select_from(Job).where(
                    Job.job_type == job_type, Job.status == "running"
                )
            )
            waiting = await db.scalar(
                select(func.count()).select_from(Job).where(
                    Job.job_type == job_type, Job.status == "pending"
                )
            )
        assert running == 2
        assert waiting == 1
        ids = [job.id for job in jobs]
        gate.set()
        await wait_for(lambda: all_succeeded(ids), timeout=10)
    finally:
        await worker.stop()
    assert max_active == 2
    assert max_per_user == 1


async def test_shared_model_limit_across_job_types() -> None:
    """Different job types using one model/role share the same cap."""

    gate = asyncio.Event()
    started: list[tuple[str, str | None]] = []

    async def handler(ctx: JobContext):
        started.append((ctx.job_type, ctx.payload.get("model_config_id")))
        await gate.wait()
        return {"ok": True}

    settings = JobRuntimeSettings(
        poll_interval_seconds=0.02,
        lease_seconds=5,
        heartbeat_seconds=0.2,
        global_max_concurrency=4,
        user_max_concurrency=4,
        model_max_concurrency=1,
        recovery_interval_seconds=0,
    )
    async with get_session_factory()() as db:
        service = JobService(db)
        jobs = [
            await service.enqueue(
                user_id=unique("user"),
                job_type="document_index",
                payload={"model_config_id": "shared-model"},
            ),
            await service.enqueue(
                user_id=unique("user"),
                job_type="memory_index",
                payload={"model_config_id": "shared-model"},
            ),
            await service.enqueue(
                user_id=unique("user"),
                job_type="image_parse",
                payload={"model_role": "vision"},
            ),
            await service.enqueue(
                user_id=unique("user"),
                job_type="document_parse",
                payload={"model_role": "vision"},
            ),
        ]
    worker = DurableJobWorker(
        handlers={
            "document_index": handler,
            "memory_index": handler,
            "image_parse": handler,
            "document_parse": handler,
        },
        settings=settings,
    )
    await worker.start()
    try:
        await wait_for(lambda: len(started) >= 2)
        # One shared-model job and one shared-role job may run; a second job
        # in either bucket must stay pending.
        assert len(started) == 2, started
        assert {entry[1] for entry in started} == {"shared-model", None}
        ids = [job.id for job in jobs]
        async with get_session_factory()() as db:
            running = await db.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.id.in_(ids), Job.status == "running")
            )
            pending = await db.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.id.in_(ids), Job.status == "pending")
            )
        assert running == 2
        assert pending == 2
        gate.set()
        await wait_for(lambda: all_succeeded(ids), timeout=10)
    finally:
        await worker.stop()


async def test_check_cancelled_requires_matching_lease_token() -> None:
    job_type = unique("probe_job")
    async with get_session_factory()() as db:
        service = JobService(db)
        job = await service.enqueue(user_id=unique("user"), job_type=job_type)
        claimed = await service.claim(worker_id="w", job_types=(job_type,))
    ctx = JobContext(
        job_id=job.id,
        user_id=job.user_id,
        job_type=job_type,
        resource_id=None,
        payload={},
        attempt=1,
        max_attempts=3,
        worker_id="w",
        lease_token=claimed.lease_token,
        session_factory=get_session_factory(),
    )
    assert await ctx.check_cancelled() is False

    async with get_session_factory()() as db:
        await db.execute(
            update(Job).where(Job.id == job.id).values(lease_token=new_id())
        )
        await db.commit()
    assert await ctx.check_cancelled() is True


async def test_duplicate_handler_registration_is_rejected() -> None:
    job_type = unique("probe_job")

    async def first(ctx: JobContext):
        return {}

    async def second(ctx: JobContext):
        return {}

    try:
        register_job_handler(job_type, first)
        register_job_handler(job_type, first)  # idempotent for the same function
        with pytest.raises(JobHandlerConfigurationError):
            register_job_handler(job_type, second)
    finally:
        clear_job_handlers()


async def test_worker_autostarts_with_application(client: AsyncClient) -> None:
    worker = get_job_worker()
    assert worker is not None
    assert worker.running
    assert {
        "document_parse",
        "image_parse",
        "document_index",
        "index_delete",
        "storage_cleanup",
        "memory_extract",
        "memory_index",
        "memory_consolidate",
        "storage_migrate",
    } <= registered_job_types()


async def test_repeated_lifespan_start_stop_leaves_no_worker_task() -> None:
    """New event loop each case must still start/stop the global worker."""

    for _ in range(3):
        async with LifespanManager(app):
            worker = get_job_worker()
            assert worker is not None
            assert worker.running
            await asyncio.sleep(0.05)
        assert get_job_worker() is None


# ----------------------------------------------------------------------------- API


async def _create_user(client: AsyncClient, admin: dict[str, str]) -> tuple[str, dict[str, str]]:
    username = f"job-user-{uuid.uuid4().hex[:10]}"
    response = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": "job-user-pass-123",
            "display_name": "Job User",
            "role_names": ["user"],
        },
    )
    assert response.status_code == 201, response.text
    login = await client.post(
        f"{API}/auth/login",
        json={"username": username, "password": "job-user-pass-123"},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return response.json()["id"], headers


async def _insert_job(user_id: str, *, status: str = "pending", payload=None) -> str:
    job_type = unique("probe_job")
    async with get_session_factory()() as db:
        job = await JobService(db).enqueue(
            user_id=user_id,
            job_type=job_type,
            resource_id="res-1",
            payload=payload or {"secret_value": "must-not-be-audited"},
            idempotency_key=unique("api"),
        )
        if status != "pending":
            await db.execute(update(Job).where(Job.id == job.id).values(status=status))
            await db.commit()
    return job.id


async def test_job_api_is_actor_scoped_and_admin_access_is_audited(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    user_id, user_headers = await _create_user(client, admin)
    job_id = await _insert_job(user_id)

    own = await client.get(f"{API}/jobs/{job_id}", headers=user_headers)
    assert own.status_code == 200, own.text
    assert own.json()["user_id"] == user_id

    listed = await client.get(f"{API}/jobs", headers=user_headers)
    assert listed.status_code == 200
    assert job_id in {item["id"] for item in listed.json()}

    # A superuser's normal surface is still actor-scoped.
    admin_other = await client.get(f"{API}/jobs/{job_id}", headers=admin)
    assert admin_other.status_code == 404
    admin_list = await client.get(f"{API}/jobs", headers=admin)
    assert admin_list.status_code == 200
    assert job_id not in {item["id"] for item in admin_list.json()}

    # A non-admin user cannot use the cross-user surface.
    forbidden = await client.get(
        f"{API}/admin/jobs/{job_id}?purpose=test", headers=user_headers
    )
    assert forbidden.status_code == 403

    # Admin reads require a purpose and are audited without payload content.
    missing_purpose = await client.get(f"{API}/admin/jobs/{job_id}", headers=admin)
    assert missing_purpose.status_code == 422
    admin_read = await client.get(
        f"{API}/admin/jobs/{job_id}?purpose=incident-review", headers=admin
    )
    assert admin_read.status_code == 200, admin_read.text
    assert admin_read.json()["user_id"] == user_id

    async with get_session_factory()() as db:
        audit = await db.scalar(
            select(AuditLog)
            .where(
                AuditLog.action == "job.admin.read",
                AuditLog.resource_id == job_id,
            )
            .order_by(AuditLog.created_at.desc())
        )
        assert audit is not None
        assert audit.actor_id is not None
        assert audit.details["purpose"] == "incident-review"
        assert audit.details["target_user"] == user_id
        assert "secret_value" not in str(audit.details)

    admin_listing = await client.get(
        f"{API}/admin/jobs?purpose=incident-review&user_id={user_id}", headers=admin
    )
    assert admin_listing.status_code == 200
    assert job_id in {item["id"] for item in admin_listing.json()}

    # Admin actions are separate and audited.
    cancel = await client.post(
        f"{API}/admin/jobs/{job_id}/cancel?purpose=incident-review", headers=admin
    )
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "cancelled"
    retry = await client.post(
        f"{API}/admin/jobs/{job_id}/retry?purpose=incident-review", headers=admin
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "pending"

    async with get_session_factory()() as db:
        actions = set(
            (
                await db.scalars(
                    select(AuditLog.action).where(AuditLog.resource_id == job_id)
                )
            ).all()
        )
    assert {"job.admin.read", "job.admin.cancel", "job.admin.retry"} <= actions


async def test_job_api_normal_cancel_retry_and_validation(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    user_id, user_headers = await _create_user(client, admin)
    job_id = await _insert_job(user_id)

    cancelled = await client.post(f"{API}/jobs/{job_id}/cancel", headers=user_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    retried = await client.post(f"{API}/jobs/{job_id}/retry", headers=user_headers)
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"
    assert retried.json()["attempts"] == 0

    invalid_status = await client.get(f"{API}/jobs?status=nope", headers=user_headers)
    assert invalid_status.status_code == 422

    stats = await client.get(f"{API}/jobs/stats", headers=user_headers)
    assert stats.status_code == 200
    assert stats.json()["total"] >= 1

    admin_stats = await client.get(
        f"{API}/admin/jobs/stats?purpose=capacity", headers=admin
    )
    assert admin_stats.status_code == 200
    assert "pending" in admin_stats.json()["by_status"]
