"""Permission-scoped, on-demand knowledge retrieval for the Agent loop.

The planner owns the per-execution retrieval budget and cache.  Every query is
authorized by the caller: it only receives the base ids resolved for the
authenticated user, and the knowledge gateway still re-checks ownership and
document status before returning chunks.  A retrieval failure degrades the
answer instead of failing the execution; no result is ever invented.

Cache keys include the user, the authorized base set and the vector index
generation (when the gateway exposes one), so a planner can never reuse another
user's or another index generation's results.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.context import count_tokens
from app.core.contracts import RetrievalChunk, UserContext
from app.core.logging import get_logger

logger = get_logger(__name__)

# Defaults from the delivery plan (configurable once the shared settings
# surface owns retrieval tuning; no per-Agent knob is exposed here).
DEFAULT_EXTRA_RETRIEVALS = 3
DEFAULT_EXTRA_RETRIEVAL_SECONDS = 15.0
DEFAULT_RETRIEVAL_TIMEOUT_SECONDS = 10.0
MAX_QUERY_CHARS = 300
MAX_CACHE_ENTRIES = 64

_EXPLICIT_MARKERS = (
    "知识库",
    "资料",
    "文档",
    "手册",
    "制度",
    "查一下",
    "查查",
    "查阅",
    "检索",
    "搜索一下",
    "根据资料",
    "根据文档",
    "knowledge base",
    "look up",
    "search the docs",
    "according to the document",
)
_TOOL_GAP_MARKERS = (
    "no results",
    "not found",
    "nothing found",
    "no matches",
    "未找到",
    "没有找到",
    "无结果",
    "暂无结果",
    "empty result",
)
_QUERY_ARG_KEYS = ("query", "q", "keyword", "keywords", "search", "term", "text")
_WHITESPACE = re.compile(r"\s+")


class KnowledgeSearchGateway(Protocol):
    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int = 5,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]: ...


@dataclass(frozen=True, slots=True)
class RetrievalDecision:
    query: str
    reason: str


@dataclass(slots=True)
class RetrievalOutcome:
    chunks: list[RetrievalChunk] = field(default_factory=list)
    degraded: bool = False
    error: str | None = None
    latency_ms: float = 0.0
    cache_hit: bool = False
    generation: str | None = None
    mode: str | None = None


async def resolve_retrieval_generation(gateway: Any) -> str | None:
    """Committed index generation used to scope the per-execution cache.

    ``RetrievalService.index_generation(kind)`` is the production contract;
    a plain string attribute remains compatible with older/degraded gateways.
    Unknown generations are bound from the first diagnostics result instead.
    """

    getter = getattr(gateway, "index_generation", None)
    if not callable(getter):
        return str(getter) if isinstance(getter, str) and getter else None
    try:
        value = await getter("knowledge")
    except Exception:  # noqa: BLE001 - optional capability; diagnostics binds it
        logger.warning("failed to resolve retrieval index generation", exc_info=True)
        return None
    return str(value) if value else None


def _normalize(value: str) -> str:
    return _WHITESPACE.sub(" ", str(value or "")).strip()[:MAX_QUERY_CHARS]


def _last_user_text(messages: Sequence[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


def _tool_call_query(call: dict[str, Any]) -> str:
    raw_function = call.get("function")
    function: dict[str, Any] = raw_function if isinstance(raw_function, dict) else {}
    arguments = call.get("arguments") or function.get("arguments") or {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError):
            return ""
    if not isinstance(arguments, dict):
        return ""
    for key in _QUERY_ARG_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return _normalize(value)
    return ""


def _tool_gap_query(messages: Sequence[dict[str, Any]]) -> str:
    """Use the failed search's own query, not the raw tool output, for a retry."""

    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "").lower()
        if not any(marker in content for marker in _TOOL_GAP_MARKERS):
            return ""
        for previous in range(index - 1, -1, -1):
            candidate = messages[previous]
            if candidate.get("role") == "user":
                break
            if candidate.get("role") != "assistant":
                continue
            for call in candidate.get("tool_calls") or []:
                if isinstance(call, dict):
                    query = _tool_call_query(call)
                    if query:
                        return query
        return ""
    return ""


async def resolve_knowledge_scope(
    resolver: Any,
    user: UserContext,
    fallback_ids: Sequence[str] = (),
) -> tuple[list[str], str | None]:
    """Resolve authorized base ids, or report a degraded scope.

    With a resolver, the fallback (an Agent/Workflow snapshot binding) is never
    used: stale ids could belong to another user.  Without one, custom/legacy
    gateways keep their previous snapshot behavior.
    """

    if resolver is None:
        return list(dict.fromkeys(str(item) for item in fallback_ids if item)), None
    try:
        resolved = await resolver(user)
        return list(dict.fromkeys(str(item) for item in resolved if item)), None
    except Exception as exc:  # noqa: BLE001 - retrieval scope must degrade
        logger.warning(
            "failed to resolve personal knowledge scope",
            extra={"error": str(exc)[:300]},
        )
        return [], "scope_resolution_failed"


class RetrievalPlanner:
    """One execution's supplemental retrieval budget, cache and diagnostics."""

    def __init__(
        self,
        *,
        gateway: KnowledgeSearchGateway,
        user: UserContext,
        knowledge_base_ids: Sequence[str],
        top_k: int = 5,
        max_extra_calls: int = DEFAULT_EXTRA_RETRIEVALS,
        time_budget_seconds: float = DEFAULT_EXTRA_RETRIEVAL_SECONDS,
        timeout_seconds: float = DEFAULT_RETRIEVAL_TIMEOUT_SECONDS,
        candidate_max_tokens: int = 0,
        generation: str = "",
        metadata_filter: dict[str, Any] | None = None,
    ) -> None:
        self.gateway = gateway
        self.user = user
        self.knowledge_base_ids = tuple(dict.fromkeys(str(item) for item in knowledge_base_ids if item))
        self.top_k = max(1, int(top_k))
        self.max_extra_calls = max(0, int(max_extra_calls))
        self.time_budget_seconds = max(0.0, float(time_budget_seconds))
        self.timeout_seconds = max(0.0, float(timeout_seconds))
        self.candidate_max_tokens = max(0, int(candidate_max_tokens))
        self.metadata_filter = metadata_filter
        self.generation = str(generation or "") or None
        self._cache_scope = self._scope_key()
        self._cache: dict[str, RetrievalOutcome] = {}
        self._extra_calls = 0
        self._attempts = 0
        self._cache_hits = 0
        self._skipped_budget = 0
        self._degraded: list[str] = []
        self._latency_ms = 0.0
        self._extra_started = time.monotonic()

    # ------------------------------------------------------------------ state

    @property
    def enabled(self) -> bool:
        return bool(self.knowledge_base_ids) and self.max_extra_calls >= 0

    @property
    def extra_calls(self) -> int:
        return self._extra_calls

    def metrics(self) -> dict[str, Any]:
        return {
            "attempts": self._attempts,
            "extra_calls": self._extra_calls,
            "cache_hits": self._cache_hits,
            "skipped_budget": self._skipped_budget,
            "degraded": list(self._degraded),
            "latency_ms": round(self._latency_ms, 2),
            "generation": self.generation,
        }

    # --------------------------------------------------------------- decision

    def decide(
        self,
        state: dict[str, Any],
        messages: Sequence[dict[str, Any]],
    ) -> RetrievalDecision | None:
        """Return at most one supplemental query for this model call."""

        if not self.enabled:
            return None
        if self._extra_calls >= self.max_extra_calls:
            self._skipped_budget += 1
            return None
        elapsed = time.monotonic() - self._extra_started
        if self.time_budget_seconds and elapsed >= self.time_budget_seconds:
            self._skipped_budget += 1
            self._degraded.append("supplemental_time_budget")
            return None

        plan_query = ""
        for item in state.get("plan") or []:
            if isinstance(item, dict) and item.get("status") == "in_progress":
                plan_query = _normalize(str(item.get("title") or ""))
                break
        candidates: list[RetrievalDecision] = []
        if plan_query:
            candidates.append(RetrievalDecision(plan_query, "plan_step"))
        user_text = _normalize(_last_user_text(messages))
        if user_text and any(
            marker in user_text.lower() for marker in _EXPLICIT_MARKERS
        ):
            candidates.append(RetrievalDecision(user_text, "explicit_request"))
        gap_query = _tool_gap_query(messages)
        if gap_query:
            candidates.append(RetrievalDecision(gap_query, "tool_gap"))

        for decision in candidates:
            if self._cached(decision.query) is not None:
                # Same query already answered during this execution: reuse it
                # without spending another call or duplicating citations.
                self._cache_hits += 1
                continue
            return decision
        return None

    # --------------------------------------------------------------- retrieval

    async def retrieve(
        self,
        query: str,
        *,
        reason: str,
        step: int | None = None,
    ) -> RetrievalOutcome | None:
        """Run one authorized search; ``None`` means the budget refused it."""

        text = _normalize(query)
        if not text or not self.knowledge_base_ids:
            return RetrievalOutcome()
        # The cache is generation-bound. Re-read the committed generation
        # before serving a hit so an activation/rollback during a long run
        # cannot reuse chunks from the old vector space.
        generation_locator = getattr(self.gateway, "index_generation", None)
        current_generation = await resolve_retrieval_generation(self.gateway)
        if current_generation:
            self.bind_generation(current_generation)
        elif callable(generation_locator) or isinstance(generation_locator, str):
            # The gateway reports "no active generation": do not serve cached
            # vectors from a generation that was rolled back/deactivated.
            self.bind_generation(None, force=True)
        cached = self._cached(text)
        if cached is not None:
            self._cache_hits += 1
            return RetrievalOutcome(
                chunks=list(cached.chunks),
                degraded=cached.degraded,
                error=cached.error,
                latency_ms=cached.latency_ms,
                cache_hit=True,
                generation=cached.generation,
                mode=cached.mode,
            )
        if reason != "initial":
            if self._extra_calls >= self.max_extra_calls:
                self._skipped_budget += 1
                return None
            elapsed = time.monotonic() - self._extra_started
            if self.time_budget_seconds and elapsed >= self.time_budget_seconds:
                self._skipped_budget += 1
                self._degraded.append("supplemental_time_budget")
                return None
        started = time.perf_counter()
        self._attempts += 1
        if reason != "initial":
            self._extra_calls += 1

        async def _search() -> tuple[
            list[RetrievalChunk], str | None, str | None, bool, str | None
        ]:
            diagnostics_search = getattr(
                self.gateway, "search_with_diagnostics", None
            )
            if callable(diagnostics_search):
                result = await diagnostics_search(
                    knowledge_base_ids=list(self.knowledge_base_ids),
                    query=text,
                    user=self.user,
                    top_k=self.top_k,
                    metadata_filter=self.metadata_filter,
                )
                found = list(result.chunks)
                diagnostics = result.diagnostics
                found_generation = getattr(diagnostics, "generation", None)
                found_mode = getattr(diagnostics, "mode", None)
                found_degraded = bool(getattr(diagnostics, "degraded", False))
                found_error = getattr(diagnostics, "error_code", None)
                detail = getattr(diagnostics, "detail", None) or {}
                if found_error and detail.get("vector_error"):
                    found_error = (
                        f"{found_error}: {str(detail['vector_error'])[:120]}"
                    )
                return (
                    found,
                    found_generation,
                    found_mode,
                    found_degraded,
                    found_error,
                )
            found = list(
                await self.gateway.search(
                    knowledge_base_ids=list(self.knowledge_base_ids),
                    query=text,
                    user=self.user,
                    top_k=self.top_k,
                    metadata_filter=self.metadata_filter,
                )
            )
            return found, None, None, False, None

        try:
            if self.timeout_seconds > 0:
                async with asyncio.timeout(self.timeout_seconds):
                    chunks, generation, mode, degraded, error_text = await _search()
            else:
                chunks, generation, mode, degraded, error_text = await _search()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - retrieval must never fail the run
            latency = (time.perf_counter() - started) * 1000
            self._latency_ms += latency
            label = f"{reason}:{type(exc).__name__}:{str(exc)[:160]}"
            self._degraded.append(label)
            logger.warning(
                "knowledge retrieval degraded",
                extra={"reason": reason, "step": step, "error": str(exc)[:300]},
            )
            return RetrievalOutcome(
                degraded=True,
                error=str(exc)[:300],
                latency_ms=latency,
                generation=self.generation,
            )
        latency = (time.perf_counter() - started) * 1000
        self._latency_ms += latency
        chunks = self._trim_candidates(chunks)
        self.bind_generation(generation)
        if degraded:
            label = f"{reason}:{error_text or 'degraded'}"
            self._degraded.append(label)
        outcome = RetrievalOutcome(
            chunks=chunks,
            degraded=degraded,
            error=error_text,
            latency_ms=latency,
            generation=self.generation,
            mode=mode,
        )
        # A degraded result may be a temporary keyword fallback; do not let it
        # mask a recovered vector generation for the rest of the execution.
        if not degraded and len(self._cache) < MAX_CACHE_ENTRIES:
            self._cache[self._key(text)] = outcome
        return outcome

    def _trim_candidates(self, chunks: list[RetrievalChunk]) -> list[RetrievalChunk]:
        """Cap one retrieval result by candidate tokens; 0 keeps everything."""

        if self.candidate_max_tokens <= 0:
            return chunks
        remaining = self.candidate_max_tokens
        selected: list[RetrievalChunk] = []
        for chunk in chunks:
            tokens = count_tokens(chunk.content)
            if tokens <= remaining:
                selected.append(chunk)
                remaining -= tokens
                continue
            if remaining > 0 and chunk.content:
                ratio = remaining / max(1, tokens)
                keep = max(1, int(len(chunk.content) * ratio))
                selected.append(
                    chunk.model_copy(update={"content": chunk.content[:keep]})
                )
                remaining = 0
            break
        return selected

    def bind_generation(self, generation: str | None, *, force: bool = False) -> None:
        """Bind the cache to the generation actually used by retrieval.

        A switch (or a first successful diagnostics result) invalidates all
        prior entries, so a generation change can never serve stale chunks.
        ``force`` also applies an explicit "no active generation" result.
        """

        resolved = str(generation or "") or None
        if resolved is None and not force:
            return
        if resolved == self.generation:
            return
        self.generation = resolved
        self._cache.clear()
        self._cache_scope = self._scope_key()

    def _scope_key(self) -> str:
        return "|".join(
            (
                self.user.user_id,
                ",".join(sorted(self.knowledge_base_ids)),
                self.generation or "",
            )
        )

    def _key(self, query: str) -> str:
        return f"{self._cache_scope}:{_normalize(query).casefold()}"

    def _cached(self, query: str) -> RetrievalOutcome | None:
        return self._cache.get(self._key(query))


__all__ = [
    "DEFAULT_EXTRA_RETRIEVALS",
    "resolve_knowledge_scope",
    "DEFAULT_EXTRA_RETRIEVAL_SECONDS",
    "DEFAULT_RETRIEVAL_TIMEOUT_SECONDS",
    "KnowledgeSearchGateway",
    "RetrievalDecision",
    "resolve_retrieval_generation",
    "RetrievalOutcome",
    "RetrievalPlanner",
]
