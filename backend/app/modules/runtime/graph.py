"""LangGraph wiring for one agent execution.

The graph is intentionally built per run so it can close over the user context
and the execution sink; the checkpointer carries the durable state between
runs (including approval interrupts).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import weakref
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.core.config import get_settings
from app.core.context import (
    ContextEngine,
    ContextRequest,
    count_messages_tokens,
    count_tokens,
)
from app.core.context.registry import get_context_inspector
from app.core.contracts import (
    AgentSnapshot,
    ChatMessage,
    ModelGateway,
    SkillContext,
    ToolCall,
    ToolDescriptor,
    ToolGateway,
    ToolInvocation,
    UserContext,
)
from app.core.output_limit import fit_output_limit, fit_thinking_budget
from app.core.plan import PLAN_TOOL_NAME, normalize_plan, render_plan_section
from app.core.policy import PolicyEffect, decide_tool_call
from app.modules.runtime.compaction import (
    DEFAULT_KEEP_RECENT_TOKENS,
    DEFAULT_RESERVE_TOKENS,
    CompactionConfig,
    should_compact,
)
from app.modules.runtime.compaction import (
    compact_messages as compact_context,
)
from app.modules.runtime.context import (
    MAX_TOOL_RESULT_CHARS_PER_PHASE,
    AgentState,
    CompactionRecord,
    ExecutionSink,
    LLMCallRecord,
    accumulate_usage,
    completion_feedback,
    enforce_hard_input_limit,
    enforce_token_budget,
    mask_arguments,
    model_profile_from_resolver,
    render_knowledge_block,
    render_platform_context,
    sync_plan_message,
    to_chat_messages,
    tool_error_content,
    truncate_tool_output,
    truncate_tool_output_to_budget,
)
from app.modules.runtime.context import (
    compact_messages as trim_messages,
)
from app.modules.runtime.execution_phase import (
    BUILD_PHASE_PROMPT,
    PHASE_BUILD,
    PHASE_PLAN,
    phase_allows_tool,
)
from app.modules.runtime.file_guard import check_write, record_success
from app.modules.runtime.retrieval import RetrievalPlanner
from app.modules.runtime.thinking_policy import resolve_thinking_effort
from app.modules.runtime.tool_input_repair import repair_tool_arguments
from app.modules.runtime.tool_results import spill_tool_output
from app.modules.runtime.turn_policy import (
    LENGTH_CONTINUATION_PROMPT,
    MAX_STEPS_PROMPT,
    TurnOutcome,
    bounded_length_outcome,
)
from app.modules.tool.builtin import (
    BASELINE_TOOL_NAMES,
    SEARCH_TOOL_NAME,
    WORKSPACE_TOOL_NAMES,
)

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph


_TOOL_SEMAPHORES: weakref.WeakKeyDictionary[Any, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)

_WEB_CITATION_TOOLS = frozenset({"platform_web_search", "platform_web_fetch"})
_MAX_WEB_CITATIONS = 20
_MAX_EVENT_OUTPUT_CHARS = 4000
_MAX_THINKING_EVENT_CHARS = 4000


def _classify_model_failure(error: str | None, finish_reason: str) -> str:
    text = (error or "").lower()
    if any(
        token in text
        for token in (
            "peer closed connection",
            "incomplete chunked read",
            "remote protocol",
            "read error",
        )
    ):
        return "provider_stream_interrupted"
    if "timed out" in text or "timeout" in text:
        return "provider_timeout"
    if "429" in text or "rate limit" in text:
        return "provider_429"
    if any(code in text for code in ("500", "502", "503", "504")):
        return "provider_5xx"
    if "context" in text and any(
        token in text for token in ("length", "maximum", "too long", "token")
    ):
        return "context_overflow"
    if finish_reason in {"length", "max_tokens"}:
        return "length"
    if "empty stream" in text:
        return "provider_empty_stream"
    return "provider_error"


def _thinking_chunks(
    content: str, limit: int = _MAX_THINKING_EVENT_CHARS
) -> Iterator[str]:
    """Split one provider reasoning chunk so no persisted event grows unbounded."""

    for start in range(0, len(content), limit):
        chunk = content[start : start + limit]
        if chunk:
            yield chunk


def _event_output_preview(value: Any, limit: int = _MAX_EVENT_OUTPUT_CHARS) -> Any:
    """Keep live trace payloads bounded while preserving small tool results."""

    if value is None:
        return None
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= limit:
        return value
    return {
        "truncated": True,
        "original_chars": len(text),
        "preview": text[:limit],
    }

_EMPTY_RESPONSE_MAX_RETRIES = 1
_EMPTY_RESPONSE_FEEDBACK = (
    "上一次模型调用没有产生最终回答，可能只产生了推理内容。"
    "请直接给出最终答案，不要输出推理过程；"
    "如果信息不足，请明确说明缺少什么，而不是返回空内容。"
)
_REASONING_LENGTH_FEEDBACK = (
    "上一次调用把全部输出预算用于内部推理，没有产生正文或工具调用。"
    "下一次调用必须停止内部推理，直接执行下一步：优先调用 platform_write_file "
    "分块写入工作区（append=true），不要先在 reasoning 中写完整文件。"
    "只输出一个必要的工具调用或简短最终答案。"
)


def _web_citation_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    return text


def _web_citation_title(value: Any, url: str) -> str:
    title = " ".join(str(value or "").split())
    if title:
        return title[:200]
    try:
        return urlsplit(url).hostname or url
    except ValueError:
        return url


def _web_citations_from_tool(name: str, output: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize successful web search/fetch outputs into citation records."""

    citations: list[dict[str, Any]] = []
    if name == "platform_web_search":
        results = output.get("results")
        if not isinstance(results, list):
            return []
        for item in results:
            if not isinstance(item, dict):
                continue
            url = _web_citation_url(item.get("url"))
            if url is None:
                continue
            snippet = " ".join(str(item.get("snippet") or "").split())
            citations.append(
                {
                    "title": _web_citation_title(item.get("title"), url),
                    "url": url,
                    "snippet": snippet[:300],
                    "source": "web_search",
                }
            )
        return citations
    if name == "platform_web_fetch":
        url = _web_citation_url(output.get("final_url") or output.get("url"))
        if url is None:
            return []
        snippet = " ".join(str(output.get("text") or "").split())
        return [
            {
                "title": _web_citation_title(output.get("title"), url),
                "url": url,
                "snippet": snippet[:300],
                "source": "web_fetch",
            }
        ]
    return citations


def _tool_semaphore(limit: int) -> asyncio.Semaphore:
    """One semaphore per event loop, shared by every execution on it.

    A per-batch semaphore would multiply the DB pool demand by the number of
    concurrent executions, so the ceiling must be process/loop wide.
    """

    loop = asyncio.get_running_loop()
    semaphore = _TOOL_SEMAPHORES.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(max(1, limit))
        _TOOL_SEMAPHORES[loop] = semaphore
    return semaphore


def _transcript_call_ids(messages: Sequence[dict[str, Any]]) -> set[str]:
    """Every tool-call id already present in the transcript."""

    used: set[str] = set()
    for message in messages:
        if message.get("role") == "assistant":
            for raw in message.get("tool_calls") or []:
                if isinstance(raw, dict):
                    call_id = raw.get("id")
                else:
                    call_id = getattr(raw, "id", None)
                if call_id:
                    used.add(str(call_id))
        elif message.get("role") == "tool" and message.get("tool_call_id"):
            used.add(str(message["tool_call_id"]))
    return used


def _tool_signature(name: str, arguments: Any) -> str:
    payload = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
    return f"{name}:{hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]}"


def _result_digest(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _normalize_decision(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bool):
        return {"approved": raw, "comment": ""}
    if isinstance(raw, dict):
        approved = raw.get("approved")
        if isinstance(approved, str):
            approved = approved.strip().lower() in {"1", "true", "yes", "approved"}
        return {"approved": bool(approved), "comment": str(raw.get("comment") or "")}
    return {"approved": False, "comment": ""}


_ARTIFACT_BLOCK = re.compile(
    r"```(?:artifact|json)\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE
)


def extract_artifact_tool_call(
    text: str, step: int, allowed_tools: set[str]
) -> ToolCall | None:
    """Validated structured-output adapter for models without tool calling.

    Only an explicit ```artifact block with the exact create_artifact argument
    shape is accepted. Arbitrary prose is never interpreted as a tool call.
    """

    if "create_artifact" not in allowed_tools:
        return None
    for match in _ARTIFACT_BLOCK.finditer(text or ""):
        try:
            payload = json.loads(match.group(1))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if set(payload) - {"filename", "format", "content", "source_path"}:
            continue
        if not {"filename", "format"} <= set(payload):
            continue
        if not isinstance(payload["filename"], str) or not payload["filename"].strip():
            continue
        if payload["format"] not in {
            "md",
            "html",
            "docx",
            "pdf",
            "xlsx",
            "csv",
            "json",
        }:
            continue
        has_content = isinstance(payload.get("content"), dict)
        has_source = (
            isinstance(payload.get("source_path"), str)
            and bool(payload["source_path"].strip())
        )
        if not (has_content or has_source):
            continue
        return ToolCall(
            id=f"structured_artifact_{step}",
            name="create_artifact",
            arguments=payload,
        )
    return None


def build_agent_graph(
    *,
    model_gateway: ModelGateway,
    tool_gateway: ToolGateway,
    sink: ExecutionSink,
    user: UserContext,
    skills: list[SkillContext] | None = None,
    checkpointer: Any = None,
    task_gateway: Any = None,
    verifier_gateway: Any = None,
    retrieval_planner: RetrievalPlanner | None = None,
) -> CompiledStateGraph:
    settings = get_settings()

    def _last_assistant_text(messages: list[dict[str, Any]]) -> str | None:
        """Last assistant text from *this* turn, never from conversation history."""

        for message in reversed(messages):
            if message.get("role") == "user":
                break
            if message.get("role") == "assistant" and message.get("content"):
                return str(message["content"])
        return None

    async def agent_node(state: AgentState) -> dict[str, Any]:
        snapshot = AgentSnapshot.model_validate(state["agent_snapshot"])
        execution_id = state.get("execution_id", "")
        steps = int(state.get("steps", 0))
        phase = str(state.get("phase") or PHASE_BUILD)
        max_iterations = int(
            state.get("max_iterations")
            or snapshot.max_iterations
            or settings.execution_max_iterations
        )
        messages = list(state.get("messages", []))
        partial = _last_assistant_text(messages)
        token_budget = state.get("token_budget")
        used_tokens = int((state.get("usage") or {}).get("total_tokens", 0))
        if token_budget and used_tokens >= int(token_budget):
            # Resource guard: never start another model call past the cap.
            await sink.emit(
                "budget_exhausted",
                {"kind": "tokens", "used": used_tokens, "limit": int(token_budget)},
            )
            return {
                "error": None,
                "steps": steps,
                "pending_tool_calls": [],
                "final_output": partial,
                "stop_reason": "token_budget",
            }
        step_limit_finalizing = (
            bool(state.get("step_limit_finalizing")) and steps >= max_iterations
        )
        if steps >= max_iterations and not step_limit_finalizing:
            # OpenCode semantics: spend exactly one final call with tools
            # disabled, asking for a text-only summary instead of returning a
            # partial answer mid-tool-loop.
            messages.append({"role": "user", "content": MAX_STEPS_PROMPT})
            step_limit_finalizing = True
            await sink.emit(
                "max_steps_finalizing",
                {"step": steps, "max_iterations": max_iterations},
            )
        elif steps >= max_iterations and step_limit_finalizing:
            # A previous forced-summary call already ran; do not loop again.
            if partial:
                return {
                    "error": None,
                    "steps": steps,
                    "pending_tool_calls": [],
                    "final_output": partial,
                    "stop_reason": "max_iterations",
                }
            return {
                "error": (
                    f"maximum iterations ({max_iterations}) exceeded "
                    "before producing an answer"
                ),
                "steps": steps,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": "max_iterations",
            }

        plan = list(state.get("plan") or [])
        # Keep the plan reminder in place inside the transcript: only its
        # content changes when the plan changes, so the prefix stays cacheable.
        messages = sync_plan_message(messages, render_plan_section(plan))

        retrieval_metrics: dict[str, Any] = dict(
            state.get("retrieval_metrics") or {}
        )
        retrieval_citations: list[dict[str, Any]] = [
            dict(item) for item in (state.get("knowledge_citations") or [])
        ]
        if retrieval_planner is not None and not step_limit_finalizing:
            decision = retrieval_planner.decide(state, messages)
            if decision is not None:
                outcome = await retrieval_planner.retrieve(
                    decision.query, reason=decision.reason, step=steps
                )
                if outcome is not None:
                    known_chunks = {
                        str(item.get("chunk_id") or "")
                        for item in retrieval_citations
                    }
                    fresh = [
                        chunk
                        for chunk in outcome.chunks
                        if chunk.chunk_id not in known_chunks
                    ]
                    start_label = len(retrieval_citations) + 1
                    if fresh:
                        block = render_knowledge_block(
                            fresh,
                            min(int(settings.knowledge_context_chars), 4000),
                            start_index=start_label,
                            supplemental=True,
                        )
                        if block:
                            messages = [
                                *messages,
                                {"role": "system", "content": block},
                            ]
                        retrieval_citations.extend(
                            {
                                "label": f"K{start_label + index}",
                                "chunk_id": chunk.chunk_id,
                                "document_id": chunk.document_id,
                                "document_title": chunk.document_title,
                                "knowledge_base_id": chunk.knowledge_base_id,
                                "score": chunk.score,
                                "content": chunk.content[:1200],
                            }
                            for index, chunk in enumerate(fresh)
                        )
                    if outcome.degraded:
                        await sink.emit(
                            "knowledge_retrieval_degraded",
                            {
                                "phase": "supplemental",
                                "reason": decision.reason,
                                "step": steps,
                                "mode": outcome.mode,
                                "generation": outcome.generation,
                                "count": len(fresh),
                                "error": outcome.error,
                                "degraded": True,
                            },
                        )
                    if fresh or not outcome.degraded:
                        await sink.emit(
                            "knowledge_retrieved",
                            {
                                "phase": "supplemental",
                                "reason": decision.reason,
                                "step": steps,
                                "count": len(fresh),
                                "citations": retrieval_citations[
                                    start_label - 1 : start_label - 1 + len(fresh)
                                ],
                            },
                        )
                    elif outcome.degraded:
                        await sink.emit(
                            "knowledge_retrieval_failed",
                            {
                                "phase": "supplemental",
                                "reason": decision.reason,
                                "step": steps,
                                "error": outcome.error,
                                "degraded": True,
                            },
                        )
            retrieval_metrics = retrieval_planner.metrics()

        resolved: Any | None = None
        provider = ""
        model_name = ""
        supports_tools = True
        model_config_id = snapshot.model.config_id
        try:
            resolved = await model_gateway.resolve(model_config_id)
            provider = resolved.provider_name or resolved.provider_type
            model_name = resolved.model
            supports_tools = resolved.supports_tools
            if model_config_id is None:
                model_config_id = resolved.config_id
        except Exception:  # noqa: BLE001 - surfaced by the model call below
            provider = "unknown"

        model_max_tokens = int(getattr(resolved, "max_tokens", 0) or 0)
        resolved_extra = getattr(resolved, "extra", {}) or {}
        strategy = str(state.get("strategy") or "direct")
        base_reasoning_effort = str(
            resolved_extra.get("reasoning_effort") or ""
        ).strip().lower()
        selection = resolve_thinking_effort(
            level=snapshot.model.thinking_level,
            phase=phase,
            strategy=strategy,
            default_effort=base_reasoning_effort,
            allowed=list(getattr(resolved, "reasoning_efforts", None) or []),
        )
        reasoning_effort = selection.effort
        if (
            state.get("reasoning_effort_retry")
            and reasoning_effort in {"high", "medium"}
        ):
            allowed = {
                str(item).strip().lower()
                for item in (getattr(resolved, "reasoning_efforts", None) or [])
                if str(item).strip()
            }
            if not allowed or "low" in allowed:
                reasoning_effort = "low"
        thinking_budget = (
            snapshot.model.thinking_budget_tokens if reasoning_effort else None
        )
        if thinking_budget:
            # OpenCode semantics: thinking may use at most half the output
            # budget, leaving the other half for the answer or tool call.
            thinking_budget = fit_thinking_budget(
                int(thinking_budget), model_max_tokens or None
            )
        if selection.reason.endswith("_downgraded"):
            await sink.emit(
                "model_capability_downgraded",
                {
                    "capability": "reasoning_effort",
                    "requested": selection.requested,
                    "selected": selection.effort,
                    "phase": phase,
                    "reason": selection.reason,
                },
            )

        stored = state.get("tool_descriptors")
        if stored is None:
            # Legacy checkpoints predate the cached descriptors.
            descriptors: list[ToolDescriptor] = []
            if snapshot.tool_names:
                try:
                    descriptors = await tool_gateway.describe(snapshot.tool_names, user)
                except Exception as exc:  # noqa: BLE001 - registry failure is fatal here
                    return {
                        "error": f"解析工具失败：{exc}",
                        "steps": steps,
                        "pending_tool_calls": [],
                        "final_output": None,
                    }
        else:
            descriptors = [ToolDescriptor.model_validate(item) for item in stored]
        specs = (
            []
            if step_limit_finalizing
            else [
                descriptor.to_spec()
                for descriptor in descriptors
                if descriptor.enabled and phase_allows_tool(phase, descriptor.name)
            ]
        )
        tool_payloads = (
            [spec.model_dump(exclude_none=True) for spec in specs]
            if supports_tools
            else []
        )

        profile = model_profile_from_resolver(resolved, snapshot, settings)
        # Fit output before the hard input check so a small window leaves room
        # for the actual prompt and tool schemas, matching OpenCode's
        # prompt-aware output limit.
        early_prompt_tokens = count_messages_tokens(
            [message.model_dump(exclude_none=True) for message in to_chat_messages(messages)]
        ) + count_tokens(json.dumps(tool_payloads, ensure_ascii=False, default=str))
        early_prompt_tokens += count_tokens(
            render_platform_context(
                user=user,
                execution_id=execution_id,
                snapshot=snapshot,
                memory=state.get("memory_context", ""),
                workspace_path=state.get("workspace_path"),
                workspace_writable=bool(state.get("workspace_writable")),
            )
        )
        fitted_output = fit_output_limit(
            model_max_tokens or profile.max_output_tokens,
            profile.context_window,
            early_prompt_tokens,
            reserve_tokens=profile.safety_margin,
        )
        model_max_tokens = fitted_output
        profile = profile.model_copy(update={"max_output_tokens": fitted_output})
        hard_input_limit = max(
            0,
            profile.context_window
            - profile.max_output_tokens
            - profile.safety_margin,
        )
        if hard_input_limit <= 0:
            await sink.emit(
                "context_overflow",
                {
                    "reason": "no_input_budget",
                    "context_window": profile.context_window,
                    "max_output_tokens": profile.max_output_tokens,
                    "reserve_tokens": profile.safety_margin,
                },
            )
            return {
                "error": (
                    "context_overflow: model window leaves no input budget "
                    f"(context={profile.context_window}, "
                    f"output={profile.max_output_tokens}, "
                    f"reserve={profile.safety_margin})"
                ),
                "steps": steps,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": "context_overflow",
            }
        protocol_tokens = (
            count_tokens(json.dumps(tool_payloads, ensure_ascii=False, default=str))
            if tool_payloads
            else 0
        )
        message_budget = hard_input_limit - protocol_tokens
        if message_budget <= 0:
            await sink.emit(
                "context_overflow",
                {
                    "reason": "tool_schema_overhead",
                    "context_window": profile.context_window,
                    "token_budget": hard_input_limit,
                    "tool_tokens": protocol_tokens,
                },
            )
            return {
                "error": (
                    "context_overflow: tool schemas consume the input budget "
                    f"({protocol_tokens} >= {hard_input_limit})"
                ),
                "steps": steps,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": "context_overflow",
            }
        # The catalog's requested output may be larger than the window allows;
        # use the same clamped value for the provider call and the budget.
        model_max_tokens = min(
            model_max_tokens or profile.max_output_tokens,
            profile.max_output_tokens,
        )
        timeout_seconds = max(
            1, int(snapshot.timeout_seconds or settings.execution_timeout_seconds)
        )

        # Keep deterministic trim aligned with the actual token budget instead
        # of a fixed character cap; 3 chars/token is conservative.
        context_char_budget = min(
            max(4000, int(settings.context_char_budget)),
            max(4000, int(message_budget) * 3),
        )
        # LLM compaction is the semantic fallback before deterministic tool
        # result trimming. It replaces the checkpoint transcript so a tool
        # loop does not pay for the same summary on every step.
        compaction_usage: dict[str, int] = {}
        if message_budget > 0:
            # OpenCode keeps a large reserve (15% or 16k) and a recent tail;
            # the summary gets a meaningful output budget instead of a fixed
            # 2k slice.
            reserve_tokens = min(
                max(DEFAULT_RESERVE_TOKENS, int(profile.context_window * 0.15)),
                max(1024, int(profile.context_window * 0.5)),
            )
            keep_recent_tokens = min(
                DEFAULT_KEEP_RECENT_TOKENS,
                max(512, int(profile.context_window * 0.20)),
            )
            compaction_config = CompactionConfig(
                reserve_tokens=reserve_tokens,
                keep_recent_tokens=keep_recent_tokens,
                summary_max_tokens=min(8192, max(2048, message_budget // 2)),
            )
            compaction_window = message_budget + reserve_tokens
            if should_compact(
                messages,
                context_window=compaction_window,
                config=compaction_config,
            ):
                summary_result = None
                compaction_error: str | None = None
                try:
                    async with asyncio.timeout(min(60, timeout_seconds)):
                        summary_result = await compact_context(
                            model_gateway,
                            model_config_id,
                            messages,
                            context_window=compaction_window,
                            config=compaction_config,
                        )
                except Exception as exc:  # noqa: BLE001 - fall back to trimming
                    compaction_error = str(exc)[:300]
                if summary_result is not None and summary_result.compacted:
                    messages = summary_result.messages
                    compaction_usage = dict(summary_result.usage)
                    await sink.record_compaction(
                        CompactionRecord(
                            summary=summary_result.summary,
                            first_kept_entry_id=(
                                f"index:{summary_result.boundary_index}"
                            ),
                            boundary_index=summary_result.boundary_index,
                            tokens_before=summary_result.tokens_before,
                            tokens_after=summary_result.tokens_after,
                            usage=dict(summary_result.usage),
                        )
                    )
                    await sink.emit(
                        "context_compacted",
                        {
                            "mode": "llm_summary",
                            "step": steps,
                            "tokens_before": summary_result.tokens_before,
                            "tokens_after": summary_result.tokens_after,
                            "summarized_messages": summary_result.summarized_messages,
                            "kept_messages": summary_result.kept_messages,
                            "token_budget": message_budget,
                            "usage": summary_result.usage,
                        },
                    )
                else:
                    await sink.emit(
                        "context_compaction_degraded",
                        {
                            "mode": "deterministic_fallback",
                            "step": steps,
                            "token_budget": message_budget,
                            "reason": compaction_error or "summary_not_smaller",
                        },
                    )

        compacted, saved = trim_messages(
            messages,
            budget_chars=context_char_budget,
            keep_recent=int(settings.context_keep_recent_messages),
        )
        if saved > 0:
            await sink.emit(
                "context_compacted",
                {
                    "chars_saved": saved,
                    "budget_chars": context_char_budget,
                    "messages": len(messages),
                },
            )
        chat_messages = to_chat_messages(compacted)
        chat_messages.append(
            ChatMessage(
                role="system",
                content=render_platform_context(
                    user=user,
                    execution_id=execution_id,
                    snapshot=snapshot,
                    memory=state.get("memory_context", ""),
                    workspace_path=state.get("workspace_path"),
                    workspace_writable=bool(state.get("workspace_writable")),
                ),
            )
        )
        fitted_dicts, tokens_saved = enforce_token_budget(
            [message.model_dump(exclude_none=True) for message in chat_messages],
            budget_tokens=message_budget,
            keep_recent=int(settings.context_keep_recent_messages),
        )
        if tokens_saved > 0:
            await sink.emit(
                "context_compacted",
                {
                    "chars_saved": 0,
                    "budget_chars": int(settings.context_char_budget),
                    "tokens_saved": tokens_saved,
                    "token_budget": message_budget,
                    "messages": len(chat_messages),
                },
            )
        hard_fitted, dropped_messages = enforce_hard_input_limit(
            fitted_dicts, budget_tokens=message_budget
        )
        if hard_fitted is None:
            await sink.emit(
                "context_overflow",
                {
                    "reason": "mandatory_messages_exceed_budget",
                    "context_window": profile.context_window,
                    "token_budget": message_budget,
                    "tool_tokens": protocol_tokens,
                    "messages": len(fitted_dicts),
                },
            )
            return {
                "error": (
                    "context_overflow: mandatory system/user messages exceed "
                    f"the {message_budget}-token input budget"
                ),
                "steps": steps,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": "context_overflow",
            }
        if dropped_messages:
            await sink.emit(
                "context_hard_trimmed",
                {
                    "dropped_messages": dropped_messages,
                    "token_budget": message_budget,
                    "tool_tokens": protocol_tokens,
                },
            )
        fitted_dicts = hard_fitted
        bundle = ContextEngine(settings=settings).build(
            ContextRequest(
                model=profile,
                mandatory_messages=fitted_dicts,
                tools=tool_payloads,
                execution_id=execution_id,
            )
        )
        report = bundle.report
        if retrieval_planner is not None:
            report = report.model_copy(
                update={
                    "retrieval_attempts": int(
                        retrieval_metrics.get("attempts", 0)
                    ),
                    "retrieval_cache_hits": int(
                        retrieval_metrics.get("cache_hits", 0)
                    ),
                    "retrieval_extra_calls": int(
                        retrieval_metrics.get("extra_calls", 0)
                    ),
                    "retrieval_degraded": list(
                        retrieval_metrics.get("degraded") or []
                    ),
                    "retrieval_latency_ms": float(
                        retrieval_metrics.get("latency_ms", 0.0)
                    ),
                }
            )
        get_context_inspector().record(execution_id, report)
        await sink.emit(
            "context_budget_report",
            {
                "phase": "model_call",
                "step": steps,
                "report": report.model_dump(),
                "retrieval": retrieval_metrics,
            },
        )
        chat_messages = to_chat_messages(fitted_dicts)
        prompt_tokens = count_messages_tokens(
            [message.model_dump(exclude_none=True) for message in chat_messages]
        ) + protocol_tokens
        requested_max_tokens = model_max_tokens
        model_max_tokens = fit_output_limit(
            model_max_tokens,
            profile.context_window,
            prompt_tokens,
            reserve_tokens=profile.safety_margin,
        )
        if model_max_tokens != requested_max_tokens:
            await sink.emit(
                "model_output_budget",
                {
                    "requested": requested_max_tokens,
                    "fitted": model_max_tokens,
                    "prompt_tokens": prompt_tokens,
                    "context_window": profile.context_window,
                },
            )

        started = time.perf_counter()
        usage = accumulate_usage(
            state.get("usage", {}),
            int(compaction_usage.get("prompt_tokens", 0)),
            int(compaction_usage.get("completion_tokens", 0)),
            int(compaction_usage.get("total_tokens", 0)),
        )
        call_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        finish_reason = "stop"
        call_completion_tokens = 0
        error: str | None = None
        failure = None
        failure_http_status = None
        failure_operation = None
        retry_after_ms = None
        reasoning_started: float | None = None
        reasoning_chars = 0
        reasoning_total_chars = 0
        thinking_buffer: list[str] = []
        thinking_buffer_chars = 0

        async def flush_thinking() -> None:
            """Coalesce provider deltas so one thought does not become 18k events."""
            nonlocal thinking_buffer, thinking_buffer_chars
            if not thinking_buffer:
                return
            content = "".join(thinking_buffer)
            thinking_buffer = []
            thinking_buffer_chars = 0
            for chunk in _thinking_chunks(content, 2000):
                await sink.emit(
                    "model_thinking_delta",
                    {"content": chunk, "step": steps},
                )

        async def close_reasoning() -> None:
            """Close the current reasoning segment with timing for the UI."""
            nonlocal reasoning_started, reasoning_chars
            await flush_thinking()
            if reasoning_started is None:
                return
            await sink.emit(
                "model_thinking_completed",
                {
                    "step": steps,
                    "chars": reasoning_chars,
                    "duration_ms": int((time.perf_counter() - reasoning_started) * 1000),
                },
            )
            reasoning_started = None
            reasoning_chars = 0

        try:
            async with asyncio.timeout(timeout_seconds):
                stream = model_gateway.stream_chat(
                    model_config_id=model_config_id,
                    messages=chat_messages,
                    tools=specs if supports_tools else (),
                    temperature=snapshot.model.temperature,
                    max_tokens=model_max_tokens or None,
                    **(
                        {"reasoning_effort": reasoning_effort}
                        if reasoning_effort
                        else {}
                    ),
                    **(
                        {"thinking_budget_tokens": thinking_budget}
                        if thinking_budget
                        else {}
                    ),
                    execution_id=execution_id,
                )
                async for event in stream:
                    if event.kind == "thinking" and event.content:
                        if reasoning_started is None:
                            reasoning_started = time.perf_counter()
                        reasoning_chars += len(event.content)
                        reasoning_total_chars += len(event.content)
                        thinking_buffer.append(str(event.content))
                        thinking_buffer_chars += len(event.content)
                        if thinking_buffer_chars >= 800:
                            await flush_thinking()
                    elif event.kind == "delta" and event.content:
                        await close_reasoning()
                        text_parts.append(event.content)
                        await sink.emit(
                            "message_delta",
                            {"content": event.content, "delta": event.content},
                        )
                    elif event.kind == "tool_call" and event.tool_call is not None:
                        await close_reasoning()
                        tool_calls.append(event.tool_call)
                    elif event.kind == "done":
                        await close_reasoning()
                        finish_reason = event.finish_reason or finish_reason
                        call_completion_tokens = event.usage.completion_tokens
                        call_usage = accumulate_usage(
                            call_usage,
                            event.usage.prompt_tokens,
                            event.usage.completion_tokens,
                            event.usage.total_tokens,
                        )
                        usage = accumulate_usage(
                            usage,
                            event.usage.prompt_tokens,
                            event.usage.completion_tokens,
                            event.usage.total_tokens,
                        )
        except TimeoutError:
            error = f"model call timed out after {timeout_seconds}s"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - model errors surface as failed executions
            failure = getattr(exc, "failure", None)
            error = f"model call failed: {exc}"

        # Flush a reasoning buffer on timeout/error too; the provider may have
        # delivered useful thinking before the failure.
        await close_reasoning()

        if failure is not None:
            raw_kind = getattr(failure.kind, "value", str(failure.kind))
            failure_kind = {
                "incomplete_stream": "provider_stream_interrupted",
                "transport": "provider_stream_interrupted",
                "provider_internal": "provider_5xx",
                "rate_limit": "provider_429",
                "timeout": "provider_timeout",
                "authentication": "provider_auth",
                "context_overflow": "context_overflow",
                "invalid_request": "provider_invalid_request",
            }.get(raw_kind, "provider_error")
            retryable = bool(getattr(failure, "retryable", False))
            retry_after_ms = getattr(failure, "retry_after_ms", None)
            failure_http_status = getattr(failure, "http_status", None)
            failure_operation = getattr(failure, "operation", None)
        else:
            failure_kind = (
                _classify_model_failure(error, finish_reason) if error else None
            )
            retryable = failure_kind in {
                "provider_5xx",
                "provider_429",
                "provider_timeout",
                "provider_stream_interrupted",
            }
            retry_after_ms = None
            failure_http_status = None
            failure_operation = None
        latency_ms = int((time.perf_counter() - started) * 1000)
        await sink.record_llm_call(
            LLMCallRecord(
                model_config_id=model_config_id,
                provider=provider,
                model=model_name,
                prompt_tokens=call_usage["prompt_tokens"],
                completion_tokens=call_usage["completion_tokens"],
                total_tokens=call_usage["total_tokens"],
                latency_ms=latency_ms,
                status="failed" if error else "success",
                error=error,
            )
        )
        await sink.emit(
            "llm_call_completed",
            {
                "step": steps,
                "provider": provider,
                "model": model_name,
                "prompt_tokens": call_usage["prompt_tokens"],
                "completion_tokens": call_usage["completion_tokens"],
                "total_tokens": call_usage["total_tokens"],
                "cumulative": dict(usage),
                "duration_ms": latency_ms,
                "status": "failed" if error else "success",
                "error": error,
                "failure_kind": failure_kind,
                "retryable": retryable if failure_kind else None,
                "http_status": failure_http_status,
                "operation": failure_operation,
                "retry_after_ms": retry_after_ms,
                "reasoning_chars": reasoning_total_chars,
            },
        )
        if error and failure_kind:
            await sink.emit(
                "model_call_failed",
                {
                    "step": steps,
                    "failure_kind": failure_kind,
                    "retryable": retryable,
                    "http_status": failure_http_status,
                    "operation": failure_operation,
                    "retry_after_ms": retry_after_ms,
                    "error": error[:500],
                },
            )
            if (
                failure_kind == "context_overflow"
                and not state.get("context_compact_retry")
                and not text_parts
                and not tool_calls
            ):
                trimmed, dropped = enforce_hard_input_limit(
                    messages, budget_tokens=max(256, message_budget // 2)
                )
                if trimmed is not None:
                    await sink.emit(
                        "context_compaction_retry",
                        {
                            "step": steps,
                            "failure_kind": failure_kind,
                            "dropped_messages": dropped,
                            "token_budget": max(256, message_budget // 2),
                        },
                    )
                    return {
                        "messages": trimmed,
                        "steps": steps,
                        "error": None,
                        "pending_tool_calls": [],
                        "final_output": None,
                        "stop_reason": None,
                        "usage": usage,
                        "empty_response_retry": True,
                        "context_compact_retry": True,
                    }
            attempts = int(state.get("model_retry_attempts", 0) or 0)
            timeout_attempts = int(state.get("model_timeout_retry_attempts", 0) or 0)
            retry_limit = (
                3
                if failure_kind == "provider_timeout"
                else 10
            )
            timeout_exhausted = (
                failure_kind == "provider_timeout" and timeout_attempts >= 3
            )
            if (
                retryable
                and attempts < retry_limit
                and not timeout_exhausted
                and not text_parts
                and not tool_calls
                and reasoning_chars == 0
            ):
                # OpenCode-style exponential retry: 2s, 4s, 8s, then 10s.
                delay = min(10.0, 2.0 * (2**attempts))
                if retry_after_ms:
                    delay = max(delay, min(900.0, retry_after_ms / 1000))
                await sink.emit(
                    "model_retry",
                    {
                        "step": steps,
                        "attempt": attempts + 1,
                        "max_attempts": retry_limit,
                        "failure_kind": failure_kind,
                        "retryable": True,
                        "delay_ms": int(delay * 1000),
                        "recovery": "retry_same_provider",
                    },
                )
                await asyncio.sleep(delay)
                return {
                    "messages": messages,
                    "steps": steps,
                    "error": None,
                    "pending_tool_calls": [],
                    "final_output": None,
                    "stop_reason": None,
                    "usage": usage,
                    "empty_response_retry": True,
                    "model_retry_attempts": attempts + 1,
                    "model_timeout_retry_attempts": (
                        timeout_attempts + 1
                        if failure_kind == "provider_timeout"
                        else timeout_attempts
                    ),
                }
            error = f"{failure_kind}: {error}"

        text = "".join(text_parts)
        if not tool_calls and not supports_tools:
            structured = extract_artifact_tool_call(
                text, steps, set(snapshot.tool_names)
            )
            if structured is not None:
                tool_calls.append(structured)
        if tool_calls:
            # Provider ids are untrusted and must be unique/pairable in the
            # whole transcript, not just this batch: tool execution replay is
            # keyed by (execution_id, tool_call_id), so a provider that reuses
            # an id in a later turn must not alias two distinct calls.
            used_ids = _transcript_call_ids(messages)
            normalized_calls: list[ToolCall] = []
            for index, call in enumerate(tool_calls):
                call_id = call.id
                if not call_id or call_id in used_ids:
                    call_id = f"call_{steps}_{index}"
                    while call_id in used_ids:
                        call_id = f"{call_id}_"
                used_ids.add(call_id)
                normalized_calls.append(call.model_copy(update={"id": call_id}))
            tool_calls = normalized_calls
        if step_limit_finalizing and tool_calls:
            await sink.emit(
                "max_steps_tool_calls_dropped",
                {"step": steps, "count": len(tool_calls)},
            )
            tool_calls = []
        max_tokens = model_max_tokens
        has_incomplete_arguments = any(
            "_raw" in (call.arguments or {}) for call in tool_calls
        )
        truncated_tool_calls = (
            has_incomplete_arguments
            and bool(tool_calls)
            and finish_reason in {"length", "max_tokens"}
        )
        malformed_tool_calls = (
            has_incomplete_arguments
            and bool(tool_calls)
            and not truncated_tool_calls
        )
        next_steps = steps + 1
        truncated = (
            finish_reason in {"length", "max_tokens"} or truncated_tool_calls
        )
        continuations = int(state.get("length_continuations", 0) or 0)
        can_continue_output = (
            not step_limit_finalizing
            and bounded_length_outcome(continuations) is TurnOutcome.LENGTH_CONTINUATION
            and steps + 1 < max_iterations
            and not (
                token_budget and int(usage.get("total_tokens", 0)) >= int(token_budget)
            )
        )
        retry_truncated = truncated_tool_calls and can_continue_output
        if truncated:
            truncated_tools = sorted(
                {call.name for call in tool_calls if "_raw" in (call.arguments or {})}
            )
            hint = (
                f"模型输出达到 max_tokens={max_tokens or 'unknown'} 上限"
                + (f"，工具 {', '.join(truncated_tools)} 的参数被截断" if truncated_tools else "，正文可能不完整")
                + "。大文件应分块写入工作区后用 source_path 生成；"
                "也可在模型管理中提高 max_tokens，或缩小本次内容/参数后重试。"
            )
            await sink.emit(
                "model_output_truncated",
                {
                    "finish_reason": finish_reason,
                    "max_tokens": max_tokens,
                    "completion_tokens": call_completion_tokens,
                    "tool_names": truncated_tools,
                    "retry": retry_truncated,
                    "recovery": (
                        "chunked_file_write"
                        if retry_truncated and truncated_tool_calls
                        else None
                    ),
                    "hint": hint,
                },
            )
        if malformed_tool_calls:
            # Invalid JSON is not truncation. Return a paired tool error like
            # OpenCode's tool-input-error path, then let the model retry with
            # complete arguments. Never execute or silently drop the batch.
            replay_calls = [
                call.model_copy(update={"arguments": {}})
                if "_raw" in (call.arguments or {})
                else call
                for call in tool_calls
            ]
            messages.append(
                {
                    "role": "assistant",
                    "content": text,
                    "tool_calls": [call.model_dump() for call in replay_calls],
                }
            )
            for call in tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": truncate_tool_output(
                            json.dumps(
                                tool_error_content(
                                    "tool_failed",
                                    code="invalid_arguments",
                                    error="Tool arguments are not complete valid JSON.",
                                    tool=call.name,
                                    hint=(
                                        "Regenerate this tool call with a complete JSON "
                                        "object. Do not execute partial arguments."
                                    ),
                                    retryable=True,
                                ),
                                ensure_ascii=False,
                                default=str,
                            )
                        ),
                    }
                )
            await sink.emit(
                "tool_call_malformed",
                {
                    "step": steps,
                    "tool_names": sorted({call.name for call in tool_calls}),
                    "raw_chars": {
                        call.name: len(
                            str((call.arguments or {}).get("_raw") or "")
                        )
                        for call in tool_calls
                    },
                },
            )
            return {
                "messages": messages,
                "steps": next_steps,
                "error": None,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": None,
                "usage": usage,
                "empty_response_retry": True,
                "step_limit_finalizing": step_limit_finalizing,
            }
        if truncated_tool_calls:
            # OpenCode semantics: finish=length may have cut tool calls off.
            # Never enqueue a partial JSON call; keep only assistant text and
            # spend one of the bounded output-limit continuations with the same
            # synthetic user instruction used for ordinary length stops.
            messages.append({"role": "assistant", "content": text})
            next_steps = steps + 1
            if can_continue_output:
                messages.append(
                    {"role": "user", "content": LENGTH_CONTINUATION_PROMPT}
                )
                await sink.emit(
                    "model_output_limit_continuation",
                    {
                        "step": steps,
                        "attempt": continuations + 1,
                        "max_attempts": 2,
                        "partial_chars": len(text),
                        "tool_calls_dropped": len(tool_calls),
                        "reason": "truncated_tool_call",
                    },
                )
                return {
                    "messages": messages,
                    "steps": next_steps,
                    "error": None,
                    "pending_tool_calls": [],
                    "final_output": None,
                    "stop_reason": None,
                    "usage": usage,
                    "empty_response_retry": True,
                    "length_continuations": continuations + 1,
                    "reasoning_effort_retry": bool(
                        state.get("reasoning_effort_retry")
                    )
                    or reasoning_effort in {"high", "medium"},
                }
            return {
                "messages": messages,
                "steps": next_steps,
                "error": None,
                "pending_tool_calls": [],
                "final_output": text or None,
                "stop_reason": "output_truncated",
                "usage": usage,
                "empty_response_retry": False,
            }
        if finish_reason in {"length", "max_tokens"}:
            # OpenCode-style output-limit continuation: the attempt is
            # preserved, but no possibly-cut tool call is executed. The next
            # turn gets a synthetic instruction to break work into pieces.
            decision = bounded_length_outcome(continuations)
            if text:
                messages.append({"role": "assistant", "content": text})
            if (
                not step_limit_finalizing
                and decision is TurnOutcome.LENGTH_CONTINUATION
                and steps + 1 < max_iterations
            ):
                messages.append(
                    {"role": "user", "content": LENGTH_CONTINUATION_PROMPT}
                )
                await sink.emit(
                    "model_output_limit_continuation",
                    {
                        "step": steps,
                        "attempt": continuations + 1,
                        "max_attempts": 2,
                        "partial_chars": len(text),
                        "tool_calls_dropped": len(tool_calls),
                    },
                )
                return {
                    "messages": messages,
                    "steps": steps + 1,
                    "error": None,
                    "pending_tool_calls": [],
                    "final_output": None,
                    "stop_reason": None,
                    "usage": usage,
                    "empty_response_retry": True,
                    "length_continuations": continuations + 1,
                    "reasoning_effort_retry": bool(
                        state.get("reasoning_effort_retry")
                    )
                    or reasoning_effort in {"high", "medium"},
                }
            await sink.emit(
                "model_output_limit_exhausted",
                {
                    "step": steps,
                    "continuations": continuations,
                    "partial_chars": len(text),
                    "tool_calls_dropped": len(tool_calls),
                },
            )
            return {
                "messages": messages,
                "steps": steps + 1,
                "error": None,
                "pending_tool_calls": [],
                "final_output": text or None,
                "stop_reason": "output_limit",
                "usage": usage,
                "empty_response_retry": False,
            }

        assistant_message: dict[str, Any] = {"role": "assistant", "content": text}
        if tool_calls:
            assistant_message["tool_calls"] = [call.model_dump() for call in tool_calls]
        messages.append(assistant_message)

        def _abandon_tool_calls(reason: str, *, hint: str, retryable: bool) -> None:
            """Pair calls we will not execute, so the saved transcript stays valid."""

            for call in tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": truncate_tool_output(
                            json.dumps(
                                tool_error_content(
                                    "cancelled",
                                    error=reason,
                                    tool=call.name,
                                    hint=hint,
                                    retryable=retryable,
                                ),
                                ensure_ascii=False,
                                default=str,
                            )
                        ),
                    }
                )

        next_steps = steps + 1
        empty_response = not text.strip() and not tool_calls and not error
        reasoning_only_length = (
            empty_response
            and finish_reason in {"length", "max_tokens"}
            and reasoning_total_chars > 0
        )
        if empty_response and not (
            token_budget and int(usage.get("total_tokens", 0)) >= int(token_budget)
        ):
            attempt = int(state.get("empty_response_attempts", 0))
            retry = attempt < _EMPTY_RESPONSE_MAX_RETRIES and next_steps < max_iterations
            fallback_to_low = (
                retry
                and finish_reason in {"length", "max_tokens"}
                and reasoning_effort in {"high", "medium"}
            )
            await sink.emit(
                "model_empty_response",
                {
                    "attempt": attempt + 1,
                    "retry": retry,
                    "provider": provider,
                    "model": model_name,
                    "finish_reason": finish_reason,
                    "reasoning_effort": reasoning_effort or None,
                    "fallback_reasoning_effort": "low" if fallback_to_low else None,
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("total_tokens", 0),
                    "reasoning_chars": reasoning_total_chars,
                    "reasoning_only_length": reasoning_only_length,
                    "message": (
                        "模型把输出预算用于推理，正在以 low reasoning effort 重试一次。"
                        if fallback_to_low
                        else (
                            "模型未返回有效回答，正在以简短提示重试一次。"
                            if retry
                            else (
                                "模型把输出预算用于推理且没有正文；本轮标记为未完成。"
                                if reasoning_only_length
                                else "模型未返回有效回答；本轮标记为未完成，可继续发送下一条消息。"
                            )
                        )
                    ),
                },
            )
            if retry:
                feedback = (
                    _REASONING_LENGTH_FEEDBACK
                    if reasoning_only_length
                    else _EMPTY_RESPONSE_FEEDBACK
                )
                return {
                    "messages": messages
                    + [{"role": "system", "content": feedback}],
                    "steps": next_steps,
                    "error": None,
                    "pending_tool_calls": [],
                    "final_output": None,
                    "stop_reason": None,
                    "usage": usage,
                    "empty_response_attempts": attempt + 1,
                    "empty_response_retry": True,
                    "reasoning_effort_retry": bool(
                        fallback_to_low or state.get("reasoning_effort_retry")
                    ),
                }
            return {
                "messages": messages,
                "steps": next_steps,
                "error": None,
                "pending_tool_calls": [],
                "final_output": None,
                "stop_reason": "reasoning_exhausted" if reasoning_only_length else "empty_response",
                "usage": usage,
                "empty_response_attempts": attempt + 1,
                "empty_response_retry": False,
            }

        await sink.emit(
            "message_completed",
            {
                "role": "assistant",
                "content": text,
                "tool_calls": [call.model_dump() for call in tool_calls],
                "finish_reason": "tool_calls" if tool_calls else "stop",
                "provider_finish_reason": finish_reason,
            },
        )
        if token_budget and int(usage.get("total_tokens", 0)) >= int(token_budget):
            await sink.emit(
                "budget_exhausted",
                {
                    "kind": "tokens",
                    "used": int(usage.get("total_tokens", 0)),
                    "limit": int(token_budget),
                },
            )
            _abandon_tool_calls(
                "tool call not executed: token budget exhausted",
                hint="额度已用尽，本次调用未执行；补充额度后可重新发起。",
                retryable=False,
            )
            return {
                "messages": messages,
                "steps": next_steps,
                "error": None,
                "pending_tool_calls": [],
                "final_output": text or _last_assistant_text(messages),
                "stop_reason": "token_budget",
                "usage": usage,
                "empty_response_retry": False,
            }
        if error:
            _abandon_tool_calls(
                f"tool call not executed: {error}",
                hint="模型调用失败，本次调用未执行；恢复后重新发起。",
                retryable=True,
            )
            return {
                "messages": messages,
                "steps": next_steps,
                "error": error,
                "pending_tool_calls": [],
                "final_output": None,
                "usage": usage,
                "empty_response_retry": False,
            }
        if tool_calls:
            return {
                "messages": messages,
                "steps": next_steps,
                "error": None,
                "pending_tool_calls": [call.model_dump() for call in tool_calls],
                "final_output": None,
                "stop_reason": None,
                "usage": usage,
                "empty_response_retry": False,
                "reasoning_effort_retry": False,
                "length_continuations": 0,
                "step_limit_finalizing": step_limit_finalizing,
                "knowledge_citations": retrieval_citations,
                "retrieval_metrics": retrieval_metrics,
            }
        return {
            "messages": messages,
            "steps": next_steps,
            "error": None,
            "pending_tool_calls": [],
            "final_output": text,
            "stop_reason": None,
            "usage": usage,
            "empty_response_retry": False,
            "reasoning_effort_retry": False,
            "length_continuations": 0,
            "step_limit_finalizing": step_limit_finalizing,
            "knowledge_citations": retrieval_citations,
            "retrieval_metrics": retrieval_metrics,
        }

    async def tools_node(state: AgentState) -> dict[str, Any]:
        snapshot = AgentSnapshot.model_validate(state["agent_snapshot"])
        execution_id = state.get("execution_id", "")
        pending: list[dict[str, Any]] = list(state.get("pending_tool_calls") or [])
        messages = list(state.get("messages", []))
        discovered = list(state.get("discovered_tool_names") or [])
        bound_tools = set(snapshot.tool_names) | set(discovered)

        pinned_versions = dict(snapshot.tool_versions or {})
        stored_descriptors = [
            ToolDescriptor.model_validate(raw)
            for raw in state.get("tool_descriptors") or []
        ]
        descriptor_map: dict[str, Any] = {}
        plan = list(state.get("plan") or [])
        plan_changed = False
        tool_counts = dict(state.get("tool_call_counts") or {})
        file_versions = dict(state.get("file_versions") or {})
        pending_write_paths: set[str] = set()
        web_citations = list(state.get("web_citations") or [])
        web_urls = {str(citation.get("url") or "") for citation in web_citations}
        web_changed = False
        pending_counts: dict[str, int] = {}
        no_progress = False
        if pending:
            pending_names = {str(call.get("name")) for call in pending}
            for descriptor in stored_descriptors:
                if descriptor.name not in pending_names:
                    continue
                if (
                    descriptor.name not in BASELINE_TOOL_NAMES
                    and descriptor.name not in WORKSPACE_TOOL_NAMES
                    and descriptor.name not in discovered
                ):
                    if pinned_versions and pinned_versions.get(descriptor.name) != descriptor.version:
                        continue
                descriptor_map[descriptor.name] = descriptor

        # Phase 1: resolve every approval before executing anything, so a
        # resumed node never replays already executed tool side effects.
        decisions: dict[int, dict[str, Any]] = {}
        seen_call_ids: set[str] = set()
        for call_index, call in enumerate(pending):
            call_id = str(call.get("id") or "")
            approval_key = f"step:{int(state.get('steps', 0))}:call:{call_index}"
            name = str(call.get("name") or "")
            if not call_id or call_id in seen_call_ids:
                # Provider-supplied ids are untrusted: an empty or duplicate id
                # could let one verdict overwrite another. Fail it shut.
                decisions[call_index] = {
                    "approved": False,
                    "invalid": True,
                    "comment": (
                        f"duplicate tool_call id: {call_id}"
                        if call_id
                        else "empty tool_call id"
                    ),
                }
                continue
            seen_call_ids.add(call_id)
            descriptor = descriptor_map.get(name)
            arguments = dict(call.get("arguments") or {})
            if descriptor is not None and arguments:
                repaired, repaired_changed = repair_tool_arguments(
                    arguments, descriptor.input_schema
                )
                if repaired_changed:
                    call["arguments"] = repaired
                    arguments = repaired
                    await sink.emit(
                        "tool_arguments_repaired",
                        {"tool_name": name, "call_id": call_id},
                    )
            if not phase_allows_tool(str(state.get("phase") or PHASE_BUILD), name):
                decisions[call_index] = {
                    "approved": False,
                    "comment": (
                        f"plan phase is read-only; {name} is not available. "
                        "Finish the plan and wait for the Build handoff."
                    ),
                    "phase_blocked": True,
                }
                continue
            relative, file_reason = check_write(
                workspace_path=state.get("workspace_path"),
                tool_name=name,
                arguments=arguments,
                versions=file_versions,
            )
            if file_reason:
                decisions[call_index] = {
                    "approved": False,
                    "comment": file_reason,
                    "file_blocked": True,
                }
                continue
            if relative is not None:
                if relative in pending_write_paths:
                    decisions[call_index] = {
                        "approved": False,
                        "comment": (
                            f"multiple writes to {relative} in one batch; "
                            "apply them sequentially"
                        ),
                        "file_blocked": True,
                    }
                    continue
                pending_write_paths.add(relative)
            # One decision function for availability, binding, access and
            # approval. Agent config may add approvals; it can never weaken
            # the platform floor.
            policy = decide_tool_call(
                descriptor,
                bound=name in bound_tools,
                access_allowed=True,
                agent_approval_levels=snapshot.approval_risk_levels,
                personal_workspace=bool(state.get("workspace_personal")),
            )
            if policy.effect is PolicyEffect.DENY:
                decisions[call_index] = {
                    "approved": False,
                    "comment": policy.reason,
                    "policy": policy,
                }
                continue
            signature = _tool_signature(name, arguments)
            allowed_so_far = (
                tool_counts.get(signature, 0) + pending_counts.get(signature, 0) + 1
            )
            if allowed_so_far > 2:
                # Mirror the execution gate before prompting: never ask a human
                # to approve a call the loop is going to refuse.
                decisions[call_index] = {
                    "approved": False,
                    "comment": "identical tool call repeated without new information",
                    "repeated": True,
                }
                continue
            if policy.effect is not PolicyEffect.REQUIRE_APPROVAL:
                pending_counts[signature] = pending_counts.get(signature, 0) + 1
                decisions[call_index] = {"approved": True, "comment": "", "policy": policy}
                continue
            raw_arguments = dict(arguments)
            safe_arguments = mask_arguments(
                raw_arguments, getattr(descriptor, "sensitive_fields", ())
            )
            handle = await sink.request_approval(
                tool_call_id=call_id,
                tool_name=name,
                arguments=safe_arguments,
                risk_level=descriptor.risk_level,
                approval_key=approval_key,
            )
            if handle.created:
                await sink.emit(
                    "approval_required",
                    {
                        "approval_id": handle.id,
                        "tool_call_id": call_id,
                        "tool_name": name,
                        "arguments": safe_arguments,
                        "risk_level": descriptor.risk_level,
                        "approval_key": approval_key,
                        "policy": policy.model_dump(mode="json"),
                    },
                )
            raw_decision = interrupt(
                {
                    "approval_id": handle.id,
                    "tool": name,
                    "tool_call_id": call_id,
                    "arguments": safe_arguments,
                    "risk_level": descriptor.risk_level,
                    "approval_key": approval_key,
                    "policy": policy.model_dump(mode="json"),
                }
            )
            decision = _normalize_decision(raw_decision)
            if decision.get("approved"):
                pending_counts[signature] = pending_counts.get(signature, 0) + 1
            decisions[call_index] = decision
            await sink.emit(
                "approval_resolved",
                {
                    "approval_id": handle.id,
                    "tool_call_id": call_id,
                    "tool_name": name,
                    "approved": decision["approved"],
                    "comment": decision["comment"],
                },
            )

        # Phase 2: decide every call first without emitting, execute approved
        # calls concurrently, then emit results strictly in call order.
        tool_messages: list[dict[str, Any]] = []
        outcomes_by_index: dict[int, dict[str, Any]] = {}
        executable: list[dict[str, Any]] = []
        batch_counts: dict[str, int] = {}

        for call_index, call in enumerate(pending):
            call_id = str(call.get("id") or "")
            name = str(call.get("name") or "")
            arguments = dict(call.get("arguments") or {})
            descriptor = descriptor_map.get(name)
            if descriptor is not None and arguments:
                repaired, repaired_changed = repair_tool_arguments(
                    arguments, descriptor.input_schema
                )
                if repaired_changed:
                    call["arguments"] = repaired
                    arguments = repaired
            decision = decisions.get(call_index) or {"approved": False, "comment": ""}
            if decision.get("invalid"):
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "invalid_call",
                    "error": str(decision.get("comment") or "invalid tool call"),
                    "hint": "同一轮工具调用 id 重复或为空；请重新规划并只提交一次。",
                }
                continue
            if decision.get("phase_blocked"):
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "phase_blocked",
                    "error": str(decision.get("comment") or "blocked by phase"),
                    "hint": "Plan 阶段只读；完成计划后平台会进入 Build 阶段再执行写入。",
                    "content_status": "phase_blocked",
                }
                continue
            if decision.get("file_blocked"):
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "file_write_blocked",
                    "error": str(decision.get("comment") or "file write blocked"),
                    "hint": "写入前先用 platform_read_file 读取当前文件；文件已变化时重新读取。",
                    "content_status": "file_write_blocked",
                }
                continue
            policy = decision.get("policy")
            if policy is not None and policy.effect is PolicyEffect.DENY:
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": policy.code,
                    "error": policy.reason,
                    "hint": "策略拒绝该调用；不要重试，改用允许的方式或说明限制。",
                }
                continue
            signature = _tool_signature(name, arguments)
            executed_times = tool_counts.get(signature, 0) + batch_counts.get(
                signature, 0
            )
            if decision.get("repeated") or executed_times >= 2:
                no_progress = True
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "repeated_call",
                    "error": "相同工具调用已连续执行且结果一致，停止重复。",
                    "hint": "不要再次提交相同调用；更换参数、换工具，或说明无法继续。",
                    "no_progress": True,
                    "signature": signature,
                    "streak": executed_times,
                }
                continue
            if not decision.get("approved"):
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "approval_rejected",
                    "error": decision.get("comment") or "rejected by user",
                    "hint": "用户拒绝了本次工具调用；不要重试，先向用户确认下一步。",
                    "status": "rejected",
                    "content_status": "approval_rejected",
                }
                continue
            if descriptor is None or not descriptor.enabled or name not in bound_tools:
                reason = (
                    "tool is not bound to this agent"
                    if name not in bound_tools
                    else "unknown or disabled tool"
                )
                outcomes_by_index[call_index] = {
                    "kind": "denied",
                    "call_id": call_id,
                    "name": name,
                    "code": "tool_unavailable",
                    "error": f"{reason}: {name}",
                    "hint": "该工具未绑定到当前 Agent 或已停用；改用其他工具或说明能力边界。",
                }
                continue
            # Only calls that will actually execute consume the repeat budget.
            batch_counts[signature] = batch_counts.get(signature, 0) + 1
            spec = {
                "call_index": call_index,
                "call_id": call_id,
                "name": name,
                "arguments": arguments,
                "descriptor": descriptor,
                "signature": signature,
            }
            outcomes_by_index[call_index] = {"kind": "execute", "spec": spec}
            executable.append(spec)

        async def _invoke(spec: dict[str, Any]) -> tuple[Any, ...]:
            started = time.perf_counter()
            try:
                result = await tool_gateway.execute(
                    ToolInvocation(
                        execution_id=execution_id,
                        tool_call_id=spec["call_id"],
                        tool_name=spec["name"],
                        arguments=spec["arguments"],
                        user_id=user.user_id,
                        agent_id=snapshot.agent_id,
                        approved=True,
                    ),
                    user,
                )
                return (
                    spec,
                    result.status,
                    result.ok,
                    result.output,
                    result.error,
                    int((time.perf_counter() - started) * 1000),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - tool failures become tool messages
                return (
                    spec,
                    "failed",
                    False,
                    None,
                    str(exc),
                    int((time.perf_counter() - started) * 1000),
                )

        for spec in executable:
            await sink.emit(
                "tool_call_started",
                {
                    "tool_call_id": spec["call_id"],
                    "tool_name": spec["name"],
                    "arguments": mask_arguments(
                        spec["arguments"],
                        getattr(spec["descriptor"], "sensitive_fields", ()),
                    ),
                },
            )

        semaphore = _tool_semaphore(int(settings.tool_max_parallel))

        async def _invoke_limited(spec: dict[str, Any]) -> tuple[Any, ...]:
            async with semaphore:
                return await _invoke(spec)

        raw_outcomes: list[Any] = (
            await asyncio.gather(
                *(_invoke_limited(spec) for spec in executable),
                return_exceptions=True,
            )
            if executable
            else []
        )
        results_by_index: dict[int, tuple[Any, ...]] = {}
        for spec, outcome in zip(executable, raw_outcomes, strict=False):
            if isinstance(outcome, asyncio.CancelledError):
                results_by_index[spec["call_index"]] = (
                    spec,
                    "cancelled",
                    False,
                    None,
                    "tool call cancelled",
                    0,
                )
            elif isinstance(outcome, BaseException):
                results_by_index[spec["call_index"]] = (
                    spec,
                    "failed",
                    False,
                    None,
                    f"tool raised {type(outcome).__name__}: {outcome}",
                    0,
                )
            else:
                results_by_index[spec["call_index"]] = outcome

        async def _emit_denial(outcome: dict[str, Any]) -> None:
            if outcome.get("no_progress"):
                await sink.emit(
                    "no_progress_detected",
                    {
                        "tool_call_id": outcome["call_id"],
                        "tool_name": outcome["name"],
                        "signature": outcome.get("signature"),
                        "streak": outcome.get("streak", 0),
                    },
                )
            content = json.dumps(
                tool_error_content(
                    outcome.get("content_status", "failed"),
                    error=outcome["error"],
                    tool=outcome["name"],
                    code=outcome["code"],
                    hint=outcome["hint"],
                    retryable=False,
                ),
                ensure_ascii=False,
            )
            if outcome.get("code") == "file_write_blocked":
                await sink.emit(
                    "file_write_blocked",
                    {
                        "tool_call_id": outcome["call_id"],
                        "tool_name": outcome["name"],
                        "reason": outcome["error"],
                    },
                )
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": outcome["call_id"],
                    "name": outcome["name"],
                    "content": content,
                }
            )
            await sink.emit(
                "tool_call_completed",
                {
                    "tool_call_id": outcome["call_id"],
                    "tool_name": outcome["name"],
                    "status": outcome.get("status", "denied"),
                    "ok": False,
                    "error": outcome["error"],
                    "error_code": outcome["code"],
                },
            )

        for call_index in range(len(pending)):
            outcome = outcomes_by_index.get(call_index)
            if outcome is None:
                continue
            if outcome["kind"] == "denied":
                await _emit_denial(outcome)
                continue
            spec = outcome["spec"]
            (
                _spec,
                status,
                ok,
                output,
                result_error,
                duration_ms,
            ) = results_by_index[call_index]
            call_id = spec["call_id"]
            name = spec["name"]
            signature = spec["signature"]
            if ok:
                content_obj = {
                    "status": status,
                    "ok": True,
                    "output": output,
                    "error": None,
                }
            else:
                content_obj = tool_error_content(
                    status, error=result_error, output=output, tool=name
                )
            spilled = (
                await spill_tool_output(
                    workspace_path=state.get("workspace_path"),
                    workspace_writable=bool(state.get("workspace_writable")),
                    execution_id=execution_id,
                    call_id=call_id,
                    output=output,
                )
                if "platform_read_file" in bound_tools
                else None
            )
            if spilled is not None:
                content_obj["output"] = spilled
                content_obj["spilled"] = True
                await sink.emit(
                    "tool_result_spilled",
                    {
                        "tool_call_id": call_id,
                        "tool_name": name,
                        "path": spilled["path"],
                        "original_chars": spilled["original_chars"],
                    },
                )
            tool_counts[signature] = tool_counts.get(signature, 0) + 1
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": truncate_tool_output(
                        json.dumps(content_obj, ensure_ascii=False, default=str)
                    ),
                }
            )
            await sink.emit(
                "tool_call_completed",
                {
                    "tool_call_id": call_id,
                    "tool_name": name,
                    "status": status,
                    "ok": ok,
                    "duration_ms": duration_ms,
                    "error": result_error,
                    "output": _event_output_preview(output),
                },
            )
            if ok:
                file_versions = record_success(
                    workspace_path=state.get("workspace_path"),
                    tool_name=name,
                    arguments=arguments,
                    versions=file_versions,
                    truncated=bool(
                        isinstance(output, dict) and output.get("truncated")
                    ),
                )
            if ok and name in _WEB_CITATION_TOOLS and isinstance(output, dict):
                for candidate in _web_citations_from_tool(name, output):
                    if len(web_citations) >= _MAX_WEB_CITATIONS:
                        break
                    url = candidate["url"]
                    if url in web_urls:
                        continue
                    web_urls.add(url)
                    web_citations.append(
                        {
                            "label": f"W{len(web_citations) + 1}",
                            **candidate,
                        }
                    )
                    web_changed = True
            if ok and name == SEARCH_TOOL_NAME and isinstance(output, dict):
                wanted = [
                    str(item.get("name"))
                    for item in output.get("tools") or []
                    if isinstance(item, dict) and item.get("name")
                ]
                known = {descriptor.name for descriptor in stored_descriptors}
                new_names = [
                    candidate
                    for candidate in dict.fromkeys(wanted)
                    if candidate not in known
                ]
                if new_names:
                    try:
                        found = await tool_gateway.describe(new_names, user)
                    except Exception:  # noqa: BLE001 - stale results are not fatal
                        found = []
                    for descriptor in found:
                        if descriptor.enabled and descriptor.name not in known:
                            stored_descriptors.append(descriptor)
                            descriptor_map[descriptor.name] = descriptor
                            discovered.append(descriptor.name)
                            known.add(descriptor.name)
            if ok and name == PLAN_TOOL_NAME and isinstance(output, dict):
                normalized = normalize_plan(output.get("plan"))
                if normalized is not None and normalized != plan:
                    plan = normalized
                    plan_changed = True
                    if task_gateway is not None:
                        # Persist on the task, not the execution: a later
                        # execution continues from the same plan.
                        await task_gateway.apply_plan(execution_id, plan)
                    await sink.emit("plan_updated", {"plan": plan})

        if web_changed:
            await sink.emit(
                "web_citations_updated",
                {"citations": web_citations, "count": len(web_citations)},
            )
        update: dict[str, Any] = {
            "messages": messages + tool_messages,
            "pending_tool_calls": [],
            "error": None,
            "tool_call_counts": tool_counts,
            "web_citations": web_citations,
            "tool_descriptors": [
                descriptor.model_dump() for descriptor in stored_descriptors
            ],
            "discovered_tool_names": discovered,
        }
        used_chars = int(state.get("tool_result_chars", 0) or 0)
        configured_budget = state.get("tool_result_budget_chars")
        phase_budget = (
            int(configured_budget)
            if configured_budget is not None
            else MAX_TOOL_RESULT_CHARS_PER_PHASE
        )
        for message in tool_messages:
            original_chars = len(str(message.get("content") or ""))
            bounded, truncated = truncate_tool_output_to_budget(
                str(message.get("content") or ""),
                max(0, phase_budget - used_chars),
            )
            message["content"] = bounded
            used_chars += len(bounded)
            if truncated:
                await sink.emit(
                    "tool_result_budget_exceeded",
                    {
                        "tool_call_id": message.get("tool_call_id"),
                        "tool_name": message.get("name"),
                        "original_chars": original_chars,
                        "injected_chars": len(bounded),
                        "phase_budget_chars": phase_budget,
                    },
                )
        if plan_changed:
            update["plan"] = plan
        if no_progress:
            update["stop_reason"] = "no_progress"
        update["tool_result_chars"] = used_chars
        update["file_versions"] = file_versions
        return update

    async def advance_phase_node(state: AgentState) -> dict[str, Any]:
        """Move from Plan to Build exactly once, preserving transcript state."""

        if str(state.get("phase") or PHASE_BUILD) != PHASE_PLAN:
            return {}
        messages = list(state.get("messages", []))
        messages.append({"role": "system", "content": BUILD_PHASE_PROMPT})
        step = int(state.get("steps", 0))
        await sink.emit(
            "execution_phase_changed",
            {
                "from": PHASE_PLAN,
                "to": PHASE_BUILD,
                "reason": "plan_complete",
                "step": step,
            },
        )
        return {
            "phase": PHASE_BUILD,
            "phase_start_steps": step,
            "tool_result_chars": 0,
            "messages": messages,
        }

    async def verify_node(state: AgentState) -> dict[str, Any]:
        snapshot = AgentSnapshot.model_validate(state["agent_snapshot"])
        execution_id = state.get("execution_id", "")
        attempts = int(state.get("verification_attempts", 0)) + 1
        if not snapshot.verification_enabled or verifier_gateway is None:
            return {
                "verification_status": "skipped",
                "verification_issues": [],
                "verification_attempts": attempts,
            }

        plan = list(state.get("plan") or [])
        citations = list(state.get("knowledge_citations") or [])
        text = str(state.get("final_output") or "")
        await sink.emit(
            "verification_started",
            {
                "attempt": attempts,
                "plan_steps": len(plan),
                "citations": len(citations),
                "answer_chars": len(text),
            },
        )
        outcome = await verifier_gateway.verify(
            execution_id=execution_id,
            snapshot=snapshot,
            plan=plan,
            output_text=text,
            citations=citations,
        )
        issues = [issue.model_dump() for issue in outcome.issues]
        await sink.emit(
            "verification_completed",
            {
                "status": outcome.status,
                "attempt": attempts,
                "next_action": outcome.next_action,
                "issues": issues,
            },
        )
        if outcome.status == "passed":
            return {
                "verification_status": "passed",
                "verification_issues": [],
                "verification_attempts": attempts,
            }

        max_retries = max(0, int(snapshot.verification_max_retries))
        if attempts <= max_retries:
            messages = list(state.get("messages", []))
            messages.append(
                {"role": "system", "content": completion_feedback(issues)}
            )
            return {
                "verification_status": "failed",
                "verification_issues": issues,
                "verification_attempts": attempts,
                "messages": messages,
                "final_output": None,
                "stop_reason": None,
            }
        # Out of retries: keep the answer, let the execution end as incomplete.
        return {
            "verification_status": "failed",
            "verification_issues": issues,
            "verification_attempts": attempts,
            "stop_reason": "verification_failed",
        }

    def route_after_agent(state: AgentState) -> str:
        if state.get("error"):
            return END
        if state.get("pending_tool_calls"):
            return "tools"
        if state.get("stop_reason") in {
            "max_iterations",
            "token_budget",
            "empty_response",
            "reasoning_exhausted",
            "output_truncated",
            "length",
            "output_limit",
        }:
            # A truncated/empty answer is not a completion claim: keep the
            # reason and do not spend a verification retry on it.
            return END
        if state.get("empty_response_retry"):
            return "agent"
        if str(state.get("phase") or PHASE_BUILD) == PHASE_PLAN:
            return "advance_phase"
        return "verify"

    def route_after_verify(state: AgentState) -> str:
        if state.get("stop_reason") == "verification_failed":
            return END
        if state.get("verification_status") == "failed":
            return "agent"
        return END

    def route_after_tools(state: AgentState) -> str:
        if state.get("error"):
            return END
        if state.get("stop_reason") == "no_progress":
            return END
        if str(state.get("phase") or PHASE_BUILD) == PHASE_PLAN:
            used = int(state.get("steps", 0)) - int(state.get("phase_start_steps", 0))
            if used >= int(state.get("plan_max_steps") or 3):
                return "advance_phase"
        return "agent"

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_node("advance_phase", advance_phase_node)
    graph.add_node("verify", verify_node)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges(
        "agent",
        route_after_agent,
        {
            "agent": "agent",
            "tools": "tools",
            "advance_phase": "advance_phase",
            "verify": "verify",
            END: END,
        },
    )
    graph.add_edge("advance_phase", "agent")
    graph.add_conditional_edges(
        "tools",
        route_after_tools,
        {"agent": "agent", "advance_phase": "advance_phase", END: END},
    )
    graph.add_conditional_edges(
        "verify", route_after_verify, {"agent": "agent", END: END}
    )
    return graph.compile(checkpointer=checkpointer)


__all__ = ["build_agent_graph"]
