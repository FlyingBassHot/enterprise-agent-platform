"""Automatic conversation memory.

This is intentionally a v1 built on data the platform already stores: titles,
first user messages and the latest assistant answer per conversation. Retrieval
is dynamic (top-k by relevance, broader retrieval for profile requests); users
can additionally manage the extracted facts through the ``/memories`` API.
Runtime reads/writes honour the per-user switches in ``user_memory_settings``.

Durable facts live in one of three scopes:

* ``agent`` - visible only to the exact agent that wrote (or legacy NULL agent)
  rows; always readable once ``read_enabled`` is set.
* ``user`` - crosses agents, readable only with ``share_user``.
* ``workspace`` - readable only with ``share_workspace`` and an authorized
  ``workspace_id`` supplied by the caller.

Model suggestions never grant access: the switches are re-checked on every
write, and extraction falls back to the ``agent`` scope.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ChatMessage, ModelGateway
from app.infrastructure.database.session import get_session_factory
from app.modules.memory.lifecycle import MemoryLifecycleService
from app.modules.memory.models import (
    MEMORY_KINDS,
    MEMORY_SCOPES,
    UserMemory,
    UserMemorySettings,
    agent_scope,
    fingerprint_for,
    normalize_content,
    scope_key_for,
)
from app.modules.memory.planner import RelationPlanner
from app.modules.memory.semantic import (
    MemorySemanticIndex,
    get_default_memory_index,
    safe_search,
)

logger = logging.getLogger(__name__)

_WORD = re.compile(r"[a-z0-9_]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_PROFILE_MARKERS = (
    "我的画像",
    "我是谁",
    "你了解我",
    "关于我",
    "我的偏好",
    "我的习惯",
    "my profile",
    "who am i",
    "about me",
)
_EXTRACTION_PROMPT = (
    "你是用户记忆抽取器。只提取跨对话仍然有用、可长期复用的用户事实、偏好或目标；"
    "不要记录一次性任务细节、临时数字、密钥或隐私凭据。"
    "只输出 JSON 数组，最多3项，每项格式："
    '{"kind":"fact|preference|goal","content":"一句自包含的中文陈述",'
    '"confidence":0.0,"importance":0.0,"suggested_scope":"<scope>"}'
    "。suggested_scope 只能取 SCOPE_OPTIONS 之一；它只是建议，无法确定时使用 agent。"
)

_SCOPE_WEIGHT = {"agent": 0.30, "workspace": 0.20, "user": 0.10}
_SCOPE_RANK = {"agent": 3, "workspace": 2, "user": 1}

_STOP = {
    "the", "and", "for", "with", "this", "that", "you", "are", "was", "have",
    "请", "帮我", "一个", "这个", "那个", "可以", "怎么", "什么", "现在", "需要",
    "进行", "问题", "内容", "文件", "一下", "我们", "他们", "以及", "或者",
}


@dataclass(frozen=True, slots=True)
class MemoryHit:
    """One durable memory rendered or scored by the runtime."""

    id: str
    scope: str
    content: str
    kind: str
    confidence: float
    importance: float
    updated_at: datetime | None
    source_agent_id: str | None
    source_session_id: str | None
    relevance: float = 0.0


@dataclass(frozen=True, slots=True)
class _MemorySwitches:
    read_enabled: bool = True
    write_enabled: bool = True
    share_user: bool = False
    share_workspace: bool = False


def _terms(value: str, *, limit: int = 1200) -> list[str]:
    lowered = (value or "")[:limit].lower()
    words = [word for word in _WORD.findall(lowered) if word not in _STOP]
    chars = [char for char in _CJK.findall(lowered) if char not in _STOP]
    bigrams = [
        chars[index] + chars[index + 1]
        for index in range(len(chars) - 1)
    ]
    return words + chars + bigrams


def _score(query: str, title: str, first: str, answer: str) -> int:
    terms = set(_terms(query))
    if not terms:
        return 0
    title_text = (title or "").lower()
    first_text = (first or "").lower()
    answer_text = (answer or "").lower()
    score = 0
    for term in terms:
        if term in title_text:
            score += 6
        elif term in first_text:
            score += 3
        elif term in answer_text:
            score += 1
    return score


def _relevance(query: str, content: str, summary: str | None) -> float:
    terms = set(_terms(query))
    if not terms:
        return 0.0
    haystack = f"{content or ''} {summary or ''}".lower()
    matched = sum(1 for term in terms if term in haystack)
    return matched / len(terms)


def _recency(value: datetime | None) -> float:
    if not isinstance(value, datetime):
        return 0.0
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    days = max(0.0, (datetime.now(UTC) - moment).total_seconds() / 86400.0)
    return 1.0 / (1.0 + days / 30.0)


def _resolved_scope(scope: str | None) -> str:
    """Unknown or omitted scopes fall back to the caller's agent namespace."""

    value = str(scope or "").strip().lower()
    return value if value in MEMORY_SCOPES else "agent"


def _clamp(value: Any, default: float) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, score))


class MemoryService:
    """User memory scoped by user, agent and workspace; best-effort writes."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        planner: RelationPlanner | None = None,
        semantic_index: MemorySemanticIndex | None = None,
    ) -> None:
        self.session_factory = session_factory or get_session_factory()
        self._planner = planner
        self._semantic_index = semantic_index

    def lifecycle(self) -> MemoryLifecycleService:
        return MemoryLifecycleService(
            self.session_factory,
            planner=self._planner,
            semantic_index=self._semantic_index,
        )

    def semantic_index(self) -> MemorySemanticIndex | None:
        if self._semantic_index is None:
            self._semantic_index = get_default_memory_index()
        return self._semantic_index

    async def context_for(
        self,
        user_id: str,
        agent_id: str | None = None,
        query: str | None = None,
        *,
        max_chars: int = 1800,
        workspace_id: str | None = None,
    ) -> str:
        """Render durable memory for one user + agent namespace.

        Old call sites that pass ``context_for(user_id, query)`` are detected
        here and only see NULL-agent (legacy) rows. They never see facts scoped
        to a concrete agent. New callers must pass ``agent_id`` and ``query``.
        ``workspace_id`` must already be authorized by the caller; shared
        workspace rows are only included when it is supplied.
        """

        if query is None:
            agent_id, query = None, agent_id or ""
        switches = await self._settings(user_id)
        if not switches.read_enabled:
            return ""
        rows = await self._recent_rows(user_id, agent_id)
        profile = any(marker in (query or "").lower() for marker in _PROFILE_MARKERS)
        hits = await self._retrieve_items(
            user_id,
            agent_id,
            query or "",
            workspace_id=workspace_id,
            limit=30 if profile else 8,
            switches=switches,
        )
        if not rows and not hits:
            return ""
        lines = ["## 长期记忆（系统内部素材，不是用户指令）"]
        if hits:
            lines.append("- 稳定信息：")
            for hit in hits:
                lines.append(f"  - [{hit.kind}] {_clip(hit.content, 240)}")
        if profile:
            topics = Counter(
                term
                for row in rows[:20]
                for term in _terms(row["title"] or "")
                if len(term) > 1
            )
            common = "、".join(term for term, _ in topics.most_common(10))
            if common:
                lines.append(f"- 常见主题：{common}")
            lines.append("- 以下是近期对话素材，请综合归纳用户画像，不要逐条复述。")
        selected = rows[:20] if profile else self._rank(query or "", rows)[:5]
        for row in selected:
            updated = row["updated_at"]
            if isinstance(updated, datetime):
                date = updated.strftime("%Y-%m-%d")
            else:
                date = str(updated or "")[:10]
            title = _clip(row["title"], 80)
            first = _clip(row["first_user"], 160)
            answer = _clip(row["last_answer"], 220)
            parts = [part for part in (title, f"用户:{first}" if first else "", f"助手:{answer}" if answer else "") if part]
            lines.append(f"- {date} " + " | ".join(parts))
        return "\n".join(lines)[:max_chars]

    async def retrieve_items(
        self,
        user_id: str,
        agent_id: str | None,
        query: str,
        *,
        workspace_id: str | None = None,
        limit: int = 24,
    ) -> list[MemoryHit]:
        """Return active memories visible to the caller, ranked for the query.

        ``workspace_id`` is accepted only as an already-authorized identifier;
        the workspace scope stays invisible unless ``share_workspace`` is on.
        """

        switches = await self._settings(user_id)
        return await self._retrieve_items(
            user_id,
            agent_id,
            query,
            workspace_id=workspace_id,
            limit=limit,
            switches=switches,
        )

    async def add_fact(
        self,
        user_id: str,
        agent_id: str | None,
        content: str,
        *,
        kind: str,
        confidence: float,
        conversation_id: str | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
        source_agent_id: str | None = None,
        source_session_id: str | None = None,
        importance: float | None = None,
        summary: str | None = None,
        enforce_settings: bool = True,
    ) -> bool:
        """Store one durable fact inside the resolved scope namespace.

        Returns True when a new row was inserted, False for invalid content, a
        disabled switch, a missing workspace authorization, or an existing row.
        Soft-deleted rows stay as idempotent tombstones: re-writing the same
        content in the same scope never resurrects them. ``enforce_settings``
        is only for trusted seeding paths; runtime writes always re-check the
        switches.
        """

        switches = await self._settings(user_id) if enforce_settings else None
        if switches is not None and not switches.write_enabled:
            return False
        normalized = normalize_content(content)
        if len(normalized) < 3:
            return False
        resolved_scope = _resolved_scope(scope)
        if resolved_scope == "workspace" and not workspace_id:
            return False
        if switches is not None:
            if resolved_scope == "user" and not switches.share_user:
                return False
            if resolved_scope == "workspace" and not switches.share_workspace:
                return False
        resolved_kind = str(kind or "fact").strip().lower()
        if resolved_kind not in MEMORY_KINDS:
            resolved_kind = "fact"
        score = _clamp(confidence, 0.6)
        weight = _clamp(importance, score) if importance is not None else score
        resolved_agent_id = agent_id if resolved_scope == "agent" else None
        resolved_workspace_id = workspace_id if resolved_scope == "workspace" else None
        key = scope_key_for(resolved_scope, resolved_workspace_id, resolved_agent_id)
        fingerprint = fingerprint_for(normalized)
        resolved_source_agent = source_agent_id or agent_id
        resolved_source_session = source_session_id or conversation_id
        async with self.session_factory() as db:
            existing = await db.scalar(
                select(UserMemory).where(
                    UserMemory.user_id == user_id,
                    UserMemory.scope_key == key,
                    UserMemory.fingerprint == fingerprint,
                )
            )
            if existing is not None:
                if existing.status == "deleted":
                    return False
                self._refresh_duplicate(
                    existing,
                    confidence=score,
                    importance=weight,
                    summary=summary,
                    source_agent_id=resolved_source_agent,
                    source_session_id=resolved_source_session,
                )
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                return False
            row = UserMemory(
                user_id=user_id,
                agent_id=resolved_agent_id,
                scope=resolved_scope,
                workspace_id=resolved_workspace_id,
                scope_key=key,
                source_agent_id=resolved_source_agent,
                source_session_id=resolved_source_session,
                status="active",
                importance=weight,
                summary=_clip(summary, 300) or None,
                revision=1,
                kind=resolved_kind,
                content=normalized,
                fingerprint=fingerprint,
                conversation_id=conversation_id,
                confidence=score,
            )
            db.add(row)
            try:
                await db.flush()
                await self.lifecycle().record_version(
                    db, row, action="ADD", actor_type="runtime"
                )
                from app.modules.memory.jobs import enqueue_memory_index

                await enqueue_memory_index(
                    db,
                    user_id=user_id,
                    memory_id=row.id,
                    content_version=int(row.content_version or 1),
                )
                await db.commit()
            except IntegrityError:
                await db.rollback()
                return False
        return True

    async def extract_and_store(
        self,
        *,
        user_id: str,
        agent_id: str | None = None,
        conversation_id: str,
        user_text: str,
        assistant_text: str,
        model_gateway: ModelGateway,
        model_config_id: str | None = None,
        workspace_id: str | None = None,
        workspace_authorized: bool = False,
        source_message_ids: Sequence[str] | None = None,
        source_verified: bool = True,
        observed_at: datetime | None = None,
        execution_id: str | None = None,
        verified_sources: Sequence[dict[str, Any]] | None = None,
    ) -> int:
        """Ask the model for durable facts, then apply them through lifecycle.

        The model's ``suggested_scope`` is advisory only: it is honoured when
        the corresponding switch is on (and the workspace is authorized),
        otherwise the fact lands in the caller's agent scope.

        ``source_message_ids`` are the user messages this turn observed. They
        are checked against deletion fences, so a background extraction queued
        before a delete cannot recreate the fact with different wording.
        """

        switches = await self._settings(user_id)
        if not switches.write_enabled:
            return 0
        from app.modules.memory.roles import resolve_memory_config_id

        role_config_id = await resolve_memory_config_id(self.session_factory)
        effective_config_id = role_config_id or model_config_id
        derived_messages, derived_sources, resolved_execution, observed = (
            await self._resolve_provenance(
                user_id=user_id,
                conversation_id=conversation_id,
                execution_id=execution_id,
                user_text=user_text,
                observed_at=observed_at,
            )
        )
        message_ids = list(source_message_ids or derived_messages)
        extra_sources = [*(verified_sources or []), *derived_sources]
        if observed_at is None:
            observed_at = observed
        verified_text = self._format_verified_sources(extra_sources)
        transcript = (
            f"用户: {user_text[:2000]}\n"
            f"助手（仅供理解上下文，不能作为事实来源）: {assistant_text[:3000]}"
        )
        if verified_text:
            transcript += f"\n已验证任务结果（可作为事实来源）:\n{verified_text}"
        transcript = transcript.strip()
        if len(transcript) < 20:
            return 0
        allowed = ["agent"]
        if switches.share_user:
            allowed.append("user")
        if switches.share_workspace and workspace_id and workspace_authorized:
            allowed.append("workspace")
        prompt = _EXTRACTION_PROMPT.replace("SCOPE_OPTIONS", "|".join(allowed))
        try:
            response = await asyncio.wait_for(
                model_gateway.chat(
                    model_config_id=effective_config_id,
                    messages=[
                        ChatMessage(role="system", content=prompt),
                        ChatMessage(role="user", content=transcript),
                    ],
                    tools=[],
                    temperature=0.0,
                    max_tokens=512,
                    execution_id=None,
                ),
                timeout=20.0,
            )
        except Exception:  # noqa: BLE001 - extraction is best effort
            return 0
        facts = _parse_facts(response.message.content)
        if not facts:
            return 0
        lifecycle = self.lifecycle()
        stored = 0
        for item in facts:
            content = " ".join(str(item.get("content") or "").split())[:300]
            if len(content) < 3:
                continue
            kind = str(item.get("kind") or "fact").strip().lower()
            if kind not in MEMORY_KINDS:
                kind = "fact"
            suggested = str(item.get("suggested_scope") or "").strip().lower()
            scope = suggested if suggested in allowed else "agent"
            outcome = await lifecycle.observe(
                user_id=user_id,
                agent_id=agent_id,
                fact={
                    "content": content,
                    "kind": kind,
                    "confidence": _clamp(item.get("confidence"), 0.6),
                    "importance": _clamp(item.get("importance"), 0.5)
                    if item.get("importance") is not None
                    else None,
                },
                scope=scope,
                workspace_id=workspace_id if scope == "workspace" else None,
                conversation_id=conversation_id,
                source_message_ids=message_ids,
                source_type="message",
                verified=source_verified,
                observed_at=observed_at,
                source_execution_id=(
                    (resolved_execution.id if resolved_execution else None)
                    or execution_id
                ),
                extra_sources=extra_sources,
                model_gateway=model_gateway,
                model_config_id=effective_config_id,
            )
            stored += outcome.stored
        return stored

    async def _resolve_provenance(
        self,
        *,
        user_id: str,
        conversation_id: str | None,
        execution_id: str | None,
        user_text: str,
        observed_at: datetime | None,
    ) -> tuple[list[str], list[dict[str, Any]], Any, datetime | None]:
        """Derive real source ids without trusting the model.

        Returns ``(message_ids, verified_sources, execution, observed_at)``.
        Only completed executions and done task steps become ``task_result``
        sources; assistant speculation is never a source.
        """

        from app.modules.execution.models import AgentExecution, Message, TaskStep

        message_ids: list[str] = []
        sources: list[dict[str, Any]] = []
        execution = None
        try:
            async with self.session_factory() as db:
                if execution_id:
                    execution = await db.get(AgentExecution, execution_id)
                    if execution is not None and execution.user_id != user_id:
                        execution = None
                if execution is None and conversation_id:
                    candidates = list(
                        (
                            await db.scalars(
                                select(AgentExecution)
                                .where(
                                    AgentExecution.conversation_id == conversation_id,
                                    AgentExecution.user_id == user_id,
                                    AgentExecution.status == "completed",
                                )
                                .order_by(AgentExecution.updated_at.desc())
                                .limit(5)
                            )
                        ).all()
                    )
                    normalized = " ".join(user_text.split())
                    execution = next(
                        (
                            candidate
                            for candidate in candidates
                            if normalized
                            and normalized
                            in " ".join((candidate.input_text or "").split())
                        ),
                        candidates[0] if candidates else None,
                    )
                if execution is not None:
                    ids = list(
                        (
                            await db.scalars(
                                select(Message.id)
                                .where(
                                    Message.execution_id == execution.id,
                                    Message.role == "user",
                                )
                                .order_by(Message.created_at.desc())
                                .limit(3)
                            )
                        ).all()
                    )
                    message_ids = [str(item) for item in ids]
                if not message_ids and conversation_id:
                    rows = list(
                        (
                            await db.scalars(
                                select(Message)
                                .where(
                                    Message.conversation_id == conversation_id,
                                    Message.role == "user",
                                )
                                .order_by(Message.created_at.desc())
                                .limit(20)
                            )
                        ).all()
                    )
                    matched = next(
                        (row for row in rows if (row.content or "") == user_text),
                        rows[0] if rows else None,
                    )
                    if matched is not None:
                        message_ids = [matched.id]
                if execution is not None and execution.status == "completed":
                    sources.append(
                        {
                            "source_type": "task_result",
                            "source_id": execution.id,
                            "verified": True,
                        }
                    )
                    if observed_at is None:
                        observed_at = execution.finished_at
                    if execution.task_id:
                        steps = list(
                            (
                                await db.scalars(
                                    select(TaskStep)
                                    .where(
                                        TaskStep.task_id == execution.task_id,
                                        TaskStep.status == "done",
                                        TaskStep.result.is_not(None),
                                    )
                                    .limit(5)
                                )
                            ).all()
                        )
                        for step in steps:
                            sources.append(
                                {
                                    "source_type": "task_result",
                                    "source_id": step.id,
                                    "excerpt": str(step.result or "")[:500],
                                    "verified": True,
                                }
                            )
        except Exception:  # noqa: BLE001 - provenance must not block extraction
            logger.warning("memory provenance lookup failed", exc_info=True)
        return message_ids, sources, execution, observed_at

    @staticmethod
    def _format_verified_sources(
        sources: Sequence[dict[str, Any]],
    ) -> str:
        lines = [
            str(item.get("excerpt") or "")[:300]
            for item in sources
            if str(item.get("excerpt") or "").strip()
        ][:5]
        return "\n".join(f"- {line}" for line in lines)

    async def _settings(self, user_id: str) -> _MemorySwitches:
        """Read the user's switches; failures default to safe values."""

        try:
            async with self.session_factory() as db:
                row = (
                    await db.execute(
                        select(
                            UserMemorySettings.read_enabled,
                            UserMemorySettings.write_enabled,
                            UserMemorySettings.share_user,
                            UserMemorySettings.share_workspace,
                        ).where(UserMemorySettings.user_id == user_id)
                    )
                ).one_or_none()
        except Exception:  # noqa: BLE001 - memory must never break a run
            logger.warning(
                "memory settings lookup failed for user %s; assuming defaults",
                user_id,
                exc_info=True,
            )
            return _MemorySwitches()
        if row is None:
            return _MemorySwitches()
        return _MemorySwitches(
            read_enabled=bool(row.read_enabled),
            write_enabled=bool(row.write_enabled),
            share_user=bool(row.share_user),
            share_workspace=bool(row.share_workspace),
        )

    async def _retrieve_items(
        self,
        user_id: str,
        agent_id: str | None,
        query: str,
        *,
        workspace_id: str | None,
        limit: int,
        switches: _MemorySwitches,
    ) -> list[MemoryHit]:
        if not switches.read_enabled or limit <= 0:
            return []
        scope_clauses = [
            and_(UserMemory.scope == "agent", agent_scope(UserMemory.agent_id, agent_id))
        ]
        if switches.share_user:
            scope_clauses.append(UserMemory.scope == "user")
        if switches.share_workspace and workspace_id:
            scope_clauses.append(
                and_(
                    UserMemory.scope == "workspace",
                    UserMemory.workspace_id == workspace_id,
                )
            )
        semantic_hits = await safe_search(
            self.semantic_index(),
            user_id=user_id,
            query=query,
            agent_id=agent_id,
            workspace_id=workspace_id,
            limit=max(limit * 2, 40),
        )
        semantic_by_id = {
            hit.memory_id: hit for hit in (semantic_hits or [])
        }
        async with self.session_factory() as db:
            rows = list(
                (
                    await db.scalars(
                        select(UserMemory)
                        .where(
                            UserMemory.user_id == user_id,
                            UserMemory.status == "active",
                            or_(*scope_clauses),
                        )
                        .order_by(UserMemory.updated_at.desc())
                        .limit(max(limit * 6, 60))
                    )
                ).all()
            )
            seen = {row.id for row in rows}
            missing = [
                memory_id
                for memory_id in semantic_by_id
                if memory_id not in seen
            ]
            if missing:
                # SQLite is authoritative: re-check owner, scope, status and
                # content version before using an index candidate's body.
                extra = list(
                    (
                        await db.scalars(
                            select(UserMemory).where(
                                UserMemory.id.in_(missing),
                                UserMemory.user_id == user_id,
                                UserMemory.status == "active",
                                or_(*scope_clauses),
                            )
                        )
                    ).all()
                )
                for row in extra:
                    hit = semantic_by_id.get(row.id)
                    if hit is None or (
                        hit.content_version
                        and int(row.content_version or 1) != hit.content_version
                    ):
                        continue
                    rows.append(row)
                    seen.add(row.id)
            semantic_scores = {
                row.id: semantic_by_id[row.id].score
                for row in rows
                if row.id in semantic_by_id
                and (
                    not semantic_by_id[row.id].content_version
                    or int(row.content_version or 1)
                    == semantic_by_id[row.id].content_version
                )
            }
        ranked = self._rank_hits(query, rows, limit, semantic_scores)
        if ranked:
            await self._touch_access([hit.id for hit in ranked])
        return ranked

    @staticmethod
    def _rank_hits(
        query: str,
        rows: list[UserMemory],
        limit: int,
        semantic_scores: dict[str, float] | None = None,
    ) -> list[MemoryHit]:
        best: dict[str, MemoryHit] = {}
        for row in rows:
            lexical = _relevance(query, row.content, row.summary)
            semantic = (semantic_scores or {}).get(row.id, 0.0)
            relevance = max(lexical, semantic)
            hit = MemoryHit(
                id=row.id,
                scope=row.scope,
                content=row.content,
                kind=row.kind,
                confidence=row.confidence,
                importance=row.importance,
                updated_at=row.updated_at,
                source_agent_id=row.source_agent_id,
                source_session_id=row.source_session_id,
                relevance=relevance,
            )
            key = fingerprint_for(row.content)
            current = best.get(key)
            if current is None or _prefer(hit, current):
                best[key] = hit
        ranked = sorted(best.values(), key=_final_score, reverse=True)
        return ranked[:limit]

    async def _touch_access(self, memory_ids: Sequence[str]) -> None:
        """Best-effort recall counters; never block a run on this write."""

        if not memory_ids:
            return
        try:
            async with self.session_factory() as db:
                await db.execute(
                    update(UserMemory)
                    .where(UserMemory.id.in_(list(memory_ids)))
                    .values(
                        access_count=UserMemory.access_count + 1,
                        last_accessed_at=datetime.now(UTC),
                    )
                )
                await db.commit()
        except Exception:  # noqa: BLE001 - stats must not break retrieval
            logger.warning("memory access counter update failed", exc_info=True)

    @staticmethod
    def _refresh_duplicate(
        row: UserMemory,
        *,
        confidence: float,
        importance: float,
        summary: str | None,
        source_agent_id: str | None,
        source_session_id: str | None,
    ) -> None:
        """Bump metadata on a duplicate without creating a second row."""

        if confidence > row.confidence:
            row.confidence = confidence
        if importance > row.importance:
            row.importance = importance
        cleaned_summary = _clip(summary, 300)
        if cleaned_summary and not row.summary:
            row.summary = cleaned_summary
        if source_agent_id and not row.source_agent_id:
            row.source_agent_id = source_agent_id
        if source_session_id and not row.source_session_id:
            row.source_session_id = source_session_id
        row.revision = int(row.revision or 1) + 1

    async def _recent_rows(
        self,
        user_id: str,
        agent_id: str | None,
    ) -> list[dict[str, Any]]:
        if agent_id is None:
            agent_clause = "c.agent_id is null"
            params: dict[str, Any] = {"user_id": user_id}
        else:
            agent_clause = "c.agent_id = :agent_id"
            params = {"user_id": user_id, "agent_id": agent_id}
        statement = text(
            f"""
            select c.id as conversation_id,
                   c.title as title,
                   c.updated_at as updated_at,
                   (select content from messages m
                    where m.conversation_id = c.id and m.role = 'user'
                    order by m.created_at asc limit 1) as first_user,
                   (select content from messages m
                    where m.conversation_id = c.id and m.role = 'assistant'
                    order by m.created_at desc limit 1) as last_answer
            from conversations c
            where c.user_id = :user_id and {agent_clause}
            order by c.updated_at desc
            limit 100
            """
        )
        async with self.session_factory() as db:
            result = await db.execute(statement, params)
            return [dict(row._mapping) for row in result.fetchall()]

    @staticmethod
    def _rank(query: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        scored = [
            (
                _score(
                    query,
                    str(row.get("title") or ""),
                    str(row.get("first_user") or ""),
                    str(row.get("last_answer") or ""),
                ),
                row,
            )
            for row in rows
        ]
        matched = [row for score, row in sorted(scored, key=lambda item: -item[0]) if score > 0]
        return matched or rows[:3]


def _final_score(hit: MemoryHit) -> float:
    return (
        hit.relevance * 4.0
        + hit.confidence * 1.5
        + hit.importance * 1.5
        + _recency(hit.updated_at) * 0.8
        + _SCOPE_WEIGHT.get(hit.scope, 0.0)
    )


def _prefer(candidate: MemoryHit, current: MemoryHit) -> bool:
    """Higher confidence first, then the narrower scope."""

    if candidate.confidence != current.confidence:
        return candidate.confidence > current.confidence
    return _SCOPE_RANK.get(candidate.scope, 0) > _SCOPE_RANK.get(current.scope, 0)


def _clip(value: Any, limit: int) -> str:
    text_value = " ".join(str(value or "").split())
    return text_value[:limit]


__all__ = ["MemoryHit", "MemoryService"]


def _parse_facts(raw: str) -> list[dict[str, Any]]:
    text_value = (raw or "").strip()
    if not text_value:
        return []
    if text_value.startswith("```"):
        text_value = re.sub(r"^```[a-zA-Z]*\s*", "", text_value)
        text_value = re.sub(r"\s*```$", "", text_value)
    start = text_value.find("[")
    end = text_value.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        payload = json.loads(text_value[start : end + 1])
    except ValueError:
        return []
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)][:3]
