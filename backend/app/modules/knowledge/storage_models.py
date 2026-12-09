"""Storage metadata for original files and parsed Markdown.

Kept separate from ``knowledge.models`` so the wave that owns the unified job
table/model registry can import it without circular imports. ``Document`` and
``DocumentVersion`` remain authoritative for document/version identity; these
tables add per-user content addressing and the parsed rendition.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, UUIDMixin
from app.modules.knowledge.models import Document


def _utcnow() -> datetime:
    return datetime.now(UTC)


class UserStoredObject(UUIDMixin, Base):
    """One physical blob per (owner, sha256); shared by originals and artifacts."""

    __tablename__ = "user_stored_objects"
    __table_args__ = (
        UniqueConstraint("owner_id", "sha256", name="uq_user_stored_object_hash"),
        Index("ix_user_stored_objects_owner_size", "owner_id", "size"),
    )

    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    ref_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )


class KnowledgeOriginal(UUIDMixin, Base):
    """Original upload linked to its immutable per-user blob."""

    __tablename__ = "knowledge_originals"
    __table_args__ = (
        UniqueConstraint("document_id", "version", name="uq_knowledge_original_version"),
        Index("ix_knowledge_originals_object", "object_id"),
        Index("ix_knowledge_originals_owner_hash", "owner_id", "sha256"),
    )

    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    object_id: Mapped[str] = mapped_column(
        ForeignKey("user_stored_objects.id", ondelete="RESTRICT"), nullable=False
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="upload", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )


class KnowledgeParsedDocument(UUIDMixin, Base):
    """Parsed Markdown rendition for one document version.

    Old renditions are retained until a newer version is promoted, so a failed
    reparse never removes the currently usable text.
    """

    __tablename__ = "knowledge_parsed_documents"
    __table_args__ = (
        UniqueConstraint("document_id", "version", name="uq_knowledge_parsed_version"),
        Index("ix_knowledge_parsed_status", "status"),
    )

    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    original_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_originals.id", ondelete="SET NULL"), nullable=True
    )
    storage_key: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    parser: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), default="1", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    error_code: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    section_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    parse_metadata: Mapped[dict] = mapped_column("metadata", default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


@event.listens_for(Document, "before_delete")
def _release_original_refs(mapper, connection, target: Document) -> None:  # noqa: ANN001, ARG001
    """Decrement shared-blob refs when a document row is deleted.

    The knowledge service deletes a document without knowing about content
    addressing; this ORM hook keeps ``UserStoredObject.ref_count`` honest so a
    still-referenced artifact blob is never collected and an unreferenced one
    becomes eligible for ``storage_cleanup``.
    """

    connection.execute(
        UserStoredObject.__table__.update()
        .where(
            UserStoredObject.__table__.c.id.in_(
                KnowledgeOriginal.__table__.select()
                .with_only_columns(KnowledgeOriginal.__table__.c.object_id)
                .where(KnowledgeOriginal.__table__.c.document_id == target.id)
            )
        )
        .values(
            ref_count=func.max(
                0, UserStoredObject.__table__.c.ref_count - 1
            )
        )
    )


__all__ = ["KnowledgeOriginal", "KnowledgeParsedDocument", "UserStoredObject"]
