#!/usr/bin/env python3
"""E0 profile experiment: build a cheap user profile from existing data.

No model calls, no schema changes. Signals:
- conversation titles (currently first-line, later summarized titles)
- first user message of each conversation
- agents used
- tools executed
- document/file types when available

The output is a JSON array of profile cards for human review. It intentionally
does not store full message bodies.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_WORD = re.compile(r"[a-z0-9_]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_STOP = {
    "the", "and", "for", "with", "this", "that", "you", "are", "was", "have",
    "请", "帮我", "一个", "这个", "那个", "可以", "怎么", "什么", "现在", "需要",
    "进行", "问题", "内容", "文件", "一下", "我们", "他们", "以及", "或者",
}


def terms(text: str, *, limit: int = 500) -> list[str]:
    lowered = (text or "")[:limit].lower()
    words = [word for word in _WORD.findall(lowered) if word not in _STOP]
    chars = [char for char in _CJK.findall(lowered)]
    bigrams = [
        chars[index] + chars[index + 1]
        for index in range(len(chars) - 1)
        if chars[index] not in _STOP and chars[index + 1] not in _STOP
    ]
    return words + bigrams


def _rows(
    connection: sqlite3.Connection, sql: str, parameters: tuple[Any, ...] = ()
) -> list[sqlite3.Row]:
    return list(connection.execute(sql, parameters).fetchall())


def build_profiles(database: Path, *, max_users: int = 200) -> list[dict[str, Any]]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        users = _rows(
            connection,
            "select id, username, display_name from users order by created_at limit ?",
            (max_users,),
        )
        profiles: list[dict[str, Any]] = []
        for user in users:
            user_id = user["id"]
            conversations = _rows(
                connection,
                "select id, title, agent_id, updated_at from conversations "
                "where user_id = ? order by updated_at desc limit 200",
                (user_id,),
            )
            if not conversations:
                continue
            conversation_ids = [row["id"] for row in conversations]
            placeholders = ",".join("?" for _ in conversation_ids)
            first_messages = _rows(
                connection,
                "select conversation_id, content from messages where role = 'user' "
                f"and conversation_id in ({placeholders}) order by created_at",
                tuple(conversation_ids),
            )
            first_by_conversation: dict[str, str] = {}
            for message in first_messages:
                first_by_conversation.setdefault(
                    message["conversation_id"], message["content"] or ""
                )

            keywords: Counter[str] = Counter()
            titles: list[str] = []
            for conversation in conversations:
                title = (conversation["title"] or "").strip()
                if title and title not in {"新对话"}:
                    titles.append(title)
                    keywords.update(terms(title))
                first = first_by_conversation.get(conversation["id"], "")
                keywords.update(terms(first))

            agent_ids = {row["agent_id"] for row in conversations if row["agent_id"]}
            agents: Counter[str] = Counter()
            if agent_ids:
                agent_placeholders = ",".join("?" for _ in agent_ids)
                for row in _rows(
                    connection,
                    f"select id, name from agents where id in ({agent_placeholders})",
                    tuple(agent_ids),
                ):
                    agents[row["name"]] += 1

            tools: Counter[str] = Counter()
            if conversation_ids:
                executions = _rows(
                    connection,
                    "select tool_name from tool_executions where user_id = ? "
                    "and tool_name is not null order by created_at desc limit 500",
                    (user_id,),
                )
                tools.update(row["tool_name"] for row in executions)

            profiles.append(
                {
                    "user_id": user_id,
                    "username": user["username"],
                    "display_name": user["display_name"] or "",
                    "conversation_count": len(conversations),
                    "last_active": conversations[0]["updated_at"],
                    "agents": agents.most_common(5),
                    "tools": tools.most_common(8),
                    "topics": [item for item, _count in keywords.most_common(12)],
                    "recent_titles": titles[:8],
                }
            )
        return profiles
    finally:
        connection.close()


def render_card(profile: dict[str, Any]) -> str:
    agents = "、".join(name for name, _ in profile["agents"]) or "无"
    tools = "、".join(name for name, _ in profile["tools"]) or "无"
    topics = "、".join(profile["topics"]) or "无"
    titles = "；".join(profile["recent_titles"][:4]) or "无"
    return "\n".join(
        [
            f"用户：{profile['display_name'] or profile['username']}",
            f"对话数：{profile['conversation_count']}，最近活跃：{profile['last_active']}",
            f"常用 Agent：{agents}",
            f"常用工具：{tools}",
            f"主题关键词：{topics}",
            f"最近对话：{titles}",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/platform.db", type=Path)
    parser.add_argument("--out", default="data/profile_experiment.json", type=Path)
    parser.add_argument("--max-users", default=200, type=int)
    args = parser.parse_args()

    profiles = build_profiles(args.db, max_users=args.max_users)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(profiles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"wrote {len(profiles)} profile(s) to {args.out} "
        f"at {datetime.now(UTC).isoformat(timespec='seconds')}"
    )
    if profiles:
        print("--- sample ---")
        print(render_card(profiles[0]))


if __name__ == "__main__":
    main()
