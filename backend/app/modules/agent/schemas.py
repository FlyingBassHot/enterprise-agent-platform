from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AgentModelBinding(BaseModel):
    config_id: str
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    # max_tokens is a model parameter (model_configs.params.max_tokens), not
    # part of the immutable Agent identity.  Runtime resolves it per call.
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    thinking_level: Literal["auto", "off", "low", "medium", "high", "max"] = "auto"
    thinking_budget_tokens: int | None = Field(default=None, ge=256, le=131072)


class PromptBinding(BaseModel):
    prompt_id: str
    version_id: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)


class VerificationSettings(BaseModel):
    enabled: bool = True
    require_plan_completion: bool = True
    require_citations: bool = False
    max_retries: int = Field(default=1, ge=0, le=2)


class ExecutionSettings(BaseModel):
    mode: Literal["agent", "workflow", "hybrid"] = "agent"
    workflow_id: str | None = None
    strategy: Literal["direct", "plan_build"] = "direct"
    plan_max_steps: int = Field(default=3, ge=1, le=20)
    plan_token_budget: int | None = Field(default=20000, ge=0)
    build_token_budget: int | None = Field(default=None, ge=0)
    max_iterations: int = Field(default=12, ge=1, le=200)
    timeout_seconds: int = Field(default=600, ge=1, le=86400)
    approval_risk_levels: list[Literal["low", "medium", "high", "critical"]] = Field(
        default_factory=lambda: ["high", "critical"]
    )
    verification: VerificationSettings = Field(default_factory=VerificationSettings)
    # Optional per-agent cap; the platform setting is an upper bound.
    token_budget: int | None = Field(default=None, ge=0)
    streaming: bool = True


class PermissionSettings(BaseModel):
    required_permissions: list[str] = Field(default_factory=list)
    allowed_roles: list[str] = Field(default_factory=list)


class RetrievalSettings(BaseModel):
    enabled: bool = True
    top_k: int = Field(default=5, ge=1, le=20)


class AgentConfig(BaseModel):
    # Legacy agents may pin a model. New agents leave this unset and the
    # user selects a model per conversation.
    model: AgentModelBinding | None = None
    prompt: PromptBinding
    tools: list[str] = Field(default_factory=list)
    knowledge_base_ids: list[str] = Field(default_factory=list)
    skill_names: list[str] = Field(default_factory=list)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)
    permissions: PermissionSettings = Field(default_factory=PermissionSettings)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tools", "knowledge_base_ids", "skill_names")
    @classmethod
    def _unique_bindings(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class AgentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    display_name: str = Field(default="", max_length=120)
    avatar: str = Field(default="", max_length=255)
    config: AgentConfig


class AgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = None
    display_name: str | None = Field(default=None, max_length=120)
    avatar: str | None = Field(default=None, max_length=255)
    config: AgentConfig | None = None


class AgentLimits(BaseModel):
    max_concurrency: int = Field(default=4, ge=1, le=64)
    max_queue_size: int = Field(default=20, ge=0, le=1000)


class AgentPublishOptions(BaseModel):
    """Optional publish-time body; omitted fields keep their stored values."""

    visibility: Literal["all", "selected"] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=64)
    max_queue_size: int | None = Field(default=None, ge=0, le=1000)


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    display_name: str = ""
    avatar: str = ""
    status: str
    owner_id: str
    visibility: str = "all"
    max_concurrency: int = 4
    max_queue_size: int = 20
    draft_config: AgentConfig
    current_version_id: str | None = None
    current_version: int | None = None
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AvailableAgentOut(BaseModel):
    """Published agent visible to the current user, without runtime config."""

    id: str
    display_name: str
    name: str
    description: str
    avatar: str
    status: str
    max_concurrency: int
    max_queue_size: int
    published_at: datetime | None = None
    current_version: int | None = None


class AgentAccessOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    user_id: str
    granted_by: str | None = None
    created_at: datetime


class AgentVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    version: int
    config: dict[str, Any]
    snapshot: dict[str, Any]
    status: str
    published_by: str | None = None
    published_at: datetime | None = None
    created_at: datetime


class AgentValidationResult(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AgentSkillPreview(BaseModel):
    name: str
    version: int | None = None
    declared_version: str | None = None
    available: bool = False


class AgentSystemPreview(BaseModel):
    """Read-only composition preview of the system message for a draft agent."""

    agent_id: str
    preview_kind: Literal["composition"] = "composition"
    notice: str
    kernel_version: str
    kernel_prompt: str
    prompt_available: bool
    prompt_error: str | None = None
    prompt_id: str | None = None
    prompt_version_id: str | None = None
    prompt_version: int | None = None
    system_prompt: str = ""
    task_prompt: str = ""
    tool_instructions: str = ""
    skills: list[AgentSkillPreview] = Field(default_factory=list)
    compiled_preview: str
