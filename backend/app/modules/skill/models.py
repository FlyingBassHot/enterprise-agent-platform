from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin

SKILL_SOURCES = ("builtin", "imported", "learned")
SKILL_STATUSES = ("installed", "staged", "retired")


class Skill(UUIDMixin, TimestampMixin, Base):
    """A skill registered in the platform-level repository.

    Files live under ``<skill_root>/<source>/<scope_id>/<skill_id>/v<version>/``.
    The database row is metadata only; ``package_path`` points at the active
    immutable version directory relative to the managed root.
    """

    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("scope_id", "name", name="uq_skill_scope_name"),)

    name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    # Optional human-facing label; empty means "use ``name``".
    display_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="imported", nullable=False)
    scope_id: Mapped[str] = mapped_column(String(64), default="public", index=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # Display-only origin (legacy path or installer source) kept for operators.
    source_path: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    source_ref: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    package_path: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="installed", nullable=False)
    review_status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    # Structured import provenance: sourceType/repository/ref/commitSha/subpath.
    source_meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    required_tools: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    required_permissions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    inputs: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    outputs: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # ``metadata`` is reserved on declarative classes, so the attribute is named
    # ``metadata_json`` while the database column keeps the documented name.
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )


class SkillVersion(UUIDMixin, Base):
    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "version", name="uq_skill_version"),)

    skill_id: Mapped[str] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    package_path: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    source_ref: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="installed", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SkillDependency(UUIDMixin, Base):
    __tablename__ = "skill_dependencies"
    __table_args__ = (
        UniqueConstraint("skill_id", "kind", "ref", name="uq_skill_dependency"),
    )

    skill_id: Mapped[str] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # tool | permission | skill
    ref: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentSkillBinding(UUIDMixin, TimestampMixin, Base):
    """Authorization edge between an Agent and a skill version.

    Published Agents pin ``version_id``; ``None`` means "follow the skill's
    active version" for legacy bindings created before pinning existed.
    """

    __tablename__ = "agent_skill_bindings"
    __table_args__ = (
        UniqueConstraint("agent_id", "skill_id", name="uq_agent_skill_binding"),
    )

    agent_id: Mapped[str] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    skill_id: Mapped[str] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_id: Mapped[str | None] = mapped_column(
        ForeignKey("skill_versions.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    bound_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class SkillInstallEvent(UUIDMixin, Base):
    """Append-only audit trail for install/update/rollback/bind operations."""

    __tablename__ = "skill_install_events"

    skill_id: Mapped[str | None] = mapped_column(
        ForeignKey("skills.id", ondelete="SET NULL"), index=True, nullable=True
    )
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    source_ref: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SkillImportJob(UUIDMixin, TimestampMixin, Base):
    """Background import job: resolve → fetch → scan → preview → install."""

    __tablename__ = "skill_import_jobs"

    actor_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True, nullable=False)
    repository: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    commit_sha: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    subpath: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    staging_path: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
