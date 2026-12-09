from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin

MEMORY_KINDS: frozenset[str] = frozenset({"fact", "preference", "goal", "profile"})
MEMORY_SCOPES: frozenset[str] = frozenset({"user", "workspace", "agent"})
MEMORY_STATUSES: frozenset[str] = frozenset(
    {"active", "archived", "conflicted", "deleted"}
)
MEMORY_SUBJECT_TYPES: frozenset[str] = frozenset(
    {"user", "project", "task", "agent", "unknown"}
)
MEMORY_INDEX_STATUSES: frozenset[str] = frozenset(
    {"pending", "indexed", "failed", "deleted"}
)
MEMORY_ACTIONS: frozenset[str] = frozenset(
    {"ADD", "UPDATE", "MERGE", "SKIP", "ARCHIVE", "CONFLICT", "DELETE", "IMPORT"}
)
MEMORY_SOURCE_TYPES: frozenset[str] = frozenset(
    {"message", "task_result", "document", "manual", "consolidation"}
)
CONSOLIDATION_STATUSES: frozenset[str] = frozenset(
    {"pending", "running", "succeeded", "failed", "cancelled"}
)


def scope_key_for(
    scope: str, workspace_id: str | None = None, agent_id: str | None = None
) -> str:
    """Stable per-scope dedupe namespace, so identical text can coexist per scope."""

    if scope == "user":
        return "user"
    if scope == "workspace":
        return f"workspace:{workspace_id or ''}"
    return f"agent:{agent_id or 'legacy'}"


def observation_scope_key(
    scope: str, workspace_id: str | None = None, agent_id: str | None = None
) -> str:
    """Dedupe namespace for new automatic writes.

    Empty agent ids must not create rows in the historical ``agent:legacy``
    bucket; unscoped observations use an explicit ``agent:unscoped`` namespace
    and stay only readable through the NULL-agent path.
    """

    if scope == "agent" and agent_id is None:
        return "agent:unscoped"
    return scope_key_for(scope, workspace_id, agent_id)


def _default_scope_key(context: Any) -> str:
    """Derive the dedupe namespace when callers omit ``scope_key``."""

    params = context.get_current_parameters()
    return scope_key_for(
        params.get("scope") or "agent",
        params.get("workspace_id"),
        params.get("agent_id"),
    )


# Kept in sync with the CHECK constraint in migration e4f5a6b7c8d9.
MEMORY_SCOPE_CHECK: str = (
    "(scope = 'user' AND agent_id IS NULL AND workspace_id IS NULL) OR "
    "(scope = 'workspace' AND workspace_id IS NOT NULL AND agent_id IS NULL) OR "
    "(scope = 'agent' AND workspace_id IS NULL)"
)


def normalize_content(value: str) -> str:
    """Collapse whitespace and cap the stored statement at 300 characters."""

    return " ".join(str(value or "").split())[:300]


def fingerprint_for(content: str) -> str:
    """Stable dedupe key: case-insensitive, whitespace-normalized content."""

    return hashlib.sha256(normalize_content(content).lower().encode("utf-8")).hexdigest()


def agent_scope(column: Any, agent_id: str | None):
    """Exact agent match; the legacy reader only sees NULL-agent rows."""

    return column.is_(None) if agent_id is None else column == agent_id


class UserMemory(UUIDMixin, TimestampMixin, Base):
    """Durable user facts/preferences, editable through the memory API."""

    __tablename__ = "user_memories"
    __table_args__ = (
        CheckConstraint(MEMORY_SCOPE_CHECK, name="ck_user_memory_scope"),
        Index(
            "uq_user_memory_scope_fingerprint",
            "user_id",
            "scope_key",
            "fingerprint",
            unique=True,
        ),
        Index("ix_user_memories_user_scope_agent", "user_id", "scope", "agent_id"),
        Index("ix_user_memories_user_scope_workspace", "user_id", "scope", "workspace_id"),
        Index("ix_user_memories_user_status", "user_id", "status"),
        Index("ix_user_memories_user_index_status", "user_id", "index_status"),
        Index(
            "ix_user_memories_subject",
            "user_id",
            "subject_type",
            "subject_key",
            "attribute_key",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    # NULL marks legacy rows written before memories were agent-scoped; they are
    # only visible through the legacy (agent_id=None) read path.
    agent_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    # Scope is one of MEMORY_SCOPES; scope_key is the dedupe namespace:
    # "user", "workspace:<id>", "agent:<id>" or "agent:legacy".
    scope: Mapped[str] = mapped_column(
        String(16), default="agent", server_default=text("'agent'"), nullable=False
    )
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_agent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default=text("'active'"), nullable=False
    )
    importance: Mapped[float] = mapped_column(
        Float, default=0.5, server_default=text("0.5"), nullable=False
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False
    )
    scope_key: Mapped[str] = mapped_column(
        String(64), default=_default_scope_key, nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), default="fact", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.6, nullable=False)

    # --- lifecycle metadata (§8) -------------------------------------
    # Stable subject/attribute keys keep facts about different projects from
    # being merged just because their wording is similar. Unknown subjects stay
    # NULL and are never force-merged.
    subject_type: Mapped[str] = mapped_column(
        String(24), default="user", server_default=text("'user'"), nullable=False
    )
    subject_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribute_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Content version is the fence index/consolidation jobs compare against.
    content_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False
    )
    observation_count: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False
    )
    index_status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'"), nullable=False
    )
    access_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    last_accessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    superseded_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MemoryVersion(UUIDMixin, Base):
    """Append-only history for every applied memory change (§11)."""

    __tablename__ = "memory_versions"
    __table_args__ = (
        UniqueConstraint("memory_id", "revision", name="uq_memory_version_revision"),
        Index("ix_memory_versions_memory_created", "memory_id", "created_at"),
    )

    memory_id: Mapped[str] = mapped_column(
        ForeignKey("user_memories.id", ondelete="CASCADE"), index=True, nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    importance: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    subject_type: Mapped[str] = mapped_column(String(24), nullable=False)
    subject_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attribute_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_type: Mapped[str] = mapped_column(
        String(16), default="user", nullable=False
    )
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class MemorySource(UUIDMixin, Base):
    """Verifiable provenance for a memory (message id, task result, document)."""

    __tablename__ = "memory_sources"
    __table_args__ = (
        UniqueConstraint(
            "memory_id", "source_type", "source_id", name="uq_memory_source_origin"
        ),
        Index("ix_memory_sources_memory", "memory_id"),
    )

    memory_id: Mapped[str] = mapped_column(
        ForeignKey("user_memories.id", ondelete="CASCADE"), index=True, nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class MemoryConsolidationRun(UUIDMixin, TimestampMixin, Base):
    """One real consolidation batch; the job handler executes pending runs."""

    __tablename__ = "memory_consolidation_runs"
    __table_args__ = (
        Index("ix_memory_consolidation_runs_user_status", "user_id", "status"),
    )

    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    trigger: Mapped[str] = mapped_column(
        String(16), default="manual", server_default=text("'manual'"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'"), nullable=False
    )
    scope: Mapped[str | None] = mapped_column(String(16), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    candidate_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    added: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    merged: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    updated: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    skipped: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    archived: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    conflicted: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MemoryDeletionFence(UUIDMixin, Base):
    """Minimal tombstone per deleted source message, without retained content.

    Old background extraction jobs carry the message ids they observed; if any
    of those ids was deleted, the job must not recreate a rephrased fact.
    """

    __tablename__ = "memory_deletion_fences"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "source_type", "source_id", name="uq_memory_deletion_fence"
        ),
        Index("ix_memory_deletion_fences_user", "user_id"),
    )

    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    source_type: Mapped[str] = mapped_column(
        String(16), default="message", server_default=text("'message'"), nullable=False
    )
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    memory_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class MemoryConsolidationAction(UUIDMixin, Base):
    """Audit trail for consolidation decisions; never holds memory content."""

    __tablename__ = "memory_consolidation_actions"
    __table_args__ = (
        Index("ix_memory_consolidation_actions_run", "run_id"),
    )

    run_id: Mapped[str] = mapped_column(
        ForeignKey("memory_consolidation_runs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    memory_id: Mapped[str] = mapped_column(
        ForeignKey("user_memories.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    before_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class UserMemorySettings(TimestampMixin, Base):
    """Per-user runtime switches for reading and writing long-term memory."""

    __tablename__ = "user_memory_settings"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    read_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    write_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    share_user: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    share_workspace: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )


__all__ = [
    "CONSOLIDATION_STATUSES",
    "MEMORY_ACTIONS",
    "MEMORY_INDEX_STATUSES",
    "MEMORY_KINDS",
    "MEMORY_SCOPE_CHECK",
    "MEMORY_SCOPES",
    "MEMORY_SOURCE_TYPES",
    "MEMORY_STATUSES",
    "MEMORY_SUBJECT_TYPES",
    "MemoryConsolidationAction",
    "MemoryConsolidationRun",
    "MemoryDeletionFence",
    "MemorySource",
    "MemoryVersion",
    "UserMemory",
    "UserMemorySettings",
    "agent_scope",
    "fingerprint_for",
    "normalize_content",
    "observation_scope_key",
    "scope_key_for",
]
