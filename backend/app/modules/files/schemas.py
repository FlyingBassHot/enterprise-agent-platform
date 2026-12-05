from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DIRECTORY_PERMISSIONS = frozenset({"READ", "WRITE", "CREATE", "DELETE", "DOWNLOAD"})
FileKind = Literal["file", "dir"]


class FileEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    parent_id: str | None = None
    name: str
    path: str
    kind: FileKind
    size: int
    created_at: datetime
    updated_at: datetime


class FileListingOut(BaseModel):
    owner_id: str
    path: str
    name: str
    entries: list[FileEntryOut] = Field(default_factory=list)


class DirectoryCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    owner_id: str | None = None


class FileMove(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    new_path: str = Field(min_length=1, max_length=4096)
    owner_id: str | None = None


class StorageQuotaOut(BaseModel):
    owner_id: str
    used_bytes: int
    limit_bytes: int
    remaining_bytes: int
    file_bytes: int
    artifact_bytes: int


class DirectoryPermissionIn(BaseModel):
    grantee_id: str = Field(min_length=1, max_length=64)
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    inherit: bool = True

    @field_validator("allow", "deny")
    @classmethod
    def _normalize_permissions(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            code = str(value).strip().upper()
            if code not in DIRECTORY_PERMISSIONS:
                raise ValueError(f"Unknown permission: {value}")
            if code not in normalized:
                normalized.append(code)
        return normalized

    @field_validator("deny")
    @classmethod
    def _validate_disjoint(cls, deny: list[str], info) -> list[str]:
        allow = info.data.get("allow", [])
        overlap = set(allow).intersection(deny)
        if overlap:
            raise ValueError(
                "Permissions cannot be both allowed and denied: "
                + ", ".join(sorted(overlap))
            )
        return deny


class DirectoryPermissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    directory_id: str
    owner_id: str
    grantee_id: str
    allow: list[str]
    deny: list[str]
    inherit: bool
    created_at: datetime
    updated_at: datetime


class AuthorizedDirectoryOut(BaseModel):
    directory_id: str
    owner_id: str
    path: str
    name: str
    allow: list[str]
    deny: list[str]
    inherit: bool
    permissions: list[str]
    created_at: datetime


__all__ = [
    "DIRECTORY_PERMISSIONS",
    "AuthorizedDirectoryOut",
    "DirectoryCreate",
    "DirectoryPermissionIn",
    "DirectoryPermissionOut",
    "FileEntryOut",
    "FileKind",
    "FileListingOut",
    "FileMove",
    "StorageQuotaOut",
]
