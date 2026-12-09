from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user, require_superuser
from app.core.contracts import UserContext
from app.core.exceptions import ValidationError
from app.core.logging import request_id_var
from app.infrastructure.database.session import get_db
from app.modules.audit_log.service import AuditService
from app.modules.jobs.schemas import JobOut, JobStatsOut
from app.modules.jobs.service import JobService

router = APIRouter(prefix="/jobs", tags=["jobs"])
admin_router = APIRouter(prefix="/admin/jobs", tags=["admin-jobs"])


@router.get("", response_model=list[JobOut])
async def list_jobs(
    status: str | None = Query(default=None),
    job_type: str | None = Query(default=None, max_length=48),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Only the authenticated actor's jobs; admins use ``/admin/jobs``."""

    return await JobService(db).list_own(
        actor=actor,
        status=status,
        job_type=job_type,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=JobStatsOut)
async def job_stats(
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await JobService(db).stats_own(actor=actor)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(
    job_id: str,
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await JobService(db).require_own(job_id, actor)


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: str,
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await JobService(db).cancel_own(job_id, actor=actor)


@router.post("/{job_id}/retry", response_model=JobOut)
async def retry_job(
    job_id: str,
    actor: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await JobService(db).retry_own(job_id, actor=actor)


# ---------------------------------------------------------------------------
# Cross-user administration: separate, superuser-only and audited.
# Audit details intentionally omit payload/result bodies.
# ---------------------------------------------------------------------------


def _purpose(value: str) -> str:
    reason = value.strip()
    if not reason:
        raise ValidationError("purpose is required for admin job access")
    return reason


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@admin_router.get("", response_model=list[JobOut])
async def admin_list_jobs(
    request: Request,
    purpose: str = Query(default=""),
    user_id: str | None = Query(default=None, max_length=36),
    status: str | None = Query(default=None),
    job_type: str | None = Query(default=None, max_length=48),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    reason = _purpose(purpose)
    jobs = await JobService(db).admin_list(
        user_id=user_id,
        status=status,
        job_type=job_type,
        limit=limit,
        offset=offset,
    )
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="job.admin.read",
        resource_type="job",
        resource_id=user_id or "all",
        details={
            "purpose": reason,
            "user_id": user_id,
            "status": status,
            "job_type": job_type,
            "returned": len(jobs),
        },
        ip_address=_client_ip(request),
        request_id=request_id_var.get(),
    )
    return jobs


@admin_router.get("/stats", response_model=JobStatsOut)
async def admin_job_stats(
    request: Request,
    purpose: str = Query(default=""),
    user_id: str | None = Query(default=None, max_length=36),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    reason = _purpose(purpose)
    stats = await JobService(db).admin_stats(user_id=user_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="job.admin.stats",
        resource_type="job",
        resource_id=user_id or "all",
        details={"purpose": reason, "user_id": user_id},
        ip_address=_client_ip(request),
        request_id=request_id_var.get(),
    )
    return stats


@admin_router.get("/{job_id}", response_model=JobOut)
async def admin_get_job(
    job_id: str,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    reason = _purpose(purpose)
    job = await JobService(db).admin_get(job_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="job.admin.read",
        resource_type="job",
        resource_id=job.id,
        details={
            "purpose": reason,
            "target_user": job.user_id,
            "job_type": job.job_type,
            "status": job.status,
        },
        ip_address=_client_ip(request),
        request_id=request_id_var.get(),
    )
    return job


@admin_router.post("/{job_id}/cancel", response_model=JobOut)
async def admin_cancel_job(
    job_id: str,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    reason = _purpose(purpose)
    job = await JobService(db).admin_cancel(job_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="job.admin.cancel",
        resource_type="job",
        resource_id=job.id,
        details={
            "purpose": reason,
            "target_user": job.user_id,
            "job_type": job.job_type,
            "status": job.status,
        },
        ip_address=_client_ip(request),
        request_id=request_id_var.get(),
    )
    return job


@admin_router.post("/{job_id}/retry", response_model=JobOut)
async def admin_retry_job(
    job_id: str,
    request: Request,
    purpose: str = Query(default=""),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
):
    reason = _purpose(purpose)
    job = await JobService(db).admin_retry(job_id)
    await AuditService(db).record(
        actor_id=user.user_id,
        actor_username=user.username,
        action="job.admin.retry",
        resource_type="job",
        resource_id=job.id,
        details={
            "purpose": reason,
            "target_user": job.user_id,
            "job_type": job.job_type,
            "status": job.status,
        },
        ip_address=_client_ip(request),
        request_id=request_id_var.get(),
    )
    return job


__all__ = ["admin_router", "router"]
