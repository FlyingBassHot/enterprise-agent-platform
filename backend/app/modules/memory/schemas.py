from __future__ import annotations

from datetime import datetime
from typing import Literal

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
    "MemoryCreate",
    "MemoryOut",
    "MemoryScope",
    "MemorySettingsOut",
    "MemorySettingsUpdate",
    "MemoryStats",
    "MemoryUpdate",
]
