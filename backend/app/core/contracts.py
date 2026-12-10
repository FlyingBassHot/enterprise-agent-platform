"""Cross-module contracts.

Modules must depend on these DTOs/protocols instead of importing each other's
ORM models. Protocols are implemented structurally by the owning services.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Chat / model
# ---------------------------------------------------------------------------


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)

    @property
    def arguments_json(self) -> str:
        import json

        return json.dumps(self.arguments, ensure_ascii=False, default=str)


class ChatImage(BaseModel):
    """One image attached to a chat message for native vision models.

    ``url`` is normally a bounded ``data:`` URI built by the runtime from an
    artifact the executing user is allowed to read. It is intentially kept on
    an object that is never persisted in graph state or event payloads.
    """

    url: str
    mime_type: str = ""
    artifact_id: str | None = None
    filename: str = ""
    size: int = 0
    # True means ``url`` is Fernet ciphertext while the message sits in a
    # LangGraph checkpoint. Runtime decrypts it only for the provider call.
    encrypted: bool = False


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    # Native image parts. Empty for every existing string-only message, so
    # providers keep emitting the historic string content unchanged.
    images: list[ChatImage] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None

    def _content_blocks(self) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        if self.content:
            blocks.append({"type": "text", "text": self.content})
        for image in self.images:
            if image.encrypted:
                raise ValueError("encrypted image must be decrypted before provider use")
            blocks.append({"type": "image_url", "image_url": {"url": image.url}})
        return blocks

    def to_provider(self) -> dict[str, Any]:
        if self.images:
            data: dict[str, Any] = {"role": self.role, "content": self._content_blocks()}
        else:
            data = {"role": self.role, "content": self.content or ""}
        if self.tool_calls:
            data["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments_json,
                    },
                }
                for call in self.tool_calls
            ]
            if not self.images:
                data["content"] = self.content or None
        if self.tool_call_id:
            data["tool_call_id"] = self.tool_call_id
        if self.name:
            data["name"] = self.name
        return data


class ToolSpec(BaseModel):
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)

    def to_provider(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatResult(BaseModel):
    message: ChatMessage
    finish_reason: str = "stop"
    usage: Usage = Field(default_factory=Usage)
    # Provider reasoning captured from non-streaming responses. Kept out of
    # ``message.content`` so it can never be mistaken for an assistant answer.
    reasoning: str = ""


class ModelStreamEvent(BaseModel):
    """Granular output of a streaming completion.

    kind=delta      -> content chunk
    kind=tool_call  -> a complete tool call (providers may emit at the end)
    kind=done       -> finish_reason + usage
    """

    kind: Literal["delta", "thinking", "tool_call", "done"]
    content: str = ""
    tool_call: ToolCall | None = None
    finish_reason: str = "stop"
    usage: Usage = Field(default_factory=Usage)


class ModelConfigResolver(BaseModel):
    """Resolved runtime model settings (secrets never cross this boundary)."""

    config_id: str | None = None
    provider_type: str = "mock"
    provider_name: str = "mock"
    model: str = "mock-agent"
    base_url: str | None = None
    supports_tools: bool = True
    supports_streaming: bool = True
    supports_vision: bool = False
    vision_formats: list[str] = Field(
        default_factory=lambda: ["png", "jpeg", "webp", "gif"]
    )
    supports_reasoning: bool = False
    reasoning_efforts: list[str] = Field(default_factory=list)
    reasoning_field: str = "reasoning_content"
    thinking_format: str = "none"
    thinking_budget_field: str = ""
    temperature: float = 0.2
    max_tokens: int = 8192
    context_window: int | None = None
    reserve_tokens: int | None = None
    top_p: float = 1.0
    extra: dict[str, Any] = Field(default_factory=dict)


class ModelGateway(Protocol):
    async def chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> ChatResult: ...

    def stream_chat(
        self,
        *,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolSpec] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        execution_id: str | None = None,
    ) -> AsyncIterator[ModelStreamEvent]: ...

    async def health(self, model_config_id: str) -> tuple[bool, str]: ...

    async def resolve(self, model_config_id: str | None) -> ModelConfigResolver: ...


# ---------------------------------------------------------------------------
# Identity / permission
# ---------------------------------------------------------------------------


class UserContext(BaseModel):
    user_id: str
    username: str
    display_name: str = ""
    is_superuser: bool = False
    # Exactly one of "admin" or "user"; kept as a list for consumers that
    # still read the role collection.
    roles: list[str] = Field(default_factory=list)
    permissions: set[str] = Field(default_factory=set)
    role: Literal["admin", "user"] = "user"
    storage_quota_bytes: int | None = None
    department_id: str | None = None
    tenant_id: str = "default"

    def has(self, permission: str) -> bool:
        return permission in self.permissions or "*" in self.permissions


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class AgentModelSettings(BaseModel):
    config_id: str | None = None
    temperature: float = 0.2
    # Kept out of the Agent snapshot; the model config owns max_tokens.
    top_p: float = 1.0
    # auto keeps provider/default behavior (and phase defaults only for
    # plan_build); explicit levels apply to Build/Verify.
    thinking_level: str = "auto"
    thinking_budget_tokens: int | None = None


class AgentSnapshot(BaseModel):
    """Immutable published configuration used by the runtime."""

    agent_id: str
    agent_name: str
    version_id: str
    version: int
    owner_id: str
    mode: str = "agent"
    # direct preserves the pre-phase loop; plan_build uses a read-only Plan
    # phase before the normal Build loop and verifier.
    strategy: str = "direct"
    plan_max_steps: int = 3
    model: AgentModelSettings = Field(default_factory=AgentModelSettings)
    system_prompt: str = "You are a helpful enterprise assistant."
    task_prompt: str = ""
    tool_instructions: str = ""
    prompt_variables: dict[str, str] = Field(default_factory=dict)
    tool_names: list[str] = Field(default_factory=list)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    skill_names: list[str] = Field(default_factory=list)
    # name -> immutable skill version id pinned at publish time. Legacy
    # snapshots omit this map and fall back to the skill's active version.
    skill_versions: dict[str, str] = Field(default_factory=dict)
    knowledge_base_ids: list[str] = Field(default_factory=list)
    retrieval_top_k: int = 5
    retrieval_enabled: bool = True
    max_iterations: int = 12
    timeout_seconds: int = 600
    approval_risk_levels: list[str] = Field(default_factory=lambda: ["high", "critical"])
    verification_enabled: bool = True
    verification_require_plan_completion: bool = True
    verification_require_citations: bool = False
    verification_max_retries: int = 1
    token_budget: int | None = None
    # OpenCode-style default: no fixed execution-wide token cap. Existing
    # snapshots without this field are treated as automatic, so legacy
    # platform defaults do not silently stop long but healthy runs.
    token_budget_auto: bool = True
    workflow_id: str | None = None
    workflow_version_id: str | None = None
    required_permissions: list[str] = Field(default_factory=list)
    allowed_roles: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentLoader(Protocol):
    async def load_published(self, agent_id: str) -> AgentSnapshot: ...


def apply_model_override(
    snapshot: AgentSnapshot, model_config_id: object
) -> AgentSnapshot:
    """Return a runtime copy with this execution's model binding applied.

    The published AgentVersion snapshot is immutable; only the in-memory copy
    handed to the runtime (and capabilities resolved for that execution) uses
    the per-execution model selection.
    """

    if not isinstance(model_config_id, str) or not model_config_id:
        return snapshot
    if snapshot.model.config_id == model_config_id:
        return snapshot
    model = snapshot.model.model_copy(update={"config_id": model_config_id})
    return snapshot.model_copy(update={"model": model})


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


class ToolDescriptor(BaseModel):
    name: str
    # Human-facing label (usually Chinese). ``name`` stays the machine identifier
    # that the model emits in tool calls, so it is never translated.
    display_name: str = ""
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    version: str = "1"
    source_type: str = "native"
    risk_level: str = "low"
    timeout_seconds: int = 60
    permission_scope: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    enabled: bool = True
    sensitive_fields: list[str] = Field(default_factory=list)

    def to_spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, input_schema=self.input_schema)


class ToolInvocation(BaseModel):
    execution_id: str | None = None
    tool_call_id: str | None = None
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    user_id: str
    agent_id: str | None = None
    approved: bool = False


class ToolContext(BaseModel):
    """Passed to native tool handlers; no ORM objects cross this boundary."""

    user: UserContext
    tool_name: str
    execution_id: str | None = None
    agent_id: str | None = None
    tool_call_id: str | None = None
    workspace_path: str | None = None
    workspace_writable: bool = False
    workspace_id: str | None = None
    workspace_personal: bool = False
    workspace_owner_id: str | None = None


class ArtifactInfo(BaseModel):
    id: str
    filename: str
    content_type: str
    size: int
    storage_key: str
    owner_id: str
    created_at: str | None = None



class ToolExecutionResult(BaseModel):
    ok: bool
    status: str = "success"
    output: Any = None
    error: str | None = None
    duration_ms: int = 0
    masked_arguments: dict[str, Any] = Field(default_factory=dict)
    replayed: bool = False


class ToolGateway(Protocol):
    async def describe(
        self, names: Sequence[str], user: UserContext
    ) -> list[ToolDescriptor]: ...

    async def execute(
        self, invocation: ToolInvocation, user: UserContext
    ) -> ToolExecutionResult: ...


class VerificationIssue(BaseModel):
    code: str
    message: str
    step_ids: list[str] = Field(default_factory=list)


class VerificationOutcome(BaseModel):
    """Deterministic verdict on a completion claim."""

    status: Literal["passed", "failed"]
    issues: list[VerificationIssue] = Field(default_factory=list)
    next_action: Literal[
        "complete", "retry", "replan", "request_input", "request_approval", "fail"
    ] = "complete"


class EnvironmentResource(BaseModel):
    id: str
    name: str
    kind: str = "artifact"
    content_type: str = ""
    size: int = 0
    access: str = "read"


class EnvironmentDescriptor(BaseModel):
    """What the agent works with, declared before the first model call."""

    kind: str
    environment_id: str
    label: str = ""
    resources: list[EnvironmentResource] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)


class EnvironmentGateway(Protocol):
    async def open(
        self, *, execution_id: str, user: UserContext
    ) -> EnvironmentDescriptor: ...

    async def close(self, environment_id: str) -> None: ...


class VerifierGateway(Protocol):
    async def verify(
        self,
        *,
        execution_id: str,
        snapshot: AgentSnapshot,
        plan: Sequence[dict[str, str]],
        output_text: str,
        citations: Sequence[dict[str, Any]],
    ) -> VerificationOutcome: ...


class TaskGateway(Protocol):
    """Task-scoped plan state that outlives a single execution."""

    async def steps_for_execution(self, execution_id: str) -> list[dict[str, str]]: ...

    async def apply_plan(
        self, execution_id: str, plan: Sequence[dict[str, str]]
    ) -> None: ...


# ---------------------------------------------------------------------------
# Knowledge / skills
# ---------------------------------------------------------------------------


class RetrievalChunk(BaseModel):
    chunk_id: str
    document_id: str
    document_title: str
    knowledge_base_id: str
    content: str
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeGateway(Protocol):
    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int = 5,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]: ...


class SkillContext(BaseModel):
    name: str
    version: str
    instructions: str
    required_tools: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    skill_id: str = ""
    version_id: str = ""
    description: str = ""
    scope_id: str = "public"
    # L1 metadata only; full content is loaded in L2.
    tags: list[str] = Field(default_factory=list)
    reference_files: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0


class SkillGateway(Protocol):
    async def resolve_for_agent(
        self,
        skill_names: Sequence[str],
        user: UserContext,
        *,
        agent_id: str | None = None,
        pinned: dict[str, str] | None = None,
        query: str | None = None,
    ) -> list[SkillContext]: ...


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


class ExecutionSpec(BaseModel):
    agent_id: str
    user_id: str
    input_text: str
    conversation_id: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionHandle(BaseModel):
    execution_id: str
    conversation_id: str
    status: str


class RuntimeEngine(Protocol):
    async def start(self, spec: ExecutionSpec, user: UserContext) -> ExecutionHandle: ...

    async def resume(self, execution_id: str, user: UserContext) -> ExecutionHandle: ...

    async def cancel(self, execution_id: str, user: UserContext) -> None: ...


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------


class WorkflowInvocation(BaseModel):
    workflow_id: str
    workflow_version: int
    execution_id: str
    user_id: str
    input: dict[str, Any] = Field(default_factory=dict)
    agent_id: str | None = None


class WorkflowGateway(Protocol):
    async def run(self, invocation: WorkflowInvocation) -> dict[str, Any]: ...
