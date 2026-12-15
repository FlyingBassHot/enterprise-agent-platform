"""Runtime adapter over LangGraph.

Depends only on ``app.core.contracts`` gateways and the execution sink
protocol; the execution module owns persistence.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from langgraph.types import Command

from app.core.config import get_settings
from app.core.context import ContextEngine, ContextItem, ContextRequest, count_tokens
from app.core.context.registry import get_context_inspector
from app.core.contracts import (
    AgentSnapshot,
    ChatImage,
    ChatMessage,
    EnvironmentDescriptor,
    EnvironmentGateway,
    KnowledgeGateway,
    ModelGateway,
    RetrievalChunk,
    SkillContext,
    SkillGateway,
    TaskGateway,
    ToolDescriptor,
    ToolGateway,
    UserContext,
    VerifierGateway,
)
from app.core.logging import get_logger
from app.modules.memory.service import MemoryService
from app.modules.runtime.checkpoint import get_checkpointer
from app.modules.runtime.context import (
    MAX_TOOL_RESULT_CHARS_PER_PHASE,
    MEMORY_CONTEXT_TOKENS,
    AgentState,
    ExecutionSink,
    build_context_items,
    build_initial_messages,
    build_system_prompt,
    model_profile_from_resolver,
    render_memory_block,
)
from app.modules.runtime.execution_phase import (
    EXECUTION_STRATEGIES,
    PHASE_BUILD,
    PHASE_PLAN,
    PLAN_PHASE_PROMPT,
    STRATEGY_DIRECT,
    STRATEGY_PLAN_BUILD,
)
from app.modules.runtime.graph import build_agent_graph
from app.modules.runtime.retrieval import (
    RetrievalPlanner,
    resolve_retrieval_generation,
)
from app.modules.tool.builtin import with_baseline_tools, with_workspace_tools

logger = get_logger(__name__)


@dataclass(slots=True)
class RuntimeResult:
    status: str
    output_text: str | None = None
    output_payload: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    approval_ids: list[str] = field(default_factory=list)


def _interrupt_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}



def _memory_hit_id(hit: Any) -> str:
    return str(getattr(hit, "id", "") or "")


def _memory_report(
    *,
    candidates: Sequence[Any],
    accepted: Sequence[ContextItem],
    trimmed: Sequence[dict[str, str]],
    rendered_tokens: int,
    legacy: bool = False,
) -> dict[str, Any]:
    """Budget accounting for memory, plus the accepted items shown in chat."""

    accepted_ids = {
        str(item.metadata.get("memory_id") or "")
        for item in accepted
        if item.source == "memory"
    }
    scopes: dict[str, int] = {}
    for item in accepted:
        if item.source != "memory":
            continue
        report_scope = str(item.metadata.get("scope") or "agent")
        scopes[report_scope] = scopes.get(report_scope, 0) + item.token_count
    dropped = [
        dict(reason) for reason in trimmed
        if str(reason.get("id") or "") not in accepted_ids
    ]
    if legacy:
        if not accepted_ids:
            dropped.append({"id": "legacy", "reason": "memory_budget"})
    else:
        for hit in candidates:
            hit_id = _memory_hit_id(hit)
            if hit_id and hit_id not in accepted_ids and not any(
                reason.get("id") == hit_id for reason in dropped
            ):
                dropped.append({"id": hit_id, "reason": "memory_budget"})
    items: list[dict[str, Any]] = []
    seen_items: set[str] = set()
    for item in accepted:
        if item.source != "memory":
            continue
        metadata = getattr(item, "metadata", {}) or {}
        memory_id = str(metadata.get("memory_id") or "")
        if not memory_id or memory_id in seen_items:
            continue
        seen_items.add(memory_id)
        items.append(
            {
                "id": memory_id,
                "scope": str(metadata.get("scope") or "agent"),
                "kind": str(metadata.get("kind") or "fact"),
                "content": item.content,
                "tokens": item.token_count,
            }
        )
    return {
        "candidates": len(candidates) if not legacy else 1,
        "accepted": len(accepted_ids),
        "tokens": rendered_tokens,
        "max_tokens": MEMORY_CONTEXT_TOKENS,
        "tokens_by_scope": scopes,
        "dropped": dropped,
        "items": items,
    }


class RuntimeService:
    def __init__(
        self,
        *,
        model_gateway: ModelGateway,
        tool_gateway: ToolGateway,
        sink: ExecutionSink,
        skill_gateway: SkillGateway | None = None,
        knowledge_gateway: KnowledgeGateway | None = None,
        checkpointer: Any = None,
        task_gateway: TaskGateway | None = None,
        verifier_gateway: VerifierGateway | None = None,
        environment_gateway: EnvironmentGateway | None = None,
        memory_gateway: MemoryService | None = None,
        artifact_image_loader: (
            Callable[[str, UserContext], Awaitable[ChatImage | None]] | None
        ) = None,
        knowledge_scope_resolver: (
            Callable[[UserContext], Awaitable[Sequence[str]]] | None
        ) = None,
    ) -> None:
        self.model_gateway = model_gateway
        self.tool_gateway = tool_gateway
        self.sink = sink
        self.skill_gateway = skill_gateway
        self.knowledge_gateway = knowledge_gateway
        self.task_gateway = task_gateway
        self.verifier_gateway = verifier_gateway
        self.environment_gateway = environment_gateway
        self.memory_gateway = memory_gateway
        self.artifact_image_loader = artifact_image_loader
        self.knowledge_scope_resolver = knowledge_scope_resolver
        self._checkpointer = checkpointer

    async def _resolve_knowledge_base_ids(
        self, snapshot: AgentSnapshot, user: UserContext
    ) -> tuple[list[str], str | None]:
        """Dynamic personal library for the authenticated user.

        With a resolver (production), the Agent's published ``knowledge_base_ids``
        are never used for retrieval: a stale binding cannot recall another
        user's documents.  Without one (custom/legacy gateway), the snapshot
        binding is still honored for compatibility.
        """

        if not snapshot.retrieval_enabled:
            return [], None
        if self.knowledge_scope_resolver is None:
            return list(snapshot.knowledge_base_ids), None
        try:
            resolved = await self.knowledge_scope_resolver(user)
            return list(dict.fromkeys(str(item) for item in resolved if item)), None
        except Exception as exc:  # noqa: BLE001 - retrieval scope must degrade
            logger.warning(
                "failed to resolve personal knowledge scope",
                extra={"error": str(exc)[:300]},
            )
            return [], "scope_resolution_failed"

    async def _build_retrieval_planner(
        self, snapshot: AgentSnapshot, user: UserContext
    ) -> tuple[RetrievalPlanner | None, str | None]:
        if not snapshot.retrieval_enabled or self.knowledge_gateway is None:
            return None, None
        base_ids, error = await self._resolve_knowledge_base_ids(snapshot, user)
        if error is not None:
            return None, error
        if not base_ids:
            return None, None
        settings = get_settings()
        generation = await resolve_retrieval_generation(self.knowledge_gateway)
        return (
            RetrievalPlanner(
                gateway=self.knowledge_gateway,
                user=user,
                knowledge_base_ids=base_ids,
                top_k=snapshot.retrieval_top_k,
                max_extra_calls=int(settings.retrieval_extra_calls),
                time_budget_seconds=float(settings.retrieval_extra_total_seconds),
                timeout_seconds=float(settings.retrieval_single_timeout_seconds),
                candidate_max_tokens=int(settings.retrieval_candidate_max_tokens),
                generation=generation,
            ),
            None,
        )

    @staticmethod
    def _retrieval_report(
        report: Any, planner: RetrievalPlanner | None
    ) -> Any:
        if planner is None:
            return report
        metrics = planner.metrics()
        return report.model_copy(
            update={
                "retrieval_attempts": int(metrics.get("attempts", 0)),
                "retrieval_cache_hits": int(metrics.get("cache_hits", 0)),
                "retrieval_extra_calls": int(metrics.get("extra_calls", 0)),
                "retrieval_degraded": list(metrics.get("degraded") or []),
                "retrieval_latency_ms": float(metrics.get("latency_ms", 0.0)),
            }
        )

    async def _resolve_checkpointer(self) -> Any:
        if self._checkpointer is not None:
            return self._checkpointer
        return await get_checkpointer()

    async def _resolve_skills(
        self, snapshot: AgentSnapshot, user: UserContext, query: str
    ) -> list[SkillContext]:
        if not snapshot.skill_names or self.skill_gateway is None:
            return []
        try:
            return await self.skill_gateway.resolve_for_agent(
                snapshot.skill_names,
                user,
                agent_id=snapshot.agent_id,
                pinned=snapshot.skill_versions,
                query=query,
            )
        except Exception as exc:  # noqa: BLE001 - bound skills must fail closed
            raise RuntimeError(f"skill resolution failed: {exc}") from exc

    @staticmethod
    def _image_format(mime_type: str) -> str:
        value = (mime_type or "").strip().lower()
        if value.startswith("image/"):
            value = value[len("image/"):]
        if value == "jpg":
            value = "jpeg"
        return value

    async def _load_vision_images(
        self,
        artifact_ids: Sequence[str],
        *,
        user: UserContext,
        resolved: Any,
        settings: Any,
        execution_id: str,
    ) -> list[ChatImage]:
        """Load bounded images for native vision models through the tool ACL.

        Only artifact metadata reaches the event stream; returned images stay
        on the in-memory chat messages handed to the model adapter.
        """
        if not settings.vision_enabled:
            await self.sink.emit(
                "vision_input_skipped",
                {"reason": "vision_disabled", "count": len(artifact_ids)},
            )
            return []
        if resolved is None or not bool(getattr(resolved, "supports_vision", False)):
            await self.sink.emit(
                "vision_input_skipped",
                {"reason": "model_not_vision_capable", "count": len(artifact_ids)},
            )
            return []
        if self.artifact_image_loader is None:
            await self.sink.emit(
                "vision_input_skipped",
                {"reason": "loader_unavailable", "count": len(artifact_ids)},
            )
            return []
        formats = {
            self._image_format(fmt)
            for fmt in (getattr(resolved, "vision_formats", None) or [])
        }
        limit = max(0, int(settings.vision_max_images))
        max_bytes = max(0, int(settings.vision_image_max_mb)) * 1024 * 1024
        selected: list[ChatImage] = []
        skipped: list[dict[str, Any]] = []
        for artifact_id in list(artifact_ids)[:limit]:
            try:
                image = await self.artifact_image_loader(artifact_id, user)
            except Exception:  # noqa: BLE001 - one bad artifact must not block the run
                logger.warning(
                    "failed to load image artifact",
                    extra={"execution_id": execution_id, "artifact_id": artifact_id},
                )
                skipped.append({"artifact_id": artifact_id, "reason": "load_failed"})
                continue
            if image is None:
                skipped.append({"artifact_id": artifact_id, "reason": "unavailable"})
                continue
            image_format = self._image_format(image.mime_type)
            if not image.mime_type.lower().startswith("image/") or (
                formats and image_format not in formats
            ):
                skipped.append(
                    {"artifact_id": artifact_id, "reason": "unsupported_format"}
                )
                continue
            if max_bytes and image.size > max_bytes:
                skipped.append({"artifact_id": artifact_id, "reason": "too_large"})
                continue
            if image.artifact_id is None:
                image = image.model_copy(update={"artifact_id": artifact_id})
            selected.append(image)
        trigger_bytes = max(0, int(settings.vision_total_trigger_mb)) * 1024 * 1024
        target_bytes = max(0, int(settings.vision_total_target_mb)) * 1024 * 1024
        if trigger_bytes and selected:
            total_bytes = sum(image.size for image in selected)
            if total_bytes > trigger_bytes:
                original_count = len(selected)
                while selected and total_bytes > target_bytes:
                    removed = selected.pop(0)
                    total_bytes -= removed.size
                await self.sink.emit(
                    "vision_input_trimmed",
                    {
                        "removed": original_count - len(selected),
                        "kept": len(selected),
                        "bytes": total_bytes,
                    },
                )
        if selected:
            await self.sink.emit(
                "vision_input",
                {
                    "count": len(selected),
                    "artifacts": [
                        {
                            "artifact_id": image.artifact_id,
                            "mime_type": image.mime_type,
                            "size": image.size,
                        }
                        for image in selected
                    ],
                },
            )
        if skipped:
            await self.sink.emit(
                "vision_input_skipped",
                {"count": len(skipped), "artifacts": skipped},
            )
        return selected

    def _graph(
        self,
        snapshot: AgentSnapshot,
        user: UserContext,
        checkpointer: Any,
        skills: list[SkillContext],
        retrieval_planner: RetrievalPlanner | None = None,
    ):
        return build_agent_graph(
            model_gateway=self.model_gateway,
            tool_gateway=self.tool_gateway,
            sink=self.sink,
            user=user,
            skills=skills,
            checkpointer=checkpointer,
            task_gateway=self.task_gateway,
            verifier_gateway=self.verifier_gateway,
            retrieval_planner=retrieval_planner,
        )

    @staticmethod
    def _config(
        execution_id: str,
        snapshot: AgentSnapshot | None,
        *,
        iterations: int | None = None,
    ) -> dict[str, Any]:
        settings = get_settings()
        iterations = int(
            iterations
            or (snapshot.max_iterations if snapshot else settings.execution_max_iterations)
            or settings.execution_max_iterations
        )
        return {
            "configurable": {"thread_id": execution_id},
            "recursion_limit": max(25, iterations * 4 + 10),
        }

    @staticmethod
    def _timeout(snapshot: AgentSnapshot | None) -> int:
        settings = get_settings()
        return max(
            1,
            int(
                (snapshot.timeout_seconds if snapshot else settings.execution_timeout_seconds)
                or settings.execution_timeout_seconds
            ),
        )

    async def run(
        self,
        *,
        execution_id: str,
        snapshot: AgentSnapshot,
        user: UserContext,
        history: Sequence[ChatMessage] = (),
        user_text: str = "",
        variables: dict[str, Any] | None = None,
        workspace_path: str | None = None,
        workspace_writable: bool = False,
        workspace_id: str | None = None,
        workspace_personal: bool = False,
        workspace_owner_id: str | None = None,
        artifact_ids: Sequence[str] = (),
    ) -> RuntimeResult:
        snapshot = with_baseline_tools(snapshot)
        snapshot = with_workspace_tools(
            snapshot,
            workspace_path=workspace_path,
            workspace_writable=workspace_writable,
        )
        settings = get_settings()
        images: list[ChatImage] = []
        resolved_model: Any | None = None
        try:
            resolved_model = await self.model_gateway.resolve(snapshot.model.config_id)
        except Exception:  # noqa: BLE001 - a budget profile must never block the run
            logger.warning(
                "failed to resolve model for context budget",
                extra={"execution_id": execution_id},
            )
        if artifact_ids:
            images = await self._load_vision_images(
                artifact_ids,
                user=user,
                resolved=resolved_model,
                settings=settings,
                execution_id=execution_id,
            )
        profile = model_profile_from_resolver(resolved_model, snapshot, settings)
        hard_input_tokens = max(
            0,
            profile.context_window
            - profile.max_output_tokens
            - profile.safety_margin,
        )
        # Keep tool output well below the input budget. The two-chars-per-token
        # factor is deliberately conservative for mixed Chinese/code output.
        tool_result_budget_chars = max(
            4_000,
            min(MAX_TOOL_RESULT_CHARS_PER_PHASE, hard_input_tokens * 2),
        )

        memory_hits: list[Any] = []
        memory_context = ""
        if self.memory_gateway is not None:
            try:
                retrieve = getattr(self.memory_gateway, "retrieve_items", None)
                if callable(retrieve):
                    memory_hits = list(
                        await retrieve(
                            user.user_id,
                            snapshot.agent_id,
                            user_text,
                            workspace_id=workspace_id,
                            limit=24,
                        )
                    )
                else:
                    # Legacy gateway (and test doubles) without scoped hits.
                    memory_context = await self.memory_gateway.context_for(
                        user.user_id, snapshot.agent_id, user_text
                    )
            except Exception:  # noqa: BLE001 - memory must not block a run
                logger.exception("failed to load long-term memory")
        skills = await self._resolve_skills(snapshot, user, user_text)
        chunks: list[RetrievalChunk] = []
        retrieval_attempted = False
        retrieval_degraded: str | None = None
        retrieval_planner, scope_error = await self._build_retrieval_planner(
            snapshot, user
        )
        if scope_error is not None:
            retrieval_degraded = scope_error
            await self.sink.emit(
                "knowledge_retrieval_failed",
                {
                    "phase": "initial",
                    "reason": scope_error,
                    "degraded": True,
                },
            )
        elif (
            retrieval_planner is None
            and snapshot.retrieval_enabled
            and (snapshot.knowledge_base_ids or self.knowledge_scope_resolver is not None)
            and self.knowledge_gateway is None
        ):
            retrieval_degraded = "gateway_unavailable"
        if retrieval_planner is not None and user_text.strip():
            outcome = await retrieval_planner.retrieve(user_text, reason="initial")
            if outcome is not None:
                chunks = outcome.chunks
                retrieval_attempted = True
                if outcome.degraded:
                    retrieval_degraded = outcome.error or "retrieval_degraded"
                    await self.sink.emit(
                        "knowledge_retrieval_degraded",
                        {
                            "phase": "initial",
                            "reason": outcome.error or "retrieval_degraded",
                            "mode": outcome.mode,
                            "generation": outcome.generation,
                            "count": len(chunks),
                            "degraded": True,
                        },
                    )
                    if not chunks:
                        retrieval_attempted = False
                        await self.sink.emit(
                            "knowledge_retrieval_failed",
                            {
                                "phase": "initial",
                                "reason": outcome.error or "retrieval_degraded",
                                "error": outcome.error,
                                "degraded": True,
                            },
                        )
        if retrieval_degraded == "gateway_unavailable":
            await self.sink.emit(
                "knowledge_retrieval_failed",
                {
                    "phase": "initial",
                    "reason": "gateway_unavailable",
                    "degraded": True,
                },
            )
        environment = await self._open_environment(execution_id, user)
        if environment is not None:
            await self.sink.emit(
                "environment_opened",
                {
                    "kind": environment.kind,
                    "environment_id": environment.environment_id,
                    "resources": [
                        {"id": item.id, "name": item.name, "size": item.size}
                        for item in environment.resources
                    ],
                    "constraints": environment.constraints,
                },
            )
        descriptors: list[ToolDescriptor] = []
        if snapshot.tool_names:
            try:
                descriptors = await self.tool_gateway.describe(snapshot.tool_names, user)
            except Exception as exc:  # noqa: BLE001 - registry failure is fatal here
                return RuntimeResult(status="failed", error=f"failed to resolve tools: {exc}")

        base_messages = [
            {
                "role": "system",
                "content": build_system_prompt(
                    snapshot,
                    variables=variables or {},
                    skills=(),
                    knowledge_chunks=(),
                    knowledge_context_chars=settings.knowledge_context_chars,
                    environment=environment,
                ),
            },
            {"role": "user", "content": user_text},
        ]
        tool_specs = [
            descriptor.to_spec().model_dump()
            for descriptor in descriptors
            if descriptor.enabled
        ]
        engine = ContextEngine(settings=settings, inspector=get_context_inspector())
        legacy_memory = bool(memory_context)
        selected_hits = list(memory_hits)
        trimmed: list[dict[str, str]] = []
        while True:
            candidates = build_context_items(
                memory_hits=selected_hits,
                memory_context=memory_context,
                knowledge_chunks=chunks,
                skills=skills,
                history=history,
                execution_id=execution_id,
            )
            bundle = engine.build(
                ContextRequest(
                    model=profile,
                    mandatory_messages=base_messages,
                    candidates=candidates,
                    tools=tool_specs,
                    execution_id=execution_id,
                )
            )
            accepted = bundle.items
            memory_items = [item for item in accepted if item.source == "memory"]
            if not selected_hits:
                # Legacy string gateway or every scoped hit has been trimmed.
                memory_context = memory_items[0].content if memory_items else ""
                break
            memory_context = render_memory_block(memory_items)
            if count_tokens(memory_context) <= MEMORY_CONTEXT_TOKENS:
                break
            # The engine's per-item limit cannot see the merged wrapper. Drop
            # the lowest-ranked accepted fact and re-allocate from scratch so
            # the report matches what is actually injected.
            drop_id = (
                str(memory_items[-1].metadata.get("memory_id") or "")
                if memory_items
                else ""
            )
            before = len(selected_hits)
            selected_hits = [
                hit for hit in selected_hits if _memory_hit_id(hit) != drop_id
            ]
            if not drop_id or len(selected_hits) == before:
                memory_context = ""
                break
            trimmed.append({"id": drop_id, "reason": "memory_token_limit"})
            memory_context = ""

        bundle = bundle.model_copy(
            update={
                "report": self._retrieval_report(bundle.report, retrieval_planner)
            }
        )
        memory_report = _memory_report(
            candidates=memory_hits,
            accepted=memory_items,
            trimmed=trimmed,
            rendered_tokens=count_tokens(memory_context),
            legacy=legacy_memory,
        )
        logger.info(
            "long-term memory selected: %s",
            {key: value for key, value in memory_report.items() if key != "items"},
        )
        accepted_knowledge_ids = {
            item.reference_id
            for item in accepted
            if item.source == "knowledge" and item.reference_id
        }
        accepted_skill_refs = {
            item.reference_id
            for item in accepted
            if item.source == "skill" and item.reference_id
        }
        accepted_history_indexes = {
            int(item.metadata.get("index", -1))
            for item in accepted
            if item.source == "history" and "index" in item.metadata
        }
        filtered_chunks = [
            chunk for chunk in chunks if chunk.chunk_id in accepted_knowledge_ids
        ]
        filtered_skills = [
            skill
            for skill in skills
            if (skill.version_id or skill.name) in accepted_skill_refs
        ]
        filtered_history = [
            message
            for index, message in enumerate(history)
            if index in accepted_history_indexes
        ]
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
            for index, chunk in enumerate(filtered_chunks, start=1)
        ]
        if retrieval_attempted:
            await self.sink.emit(
                "knowledge_retrieved",
                {"query": user_text, "count": len(citations), "citations": citations},
            )
        if filtered_skills:
            # L2 accounting: record exactly which immutable versions entered
            # this prompt and their estimated token cost.
            await self.sink.emit(
                "skills_loaded",
                {
                    "count": len(filtered_skills),
                    "estimated_tokens": sum(
                        item.estimated_tokens for item in filtered_skills
                    ),
                    "skills": [
                        {
                            "id": item.skill_id,
                            "name": item.name,
                            "version": item.version,
                            "version_id": item.version_id,
                            "estimated_tokens": item.estimated_tokens,
                            "references": list(item.reference_files),
                        }
                        for item in filtered_skills
                    ],
                },
            )
        messages = build_initial_messages(
            snapshot,
            history=filtered_history,
            user_text=user_text,
            variables=variables or {},
            skills=filtered_skills,
            knowledge_chunks=filtered_chunks,
            knowledge_context_chars=settings.knowledge_context_chars,
            environment=environment,
            images=images,
        )
        strategy = (
            snapshot.strategy
            if snapshot.strategy in EXECUTION_STRATEGIES
            else STRATEGY_DIRECT
        )
        phase = PHASE_PLAN if strategy == STRATEGY_PLAN_BUILD else PHASE_BUILD
        execution_token_budget = (
            None if snapshot.token_budget_auto else snapshot.token_budget
        )
        if phase == PHASE_PLAN:
            # Keep the phase contract next to the system prompt, but do not
            # mutate the agent-owned prompt text itself.
            messages.insert(1, {"role": "system", "content": PLAN_PHASE_PROMPT})
            await self.sink.emit(
                "execution_phase_changed",
                {
                    "from": "start",
                    "to": PHASE_PLAN,
                    "reason": "strategy",
                    "step": 0,
                },
            )
        await self.sink.emit(
            "context_budget_report",
            {
                "phase": "initial",
                "report": bundle.report.model_dump(),
                "memory": memory_report,
            },
        )
        plan: list[dict[str, str]] = []
        if self.task_gateway is not None:
            try:
                plan = await self.task_gateway.steps_for_execution(execution_id)
            except Exception:  # noqa: BLE001 - plan loading must not block the run
                logger.exception("failed to load task plan", extra={"execution_id": execution_id})
                plan = []
        state: AgentState = {
            "execution_id": execution_id,
            "agent_snapshot": snapshot.model_dump(),
            "messages": messages,
            "pending_tool_calls": [],
            "steps": 0,
            "final_output": None,
            "error": None,
            "tool_descriptors": [descriptor.model_dump() for descriptor in descriptors],
            "discovered_tool_names": [],
            "memory_context": memory_context,
            "max_iterations": int(
                snapshot.max_iterations or settings.execution_max_iterations
            ),
            "strategy": strategy,
            "phase": phase,
            "phase_start_steps": 0,
            "plan_max_steps": int(snapshot.plan_max_steps or 3),
            "plan": plan,
            "stop_reason": None,
            "verification_status": None,
            "verification_issues": [],
            "verification_attempts": 0,
            "environment": environment.model_dump() if environment else None,
            "workspace_path": workspace_path,
            "workspace_writable": bool(workspace_path) and workspace_writable,
            "workspace_personal": bool(workspace_personal),
            "workspace_owner_id": workspace_owner_id,
            "tool_call_counts": {},
            "tool_result_chars": 0,
            "tool_result_budget_chars": tool_result_budget_chars,
            "file_versions": {},
            "empty_response_attempts": 0,
            "empty_response_retry": False,
            "reasoning_effort_retry": False,
            "model_retry_attempts": 0,
            "model_timeout_retry_attempts": 0,
            "context_compact_retry": False,
            "length_continuations": 0,
            "step_limit_finalizing": False,
            "token_budget": execution_token_budget,
            "usage": {},
            "knowledge_citations": [
                {
                    "label": citation["label"],
                    "chunk_id": citation["chunk_id"],
                    "document_id": citation["document_id"],
                    "document_title": citation["document_title"],
                    "knowledge_base_id": citation["knowledge_base_id"],
                    "score": citation["score"],
                }
                for citation in citations
            ],
            "web_citations": [],
            "context_budget_report": {
                **bundle.report.model_dump(),
                "memory": memory_report,
                "retrieval": (
                    retrieval_planner.metrics() if retrieval_planner else {}
                ),
            },
            "retrieval_metrics": (
                retrieval_planner.metrics() if retrieval_planner else {}
            ),
        }
        checkpointer = await self._resolve_checkpointer()
        graph = self._graph(snapshot, user, checkpointer, skills, retrieval_planner)
        config = self._config(execution_id, snapshot)
        try:
            async with asyncio.timeout(self._timeout(snapshot)):
                result = await graph.ainvoke(state, config)
        except TimeoutError:
            await self._close_environment(execution_id, "failed")
            return RuntimeResult(
                status="failed",
                error=f"execution timed out after {self._timeout(snapshot)}s",
            )
        except asyncio.CancelledError:
            await self._close_environment(execution_id, "cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - graph failures become failed executions
            logger.exception("runtime execution failed", extra={"execution_id": execution_id})
            await self._close_environment(execution_id, "failed")
            return RuntimeResult(status="failed", error=f"runtime error: {exc}")
        outcome = await self._result_from_state(result, execution_id)
        await self._close_environment(execution_id, outcome.status)
        return outcome

    async def resume(
        self,
        *,
        execution_id: str,
        user: UserContext,
        snapshot: AgentSnapshot | None = None,
        decision: dict[str, Any] | None = None,
        interrupt_id: str | None = None,
        extra_iterations: int | None = None,
        extra_tokens: int | None = None,
        workspace_path: str | None = None,
        workspace_writable: bool = False,
        workspace_id: str | None = None,
        workspace_personal: bool = False,
        workspace_owner_id: str | None = None,
    ) -> RuntimeResult:
        # Memory is resolved once on start and lives in the checkpoint, so a
        # resume only needs the same authorized identifier for parity with run.
        _ = workspace_id
        checkpointer = await self._resolve_checkpointer()
        skills = await self._resolve_skills(snapshot, user, "") if snapshot else []
        resume_planner: RetrievalPlanner | None = None
        if snapshot is not None:
            resume_planner, scope_error = await self._build_retrieval_planner(
                snapshot, user
            )
            if scope_error is not None:
                await self.sink.emit(
                    "knowledge_retrieval_failed",
                    {
                        "phase": "resume",
                        "reason": scope_error,
                        "degraded": True,
                    },
                )
        graph = self._graph(  # type: ignore[arg-type]
            snapshot, user, checkpointer, skills, resume_planner
        )
        config = self._config(execution_id, snapshot)
        await self._open_environment(execution_id, user)
        # Workspace grants can be revoked between runs: refreshed facts travel
        # with the resume so resumed L0 never keeps a stale path. Interrupt
        # resumes carry them on the Command itself; updating the checkpoint
        # first would replace the pending interrupt.
        workspace_updates: dict[str, Any] = {
            "workspace_path": workspace_path,
            "workspace_writable": bool(workspace_path) and workspace_writable,
            "workspace_personal": bool(workspace_personal),
            "workspace_owner_id": workspace_owner_id,
            "empty_response_attempts": 0,
            "empty_response_retry": False,
            "reasoning_effort_retry": False,
            "model_retry_attempts": 0,
            "context_compact_retry": False,
            "length_continuations": 0,
            "stop_reason": None,
        }
        if (extra_iterations or extra_tokens) and decision is None and interrupt_id is None:
            # Raising the budget before resuming is what turns an exhausted run
            # into progress instead of an immediate second stop. The graph ended
            # on the agent node, so re-enter through "tools" to schedule it again.
            # `error` must be cleared too: a max_iterations stop without partial
            # text stores one, and both routing functions end the graph on it.
            updates: dict[str, Any] = {
                "stop_reason": None,
                "final_output": None,
                "error": None,
                "pending_tool_calls": [],
                **workspace_updates,
            }
            if self.task_gateway is not None:
                try:
                    fresh_plan = await self.task_gateway.steps_for_execution(execution_id)
                except Exception:  # noqa: BLE001 - keep the checkpointed plan
                    logger.exception(
                        "failed to reload task plan", extra={"execution_id": execution_id}
                    )
                    fresh_plan = []
                if fresh_plan:
                    # Another execution of the same task may have advanced the
                    # plan; resuming on a stale copy would later delete its steps.
                    updates["plan"] = fresh_plan
            current_iterations = await self._current_iterations(graph, config, snapshot)
            if extra_iterations:
                updates["max_iterations"] = min(
                    200, current_iterations + max(1, int(extra_iterations))
                )
            if extra_tokens:
                current_tokens = await self._current_token_budget(graph, config, snapshot)
                updates["token_budget"] = current_tokens + max(1, int(extra_tokens))
            await graph.aupdate_state(config, updates, as_node="tools")
            # Raise the graph recursion limit to whichever budget is now in
            # force; otherwise a resumed long run dies on the old limit.
            config = self._config(
                execution_id,
                snapshot,
                iterations=updates.get("max_iterations") or current_iterations,
            )
        if decision is None and interrupt_id is None:
            if not (extra_iterations or extra_tokens):
                await graph.aupdate_state(config, workspace_updates, as_node="tools")
            graph_input: Any = None
        elif interrupt_id:
            graph_input = Command(
                resume={interrupt_id: decision}, update=workspace_updates
            )
        else:
            graph_input = Command(resume=decision, update=workspace_updates)
        try:
            async with asyncio.timeout(self._timeout(snapshot)):
                result = await graph.ainvoke(graph_input, config)
        except TimeoutError:
            await self._close_environment(execution_id, "failed")
            return RuntimeResult(
                status="failed",
                error=f"execution timed out after {self._timeout(snapshot)}s",
            )
        except asyncio.CancelledError:
            await self._close_environment(execution_id, "cancelled")
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("runtime resume failed", extra={"execution_id": execution_id})
            await self._close_environment(execution_id, "failed")
            return RuntimeResult(status="failed", error=f"runtime error: {exc}")
        outcome = await self._result_from_state(result, execution_id)
        await self._close_environment(execution_id, outcome.status)
        return outcome

    async def _open_environment(
        self, execution_id: str, user: UserContext
    ) -> EnvironmentDescriptor | None:
        if self.environment_gateway is None:
            return None
        try:
            return await self.environment_gateway.open(execution_id=execution_id, user=user)
        except Exception:  # noqa: BLE001 - missing workspace must not block the run
            logger.exception(
                "failed to open environment", extra={"execution_id": execution_id}
            )
            return None

    async def _close_environment(self, execution_id: str, status: str) -> None:
        # A paused run keeps its environment: resume closes it.
        if self.environment_gateway is None or status == "waiting_approval":
            return
        try:
            await self.environment_gateway.close(execution_id)
        except Exception:  # noqa: BLE001 - closing is best effort
            logger.exception(
                "failed to close environment", extra={"execution_id": execution_id}
            )

    async def _current_iterations(
        self,
        graph: Any,
        config: dict[str, Any],
        snapshot: AgentSnapshot | None,
    ) -> int:
        settings = get_settings()
        fallback = int(
            (snapshot.max_iterations if snapshot else settings.execution_max_iterations)
            or settings.execution_max_iterations
        )
        try:
            saved = await graph.aget_state(config)
        except Exception:  # noqa: BLE001 - missing checkpoint means nothing to extend
            return fallback
        values = dict(getattr(saved, "values", {}) or {})
        return int(values.get("max_iterations") or fallback)

    async def _current_token_budget(
        self,
        graph: Any,
        config: dict[str, Any],
        snapshot: AgentSnapshot | None,
    ) -> int:
        if snapshot is not None and snapshot.token_budget_auto:
            return 0
        fallback = int(
            (snapshot.token_budget if snapshot else 0)
            or get_settings().execution_token_budget
            or 0
        )
        try:
            saved = await graph.aget_state(config)
        except Exception:  # noqa: BLE001 - missing checkpoint means nothing to extend
            return fallback
        values = dict(getattr(saved, "values", {}) or {})
        return int(values.get("token_budget") or fallback)

    async def _result_from_state(self, result: Any, execution_id: str) -> RuntimeResult:
        state: dict[str, Any] = result if isinstance(result, dict) else {}
        interrupts = state.get("__interrupt__") or []
        usage = dict(state.get("usage") or {})
        messages = state.get("messages") or []
        last_assistant = next(
            (item for item in reversed(messages) if item.get("role") == "assistant"), {}
        )
        stop_reason = state.get("stop_reason")
        verification_status = state.get("verification_status")
        context_report = state.get("context_budget_report")
        memory_report = (
            context_report.get("memory")
            if isinstance(context_report, dict)
            else {}
        ) or {}
        output_payload = {
            "steps": state.get("steps", 0),
            "tool_calls": last_assistant.get("tool_calls") or [],
            "knowledge_citations": state.get("knowledge_citations") or [],
            "web_citations": state.get("web_citations") or [],
            "plan": state.get("plan") or [],
            "strategy": state.get("strategy") or "direct",
            "phase": state.get("phase") or "build",
            "verification": {
                "status": verification_status or "skipped",
                "attempts": state.get("verification_attempts", 0),
                "issues": state.get("verification_issues") or [],
            },
            "retrieval": state.get("retrieval_metrics") or {},
            "memory_report": memory_report,
        }
        if stop_reason:
            output_payload["stop_reason"] = stop_reason
            output_payload["partial"] = stop_reason in {
                "max_iterations",
                "verification_failed",
                "no_progress",
                "token_budget",
                "output_truncated",
                "length",
                "output_limit",
                "reasoning_exhausted",
            }
        if state.get("token_budget"):
            output_payload["token_budget"] = int(state["token_budget"])
        if interrupts:
            approval_ids: list[str] = []
            interrupt_map: dict[str, str] = {}
            for item in interrupts:
                value = getattr(item, "value", None)
                interrupt_id = getattr(item, "id", None)
                if isinstance(item, dict):
                    value = item.get("value", value)
                    interrupt_id = item.get("id", interrupt_id)
                payload = _interrupt_payload(value)
                approval_id = payload.get("approval_id")
                if approval_id and interrupt_id:
                    interrupt_map[str(approval_id)] = str(interrupt_id)
                if approval_id:
                    approval_ids.append(str(approval_id))
            if interrupt_map:
                await self.sink.attach_interrupt_ids(interrupt_map)
            return RuntimeResult(
                status="waiting_approval",
                output_text=last_assistant.get("content") or None,
                output_payload=output_payload,
                usage=usage,
                approval_ids=approval_ids,
            )
        error = state.get("error")
        if error:
            return RuntimeResult(
                status="failed",
                output_text=last_assistant.get("content") or None,
                output_payload=output_payload,
                usage=usage,
                error=str(error),
            )
        final_output = state.get("final_output")
        if stop_reason == "no_progress" and final_output is None:
            return RuntimeResult(
                status="failed",
                output_text=None,
                output_payload=output_payload,
                usage=usage,
                error="no_progress: identical tool call repeated without new information",
            )
        if stop_reason == "token_budget" and final_output is None:
            return RuntimeResult(
                status="failed",
                output_text=None,
                output_payload=output_payload,
                usage=usage,
                error="token_budget: execution stopped at the token cap before producing an answer",
            )
        if stop_reason in {
            "max_iterations",
            "verification_failed",
            "token_budget",
        } and final_output is not None:
            return RuntimeResult(
                status="incomplete",
                output_text=str(final_output),
                output_payload=output_payload,
                usage=usage,
            )
        if stop_reason == "empty_response" and final_output is None:
            return RuntimeResult(
                status="incomplete",
                output_text=None,
                output_payload=output_payload,
                usage=usage,
                error="模型未返回有效回答；本轮未完成，可继续发送下一条消息。",
            )
        if stop_reason == "output_truncated":
            return RuntimeResult(
                status="incomplete",
                output_text=str(final_output) if final_output else None,
                output_payload=output_payload,
                usage=usage,
                error=(
                    "工具参数被 max_tokens 截断，平台未执行该调用；"
                    "请重试或改用分块写入工作区后生成文件。"
                ),
            )
        if stop_reason == "output_limit":
            return RuntimeResult(
                status="incomplete",
                output_text=str(final_output) if final_output else None,
                output_payload=output_payload,
                usage=usage,
                error=(
                    "模型连续达到输出上限，已用完两次续接；"
                    "请拆分任务或降低 reasoning effort 后重试。"
                ),
            )
        if stop_reason == "reasoning_exhausted":
            return RuntimeResult(
                status="incomplete",
                output_text=str(final_output) if final_output else None,
                output_payload=output_payload,
                usage=usage,
                error=(
                    "模型把全部输出预算用于内部推理，没有产生正文或工具调用；"
                    "请降低 reasoning effort、换用非推理模型，或拆分任务后重试。"
                ),
            )
        if stop_reason == "length":
            return RuntimeResult(
                status="incomplete",
                output_text=str(final_output) if final_output else None,
                output_payload=output_payload,
                usage=usage,
                error=(
                    "模型输出达到 max_tokens 上限，回答或工具调用可能不完整；"
                    "本轮标记为未完成，可缩小任务或提高输出预算后重试。"
                ),
            )
        if final_output is None:
            return RuntimeResult(
                status="failed",
                output_text=None,
                output_payload=output_payload,
                usage=usage,
                error="agent finished without producing an answer",
            )
        return RuntimeResult(
            status="completed",
            output_text=str(final_output),
            output_payload=output_payload,
            usage=usage,
        )


__all__ = ["RuntimeResult", "RuntimeService"]
