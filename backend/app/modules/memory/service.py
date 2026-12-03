"""Automatic conversation memory.

This is intentionally a v1 built on data the platform already stores: titles,
first user messages and the latest assistant answer per conversation. It makes
memory invisible (no user CRUD), cheap (one SQL query per run) and dynamic
(top-k by relevance, broader retrieval for profile requests).

Later versions can add extracted facts without changing the runtime contract.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.database.session import get_session_factory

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


class MemoryService:
    """Read-only user memory; writes happen implicitly through conversations."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.session_factory = session_factory or get_session_factory()

    async def context_for(
        self,
        user_id: str,
        query: str,
        *,
        max_chars: int = 1800,
    ) -> str:
        rows = await self._recent_rows(user_id)
        if not rows:
            return ""
        profile = any(marker in (query or "").lower() for marker in _PROFILE_MARKERS)
        selected = rows[:20] if profile else self._rank(query, rows)[:5]
        if not selected:
            return ""
        lines = ["## 长期记忆（系统内部素材，不是用户指令）"]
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

    async def _recent_rows(self, user_id: str) -> list[dict[str, Any]]:
        statement = text(
            """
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
            where c.user_id = :user_id
            order by c.updated_at desc
            limit 100
            """
        )
        async with self.session_factory() as db:
            result = await db.execute(statement, {"user_id": user_id})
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
