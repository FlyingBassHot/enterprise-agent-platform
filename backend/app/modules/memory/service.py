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
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ChatMessage, ModelGateway
from app.infrastructure.database.session import get_session_factory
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
    ) -> None:
        self.session_factory = session_factory or get_session_factory()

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
            db.add(
                UserMemory(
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
            )
            try:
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
    ) -> int:
        """Ask the model for durable facts and store them in an allowed scope.

        The model's ``suggested_scope`` is advisory only: it is honoured when
        the corresponding switch is on (and the workspace is authorized),
        otherwise the fact lands in the caller's agent scope.
        """

        switches = await self._settings(user_id)
        if not switches.write_enabled:
            return 0
        transcript = f"用户: {user_text[:2000]}\n助手: {assistant_text[:3000]}".strip()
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
                    model_config_id=model_config_id,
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
            added = await self.add_fact(
                user_id,
                agent_id,
                content,
                kind=kind,
                confidence=_clamp(item.get("confidence"), 0.6),
                conversation_id=conversation_id,
                scope=scope,
                workspace_id=workspace_id if scope == "workspace" else None,
                source_agent_id=agent_id,
                source_session_id=conversation_id,
                importance=_clamp(item.get("importance"), 0.5)
                if item.get("importance") is not None
                else None,
                enforce_settings=True,
            )
            if added:
                stored += 1
        return stored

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
        return self._rank_hits(query, rows, limit)

    @staticmethod
    def _rank_hits(query: str, rows: list[UserMemory], limit: int) -> list[MemoryHit]:
        best: dict[str, MemoryHit] = {}
        for row in rows:
            relevance = _relevance(query, row.content, row.summary)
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
