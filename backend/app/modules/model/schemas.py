from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.model.models import RoleName


class ProviderCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    # ``local`` speaks the OpenAI wire protocol but targets a self-hosted
    # vLLM / Ollama / LM Studio endpoint that usually needs no API key.
    provider_type: Literal["mock", "openai_compatible", "local"]
    base_url: str | None = None
    api_key: str | None = None
    enabled: bool = True
    description: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _strip_url(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @model_validator(mode="after")
    def _require_base_url(self) -> ProviderCreate:
        if self.provider_type != "mock" and not (self.base_url or "").strip():
            raise ValueError(
                "openai_compatible 和 local 类型服务商必须填写 base_url"
            )
        return self


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    base_url: str | None = None
    api_key: str | None = None
    enabled: bool | None = None
    description: str | None = None
    extra: dict[str, Any] | None = None


class ProviderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    provider_type: str
    base_url: str | None
    enabled: bool
    description: str
    has_api_key: bool = False
    masked_api_key: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ProviderProbeIn(BaseModel):
    """Probe a saved provider or the values currently typed in the form."""

    provider_id: str | None = None
    provider_type: Literal["mock", "openai_compatible", "local"] | None = None
    base_url: str | None = None
    api_key: str | None = None
    timeout: float = Field(default=5.0, ge=1.0, le=30.0)

    @field_validator("base_url")
    @classmethod
    def _strip_url(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value


class ProviderModelOut(BaseModel):
    id: str
    owned_by: str = ""


class ProviderProbeOut(BaseModel):
    ok: bool = False
    message: str = ""
    latency_ms: int = 0
    context_window: int | None = None
    models: list[ProviderModelOut] = Field(default_factory=list)


class ModelParams(BaseModel):
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=8192, ge=1, le=131072)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)


class ModelCapabilities(BaseModel):
    supports_tools: bool = True
    supports_streaming: bool = True
    # Native image input. Off by default so existing configs keep their
    # text/tool behaviour and never receive an unexpected image block.
    supports_vision: bool = False
    vision_formats: list[str] = Field(
        default_factory=lambda: ["png", "jpeg", "webp", "gif"]
    )
    supports_json: bool = True
    context_window: int = Field(default=32768, ge=1024, le=10_000_000)
    max_output_tokens: int | None = Field(default=None, ge=1, le=131072)
    # OpenCode-style auto budget: fit the request output to the context window.
    # Existing configs default to auto so legacy fixed limits do not silently
    # cap every call.
    auto_output_limit: bool = True
    supports_reasoning: bool = False
    reasoning_efforts: list[Literal["default", "low", "medium", "high", "max"]] = Field(
        default_factory=list
    )
    reasoning_field: str = Field(default="reasoning_content", min_length=1, max_length=64)
    thinking_format: Literal[
        "none", "reasoning_content", "think_tags", "anthropic_thinking"
    ] = "none"
    # Optional top-level request field for providers that accept a token
    # budget (for example ``thinking_budget``). Empty means never send one.
    thinking_budget_field: str = Field(default="", max_length=64)
    reserve_tokens: int = Field(default=16384, ge=0, le=1_000_000)

    @field_validator("vision_formats")
    @classmethod
    def _normalize_vision_formats(cls, value: list[str]) -> list[str]:
        allowed = {"png", "jpeg", "webp", "gif"}
        normalized: list[str] = []
        for item in value:
            fmt = str(item).strip().lower().lstrip(".")
            if fmt == "jpg":
                fmt = "jpeg"
            if fmt not in allowed:
                raise ValueError(f"不支持的视觉格式：{item!r}")
            if fmt not in normalized:
                normalized.append(fmt)
        return normalized

    @field_validator("thinking_budget_field")
    @classmethod
    def _safe_budget_field(cls, value: str) -> str:
        if not value:
            return value
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", value):
            raise ValueError("thinking_budget_field 必须是安全的键名")
        reserved = {
            "model",
            "messages",
            "temperature",
            "max_tokens",
            "top_p",
            "stream",
            "stream_options",
            "tools",
            "tool_choice",
        }
        if value in reserved:
            raise ValueError("thinking_budget_field 不能覆盖核心字段")
        return value

    @model_validator(mode="after")
    def _validate_output_budget(self) -> ModelCapabilities:
        if (
            self.max_output_tokens is not None
            and self.max_output_tokens >= self.context_window
        ):
            raise ValueError("max_output_tokens 必须小于 context_window")
        return self


def _normalize_roles(value: list[RoleName] | None) -> list[RoleName] | None:
    if value is None:
        return None
    normalized: list[RoleName] = []
    for role in value:
        if role not in normalized:
            normalized.append(role)
    if not normalized:
        raise ValueError("roles 至少需要包含一个模型类别")
    return normalized


class ModelConfigCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    display_name: str = ""
    provider_id: str
    model_name: str = Field(min_length=1, max_length=200)
    params: ModelParams = Field(default_factory=ModelParams)
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    # Categories this config may serve. Defaults to chat for API compatibility;
    # the admin UI always sends the explicit selection.
    roles: list[RoleName] = Field(default_factory=lambda: ["chat"], min_length=1)
    enabled: bool = True
    is_default: bool = False
    description: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    # Known Qwen/DeepSeek names are filled from the built-in catalog unless
    # the caller explicitly turns it off for an advanced override.
    apply_catalog: bool = True

    @field_validator("roles")
    @classmethod
    def _roles_valid(cls, value: list[RoleName]) -> list[RoleName]:
        normalized = _normalize_roles(value)
        assert normalized is not None
        return normalized


class ModelConfigUpdate(BaseModel):
    display_name: str | None = None
    provider_id: str | None = None
    model_name: str | None = None
    params: ModelParams | None = None
    capabilities: ModelCapabilities | None = None
    roles: list[RoleName] | None = None
    enabled: bool | None = None
    is_default: bool | None = None
    description: str | None = None
    extra: dict[str, Any] | None = None
    apply_catalog: bool | None = None

    @field_validator("roles")
    @classmethod
    def _roles_valid(cls, value: list[RoleName] | None) -> list[RoleName] | None:
        return _normalize_roles(value)


class CatalogEntryOut(BaseModel):
    id: str
    label: str
    source: Literal["catalog"] = "catalog"
    context_window: int
    max_tokens: int
    reserve_tokens: int
    supports_tools: bool
    supports_streaming: bool
    supports_json: bool
    supports_reasoning: bool
    supports_vision: bool
    reasoning_field: str
    thinking_format: str


class ModelProbeOut(BaseModel):
    ok: bool = False
    message: str = ""
    context_window: int | None = None
    latency_ms: int = 0


class ModelCatalogLookupOut(BaseModel):
    model_name: str
    entry: CatalogEntryOut | None = None
    probe: ModelProbeOut | None = None


class ModelConfigOut(BaseModel):
    id: str
    name: str
    display_name: str
    provider_id: str
    provider_name: str
    provider_type: str
    model_name: str
    params: ModelParams
    capabilities: ModelCapabilities
    roles: list[RoleName]
    enabled: bool
    is_default: bool
    description: str
    extra: dict[str, Any] = Field(default_factory=dict)
    catalog: CatalogEntryOut | None = None
    created_at: datetime


class ModelHealthOut(BaseModel):
    ok: bool
    message: str
    latency_ms: int = 0


class AvailableModelOut(BaseModel):
    """A user-selectable model without provider secrets or admin metadata."""

    id: str
    name: str
    display_name: str
    provider_type: str
    provider_name: str = ""
    model_name: str
    is_default: bool = False
    description: str = ""


class ModelRoleUpdate(BaseModel):
    """Bind one RAG role to an existing model config (admin only)."""

    config_id: str | None = None
    enabled: bool = True
    embedding_dimensions: int | None = Field(default=None, ge=1, le=65536)
    max_input_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    batch_size: int | None = Field(default=None, ge=1, le=4096)


class ModelRoleOut(BaseModel):
    role: str
    label: str
    enabled: bool
    optional: bool
    available: bool
    direct_config_id: str | None = None
    config_id: str | None = None
    inherited_from: str | None = None
    config_name: str = ""
    provider_name: str = ""
    provider_type: str = ""
    model_name: str = ""
    supports_vision: bool = False
    embedding_dimensions: int | None = None
    max_input_tokens: int | None = None
    batch_size: int | None = None
    issues: list[str] = Field(default_factory=list)


class ModelRoleProbeOut(BaseModel):
    role: str
    ok: bool = False
    message: str = ""
    latency_ms: int = 0
    config_id: str | None = None
    config_name: str = ""
    provider_type: str = ""
    model_name: str = ""
    inherited_from: str | None = None
    optional: bool = False
    dimension: int | None = None
