from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    Index,
    Integer,
    String,
    Text,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base, TimestampMixin, UUIDMixin

MEMORY_KINDS: frozenset[str] = frozenset({"fact", "preference", "goal", "profile"})
MEMORY_SCOPES: frozenset[str] = frozenset({"user", "workspace", "agent"})
MEMORY_STATUSES: frozenset[str] = frozenset({"active", "deleted"})


def scope_key_for(
    scope: str, workspace_id: str | None = None, agent_id: str | None = None
) -> str:
    """Stable per-scope dedupe namespace, so identical text can coexist per scope."""

    if scope == "user":
        return "user"
    if scope == "workspace":
        return f"workspace:{workspace_id or ''}"
    return f"agent:{agent_id or 'legacy'}"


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
        Index(
            "ix_user_memories_user_scope_workspace",
            "user_id",
            "scope",
            "workspace_id",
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
    "MEMORY_KINDS",
    "MEMORY_SCOPE_CHECK",
    "MEMORY_SCOPES",
    "UserMemory",
    "UserMemorySettings",
    "agent_scope",
    "fingerprint_for",
    "normalize_content",
]
