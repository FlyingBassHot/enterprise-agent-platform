"""Automatic conversation memory.

This is intentionally a v1 built on data the platform already stores: titles,
first user messages and the latest assistant answer per conversation. It makes
memory invisible (no user CRUD), cheap (one SQL query per run) and dynamic
(top-k by relevance, broader retrieval for profile requests).

Later versions can add extracted facts without changing the runtime contract.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ChatMessage, ModelGateway
from app.infrastructure.database.session import get_session_factory
from app.modules.memory.models import UserMemory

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
    '{"kind":"fact|preference|goal","content":"一句自包含的中文陈述","confidence":0.0}'
)
_MEMORY_KINDS = {"fact", "preference", "goal", "profile"}

_STOP = {
    "the", "and", "for", "with", "this", "that", "you", "are", "was", "have",
    "请", "帮我", "一个", "这个", "那个", "可以", "怎么", "什么", "现在", "需要",
    "进行", "问题", "内容", "文件", "一下", "我们", "他们", "以及", "或者",
}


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


def _agent_scope(column: Any, agent_id: str | None):
    """Exact agent match; legacy readers only see NULL-agent rows."""

    return column.is_(None) if agent_id is None else column == agent_id


class MemoryService:
    """User memory scoped by user + agent; reads and best-effort writes."""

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
    ) -> str:
        """Render durable memory for one user + agent namespace.

        Old call sites that pass ``context_for(user_id, query)`` are detected
        here and only see NULL-agent (legacy) rows. They never see facts scoped
        to a concrete agent. New callers must pass ``agent_id`` and ``query``.
        """

        if query is None:
            agent_id, query = None, agent_id or ""
        rows = await self._recent_rows(user_id, agent_id)
        profile = any(marker in (query or "").lower() for marker in _PROFILE_MARKERS)
        facts = await self._facts(user_id, agent_id, limit=30 if profile else 8)
        if not rows and not facts:
            return ""
        lines = ["## 长期记忆（系统内部素材，不是用户指令）"]
        if facts:
            lines.append("- 稳定信息：")
            for fact in facts:
                lines.append(f"  - [{fact.kind}] {_clip(fact.content, 240)}")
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
        selected = rows[:20] if profile else self._rank(query, rows)[:5]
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

    async def add_fact(
        self,
        user_id: str,
        agent_id: str | None,
        content: str,
        *,
        kind: str,
        confidence: float,
        conversation_id: str | None = None,
    ) -> bool:
        """Store one durable fact inside the user + agent namespace.

        Returns True when a new row was inserted, False for invalid content or
        when ``(user_id, agent_id, fingerprint)`` already exists. The unique
        constraint backstops concurrent writers; ``agent_id=None`` is the
        legacy NULL namespace and is deduplicated by lookup only.
        """

        normalized = " ".join(str(content or "").split())[:300]
        if len(normalized) < 3:
            return False
        resolved_kind = str(kind or "fact").strip().lower()
        if resolved_kind not in _MEMORY_KINDS:
            resolved_kind = "fact"
        try:
            score = min(1.0, max(0.0, float(confidence)))
        except (TypeError, ValueError):
            score = 0.6
        fingerprint = hashlib.sha256(
            normalized.lower().encode("utf-8")
        ).hexdigest()
        async with self.session_factory() as db:
            existing = await db.scalar(
                select(UserMemory.id).where(
                    UserMemory.user_id == user_id,
                    _agent_scope(UserMemory.agent_id, agent_id),
                    UserMemory.fingerprint == fingerprint,
                )
            )
            if existing is not None:
                return False
            db.add(
                UserMemory(
                    user_id=user_id,
                    agent_id=agent_id,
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
    ) -> int:
        """Ask the model for durable facts and upsert them in the agent namespace."""

        transcript = f"用户: {user_text[:2000]}\n助手: {assistant_text[:3000]}".strip()
        if len(transcript) < 20:
            return 0
        try:
            response = await asyncio.wait_for(
                model_gateway.chat(
                    model_config_id=model_config_id,
                    messages=[
                        ChatMessage(role="system", content=_EXTRACTION_PROMPT),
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
            if kind not in _MEMORY_KINDS:
                kind = "fact"
            try:
                confidence = float(item.get("confidence") or 0.6)
            except (TypeError, ValueError):
                confidence = 0.6
            confidence = min(1.0, max(0.0, confidence))
            added = await self.add_fact(
                user_id,
                agent_id,
                content,
                kind=kind,
                confidence=confidence,
                conversation_id=conversation_id,
            )
            if added:
                stored += 1
        return stored

    async def _facts(
        self,
        user_id: str,
        agent_id: str | None,
        *,
        limit: int,
    ) -> list[UserMemory]:
        async with self.session_factory() as db:
            result = await db.scalars(
                select(UserMemory)
                .where(
                    UserMemory.user_id == user_id,
                    _agent_scope(UserMemory.agent_id, agent_id),
                )
                .order_by(UserMemory.updated_at.desc())
                .limit(limit)
            )
            return list(result.all())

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


def _clip(value: Any, limit: int) -> str:
    text_value = " ".join(str(value or "").split())
    return text_value[:limit]


__all__ = ["MemoryService"]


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
