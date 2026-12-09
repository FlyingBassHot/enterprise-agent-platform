"""Public data types of the unified context engine."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.core.context.tokenizer import count_tokens


class ContextItem(BaseModel):
    """A candidate context fragment produced by a retriever or the runtime."""

    id: str
    source: str
    content: str
    token_count: int = 0
    priority: int = 0
    relevance: float = 0.0
    pinned: bool = False
    reference_id: str | None = None
    scope: str | None = None
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fill_token_count(self) -> ContextItem:
        if self.token_count <= 0:
            self.token_count = count_tokens(self.content)
        return self


class ModelProfile(BaseModel):
    """Provider-side capabilities of the model that will receive the context."""

    model: str = "unknown"
    context_window: int = 32768
    max_output_tokens: int = 8192
    # 0 means "use safety_margin"; resolved runtime profiles set this explicitly.
    reserve_tokens: int = 0
    safety_margin: int = 2048
    input_target: int | None = None


class BudgetReport(BaseModel):
    """Budget accounting for one model call.

    ``allocated`` is the post-dedupe candidate demand per source, ``injected``
    is what was actually placed, and ``dropped == allocated - injected``.
    ``items`` carries per-candidate statistics only; never content.
    """

    model: str = "unknown"
    context_window: int = 0
    reserved_output: int = 0
    reserve_tokens: int = 0
    safety_margin: int = 0
    hard_input_limit: int = 0
    input_target: int = 0
    mandatory_tokens: int = 0
    protocol_overhead: int = 0
    remaining: int = 0
    allocated: dict[str, int] = Field(default_factory=dict)
    injected: dict[str, int] = Field(default_factory=dict)
    dropped: dict[str, int] = Field(default_factory=dict)
    candidate_items: int = 0
    injected_items: int = 0
    compressed_before_tokens: int = 0
    compressed_after_tokens: int = 0
    retrieval_latency_ms: float = 0.0
    cache_hit: bool = False
    # Retrieval diagnostics: counts and stable reasons only. Never queries or
    # document text, because the inspector keeps these reports in memory.
    retrieval_attempts: int = 0
    retrieval_cache_hits: int = 0
    retrieval_extra_calls: int = 0
    retrieval_degraded: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)


class ContextRequest(BaseModel):
    """Everything a model call may need, before budget allocation."""

    model: ModelProfile
    mandatory_messages: list[dict[str, Any]]
    candidates: list[ContextItem] = Field(default_factory=list)
    tools: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    source_soft_limits: dict[str, int] | None = None
    execution_id: str | None = None


class ContextBundle(BaseModel):
    """The assembled, budget-compliant payload for one model call."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    items: list[ContextItem] = Field(default_factory=list)
    report: BudgetReport
