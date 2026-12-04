from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SkillDependencyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    ref: str


class SkillOut(BaseModel):
    id: str
    name: str
    display_name: str
    description: str
    version: str
    current_version: int
    enabled: bool
    source: str = "imported"
    scope_id: str = "public"
    content_hash: str = ""
    source_path: str = ""
    source_ref: str = ""
    package_path: str = ""
    status: str = "installed"
    review_status: str = "pending"
    source_meta: dict[str, Any] = Field(default_factory=dict)
    version_id: str = ""
    required_tools: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class SkillDetailOut(SkillOut):
    instructions: str = ""
    dependencies: list[SkillDependencyOut] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)


class SkillVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    skill_id: str
    version: int
    content: str
    snapshot: dict[str, Any] = Field(default_factory=dict)
    content_hash: str = ""
    package_path: str = ""
    source_ref: str = ""
    status: str = "installed"
    created_by: str | None = None
    created_at: datetime


class SkillIndexOut(BaseModel):
    id: str
    name: str
    description: str
    version: str
    current_version: int
    enabled: bool
    source: str
    scope_id: str
    tags: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    score: float = 0.0


class SkillPreviewRequest(BaseModel):
    source: str
    select: list[str] | None = None
    scope_id: str = "public"


class SkillPreviewOut(BaseModel):
    name: str
    declared_version: str
    description: str
    content_hash: str
    files: int
    origin: str
    conflict: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SkillInstallRequest(BaseModel):
    source: str | None = None
    job_id: str | None = None
    candidate_ids: list[str] = Field(default_factory=list)
    scope_id: str = "public"
    enable: bool | None = None
    bind_agents: list[str] = Field(default_factory=list)
    select: list[str] | None = None


class SkillSourceRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    command: str | None = None
    source_type: str | None = Field(default=None, alias="sourceType")
    repository: str | None = None
    url: str | None = None
    ref: str | None = None
    subpath: str | None = None
    selected_skills: list[str] = Field(default_factory=list, alias="selectedSkills")


class SkillSourceOut(BaseModel):
    source_type: str
    repository: str = ""
    ref: str | None = None
    subpath: str | None = None
    selected_skills: list[str] = Field(default_factory=list)
    origin: str = ""
    command: str | None = None


class SkillCandidateOut(BaseModel):
    id: str
    name: str
    description: str = ""
    declared_version: str = ""
    relative_path: str = ""
    content_hash: str
    files: list[str] = Field(default_factory=list)
    scripts: list[str] = Field(default_factory=list)
    dependencies: dict[str, Any] = Field(default_factory=dict)
    risks: list[dict[str, str]] = Field(default_factory=list)
    risk_level: str = "low"
    conflict: dict[str, Any] | None = None


class SkillJobOut(BaseModel):
    id: str
    status: str
    source_type: str
    source: dict[str, Any] = Field(default_factory=dict)
    repository: str = ""
    ref: str | None = None
    commit_sha: str = ""
    subpath: str = ""
    candidates: list[SkillCandidateOut] = Field(default_factory=list)
    result: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    created_at: datetime
    updated_at: datetime


class SkillEnabledRequest(BaseModel):
    enabled: bool


class SkillDisplayNameRequest(BaseModel):
    display_name: str


class SkillRollbackRequest(BaseModel):
    version: int


class SkillBindRequest(BaseModel):
    agent_id: str
    version: int | str | None = None
    enabled: bool = True


class SkillBindingOut(BaseModel):
    id: str
    agent_id: str
    skill_id: str
    skill_name: str
    version_id: str | None = None
    version: int | None = None
    declared_version: str = ""
    enabled: bool
    bound_by: str | None = None
    created_at: datetime


class SkillReferenceOut(BaseModel):
    skill: str
    version: int
    path: str
    content: str
    content_type: str = "text/plain"
