from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin

GENERATION_STATUSES: frozenset[str] = frozenset(
    {"building", "active", "retired", "failed", "rolled_back"}
)
RETRIEVAL_KINDS: frozenset[str] = frozenset({"knowledge", "memory"})
RETRIEVAL_MODES: frozenset[str] = frozenset({"vector", "keyword", "hybrid", "fallback"})


class IndexGeneration(UUIDMixin, TimestampMixin, Base):
    """One physical vector collection generation for a logical collection alias.

    Query traffic always resolves the active generation first and pins its
    ``index_version``; a rebuild writes into a separate physical collection and
    only becomes visible when the alias is switched atomically. The previous
    generation is retained (``retired``) so rollback is a metadata + alias
    operation, not a re-embedding run.
    """

    __tablename__ = "index_generations"
    __table_args__ = (
        UniqueConstraint(
            "collection", "generation", name="uq_index_generation_collection_generation"
        ),
        Index("ix_index_generations_collection_status", "collection", "status"),
        # At most one active generation per logical collection (SQLite + PG
        # partial unique indexes); the CAS updates rely on this invariant.
        Index(
            "uq_index_generations_active_collection",
            "collection",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    collection: Mapped[str] = mapped_column(String(64), nullable=False)
    generation: Mapped[str] = mapped_column(String(64), nullable=False)
    physical_collection: Mapped[str] = mapped_column(
        String(160), unique=True, nullable=False
    )
    provider: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    dimension: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    index_version: Mapped[str] = mapped_column(String(64), default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="building", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


class RetrievalMetric(TimestampMixin, Base):
    """Best-effort observability row; never participates in authorization."""

    __tablename__ = "retrieval_metrics"
    __table_args__ = (
        Index("ix_retrieval_metrics_created_kind", "created_at", "kind"),
        Index("ix_retrieval_metrics_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    query_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    query_chars: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), default="hybrid", nullable=False)
    degraded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    candidate_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    result_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    generation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


__all__ = [
    "GENERATION_STATUSES",
    "IndexGeneration",
    "RETRIEVAL_KINDS",
    "RETRIEVAL_MODES",
    "RetrievalMetric",
]
