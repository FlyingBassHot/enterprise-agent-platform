from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FileRootPermission = Literal["read", "write"]
FileRootKind = Literal["shared", "personal"]


class UsableAgentOut(BaseModel):
    """An Agent the current user may enter a workspace for."""

    id: str
    name: str
    description: str
    status: str
    current_version: int
    published_at: datetime | None = None


class WorkspaceConversationCreate(BaseModel):
    title: str = ""
    root_id: str | None = None
    workspace_path: str = ""


class WorkspaceConversationBranch(BaseModel):
    message_id: str | None = None
    title: str | None = None


class FileRootAccessOut(BaseModel):
    id: str
    name: str
    description: str
    permission: FileRootPermission
    kind: FileRootKind = "shared"


class FileRootEntryOut(BaseModel):
    name: str
    path: str
    type: Literal["file", "directory"]
    size: int
    modified_at: datetime | None = None


class FileRootCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    # Administrators may create a root inside another user's workspace.
    owner_id: str | None = None


class FileRootFromPathCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(default="", max_length=120)
    owner_id: str | None = None


class DirectoryEntryOut(BaseModel):
    name: str
    path: str


class DirectoryListingOut(BaseModel):
    path: str
    name: str
    parent: str | None = None
    roots: list[str] = Field(default_factory=list)
    entries: list[DirectoryEntryOut] = Field(default_factory=list)


class FileRootOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    owner_id: str
    kind: FileRootKind = "shared"
    created_at: datetime
    updated_at: datetime


class FileRootGrantCreate(BaseModel):
    agent_id: str
    permission: FileRootPermission = "read"


class FileRootGrantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    root_id: str
    permission: FileRootPermission
    agent_name: str = ""
    created_at: datetime
    updated_at: datetime


__all__ = [
    "DirectoryEntryOut",
    "DirectoryListingOut",
    "FileRootAccessOut",
    "FileRootCreate",
    "FileRootEntryOut",
    "FileRootFromPathCreate",
    "FileRootGrantCreate",
    "FileRootGrantOut",
    "FileRootKind",
    "FileRootOut",
    "FileRootPermission",
    "UsableAgentOut",
    "WorkspaceConversationBranch",
    "WorkspaceConversationCreate",
]
