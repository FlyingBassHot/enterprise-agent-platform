from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Conversations / messages
# ---------------------------------------------------------------------------


class ConversationCreate(BaseModel):
    agent_id: str
    root_id: str | None = None
    title: str = ""
    workspace_path: str = ""


class ConversationOut(_ORMModel):
    id: str
    agent_id: str
    user_id: str
    root_id: str | None = None
    title: str
    workspace_path: str = ""
    parent_conversation_id: str | None = None
    branch_from_message_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ConversationBranchOut(ConversationOut):
    """A newly created branch conversation plus its copied history size."""

    copied_message_count: int


class MessageOut(_ORMModel):
    id: str
    conversation_id: str
    role: str
    content: str
    tool_calls: list[Any] | None = None
    execution_id: str | None = None
    created_at: datetime


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


class TaskStepOut(_ORMModel):
    id: str
    step_key: str
    position: int
    title: str
    status: str
    result: str | None = None
    verified: bool | None = None


class TaskOut(_ORMModel):
    id: str
    agent_id: str
    user_id: str
    conversation_id: str | None = None
    goal: str
    constraints: dict[str, Any] = Field(default_factory=dict)
    success_criteria: list[Any] = Field(default_factory=list)
    status: str
    created_at: datetime
    updated_at: datetime


class TaskDetailOut(TaskOut):
    steps: list[TaskStepOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Executions
# ---------------------------------------------------------------------------


class ExecutionCreate(BaseModel):
    agent_id: str | None = None
    workflow_id: str | None = None
    # Optional per-execution model binding. Only agent-mode executions accept
    # it: the published AgentVersion snapshot stays immutable, so the override
    # is persisted on the execution and applied to a runtime copy only.
    # Workflow and hybrid executions resolve models per node and are rejected.
    model_config_id: str | None = None
    root_id: str | None = None
    input: str = ""
    conversation_id: str | None = None
    # Continue an existing task instead of creating a fresh one.
    task_id: str | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    variables: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _require_target(self) -> ExecutionCreate:
        if not self.agent_id and not self.workflow_id:
            raise ValueError("agent_id 或 workflow_id 不能为空")
        return self


class ExecutionOut(_ORMModel):
    id: str
    task_id: str | None = None
    agent_id: str
    agent_version_id: str
    agent_version: int
    workflow_id: str | None = None
    workflow_version_id: str | None = None
    user_id: str
    conversation_id: str | None
    mode: str
    status: str
    input_text: str
    output_text: str | None = None
    error: str | None = None
    trace_id: str | None = None
    token_usage: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ExecutionEventOut(_ORMModel):
    seq: int
    execution_id: str
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class CompactionEntryOut(_ORMModel):
    id: str
    execution_id: str
    summary: str
    first_kept_entry_id: str | None = None
    boundary_index: int
    tokens_before: int
    tokens_after: int
    usage: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class LLMCallOut(_ORMModel):
    id: str
    execution_id: str
    model_config_id: str | None = None
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    status: str
    error: str | None = None
    created_at: datetime


class ApprovalOut(_ORMModel):
    id: str
    execution_id: str
    kind: str
    tool_call_id: str | None = None
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    status: str
    requested_at: datetime
    resolved_at: datetime | None = None
    resolved_by: str | None = None
    comment: str | None = None


class ExecutionDetailOut(ExecutionOut):
    steps: list[TaskStepOut] = Field(default_factory=list)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    output_payload: dict[str, Any] | None = None
    events_count: int = 0
    approvals: list[ApprovalOut] = Field(default_factory=list)
    llm_calls: list[LLMCallOut] = Field(default_factory=list)


class ResumeExecutionRequest(BaseModel):
    """Optional extra budget for resuming an exhausted execution."""

    extra_iterations: int | None = Field(default=None, ge=1, le=100)
    extra_tokens: int | None = Field(default=None, ge=1, le=50_000_000)


class ApprovalDecision(BaseModel):
    comment: str = ""


class CancelResult(BaseModel):
    execution_id: str
    status: str


class AgentMetricsOut(BaseModel):
    """Live capacity plus historical performance for one agent.

    Averages and success_rate stay ``None`` until there is real data; they are
    never filled with placeholder values.
    """

    agent_id: str
    online: bool
    running: int
    queued: int
    max_concurrency: int
    max_queue_size: int
    utilization: float
    avg_first_token_latency_ms: float | None = None
    avg_response_time_ms: float | None = None
    success_rate: float | None = None
    sampled_at: datetime


class ExecutionQueueOut(BaseModel):
    status: str
    position: int | None = None


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


class ArtifactVersionCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4_000_000)


class ArtifactIngestRequest(BaseModel):
    knowledge_base_id: str | None = None


class ArtifactOut(_ORMModel):
    id: str
    filename: str
    content_type: str
    size: int
    storage_key: str
    owner_id: str
    conversation_id: str | None = None
    format: str = ""
    status: str = "ready"
    version: int = 1
    execution_id: str | None = None
    message_id: str | None = None
    checksum: str | None = None
    error: str | None = None
    mime_type: str = ""
    preview_url: str = ""
    download_url: str = ""
    ingestion_status: str = ""
    knowledge_document_id: str | None = None
    knowledge_base_id: str | None = None
    ingestion_error: str = ""
    # "generated" for tool-generated artifacts, "uploaded" for user attachments.
    origin: str = "uploaded"
    created_at: datetime


__all__ = [
    "AgentMetricsOut",
    "ApprovalDecision",
    "ApprovalOut",
    "ArtifactIngestRequest",
    "ArtifactOut",
    "CancelResult",
    "ConversationBranchOut",
    "ConversationCreate",
    "ConversationOut",
    "ExecutionCreate",
    "ExecutionDetailOut",
    "ExecutionEventOut",
    "ExecutionOut",
    "ExecutionQueueOut",
    "LLMCallOut",
    "MessageOut",
    "ResumeExecutionRequest",
    "TaskDetailOut",
    "TaskOut",
    "TaskStepOut",
]
