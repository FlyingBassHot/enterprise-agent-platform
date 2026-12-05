from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin

KIND_FILE = "file"
KIND_DIR = "dir"


class FileMetadata(UUIDMixin, TimestampMixin, Base):
    """Stable identity for one file or directory inside a personal space.

    ``virtual_path`` is relative to the owner's data root and never contains an
    absolute server path.  ``parent_id`` keeps the on-disk tree addressable by
    ID so renaming or moving does not change directory identities.
    """

    __tablename__ = "file_metadata"
    __table_args__ = (
        UniqueConstraint("owner_id", "virtual_path", name="uq_file_metadata_owner_path"),
    )

    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("file_metadata.id", ondelete="CASCADE"), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    virtual_path: Mapped[str] = mapped_column(String(4096), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), default=KIND_FILE, nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class DirectoryPermission(UUIDMixin, TimestampMixin, Base):
    """ACL grant on one existing directory owned by ``owner_id``."""

    __tablename__ = "directory_permissions"
    __table_args__ = (
        UniqueConstraint(
            "directory_id", "grantee_id", name="uq_directory_permission_grantee"
        ),
    )

    directory_id: Mapped[str] = mapped_column(
        ForeignKey("file_metadata.id", ondelete="CASCADE"), index=True, nullable=False
    )
    owner_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    grantee_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    allow: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    deny: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    inherit: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


__all__ = ["KIND_DIR", "KIND_FILE", "DirectoryPermission", "FileMetadata"]
