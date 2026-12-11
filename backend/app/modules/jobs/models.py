from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin
from app.modules.jobs.constants import JOB_STATUSES


def _now() -> datetime:
    return datetime.now(UTC)


class Job(UUIDMixin, TimestampMixin, Base):
    """One durable unit of background work.

    ``user_id`` is the owning user; the empty string is reserved for
    administrator/system jobs and is never returned to non-admin callers.

    ``idempotency_key`` is optional and unique per user (SQLite permits many
    NULLs).  Enqueueing the same key again returns the existing row, which
    makes the table usable as a transactional outbox: write the job in the
    same transaction as the business change.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_jobs_user_idempotency"),
        CheckConstraint(
            "status IN ('pending', 'running', 'retry_waiting', 'succeeded', 'failed', 'cancelled')",
            name="ck_jobs_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_jobs_attempts"),
        CheckConstraint("max_attempts >= 1", name="ck_jobs_max_attempts"),
        Index("ix_jobs_status_available", "status", "available_at"),
        Index("ix_jobs_user_status", "user_id", "status"),
        Index("ix_jobs_type_status", "job_type", "status"),
        Index("ix_jobs_status_lease", "status", "lease_until"),
    )

    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    job_type: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", index=True, nullable=False
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    worker_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_code: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    error_message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"Job(id={self.id!r}, type={self.job_type!r}, status={self.status!r})"


__all__ = ["JOB_STATUSES", "Job"]
