from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

AccessScope = Literal["public", "department", "private"]
KnowledgeBaseStatus = Literal["active", "disabled"]
DocumentStatus = Literal[
    "pending", "parsing", "indexing", "processing", "ready", "failed", "deleted"
]
VersionKind = Literal["original", "edited"]
VersionStatus = Literal["pending", "processing", "ready", "failed", "superseded"]


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    department_id: str | None = None
    access_scope: AccessScope = "private"
    status: KnowledgeBaseStatus = "active"
    embedding_model: str | None = Field(default=None, max_length=120)
    chunk_size: int | None = Field(default=None, ge=100, le=8000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=4000)

    @model_validator(mode="after")
    def _check_overlap(self) -> KnowledgeBaseCreate:
        if (
            self.chunk_size is not None
            and self.chunk_overlap is not None
            and self.chunk_overlap >= self.chunk_size
        ):
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    department_id: str | None = None
    access_scope: AccessScope | None = None
    status: KnowledgeBaseStatus | None = None
    embedding_model: str | None = Field(default=None, max_length=120)
    chunk_size: int | None = Field(default=None, ge=100, le=8000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=4000)


class KnowledgeBaseOut(BaseModel):
    id: str
    name: str
    description: str
    owner_id: str
    tenant_id: str
    department_id: str | None
    access_scope: AccessScope
    status: KnowledgeBaseStatus
    is_personal: bool = False
    embedding_model: str
    chunk_size: int
    chunk_overlap: int
    document_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentOut(BaseModel):
    id: str
    knowledge_base_id: str
    owner_id: str
    department_id: str | None
    tenant_id: str
    filename: str
    content_type: str
    size: int
    status: DocumentStatus
    version: int
    ready_version: int = 0
    pending_version: int | None = None
    pending_status: str | None = None
    error: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    access_scope: AccessScope
    parser_version: str = ""
    source: str = "upload"
    index_status: str = ""
    tags: list[str] = Field(default_factory=list)
    preview_available: bool = False
    original_available: bool = True
    chunk_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentVersionOut(BaseModel):
    id: str
    document_id: str
    version: int
    kind: VersionKind = "original"
    status: VersionStatus = "ready"
    size: int
    checksum: str
    created_by: str | None
    created_at: datetime


class DocumentPreviewOut(BaseModel):
    document_id: str
    version: int
    markdown: str
    text: str
    sections: list[dict[str, Any]] = Field(default_factory=list)
    parser_version: str = ""
    original_available: bool = True
    warnings: list[str] = Field(default_factory=list)


class DocumentRevisionIn(BaseModel):
    content_markdown: str = Field(min_length=1, max_length=2_000_000)
    expected_version: int | None = Field(default=None, ge=1)


class ChunkOut(BaseModel):
    id: str
    document_id: str
    knowledge_base_id: str
    version: int
    chunk_index: int
    content: str
    char_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=50)
    metadata_filter: dict[str, Any] | None = None


class PersonalSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=50)


class SearchHit(BaseModel):
    chunk_id: str
    document_id: str
    document_title: str
    knowledge_base_id: str
    content: str
    score: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    query: str
    knowledge_base_ids: list[str]
    results: list[SearchHit] = Field(default_factory=list)


class UserKnowledgeSettingsOut(BaseModel):
    user_id: str
    auto_ingest_attachments: bool = False
    auto_ingest_scope: str = "personal"
    search_top_k: int = 5
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UserKnowledgeSettingsUpdate(BaseModel):
    auto_ingest_attachments: bool | None = None
    auto_ingest_scope: Literal["personal"] | None = None
    search_top_k: int | None = Field(default=None, ge=1, le=50)


class BindingValidationOut(BaseModel):
    knowledge_bases: list[KnowledgeBaseOut] = Field(default_factory=list)


# ------------------------------------------------------------------ admin views


class AdminKnowledgeStatsOut(BaseModel):
    users: int = 0
    knowledge_bases: int = 0
    personal_bases: int = 0
    documents: int = 0
    ready_documents: int = 0
    failed_documents: int = 0
    chunks: int = 0
    bytes: int = 0


class AdminKnowledgeUserOut(BaseModel):
    user_id: str
    username: str
    display_name: str
    personal_base_id: str | None = None
    documents: int = 0
    chunks: int = 0
    bytes: int = 0


class AdminKnowledgeUserPage(BaseModel):
    items: list[AdminKnowledgeUserOut] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class DocumentPage(BaseModel):
    items: list[DocumentOut] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class ChunkPage(BaseModel):
    items: list[ChunkOut] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
