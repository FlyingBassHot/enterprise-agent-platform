from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MemoryScope = Literal["user", "workspace", "agent"]


class MemoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    content: str
    confidence: float
    conversation_id: str | None
    updated_at: datetime
    scope: MemoryScope
    workspace_id: str | None = None
    agent_id: str | None = None
    source_agent_id: str | None = None
    source_session_id: str | None = None
    status: str
    importance: float
    summary: str | None = None
    revision: int
    created_at: datetime


class MemoryCreate(BaseModel):
    content: str = Field(min_length=3, max_length=300)
    kind: str = "fact"
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    agent_id: str | None = None
    conversation_id: str | None = None
    scope: MemoryScope | None = None
    workspace_id: str | None = None
    confirm_scope: bool = False


class MemoryUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=3, max_length=300)
    kind: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    scope: MemoryScope | None = None
    workspace_id: str | None = None
    agent_id: str | None = None
    confirm_scope: bool = False
    expected_revision: int | None = Field(default=None, ge=1)


class MemoryDetailOut(MemoryOut):
    """Superset used by `/memories/{id}` without changing list responses."""

    subject_type: str = "user"
    subject_key: str | None = None
    attribute_key: str | None = None
    content_version: int = 1
    observation_count: int = 1
    index_status: str = "pending"
    access_count: int = 0
    last_accessed_at: datetime | None = None
    expires_at: datetime | None = None
    superseded_by: str | None = None
    deleted_at: datetime | None = None


class MemoryVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    memory_id: str
    revision: int
    content: str
    kind: str
    status: str
    confidence: float
    importance: float
    subject_type: str
    subject_key: str | None = None
    attribute_key: str | None = None
    action: str
    actor_type: str
    actor_id: str | None = None
    source_id: str | None = None
    created_at: datetime


class MemorySourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    memory_id: str
    revision: int
    source_type: str
    source_id: str
    conversation_id: str | None = None
    message_id: str | None = None
    excerpt: str | None = None
    verified: bool
    created_at: datetime


class MemoryResolveRequest(BaseModel):
    resolution: str = Field(pattern="^(accept|reject|keep|discard|merge)$")
    supersedes: str | None = None
    merged_content: str | None = Field(default=None, min_length=3, max_length=300)


class MemoryConsolidateRequest(BaseModel):
    scope: MemoryScope | None = None
    agent_id: str | None = None
    workspace_id: str | None = None


class MemoryConsolidationRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    trigger: str
    status: str
    scope: str | None = None
    agent_id: str | None = None
    workspace_id: str | None = None
    candidate_count: int
    added: int
    merged: int
    updated: int
    skipped: int
    archived: int
    conflicted: int
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MemoryConsolidationActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    memory_id: str
    action: str
    before_revision: int | None = None
    after_revision: int | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class MemorySettingsOut(BaseModel):
    read_enabled: bool
    write_enabled: bool
    share_user: bool = False
    share_workspace: bool = False
    updated_at: datetime | None = None


class MemorySettingsUpdate(BaseModel):
    read_enabled: bool | None = None
    write_enabled: bool | None = None
    share_user: bool | None = None
    share_workspace: bool | None = None


class MemoryStats(BaseModel):
    total: int
    by_kind: dict[str, int]
    by_scope: dict[str, int]
    last_updated_at: datetime | None
    read_enabled: bool
    write_enabled: bool
    share_user: bool
    share_workspace: bool


class AdminMemoryStats(BaseModel):
    users: int
    total_memories: int
    by_kind: dict[str, int]
    by_scope: dict[str, int]
    disabled_read: int
    disabled_write: int


class AdminMemoryUser(BaseModel):
    user_id: str
    username: str | None = None
    display_name: str | None = None
    total: int
    by_kind: dict[str, int]
    by_scope: dict[str, int]
    updated_at: datetime | None = None


__all__ = [
    "AdminMemoryStats",
    "AdminMemoryUser",
    "MemoryConsolidateRequest",
    "MemoryConsolidationActionOut",
    "MemoryConsolidationRunOut",
    "MemoryCreate",
    "MemoryDetailOut",
    "MemoryOut",
    "MemoryResolveRequest",
    "MemoryScope",
    "MemorySettingsOut",
    "MemorySettingsUpdate",
    "MemorySourceOut",
    "MemoryStats",
    "MemoryUpdate",
    "MemoryVersionOut",
]
