"""Link between a chat attachment and its personal-knowledge document.

Kept separate from ``execution.models`` so job/registry work can import it
without touching the large execution model module. One artifact maps to at most
one knowledge document; repeated ingest requests are idempotent.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, UUIDMixin


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ArtifactIngestion(UUIDMixin, Base):
    __tablename__ = "artifact_ingestions"
    __table_args__ = (
        Index("ix_artifact_ingestions_status", "status"),
        Index("ix_artifact_ingestions_document", "document_id"),
    )

    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("artifacts.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    knowledge_base_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default="CURRENT_TIMESTAMP", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default="CURRENT_TIMESTAMP",
        nullable=False,
    )


__all__ = ["ArtifactIngestion"]
