"""LangGraph wiring for frozen workflow definitions.

The graph is rebuilt for every run so node functions can close over the user
context, gateways and execution sink.  Durable state (including approval
interrupts) lives in the checkpointer, keyed by ``thread_id=execution_id``.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict

from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.core.config import get_settings
from app.core.context import ContextEngine, ContextRequest
from app.core.context.registry import get_context_inspector
from app.core.contracts import (
    AgentLoader,
    AgentSnapshot,
    ChatMessage,
    KnowledgeGateway,
    ModelGateway,
    SkillGateway,
    ToolGateway,
    ToolInvocation,
    UserContext,
)
from app.modules.runtime.context import (
    ExecutionSink,
    LLMCallRecord,
    accumulate_usage,
    build_system_prompt,
    enforce_token_budget,
    mask_arguments,
    model_profile_from_resolver,
    to_chat_messages,
    truncate_tool_output,
)
from app.modules.runtime.file_guard import GuardedToolGateway
from app.modules.runtime.retrieval import resolve_knowledge_scope
from app.modules.workflow.schemas import WorkflowNode, WorkflowSnapshot

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

from app.core.policy import PolicyEffect, decide_tool_approval
from app.modules.workflow.deep_research import (
    DEFAULT_FOLLOWUP_QUERIES,
    DEFAULT_MAX_QUERIES,
    DEFAULT_MAX_ROUNDS,
    DEFAULT_MAX_SOURCE_CHARS,
    DEFAULT_MAX_SOURCES,
    DEFAULT_RESULTS_PER_QUERY,
    FETCH_TOOL,
    MAX_FOLLOWUP_QUERIES,
    MAX_QUERIES,
    MAX_ROUNDS,
    MAX_SOURCES,
    MIN_FOLLOWUP_QUERIES,
    MIN_QUERIES,
    MIN_ROUNDS,
    SEARCH_TOOL,
    citation_check,
    citation_payload,
    citation_retry_messages,
    format_report,
    gap_analysis_messages,
    merge_candidates,
    normalize_search_results,
    parse_gap_plan,
    parse_query_plan,
    planning_messages,
    research_tool_call_id,
    select_prefetch_candidates,
    select_quality_sources,
    sources_from_entries,
    synthesis_messages,
)

_TEMPLATE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}")
_OUTPUT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_CONDITION_RE = re.compile(
    r"^\s*(?P<neg>not\s+)?"
    r"(?P<field>[A-Za-z_][A-Za-z0-9_.-]*)"
    r"\s*(?P<op>==|!=|>=|<=|>|<|contains)\s*"
    r"(?P<literal>.+?)\s*$"
)
_MISSING = object()


class WorkflowState(TypedDict, total=False):
    execution_id: str
    variables: dict[str, Any]
    steps: list[dict[str, Any]]
    usage: dict[str, int]
    final_output: str | None
    error: str | None
    last_condition: bool | None
    citations: list[dict[str, Any]]
    node_outputs: dict[str, Any]
    node_payloads: dict[str, dict[str, Any]]
    last_step_output: Any
    file_versions: dict[str, str]


@dataclass(slots=True)
class _Outcome:
    output: Any = None
    variables: dict[str, Any] | None = None
    usage: dict[str, int] | None = None
    citations: list[dict[str, Any]] | None = None
    last_condition: bool | None = None
    final_output: str | None = None
    payload: dict[str, Any] | None = None
    status: str = "success"


# ---------------------------------------------------------------------------
# Template rendering / JSON helpers
# ---------------------------------------------------------------------------


def _lookup(path: str, variables: dict[str, Any]) -> Any:
    current: Any = variables
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


def render_text(template: str, variables: dict[str, Any] | None = None) -> str:
    """Render ``{{ dotted.path }}`` placeholders; unknown paths stay verbatim."""

    if not template:
        return ""
    values = variables or {}

    def replace(match: re.Match[str]) -> str:
        value = _lookup(match.group(1), values)
        if value is _MISSING:
            return match.group(0)
        if isinstance(value, str):
            return value
        return json.dumps(json_safe(value), ensure_ascii=False, default=str)

    return _TEMPLATE_RE.sub(replace, template)


def render_value(value: Any, variables: dict[str, Any] | None = None) -> Any:
    """Recursively render templates inside tool arguments and filters."""

    if isinstance(value, str):
        return render_text(value, variables)
    if isinstance(value, dict):
        return {key: render_value(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render_value(item, variables) for item in value]
    return value


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    return str(value)


def _preview(value: Any, limit: int = 400) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(json_safe(value), ensure_ascii=False, default=str)
    return text[:limit]


def _output_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(json_safe(value), ensure_ascii=False, default=str)


def _output_key(config: dict[str, Any], default: str) -> str:
    value = config.get("output_key", default)
    if isinstance(value, str) and _OUTPUT_KEY_RE.match(value):
        return value
    return default


def _config_int(
    config: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    value = config.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


def _normalize_decision(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bool):
        return {"approved": raw, "comment": ""}
    if isinstance(raw, dict):
        approved = raw.get("approved")
        if isinstance(approved, str):
            approved = approved.strip().lower() in {"1", "true", "yes", "approved"}
        return {"approved": bool(approved), "comment": str(raw.get("comment") or "")}
    return {"approved": False, "comment": ""}


# ---------------------------------------------------------------------------
# Safe condition evaluation
# ---------------------------------------------------------------------------


def _parse_literal(raw: str) -> Any:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        if text[0] == '"':
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text[1:-1]
        return text[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none"}:
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", text) and "." in text:
        return float(text)
    raise ValueError(f"unsupported condition literal {raw!r}; quote string literals")


def _compare(actual: Any, op: str, expected: Any) -> bool:
    if actual is _MISSING:
        return False
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if op == "contains":
        if isinstance(actual, str):
            return str(expected) in actual
        if isinstance(actual, (list, tuple, set)):
            return expected in actual
        if isinstance(actual, dict):
            return expected in actual
        return False
    if isinstance(actual, bool) or isinstance(expected, bool):
        raise ValueError(f"operator {op!r} requires comparable values")
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        left: Any = actual
        right: Any = expected
    elif isinstance(actual, str) and isinstance(expected, str):
        left, right = actual, expected
    else:
        raise ValueError(
            f"operator {op!r} cannot compare {type(actual).__name__} with {type(expected).__name__}"
        )
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    if op == "<":
        return left < right
    return left <= right


def evaluate_condition(expression: str, variables: dict[str, Any]) -> bool:
    """Evaluate ``field op literal`` (optionally prefixed with ``not``)."""

    match = _CONDITION_RE.match(expression or "")
    if not match:
        raise ValueError(
            "unsupported condition expression; expected 'field op literal' "
            "with op in ==, !=, >, >=, <, <=, contains"
        )
    field = match.group("field")
    op = match.group("op")
    expected = _parse_literal(match.group("literal"))
    result = _compare(_lookup(field, variables), op, expected)
    return not result if match.group("neg") else result


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


class _WorkflowExecutor:
    def __init__(
        self,
        *,
        snapshot: WorkflowSnapshot,
        model_gateway: ModelGateway,
        tool_gateway: ToolGateway,
        knowledge_gateway: KnowledgeGateway | None,
        skill_gateway: SkillGateway | None,
        agent_loader: AgentLoader | None,
        sink: ExecutionSink,
        user: UserContext,
        execution_id: str,
        knowledge_scope_resolver: (
            Callable[[UserContext], Awaitable[Sequence[str]]] | None
        ) = None,
    ) -> None:
        self.snapshot = snapshot
        self.definition = snapshot.definition
        self.model_gateway = model_gateway
        self.tool_gateway = tool_gateway
        self.knowledge_gateway = knowledge_gateway
        self.skill_gateway = skill_gateway
        self.agent_loader = agent_loader
        self.sink = sink
        self.user = user
        self.execution_id = execution_id
        self.knowledge_scope_resolver = knowledge_scope_resolver

    # -- helpers ---------------------------------------------------------

    async def _with_retry(self, node: WorkflowNode, operation: Callable[[], Awaitable[Any]]) -> Any:
        policy = node.retry
        attempts = policy.max_attempts if policy else 1
        backoff = policy.backoff_seconds if policy else 0.0
        for attempt in range(1, attempts + 1):
            try:
                return await operation()
            except (GraphBubbleUp, asyncio.CancelledError):
                raise
            except Exception:
                if attempt >= attempts:
                    raise
                if backoff:
                    await asyncio.sleep(backoff)
        raise RuntimeError("retry loop exhausted")  # pragma: no cover - defensive

    def _node_timeout(self, node: WorkflowNode) -> float | None:
        raw = node.config.get("timeout_seconds")
        if raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    async def _chat(
        self,
        *,
        node: WorkflowNode,
        model_config_id: str | None,
        messages: Sequence[ChatMessage],
        tools: Sequence[Any] = (),
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> Any:
        provider = "unknown"
        model_name = "unknown"
        resolved_id = model_config_id
        try:
            resolved = await self.model_gateway.resolve(model_config_id)
            provider = resolved.provider_name or resolved.provider_type
            model_name = resolved.model
            resolved_id = resolved.config_id or model_config_id
        except (GraphBubbleUp, asyncio.CancelledError):
            raise
        except Exception:  # noqa: BLE001 - surfaced by the model call below
            pass

        started = time.perf_counter()
        try:
            async with asyncio.timeout(timeout_seconds):
                result = await self.model_gateway.chat(
                    model_config_id=model_config_id,
                    messages=messages,
                    tools=tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    execution_id=self.execution_id,
                )
        except (GraphBubbleUp, asyncio.CancelledError):
            raise
        except Exception as exc:
            await self.sink.record_llm_call(
                LLMCallRecord(
                    model_config_id=resolved_id,
                    provider=provider,
                    model=model_name,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="failed",
                    error=str(exc),
                )
            )
            raise
        usage = result.usage
        await self.sink.record_llm_call(
            LLMCallRecord(
                model_config_id=resolved_id,
                provider=provider,
                model=model_name,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="success",
            )
        )
        return result

    async def _research_tool_call(
        self,
        node: WorkflowNode,
        descriptor: Any,
        arguments: dict[str, Any],
        tool_call_id: str,
    ) -> Any:
        """Execute one search/fetch call with the standard tool event contract."""

        safe_arguments = mask_arguments(arguments, descriptor.sensitive_fields)
        await self.sink.emit(
            "tool_call_started",
            {
                "tool_call_id": tool_call_id,
                "tool_name": descriptor.name,
                "arguments": safe_arguments,
                "node_id": node.id,
                "phase": "deep_research",
            },
        )
        started = time.perf_counter()
        try:
            result = await self.tool_gateway.execute(
                ToolInvocation(
                    execution_id=self.execution_id,
                    tool_call_id=tool_call_id,
                    tool_name=descriptor.name,
                    arguments=arguments,
                    user_id=self.user.user_id,
                    approved=True,
                ),
                self.user,
            )
        except (GraphBubbleUp, asyncio.CancelledError):
            raise
        except Exception as exc:
            await self.sink.emit(
                "tool_call_completed",
                {
                    "tool_call_id": tool_call_id,
                    "tool_name": descriptor.name,
                    "status": "failed",
                    "ok": False,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                    "error": str(exc),
                    "node_id": node.id,
                    "phase": "deep_research",
                },
            )
            raise
        await self.sink.emit(
            "tool_call_completed",
            {
                "tool_call_id": tool_call_id,
                "tool_name": descriptor.name,
                "status": result.status,
                "ok": result.ok,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "error": result.error,
                "node_id": node.id,
                "phase": "deep_research",
            },
        )
        return result

    # -- node implementations -------------------------------------------

    async def _start(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        return _Outcome(output=state.get("variables", {}))

    async def _llm(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        config = node.config
        variables = dict(state.get("variables") or {})
        prompt = render_text(str(config.get("prompt") or ""), variables)
        messages: list[ChatMessage] = []
        system_prompt = config.get("system_prompt")
        if isinstance(system_prompt, str) and system_prompt.strip():
            messages.append(
                ChatMessage(role="system", content=render_text(system_prompt, variables))
            )
        messages.append(ChatMessage(role="user", content=prompt))
        model_config_id = config.get("model_config_id")
        temperature = config.get("temperature")
        max_tokens = config.get("max_tokens")
        timeout_seconds = self._node_timeout(node)
        result = await self._with_retry(
            node,
            lambda: self._chat(
                node=node,
                model_config_id=model_config_id if isinstance(model_config_id, str) else None,
                messages=messages,
                temperature=float(temperature) if isinstance(temperature, (int, float)) else None,
                max_tokens=int(max_tokens) if isinstance(max_tokens, int) else None,
                timeout_seconds=timeout_seconds,
            ),
        )
        text = result.message.content or ""
        await self.sink.emit(
            "message_completed",
            {"role": "assistant", "content": text, "node_id": node.id, "finish_reason": "stop"},
        )
        key = _output_key(config, "llm_output")
        usage = accumulate_usage(
            state.get("usage", {}),
            result.usage.prompt_tokens,
            result.usage.completion_tokens,
            result.usage.total_tokens,
        )
        return _Outcome(output=text, variables={key: text}, usage=usage)

    async def _agent(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        if self.agent_loader is None:
            raise RuntimeError("agent node requires an agent loader")
        config = node.config
        variables = dict(state.get("variables") or {})
        agent_id = str(config.get("agent_id") or "")
        version_id = str(config.get("agent_version_id") or "")
        loader = self.agent_loader
        if version_id and callable(getattr(loader, "load_version", None)):
            snapshot: AgentSnapshot = await self._with_retry(
                node, lambda: loader.load_version(agent_id, version_id)  # type: ignore[union-attr]
            )
        else:
            snapshot = await self._with_retry(
                node, lambda: loader.load_published(agent_id)  # type: ignore[union-attr]
            )
        if snapshot.required_permissions:
            missing = [
                code for code in snapshot.required_permissions if not self.user.has(code)
            ]
            if missing:
                raise PermissionError(
                    f"agent node {node.id} requires permissions: {', '.join(missing)}"
                )
        if snapshot.allowed_roles:
            # Same audience rule as AgentService.require_snapshot_access:
            # admin/user are the only meaningful roles, an empty list means
            # unrestricted, and retired role names fail closed to admins.
            from app.modules.agent.service import AGENT_ALLOWED_ROLES

            allowed = set(snapshot.allowed_roles)
            if allowed - AGENT_ALLOWED_ROLES:
                if "admin" not in self.user.roles:
                    raise PermissionError(
                        f"agent node {node.id} uses retired roles; only admins may run it"
                    )
            elif not allowed.intersection(self.user.roles):
                raise PermissionError(
                    f"agent node {node.id} role is not allowed to run the agent"
                )
        descriptors = []
        if snapshot.tool_names:
            descriptors = await self._with_retry(
                node, lambda: self.tool_gateway.describe(snapshot.tool_names, self.user)
            )
        blocked = [
            descriptor
            for descriptor in descriptors
            if decide_tool_approval(
                descriptor,
                agent_approval_levels=snapshot.approval_risk_levels,
            ).effect
            is PolicyEffect.REQUIRE_APPROVAL
        ]
        if blocked:
            names = ", ".join(sorted(descriptor.name for descriptor in blocked))
            raise PermissionError(
                f"agent node {node.id} binds tools that require approval: {names}"
            )
        tools = [descriptor.to_spec() for descriptor in descriptors if descriptor.enabled]
        descriptor_by_name = {descriptor.name: descriptor for descriptor in descriptors}

        input_text = render_text(str(config.get("input") or ""), variables)
        skills = []
        if snapshot.skill_names and self.skill_gateway is not None:
            skills = await self.skill_gateway.resolve_for_agent(
                snapshot.skill_names,
                self.user,
                agent_id=snapshot.agent_id,
                pinned=snapshot.skill_versions,
                query=input_text,
            )
            if skills:
                await self.sink.emit(
                    "skills_loaded",
                    {
                        "node_id": node.id,
                        "count": len(skills),
                        "estimated_tokens": sum(item.estimated_tokens for item in skills),
                        "skills": [
                            {
                                "id": item.skill_id,
                                "name": item.name,
                                "version": item.version,
                                "version_id": item.version_id,
                                "estimated_tokens": item.estimated_tokens,
                            }
                            for item in skills
                        ],
                    },
                )
        chunks = []
        if snapshot.retrieval_enabled and self.knowledge_gateway is not None:
            base_ids, scope_error = await resolve_knowledge_scope(
                self.knowledge_scope_resolver,
                self.user,
                snapshot.knowledge_base_ids,
            )
            if scope_error is not None:
                await self.sink.emit(
                    "knowledge_retrieval_failed",
                    {
                        "node_id": node.id,
                        "phase": "workflow_agent",
                        "reason": scope_error,
                        "degraded": True,
                    },
                )
            elif base_ids and input_text.strip():
                try:
                    chunks = list(
                        await self.knowledge_gateway.search(
                            knowledge_base_ids=base_ids,
                            query=input_text,
                            user=self.user,
                            top_k=snapshot.retrieval_top_k,
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - retrieval degrades the node
                    await self.sink.emit(
                        "knowledge_retrieval_failed",
                        {
                            "node_id": node.id,
                            "phase": "workflow_agent",
                            "reason": "search_failed",
                            "error": str(exc)[:300],
                            "degraded": True,
                        },
                    )
                else:
                    if chunks:
                        await self.sink.emit(
                            "knowledge_retrieved",
                            {
                                "node_id": node.id,
                                "count": len(chunks),
                                "citations": [
                                    {
                                        "chunk_id": chunk.chunk_id,
                                        "document_id": chunk.document_id,
                                        "document_title": chunk.document_title,
                                        "score": chunk.score,
                                    }
                                    for chunk in chunks
                                ],
                            },
                        )
        system_prompt = build_system_prompt(
            snapshot,
            variables=variables,
            skills=skills,
            knowledge_chunks=chunks,
            knowledge_context_chars=get_settings().knowledge_context_chars,
        )
        messages: list[ChatMessage] = []
        if system_prompt:
            messages.append(ChatMessage(role="system", content=system_prompt))
        messages.append(ChatMessage(role="user", content=input_text))

        max_iterations = int(config.get("max_iterations") or 4)
        max_iterations = max(1, min(max_iterations, 20))
        timeout_seconds = self._node_timeout(node) or float(snapshot.timeout_seconds or 0) or None
        usage = dict(state.get("usage") or {})
        final_text: str | None = None
        settings = get_settings()
        resolved_model: Any | None = None
        try:
            resolved_model = await self.model_gateway.resolve(snapshot.model.config_id)
        except Exception:  # noqa: BLE001 - only the budget profile degrades here
            resolved_model = None
        profile = model_profile_from_resolver(resolved_model, snapshot, settings)
        hard_input_limit = max(
            0,
            profile.context_window
            - profile.max_output_tokens
            - max(profile.reserve_tokens, profile.safety_margin),
        )

        for _ in range(max_iterations):
            fitted, _tokens_saved = enforce_token_budget(
                [message.model_dump(exclude_none=True) for message in messages],
                budget_tokens=hard_input_limit,
                keep_recent=int(settings.context_keep_recent_messages),
            )
            bundle = ContextEngine(
                settings=settings, inspector=get_context_inspector()
            ).build(
                ContextRequest(
                    model=profile,
                    mandatory_messages=fitted,
                    execution_id=self.execution_id,
                )
            )
            await self.sink.emit(
                "context_budget_report",
                {
                    "phase": "workflow",
                    "node_id": node.id,
                    "report": bundle.report.model_dump(),
                },
            )
            call_messages = to_chat_messages(fitted)
            result = await self._with_retry(
                node,
                lambda call_messages=call_messages: self._chat(
                    node=node,
                    model_config_id=snapshot.model.config_id,
                    messages=call_messages,
                    tools=tools,
                    temperature=snapshot.model.temperature,
                    max_tokens=None,
                    timeout_seconds=timeout_seconds,
                ),
            )
            usage = accumulate_usage(
                usage,
                result.usage.prompt_tokens,
                result.usage.completion_tokens,
                result.usage.total_tokens,
            )
            assistant = result.message
            text = assistant.content or ""
            messages.append(assistant)
            await self.sink.emit(
                "message_completed",
                {
                    "role": "assistant",
                    "content": text,
                    "tool_calls": [call.model_dump() for call in assistant.tool_calls],
                    "node_id": node.id,
                    "finish_reason": "tool_calls" if assistant.tool_calls else "stop",
                },
            )
            if not assistant.tool_calls:
                final_text = text
                break
            seen_call_ids: set[str] = set()
            for call in assistant.tool_calls:
                call_descriptor = descriptor_by_name.get(call.name)
                if not call.id or call.id in seen_call_ids:
                    # Empty/duplicate provider ids break approval/replay keying.
                    messages.append(
                        ChatMessage(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=json.dumps(
                                {
                                    "status": "denied",
                                    "ok": False,
                                    "error_code": "invalid_call",
                                    "error": (
                                        "duplicate tool_call id"
                                        if call.id
                                        else "empty tool_call id"
                                    ),
                                    "retryable": False,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    )
                    await self.sink.emit(
                        "tool_call_completed",
                        {
                            "tool_call_id": call.id,
                            "tool_name": call.name,
                            "status": "denied",
                            "ok": False,
                            "error": "invalid_call",
                            "error_code": "invalid_call",
                            "node_id": node.id,
                        },
                    )
                    continue
                seen_call_ids.add(call.id)
                if call_descriptor is None:
                    # The model may name tools that are not bound to this agent;
                    # least privilege is enforced here, not merely advertised.
                    messages.append(
                        ChatMessage(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=json.dumps(
                                {
                                    "status": "denied",
                                    "ok": False,
                                    "error_code": "tool_not_bound",
                                    "error": f"tool not bound to this agent: {call.name}",
                                    "retryable": False,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    )
                    await self.sink.emit(
                        "tool_call_completed",
                        {
                            "tool_call_id": call.id,
                            "tool_name": call.name,
                            "status": "denied",
                            "ok": False,
                            "error": "tool_not_bound",
                            "error_code": "tool_not_bound",
                            "node_id": node.id,
                        },
                    )
                    continue
                await self.sink.emit(
                    "tool_call_started",
                    {
                        "tool_call_id": call.id,
                        "tool_name": call.name,
                        "arguments": mask_arguments(
                            call.arguments,
                            getattr(call_descriptor, "sensitive_fields", ()),
                        ),
                        "node_id": node.id,
                    },
                )
                started = time.perf_counter()
                status = "success"
                ok = False
                output: Any = None
                error: str | None = None
                try:
                    result_tool = await self.tool_gateway.execute(
                        ToolInvocation(
                            execution_id=self.execution_id,
                            tool_call_id=call.id,
                            tool_name=call.name,
                            arguments=call.arguments,
                            user_id=self.user.user_id,
                            agent_id=snapshot.agent_id,
                            approved=False,
                        ),
                        self.user,
                    )
                    status = result_tool.status
                    ok = result_tool.ok
                    output = result_tool.output
                    error = result_tool.error
                except (GraphBubbleUp, asyncio.CancelledError):
                    raise
                except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
                    status = "failed"
                    error = str(exc)
                duration_ms = int((time.perf_counter() - started) * 1000)
                await self.sink.emit(
                    "tool_call_completed",
                    {
                        "tool_call_id": call.id,
                        "tool_name": call.name,
                        "status": status,
                        "ok": ok,
                        "duration_ms": duration_ms,
                        "error": error,
                        "node_id": node.id,
                    },
                )
                content = json.dumps(
                    {"status": status, "ok": ok, "output": output, "error": error},
                    ensure_ascii=False,
                    default=str,
                )
                messages.append(
                    ChatMessage(
                        role="tool",
                        tool_call_id=call.id,
                        name=call.name,
                        content=truncate_tool_output(content),
                    )
                )
        if final_text is None:
            raise RuntimeError(
                f"agent node {node.id} exceeded max_iterations ({max_iterations}) "
                "without a final answer"
            )
        key = _output_key(config, "agent_output")
        return _Outcome(output=final_text, variables={key: final_text}, usage=usage)

    async def _tool(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        config = node.config
        variables = dict(state.get("variables") or {})
        tool_name = str(config.get("tool_name") or "")
        descriptors = await self._with_retry(
            node, lambda: self.tool_gateway.describe([tool_name], self.user)
        )
        descriptor = next(
            (item for item in descriptors if item.name == tool_name and item.enabled), None
        )
        if descriptor is None:
            raise RuntimeError(f"tool {tool_name!r} is unknown or disabled")
        arguments = render_value(config.get("arguments") or {}, variables)
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}

        policy = decide_tool_approval(descriptor)
        needs_approval = bool(config.get("requires_approval")) or (
            policy.effect is PolicyEffect.REQUIRE_APPROVAL
        )
        tool_call_id = f"node:{node.id}"
        if needs_approval:
            safe_arguments = mask_arguments(arguments, descriptor.sensitive_fields)
            title = str(config.get("title") or node.name or tool_name)
            handle = await self.sink.request_approval(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                arguments=safe_arguments,
                risk_level=descriptor.risk_level,
                kind="tool_call",
                title=title,
                approval_key=f"node:{node.id}",
            )
            if handle.created:
                await self.sink.emit(
                    "approval_required",
                    {
                        "approval_id": handle.id,
                        "tool_call_id": tool_call_id,
                        "tool_name": tool_name,
                        "arguments": safe_arguments,
                        "risk_level": descriptor.risk_level,
                        "node_id": node.id,
                        "title": title,
                        "policy": policy.model_dump(),
                    },
                )
            raw_decision = interrupt(
                {
                    "approval_id": handle.id,
                    "tool_call_id": tool_call_id,
                    "tool_name": tool_name,
                    "arguments": safe_arguments,
                    "risk_level": descriptor.risk_level,
                    "node_id": node.id,
                }
            )
            decision = _normalize_decision(raw_decision)
            await self.sink.emit(
                "approval_resolved",
                {
                    "approval_id": handle.id,
                    "tool_call_id": tool_call_id,
                    "tool_name": tool_name,
                    "approved": decision["approved"],
                    "comment": decision["comment"],
                    "node_id": node.id,
                },
            )
            if not decision["approved"]:
                key = _output_key(config, "tool_output")
                rejected = {
                    "status": "rejected",
                    "ok": False,
                    "comment": decision["comment"],
                }
                if str(config.get("on_reject") or "fail") == "continue":
                    return _Outcome(
                        output=rejected,
                        variables={key: rejected},
                        status="rejected",
                    )
                raise PermissionError(
                    f"tool {tool_name!r} was rejected by the user"
                    + (f": {decision['comment']}" if decision["comment"] else "")
                )
        else:
            decision = {"approved": True, "comment": ""}

        await self.sink.emit(
            "tool_call_started",
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "arguments": mask_arguments(
                    arguments, getattr(descriptor, "sensitive_fields", ())
                ),
                "node_id": node.id,
            },
        )
        started = time.perf_counter()

        async def execute() -> Any:
            result = await self.tool_gateway.execute(
                ToolInvocation(
                    execution_id=self.execution_id,
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    arguments=arguments,
                    user_id=self.user.user_id,
                    approved=True,
                ),
                self.user,
            )
            if not result.ok:
                raise RuntimeError(result.error or f"tool returned status {result.status}")
            return result

        try:
            result = await self._with_retry(node, execute)
        except (GraphBubbleUp, asyncio.CancelledError):
            raise
        except Exception as exc:
            await self.sink.emit(
                "tool_call_completed",
                {
                    "tool_call_id": tool_call_id,
                    "tool_name": tool_name,
                    "status": "failed",
                    "ok": False,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                    "error": str(exc),
                    "node_id": node.id,
                },
            )
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)
        await self.sink.emit(
            "tool_call_completed",
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "status": result.status,
                "ok": result.ok,
                "duration_ms": duration_ms,
                "node_id": node.id,
            },
        )
        key = _output_key(config, "tool_output")
        return _Outcome(output=json_safe(result.output), variables={key: json_safe(result.output)})

    async def _knowledge(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        if self.knowledge_gateway is None:
            raise RuntimeError("knowledge node requires a knowledge gateway")
        config = node.config
        variables = dict(state.get("variables") or {})
        query = render_text(str(config.get("query") or ""), variables)
        bases = render_value(config.get("knowledge_base_ids") or [], variables)
        if isinstance(bases, str):
            bases = [bases]
        top_k = int(config.get("top_k") or 5)
        metadata_filter = config.get("metadata_filter")
        if isinstance(metadata_filter, dict):
            metadata_filter = render_value(metadata_filter, variables)
        else:
            metadata_filter = None
        if self.knowledge_scope_resolver is not None:
            # Production: ignore legacy snapshot ids entirely and use the
            # authenticated user's personal library.
            base_ids, scope_error = await resolve_knowledge_scope(
                self.knowledge_scope_resolver, self.user, ()
            )
        else:
            # Legacy/custom gateway doubles without a resolver keep the
            # explicit ids they were configured with.
            base_ids, scope_error = list(bases), None
        chunks = []
        degraded_reason: str | None = None
        degraded_error: str | None = None
        if scope_error is not None:
            degraded_reason = scope_error
        elif not base_ids:
            degraded_reason = "no_authorized_base"
        elif query.strip():
            try:
                chunks = list(
                    await self._with_retry(
                        node,
                        lambda: self.knowledge_gateway.search(  # type: ignore[union-attr]
                            knowledge_base_ids=list(base_ids),
                            query=query,
                            user=self.user,
                            top_k=top_k,
                            metadata_filter=metadata_filter,
                        ),
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - degrade instead of failing
                degraded_reason = "search_failed"
                degraded_error = str(exc)[:300]
        citations = [
            {
                "label": f"K{index}",
                "chunk_id": chunk.chunk_id,
                "document_id": chunk.document_id,
                "document_title": chunk.document_title,
                "knowledge_base_id": chunk.knowledge_base_id,
                "score": chunk.score,
                "content": chunk.content[:1200],
            }
            for index, chunk in enumerate(chunks, start=1)
        ]
        parts = ["## Retrieved Knowledge"]
        for index, chunk in enumerate(chunks, start=1):
            parts.append(
                f"[K{index}] {chunk.document_title} "
                f"(chunk={chunk.chunk_id}, score={chunk.score:.3f})\n"
                f"{chunk.content.strip()[:1200]}"
            )
        if degraded_reason is not None:
            context = f"知识检索不可用（{degraded_reason}）；不要编造检索结果。"
            await self.sink.emit(
                "knowledge_retrieval_failed",
                {
                    "node_id": node.id,
                    "phase": "workflow_knowledge",
                    "reason": degraded_reason,
                    "error": degraded_error,
                    "degraded": True,
                },
            )
        else:
            context = "\n\n".join(parts) if chunks else ""
            await self.sink.emit(
                "knowledge_retrieved",
                {
                    "query": query,
                    "count": len(citations),
                    "citations": citations,
                    "node_id": node.id,
                },
            )
        key = _output_key(config, "knowledge")
        return _Outcome(
            output=context,
            variables={key: context},
            citations=citations,
        )

    async def _research_search_round(
        self,
        node: WorkflowNode,
        descriptor: Any,
        queries: Sequence[str],
        *,
        round_number: int,
        results_per_query: int,
    ) -> tuple[list[list[dict[str, str]]], list[str]]:
        async def search(index: int, query: str) -> Any:
            outcome = await self._with_retry(
                node,
                lambda index=index, query=query: self._research_tool_call(
                    node,
                    descriptor,
                    {"query": query, "max_results": results_per_query},
                    research_tool_call_id(
                        node.id, f"search:r{round_number}", index, query
                    ),
                ),
            )
            if not getattr(outcome, "ok", False):
                return outcome
            if normalize_search_results(getattr(outcome, "output", None)):
                return outcome
            # Search engines occasionally return an empty batch under load or
            # rate limiting. Retry once with a fresh call id (the first attempt
            # is already recorded) instead of failing the whole research.
            await asyncio.sleep(0.8)
            return await self._with_retry(
                node,
                lambda index=index, query=query: self._research_tool_call(
                    node,
                    descriptor,
                    {"query": query, "max_results": results_per_query},
                    research_tool_call_id(
                        node.id, f"search-retry:r{round_number}", index, query
                    ),
                ),
            )

        outcomes = await asyncio.gather(
            *(search(index, query) for index, query in enumerate(queries)),
            return_exceptions=True,
        )
        batches: list[list[dict[str, str]]] = []
        errors: list[str] = []
        for query, outcome in zip(queries, outcomes, strict=True):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException):
                errors.append(f"{query}: {outcome}")
                await self.sink.emit(
                    "deep_research_query_failed",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "query": query,
                        "error": str(outcome),
                    },
                )
                continue
            if not outcome.ok:
                error = outcome.error or outcome.status
                errors.append(f"{query}: {error}")
                await self.sink.emit(
                    "deep_research_query_failed",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "query": query,
                        "error": error,
                    },
                )
                continue
            results = normalize_search_results(outcome.output)
            if results:
                batches.append(results)
            else:
                errors.append(f"{query}: no results")
        return batches, errors

    async def _research_fetch_round(
        self,
        node: WorkflowNode,
        descriptor: Any,
        candidates: Sequence[dict[str, Any]],
        *,
        round_number: int,
        max_source_chars: int,
    ) -> tuple[list[tuple[dict[str, Any], Any]], list[str]]:
        async def fetch(index: int, candidate: dict[str, Any]) -> Any:
            return await self._with_retry(
                node,
                lambda index=index, candidate=candidate: self._research_tool_call(
                    node,
                    descriptor,
                    {"url": candidate["url"], "max_chars": max_source_chars},
                    research_tool_call_id(
                        node.id,
                        f"fetch:r{round_number}",
                        index,
                        candidate["url"],
                    ),
                ),
            )

        outcomes = await asyncio.gather(
            *(fetch(index, candidate) for index, candidate in enumerate(candidates)),
            return_exceptions=True,
        )
        fetched: list[tuple[dict[str, Any], Any]] = []
        errors: list[str] = []
        for candidate, outcome in zip(candidates, outcomes, strict=True):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            if isinstance(outcome, BaseException):
                errors.append(f"{candidate['url']}: {outcome}")
                await self.sink.emit(
                    "deep_research_source_failed",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "url": candidate["url"],
                        "error": str(outcome),
                    },
                )
                continue
            if not outcome.ok:
                error = outcome.error or outcome.status
                errors.append(f"{candidate['url']}: {error}")
                await self.sink.emit(
                    "deep_research_source_failed",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "url": candidate["url"],
                        "error": error,
                    },
                )
                continue
            fetched.append((candidate, outcome.output))
        return fetched, errors

    async def _research_gap_chat(
        self,
        node: WorkflowNode,
        *,
        question: str,
        previous_queries: Sequence[str],
        entries: Any,
        maximum: int,
        model_config_id: str | None,
        temperature: float | None,
        max_tokens: int | None,
        timeout_seconds: float | None,
    ) -> Any | None:
        messages = gap_analysis_messages(
            question, previous_queries, entries, maximum
        )
        try:
            return await self._with_retry(
                node,
                lambda: self._chat(
                    node=node,
                    model_config_id=model_config_id,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_seconds=timeout_seconds,
                ),
            )
        except (GraphBubbleUp, asyncio.CancelledError):
            raise
        except Exception as exc:
            await self.sink.emit(
                "deep_research_gap_failed",
                {"node_id": node.id, "error": str(exc)},
            )
            return None

    async def _deep_research(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        config = node.config
        variables = dict(state.get("variables") or {})
        question = render_text(
            str(config.get("question") or "{{ input }}"), variables
        ).strip()
        if not question or ("{{" in question and "}}" in question):
            raise RuntimeError(
                f"deep_research node {node.id} requires a non-empty question"
            )

        max_queries = _config_int(
            config,
            "max_queries",
            DEFAULT_MAX_QUERIES,
            minimum=MIN_QUERIES,
            maximum=MAX_QUERIES,
        )
        max_rounds = _config_int(
            config,
            "max_rounds",
            DEFAULT_MAX_ROUNDS,
            minimum=MIN_ROUNDS,
            maximum=MAX_ROUNDS,
        )
        followup_queries = _config_int(
            config,
            "followup_queries",
            DEFAULT_FOLLOWUP_QUERIES,
            minimum=MIN_FOLLOWUP_QUERIES,
            maximum=MAX_FOLLOWUP_QUERIES,
        )
        results_per_query = _config_int(
            config,
            "results_per_query",
            DEFAULT_RESULTS_PER_QUERY,
            minimum=1,
            maximum=10,
        )
        max_sources = _config_int(
            config,
            "max_sources",
            DEFAULT_MAX_SOURCES,
            minimum=1,
            maximum=MAX_SOURCES,
        )
        max_source_chars = _config_int(
            config,
            "max_source_chars",
            DEFAULT_MAX_SOURCE_CHARS,
            minimum=500,
            maximum=20000,
        )
        model_config_id = (
            config.get("model_config_id")
            if isinstance(config.get("model_config_id"), str)
            else None
        )
        temperature = config.get("temperature")
        temperature = (
            float(temperature)
            if isinstance(temperature, (int, float)) and not isinstance(temperature, bool)
            else None
        )
        max_tokens = config.get("max_tokens")
        max_tokens = (
            int(max_tokens)
            if isinstance(max_tokens, int) and not isinstance(max_tokens, bool)
            else None
        )
        timeout_seconds = self._node_timeout(node)

        descriptors = await self._with_retry(
            node,
            lambda: self.tool_gateway.describe([SEARCH_TOOL, FETCH_TOOL], self.user),
        )
        available = {
            descriptor.name: descriptor
            for descriptor in descriptors
            if descriptor.enabled
        }
        missing = [
            name for name in (SEARCH_TOOL, FETCH_TOOL) if name not in available
        ]
        if missing:
            raise RuntimeError(
                f"deep_research node {node.id} requires tools: {', '.join(missing)}"
            )
        for name in (SEARCH_TOOL, FETCH_TOOL):
            descriptor = available[name]
            if decide_tool_approval(descriptor).effect is PolicyEffect.REQUIRE_APPROVAL:
                raise RuntimeError(
                    f"deep_research node {node.id} cannot use {name!r}: "
                    "interactive approval is not supported inside the node"
                )

        await self.sink.emit(
            "deep_research_started",
            {
                "node_id": node.id,
                "question": question,
                "max_queries": max_queries,
                "max_rounds": max_rounds,
                "followup_queries": followup_queries,
                "max_sources": max_sources,
            },
        )

        plan_result = await self._with_retry(
            node,
            lambda: self._chat(
                node=node,
                model_config_id=model_config_id,
                messages=planning_messages(question),
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
            ),
        )
        plan_usage = plan_result.usage
        usage = accumulate_usage(
            state.get("usage", {}),
            plan_usage.prompt_tokens,
            plan_usage.completion_tokens,
            plan_usage.total_tokens,
        )
        queries = parse_query_plan(
            plan_result.message.content or "",
            question=question,
            maximum=max_queries,
        )
        await self.sink.emit(
            "deep_research_planned",
            {"node_id": node.id, "question": question, "queries": queries},
        )

        search_descriptor = available[SEARCH_TOOL]
        fetch_descriptor = available[FETCH_TOOL]
        initial_queries = list(queries)
        entries: dict[str, dict[str, Any]] = {}
        attempted: set[str] = set()
        used_source_urls: set[str] = set()
        all_queries = list(initial_queries)
        rounds_run = 0

        async def run_round(round_number: int, round_queries: Sequence[str]) -> int:
            await self.sink.emit(
                "deep_research_round_started",
                {
                    "node_id": node.id,
                    "round": round_number,
                    "queries": list(round_queries),
                },
            )
            batches, search_errors = await self._research_search_round(
                node,
                search_descriptor,
                round_queries,
                round_number=round_number,
                results_per_query=results_per_query,
            )
            if not batches:
                if round_number == 1:
                    detail = search_errors[0] if search_errors else "no results"
                    raise RuntimeError(f"deep research search failed: {detail}")
                await self.sink.emit(
                    "deep_research_round_completed",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "fetched": 0,
                        "candidates": len(entries),
                    },
                )
                return 0
            merge_candidates(entries, batches, round_number=round_number)
            targets = select_prefetch_candidates(
                entries.values(), limit=max_sources, exclude=attempted
            )
            if targets:
                attempted.update(target["url"] for target in targets)
                await self.sink.emit(
                    "deep_research_sources_selected",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "sources": [
                            {"title": target["title"], "url": target["url"]}
                            for target in targets
                        ],
                    },
                )
                fetched, fetch_errors = await self._research_fetch_round(
                    node,
                    fetch_descriptor,
                    targets,
                    round_number=round_number,
                    max_source_chars=max_source_chars,
                )
            else:
                fetched, fetch_errors = [], []
            fetched_count = 0
            for candidate, output in fetched:
                if not isinstance(output, dict):
                    fetch_errors.append(f"{candidate['url']}: invalid fetch output")
                    continue
                text = str(output.get("text") or "").strip()
                if not text:
                    fetch_errors.append(f"{candidate['url']}: no extractable text")
                    continue
                source_url = str(
                    output.get("final_url") or output.get("url") or candidate["url"]
                )
                entry = entries[candidate["url"]]
                entry["fetch_attempted"] = True
                if source_url in used_source_urls:
                    entry["duplicate"] = True
                    continue
                entry["fetch_ok"] = True
                entry["content"] = text[:max_source_chars]
                entry["source_url"] = source_url
                entry["fetch_title"] = str(
                    output.get("title") or candidate.get("title") or source_url
                ).strip()
                used_source_urls.add(source_url)
                fetched_count += 1
            await self.sink.emit(
                "deep_research_round_completed",
                {
                    "node_id": node.id,
                    "round": round_number,
                    "fetched": fetched_count,
                    "candidates": len(entries),
                    "errors": fetch_errors[:5],
                },
            )
            return fetched_count

        for round_number in range(1, max_rounds + 1):
            if round_number > 1:
                gap_result = await self._research_gap_chat(
                    node,
                    question=question,
                    previous_queries=all_queries,
                    entries=entries.values(),
                    maximum=followup_queries,
                    model_config_id=model_config_id,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_seconds=timeout_seconds,
                )
                if gap_result is None:
                    break
                gap_usage = gap_result.usage
                usage = accumulate_usage(
                    usage,
                    gap_usage.prompt_tokens,
                    gap_usage.completion_tokens,
                    gap_usage.total_tokens,
                )
                followups, missing = parse_gap_plan(
                    gap_result.message.content or "",
                    maximum=followup_queries,
                    exclude=all_queries,
                )
                await self.sink.emit(
                    "deep_research_gap_planned",
                    {
                        "node_id": node.id,
                        "round": round_number,
                        "missing": missing,
                        "queries": followups,
                    },
                )
                if not followups:
                    break
                all_queries.extend(followups)
                queries = followups
            fetched_count = await run_round(round_number, queries)
            rounds_run = round_number
            if round_number == 1 and fetched_count == 0:
                raise RuntimeError(
                    "deep research could not fetch any source after round 1"
                )
            if round_number > 1 and fetched_count == 0:
                break
        if rounds_run == 0:
            raise RuntimeError("deep research did not complete a search round")

        selected = select_quality_sources(entries.values(), limit=max_sources)
        if not selected:
            raise RuntimeError("deep research could not fetch any source")
        sources = sources_from_entries(selected, max_chars=max_source_chars)
        selected_urls = {entry["url"] for entry in selected}
        dropped = sum(
            1
            for entry in entries.values()
            if entry.get("fetch_ok") and entry["url"] not in selected_urls
        )
        citations = citation_payload(sources)
        await self.sink.emit(
            "deep_research_sources_ready",
            {
                "node_id": node.id,
                "count": len(sources),
                "rounds": rounds_run,
                "dropped": dropped,
                "citations": citations,
            },
        )

        synthesis_result = await self._with_retry(
            node,
            lambda: self._chat(
                node=node,
                model_config_id=model_config_id,
                messages=synthesis_messages(question, sources),
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
            ),
        )
        synthesis_usage = synthesis_result.usage
        usage = accumulate_usage(
            usage,
            synthesis_usage.prompt_tokens,
            synthesis_usage.completion_tokens,
            synthesis_usage.total_tokens,
        )
        body = (synthesis_result.message.content or "").strip()
        if not body:
            raise RuntimeError("deep research synthesis returned an empty report")
        check = citation_check(body, len(sources))
        if not check["valid"]:
            try:
                retry_result = await self._with_retry(
                    node,
                    lambda: self._chat(
                        node=node,
                        model_config_id=model_config_id,
                        messages=citation_retry_messages(question, sources, body),
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout_seconds=timeout_seconds,
                    ),
                )
            except (GraphBubbleUp, asyncio.CancelledError):
                raise
            except Exception as exc:
                check["retry_error"] = str(exc)
            else:
                retry_usage = retry_result.usage
                usage = accumulate_usage(
                    usage,
                    retry_usage.prompt_tokens,
                    retry_usage.completion_tokens,
                    retry_usage.total_tokens,
                )
                retry_body = (retry_result.message.content or "").strip()
                if retry_body:
                    body = retry_body
                check = citation_check(body, len(sources))
            check["retried"] = True
        report = format_report(body, sources)
        key = _output_key(config, "research_report")
        await self.sink.emit(
            "message_completed",
            {
                "role": "assistant",
                "content": report,
                "node_id": node.id,
                "finish_reason": "stop",
            },
        )
        await self.sink.emit(
            "deep_research_citation_check",
            {"node_id": node.id, "citation_check": check},
        )
        await self.sink.emit(
            "deep_research_completed",
            {
                "node_id": node.id,
                "question": question,
                "queries": all_queries,
                "rounds": rounds_run,
                "sources": citations,
                "citation_check": check,
                "report_chars": len(report),
            },
        )
        return _Outcome(
            output=report,
            variables={key: report},
            usage=usage,
            citations=citations,
            payload={"citation_check": check},
        )

    async def _condition(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        variables = dict(state.get("variables") or {})
        expression = str(node.config.get("expression") or "")
        result = evaluate_condition(expression, variables)
        return _Outcome(
            output={"expression": expression, "result": result},
            last_condition=result,
        )

    async def _approval(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        config = node.config
        title = str(config.get("title") or node.name or node.id)
        description = str(config.get("description") or "")
        tool_call_id = f"node:{node.id}"
        handle = await self.sink.request_approval(
            tool_call_id=tool_call_id,
            tool_name=title,
            arguments=config,
            risk_level="high",
            kind="workflow_node",
            title=title,
            approval_key=f"node:{node.id}",
        )
        if handle.created:
            await self.sink.emit(
                "approval_required",
                {
                    "approval_id": handle.id,
                    "node_id": node.id,
                    "kind": "workflow_node",
                    "title": title,
                    "description": description,
                },
            )
        raw_decision = interrupt(
            {
                "approval_id": handle.id,
                "node_id": node.id,
                "kind": "workflow_node",
                "title": title,
                "description": description,
            }
        )
        decision = _normalize_decision(raw_decision)
        await self.sink.emit(
            "approval_resolved",
            {
                "approval_id": handle.id,
                "node_id": node.id,
                "kind": "workflow_node",
                "approved": decision["approved"],
                "comment": decision["comment"],
            },
        )
        output: dict[str, Any] = {
            "approved": decision["approved"],
            "comment": decision["comment"],
        }
        if not decision["approved"]:
            if str(config.get("on_reject") or "fail") != "continue":
                raise PermissionError(
                    f"approval node {node.id} was rejected"
                    + (f": {decision['comment']}" if decision["comment"] else "")
                )
            return _Outcome(output=output, variables={node.id: output}, status="rejected")
        return _Outcome(output=output, variables={node.id: output})

    async def _end(self, node: WorkflowNode, state: WorkflowState) -> _Outcome:
        variables = dict(state.get("variables") or {})
        config = node.config
        output_key = config.get("output_key")
        if isinstance(output_key, str) and _OUTPUT_KEY_RE.match(output_key):
            value = variables.get(output_key)
        elif self.definition.output.strip():
            value = render_text(self.definition.output, variables)
        else:
            value = state.get("last_step_output")
        text = _output_text(value)
        return _Outcome(output=text, final_output=text, variables={"output": text})

    # -- graph node wrapper ---------------------------------------------

    def _handler(self, node: WorkflowNode) -> Callable[[WorkflowState], Awaitable[_Outcome]]:
        handlers: dict[str, Callable[[WorkflowNode, WorkflowState], Awaitable[_Outcome]]] = {
            "start": self._start,
            "llm": self._llm,
            "agent": self._agent,
            "tool": self._tool,
            "knowledge": self._knowledge,
            "deep_research": self._deep_research,
            "condition": self._condition,
            "approval": self._approval,
            "end": self._end,
        }
        return lambda state: handlers[node.type](node, state)

    def make_node(self, node: WorkflowNode) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
        handler = self._handler(node)

        async def run(state: WorkflowState) -> dict[str, Any]:
            started = time.perf_counter()
            guard = (
                self.tool_gateway
                if isinstance(self.tool_gateway, GuardedToolGateway)
                else None
            )
            if guard is not None:
                # The checkpoint is the source of truth across a resume.
                guard.set_versions(state.get("file_versions") or {})
            await self.sink.emit(
                "workflow_node_started",
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "name": node.name or node.id,
                },
            )
            try:
                outcome = await handler(state)
            except (GraphBubbleUp, asyncio.CancelledError):
                raise
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                error = f"{node.type} node '{node.id}' failed: {exc}"
                await self.sink.emit(
                    "workflow_node_failed",
                    {
                        "node_id": node.id,
                        "node_type": node.type,
                        "name": node.name or node.id,
                        "error": str(exc),
                        "duration_ms": duration_ms,
                    },
                )
                step = {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "failed",
                    "error": str(exc),
                    "duration_ms": duration_ms,
                }
                return {
                    "error": error,
                    "steps": [*state.get("steps", []), step],
                    "last_step_output": None,
                }

            duration_ms = int((time.perf_counter() - started) * 1000)
            variables = json_safe(dict(state.get("variables") or {}))
            if outcome.variables:
                variables.update(json_safe(outcome.variables))
            node_outputs = dict(state.get("node_outputs") or {})
            output = json_safe(outcome.output)
            node_outputs[node.id] = output
            node_payloads = dict(state.get("node_payloads") or {})
            if outcome.payload:
                node_payloads[node.id] = json_safe(outcome.payload)
            citations = list(state.get("citations") or [])
            if outcome.citations:
                citations.extend(outcome.citations)
            preview = _preview(output)
            await self.sink.emit(
                "workflow_node_completed",
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "name": node.name or node.id,
                    "status": outcome.status,
                    "output_preview": preview,
                    "duration_ms": duration_ms,
                },
            )
            step = {
                "node_id": node.id,
                "node_type": node.type,
                "status": outcome.status,
                "output_preview": preview,
                "duration_ms": duration_ms,
            }
            update: dict[str, Any] = {
                "variables": variables,
                "steps": [*state.get("steps", []), step],
                "node_outputs": node_outputs,
                "node_payloads": node_payloads,
                "citations": citations,
                "last_step_output": output,
                "error": None,
            }
            if guard is not None:
                update["file_versions"] = guard.export_versions()
            if outcome.usage is not None:
                update["usage"] = outcome.usage
            if outcome.last_condition is not None:
                update["last_condition"] = outcome.last_condition
            if outcome.final_output is not None:
                update["final_output"] = outcome.final_output
            return update

        return run


def build_workflow_graph(
    *,
    snapshot: WorkflowSnapshot,
    model_gateway: ModelGateway,
    tool_gateway: ToolGateway,
    sink: ExecutionSink,
    user: UserContext,
    execution_id: str,
    knowledge_gateway: KnowledgeGateway | None = None,
    skill_gateway: SkillGateway | None = None,
    agent_loader: AgentLoader | None = None,
    checkpointer: Any = None,
    knowledge_scope_resolver: (
        Callable[[UserContext], Awaitable[Sequence[str]]] | None
    ) = None,
) -> CompiledStateGraph:
    """Compile the frozen definition into a LangGraph state graph."""

    definition = snapshot.definition
    executor = _WorkflowExecutor(
        snapshot=snapshot,
        model_gateway=model_gateway,
        tool_gateway=tool_gateway,
        knowledge_gateway=knowledge_gateway,
        skill_gateway=skill_gateway,
        agent_loader=agent_loader,
        sink=sink,
        user=user,
        execution_id=execution_id,
        knowledge_scope_resolver=knowledge_scope_resolver,
    )
    graph: StateGraph = StateGraph(WorkflowState)
    nodes = {node.id: node for node in definition.nodes}
    for node in definition.nodes:
        graph.add_node(node.id, executor.make_node(node))

    start_id = definition.start_node or next(
        (node.id for node in definition.nodes if node.type == "start"), None
    )
    if start_id is None:  # pragma: no cover - validation rejects this
        raise ValueError("workflow has no start node")
    graph.add_edge(START, start_id)

    for node in definition.nodes:
        if node.type == "end":
            graph.add_edge(node.id, END)
            continue
        if node.type == "condition":
            targets = {
                "true": node.on_true or "",
                "false": node.on_false or "",
                END: END,
            }

            def route_condition(state: WorkflowState, *, targets: dict[str, str] = targets) -> str:
                if state.get("error"):
                    return END
                return "true" if state.get("last_condition") else "false"

            graph.add_conditional_edges(node.id, route_condition, targets)
            continue
        target = node.next
        if not target:  # pragma: no cover - validation rejects this
            continue
        if target not in nodes:  # pragma: no cover - validation rejects this
            continue
        targets = {target: target, END: END}

        def route_next(state: WorkflowState, *, target: str = target) -> str:
            if state.get("error"):
                return END
            return target

        graph.add_conditional_edges(node.id, route_next, targets)
    return graph.compile(checkpointer=checkpointer)


__all__ = [
    "WorkflowState",
    "build_workflow_graph",
    "evaluate_condition",
    "json_safe",
    "render_text",
    "render_value",
]
