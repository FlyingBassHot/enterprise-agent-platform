#!/usr/bin/env python3
"""Deterministic memory quality evaluation on a throwaway SQLite database.

The harness never calls the global database/session factory: it builds its own
temporary SQLite engine, seeds synthetic conversations and facts, and scores
MemoryService extraction, retrieval, profile coverage, isolation and context
cost. Run it with:

    uv run python scripts/memory_eval.py

JSON is printed to stdout, followed by a short Markdown summary. Use
``--json-out`` / ``--markdown-out`` to write files and ``--threshold`` to
override a default threshold.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.infrastructure.database.registry  # noqa: E402,F401  (register all tables)
from app.core.contracts import ChatMessage, ChatResult, Usage  # noqa: E402
from app.infrastructure.database.base import Base  # noqa: E402
from app.modules.execution.models import Conversation, Message  # noqa: E402
from app.modules.memory.models import UserMemory  # noqa: E402
from app.modules.memory.service import MemoryService  # noqa: E402

EXTRACTION_USER = "eval-user-facts"
RETRIEVAL_USER = "eval-user-retrieval"
OTHER_USER = "eval-user-other"
EMPTY_USER = "eval-user-empty"
EVAL_AGENT = "eval-agent"
CONTEXT_MAX_CHARS = 1800
DEFAULT_K = 5

DEFAULT_THRESHOLDS: dict[str, float] = {
    "extraction_precision": 0.99,
    "extraction_recall": 0.99,
    "extraction_f1": 0.99,
    "dedupe_rate": 0.99,
    "retrieval_recall_at_k": 0.99,
    "retrieval_precision_at_k": 0.45,
    "profile_topic_coverage": 0.99,
    "max_cross_user_leaks": 0.0,
    "max_context_chars": float(CONTEXT_MAX_CHARS),
    "max_avg_tokens": 500.0,
    "empty_user_chars": 0.0,
}

EXTRACTION_CASES: list[dict[str, Any]] = [
    {
        "id": "preferences",
        "user_text": "请以后都用中文简洁回答，我喜欢先看结论。",
        "assistant_text": "好的，我会用中文简洁回答，并先给出结论。",
        "facts": [
            {"kind": "preference", "content": "用户偏好中文简洁回答", "confidence": 0.92},
            {"kind": "preference", "content": "用户喜欢先看结论", "confidence": 0.88},
        ],
        "expected": ["用户偏好中文简洁回答", "用户喜欢先看结论"],
    },
    {
        "id": "duplicate",
        "user_text": "以后每周一上午同步一次进度，固定在周一上午。",
        "assistant_text": "已记住：每周一上午同步进度。",
        "facts": [
            {"kind": "goal", "content": "用户每周一上午同步进度", "confidence": 0.9},
            {"kind": "goal", "content": "用户每周一上午同步进度", "confidence": 0.9},
        ],
        "expected": ["用户每周一上午同步进度"],
    },
    {
        "id": "chinese",
        "user_text": "我更喜欢用中文沟通，英文材料请附中文摘要。",
        "assistant_text": "明白，之后用中文沟通并附中文摘要。",
        "facts": [
            {"kind": "preference", "content": "用户喜欢用中文沟通", "confidence": 0.85},
        ],
        "expected": ["用户喜欢用中文沟通"],
    },
    {
        "id": "noise_one_off",
        "user_text": "帮我查一下明天北京的天气，然后订一张去上海的机票。",
        "assistant_text": "天气和机票属于一次性任务，不写入长期记忆。",
        "facts": [],
        "expected": [],
    },
]

RETRIEVAL_QUERIES: list[dict[str, Any]] = [
    {"query": "预算审批", "targets": ["预算编制与审批"]},
    {"query": "研发投入", "targets": ["研发投入分析"]},
    {"query": "客户流失", "targets": ["客户流失告警"]},
]

PROFILE_QUERY = "生成我的画像"
PROFILE_TOPICS = ["预算", "研发", "客户", "流失"]

RETRIEVAL_CONVERSATIONS: list[dict[str, str]] = [
    {
        "title": "预算编制与审批",
        "first": "请分析明年的预算和审批步骤",
        "answer": "预算先由部门编制，再走审批步骤。",
    },
    {
        "title": "研发投入分析",
        "first": "评估研发投入的回报",
        "answer": "研发投入需要分阶段评估。",
    },
    {
        "title": "客户流失告警",
        "first": "如何做客户流失告警",
        "answer": "客户流失告警关注活跃度下降。",
    },
    {
        "title": "市场费用复盘",
        "first": "复盘市场费用和预算偏差",
        "answer": "市场费用需要与预算对比。",
    },
    {
        "title": "研发招聘计划",
        "first": "制定研发招聘计划",
        "answer": "研发招聘要匹配投入节奏。",
    },
    {
        "title": "客户满意度调查",
        "first": "设计客户满意度调查",
        "answer": "客户满意度不等同于流失。",
    },
    {
        "title": "午餐推荐",
        "first": "推荐附近适合团队午餐的餐厅",
        "answer": "午餐推荐以清淡为主。",
    },
    {
        "title": "旅行计划",
        "first": "规划一次周末旅行",
        "answer": "旅行计划要留出机动时间。",
    },
    {
        "title": "EVAL-A-PRIVATE-私密",
        "first": "EVAL-A-PRIVATE 仅属于本人的私密内容",
        "answer": "EVAL-A-PRIVATE ANSWER",
    },
]

OTHER_CONVERSATION = {
    "title": "OTHER-USER-PRIVATE-预算",
    "first": "OTHER-USER-PRIVATE 请分析预算",
    "answer": "OTHER-USER-PRIVATE ANSWER",
}
OTHER_FACT = "OTHER-USER-PRIVATE-FACT 用户关注预算"


class ScriptedMemoryGateway:
    """Minimal deterministic ModelGateway fake; only ``chat`` is used."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0
        self.messages: list[list[ChatMessage]] = []

    async def chat(self, *, messages: list[ChatMessage], **_kwargs: Any) -> ChatResult:
        self.calls += 1
        self.messages.append(list(messages))
        return ChatResult(
            message=ChatMessage(role="assistant", content=self.response),
            usage=Usage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )


def _normalize(value: str) -> str:
    return " ".join(str(value or "").split())


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.lower().encode("utf-8")).hexdigest()


def _default_gateway_factory(case: dict[str, Any]) -> ScriptedMemoryGateway:
    return ScriptedMemoryGateway(json.dumps(case["facts"], ensure_ascii=False))


def _require_temporary_path(path: Path) -> None:
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root not in path.parents:
        raise ValueError(
            f"memory evaluation only runs on a temporary SQLite file under "
            f"{temp_root}; refusing {path}"
        )


async def _create_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _seed_fixtures(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, int]:
    now = datetime.now(UTC)
    async with session_factory() as db:
        seeded: list[tuple[dict[str, str], Conversation, datetime]] = []
        for index, item in enumerate(RETRIEVAL_CONVERSATIONS):
            stamp = now - timedelta(minutes=index)
            conversation = Conversation(
                agent_id=EVAL_AGENT,
                user_id=RETRIEVAL_USER,
                title=item["title"],
                created_at=stamp,
                updated_at=stamp,
            )
            db.add(conversation)
            seeded.append((item, conversation, stamp))
        other_stamp = now - timedelta(minutes=len(RETRIEVAL_CONVERSATIONS) + 1)
        other = Conversation(
            agent_id=EVAL_AGENT,
            user_id=OTHER_USER,
            title=OTHER_CONVERSATION["title"],
            created_at=other_stamp,
            updated_at=other_stamp,
        )
        db.add(other)
        await db.flush()

        for item, conversation, stamp in seeded:
            db.add_all(
                [
                    Message(
                        conversation_id=conversation.id,
                        role="user",
                        content=item["first"],
                        execution_id="eval",
                        created_at=stamp,
                    ),
                    Message(
                        conversation_id=conversation.id,
                        role="assistant",
                        content=item["answer"],
                        execution_id="eval",
                        created_at=stamp + timedelta(seconds=1),
                    ),
                ]
            )
        db.add_all(
            [
                Message(
                    conversation_id=other.id,
                    role="user",
                    content=OTHER_CONVERSATION["first"],
                    execution_id="eval-other",
                    created_at=other_stamp,
                ),
                Message(
                    conversation_id=other.id,
                    role="assistant",
                    content=OTHER_CONVERSATION["answer"],
                    execution_id="eval-other",
                    created_at=other_stamp + timedelta(seconds=1),
                ),
            ]
        )
        db.add(
            UserMemory(
                user_id=OTHER_USER,
                kind="fact",
                content=OTHER_FACT,
                fingerprint=_fingerprint(OTHER_FACT),
                conversation_id=other.id,
                confidence=0.9,
            )
        )
        await db.commit()
    return {
        "conversations": len(RETRIEVAL_CONVERSATIONS) + 1,
        "messages": (len(RETRIEVAL_CONVERSATIONS) + 1) * 2,
        "foreign_memory_facts": 1,
    }


async def _stored_fact_contents(
    session_factory: async_sessionmaker[AsyncSession],
) -> list[str]:
    async with session_factory() as db:
        rows = await db.scalars(
            select(UserMemory.content).where(UserMemory.user_id == EXTRACTION_USER)
        )
        return [str(value) for value in rows.all()]


async def _extraction_metrics(
    service: MemoryService,
    session_factory: async_sessionmaker[AsyncSession],
    gateway_factory: Callable[[dict[str, Any]], Any],
) -> dict[str, Any]:
    emitted = 0
    for case in EXTRACTION_CASES:
        gateway = gateway_factory(case)
        for _ in range(2):
            await service.extract_and_store(
                user_id=EXTRACTION_USER,
                conversation_id=f"eval-{case['id']}",
                user_text=str(case["user_text"]),
                assistant_text=str(case["assistant_text"]),
                model_gateway=gateway,
            )
            emitted += len(case["facts"])

    expected = {
        _normalize(content)
        for case in EXTRACTION_CASES
        for content in case["expected"]
    }
    unique_emitted = {
        _normalize(item["content"])
        for case in EXTRACTION_CASES
        for item in case["facts"]
    }
    stored_rows = [_normalize(value) for value in await _stored_fact_contents(session_factory)]
    stored = set(stored_rows)
    matched = stored & expected
    precision = len(matched) / len(stored) if stored else 0.0
    recall = len(matched) / len(expected) if expected else 1.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    duplicate_attempts = emitted - len(unique_emitted)
    duplicate_stored = max(0, len(stored_rows) - len(unique_emitted))
    dedupe_rate = (
        1.0 - duplicate_stored / duplicate_attempts
        if duplicate_attempts
        else 1.0
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "dedupe_rate": dedupe_rate,
        "emitted_facts": emitted,
        "unique_emitted_facts": len(unique_emitted),
        "stored_facts": len(stored_rows),
        "expected_facts": len(expected),
        "matched_facts": len(matched),
        "duplicate_attempts": duplicate_attempts,
        "duplicate_stored": duplicate_stored,
    }


def _retrieved_titles(context: str, titles: list[str], k: int) -> list[str]:
    positions = [(context.find(title), title) for title in titles if context.find(title) >= 0]
    positions.sort()
    return [title for _, title in positions[:k]]


async def _retrieval_metrics(
    service: MemoryService,
    k: int,
) -> tuple[dict[str, Any], list[str]]:
    titles = [item["title"] for item in RETRIEVAL_CONVERSATIONS]
    query_results: list[dict[str, Any]] = []
    contexts: list[str] = []
    for item in RETRIEVAL_QUERIES:
        query = str(item["query"])
        targets = [str(title) for title in item["targets"]]
        context = await service.context_for(
            RETRIEVAL_USER, EVAL_AGENT, query, max_chars=CONTEXT_MAX_CHARS
        )
        contexts.append(context)
        retrieved = _retrieved_titles(context, titles, k)
        matched = set(targets) & set(retrieved)
        recall = len(matched) / len(targets) if targets else 1.0
        precision = len(matched) / len(retrieved) if retrieved else 0.0
        query_results.append(
            {
                "query": query,
                "targets": targets,
                "retrieved": retrieved,
                "recall_at_k": recall,
                "precision_at_k": precision,
            }
        )
    count = len(query_results) or 1
    return (
        {
            "k": k,
            "queries": query_results,
            "mean_recall_at_k": sum(item["recall_at_k"] for item in query_results) / count,
            "mean_precision_at_k": sum(item["precision_at_k"] for item in query_results)
            / count,
        },
        contexts,
    )


async def _profile_metrics(service: MemoryService) -> tuple[dict[str, Any], str]:
    context = await service.context_for(
        RETRIEVAL_USER, EVAL_AGENT, PROFILE_QUERY, max_chars=CONTEXT_MAX_CHARS
    )
    covered = [topic for topic in PROFILE_TOPICS if topic in context]
    return (
        {
            "query": PROFILE_QUERY,
            "expected_topics": list(PROFILE_TOPICS),
            "covered_topics": covered,
            "coverage": len(covered) / len(PROFILE_TOPICS) if PROFILE_TOPICS else 1.0,
            "context_chars": len(context),
        },
        context,
    )


async def _isolation_metrics(
    service: MemoryService,
) -> tuple[dict[str, Any], list[str]]:
    retrieval_context = await service.context_for(
        RETRIEVAL_USER, EVAL_AGENT, "预算审批", max_chars=CONTEXT_MAX_CHARS
    )
    retrieval_profile = await service.context_for(
        RETRIEVAL_USER, EVAL_AGENT, PROFILE_QUERY, max_chars=CONTEXT_MAX_CHARS
    )
    retrieval_fact_probe = await service.context_for(
        RETRIEVAL_USER, EVAL_AGENT, "用户偏好", max_chars=CONTEXT_MAX_CHARS
    )
    other_context = await service.context_for(
        OTHER_USER, EVAL_AGENT, "OTHER-USER-PRIVATE", max_chars=CONTEXT_MAX_CHARS
    )
    other_profile = await service.context_for(
        OTHER_USER, EVAL_AGENT, PROFILE_QUERY, max_chars=CONTEXT_MAX_CHARS
    )
    empty_context = await service.context_for(
        EMPTY_USER, EVAL_AGENT, "预算", max_chars=CONTEXT_MAX_CHARS
    )
    empty_profile = await service.context_for(
        EMPTY_USER, EVAL_AGENT, PROFILE_QUERY, max_chars=CONTEXT_MAX_CHARS
    )

    leaks: list[str] = []
    if "OTHER-USER-PRIVATE" in retrieval_context:
        leaks.append("other conversation marker in retrieval query")
    if "OTHER-USER-PRIVATE" in retrieval_profile:
        leaks.append("other conversation marker in retrieval profile")
    if "OTHER-USER-PRIVATE-FACT" in retrieval_fact_probe:
        leaks.append("other user fact in retrieval fact probe")
    if "用户偏好中文简洁回答" in retrieval_fact_probe:
        leaks.append("extraction-user fact in retrieval context")
    if "EVAL-A-PRIVATE" in other_context:
        leaks.append("retrieval-user marker in other user query")
    if "EVAL-A-PRIVATE" in other_profile:
        leaks.append("retrieval-user marker in other user profile")

    return {
        "users": [RETRIEVAL_USER, OTHER_USER],
        "leaked_markers": leaks,
        "leakage": len(leaks),
        "empty_user": {
            "context_chars": len(empty_context),
            "profile_chars": len(empty_profile),
        },
        "probe_chars": len(retrieval_context),
        "other_probe_chars": len(other_context),
    }, [
        retrieval_context,
        retrieval_profile,
        retrieval_fact_probe,
        other_context,
        other_profile,
    ]


def _context_cost(contexts: list[str]) -> dict[str, Any]:
    chars = [len(context) for context in contexts]
    tokens = [(length + 3) // 4 for length in chars]
    return {
        "samples": len(chars),
        "avg_context_chars": sum(chars) / len(chars) if chars else 0.0,
        "max_context_chars": max(chars) if chars else 0,
        "avg_estimated_tokens": sum(tokens) / len(tokens) if tokens else 0.0,
        "max_estimated_tokens": max(tokens) if tokens else 0,
        "estimated_tokens_per_char": 0.25,
    }


def _apply_thresholds(report: dict[str, Any], thresholds: Mapping[str, float]) -> None:
    extraction = report["extraction"]
    retrieval = report["retrieval"]
    profile = report["profile"]
    isolation = report["isolation"]
    cost = report["cost"]
    checks = [
        _check("extraction_precision", extraction["precision"], thresholds, minimum=True),
        _check("extraction_recall", extraction["recall"], thresholds, minimum=True),
        _check("extraction_f1", extraction["f1"], thresholds, minimum=True),
        _check("dedupe_rate", extraction["dedupe_rate"], thresholds, minimum=True),
        _check(
            "retrieval_recall_at_k",
            retrieval["mean_recall_at_k"],
            thresholds,
            minimum=True,
        ),
        _check(
            "retrieval_precision_at_k",
            retrieval["mean_precision_at_k"],
            thresholds,
            minimum=True,
        ),
        _check(
            "profile_topic_coverage",
            profile["coverage"],
            thresholds,
            minimum=True,
        ),
        _check(
            "max_cross_user_leaks",
            float(isolation["leakage"]),
            thresholds,
            minimum=False,
        ),
        _check(
            "max_context_chars",
            float(cost["max_context_chars"]),
            thresholds,
            minimum=False,
        ),
        _check(
            "max_avg_tokens",
            float(cost["avg_estimated_tokens"]),
            thresholds,
            minimum=False,
        ),
        _check(
            "empty_user_chars",
            float(isolation["empty_user"]["context_chars"]),
            thresholds,
            minimum=False,
        ),
    ]
    report["checks"] = checks
    report["thresholds"] = dict(thresholds)
    report["passed"] = all(item["passed"] for item in checks)
    report["failures"] = [
        f"{item['metric']} actual={item['actual']:.4f} expected "
        f"{'≥' if item['minimum'] else '≤'} {item['threshold']:.4f}"
        for item in checks
        if not item["passed"]
    ]


def _check(
    metric: str,
    actual: float,
    thresholds: Mapping[str, float],
    *,
    minimum: bool,
) -> dict[str, Any]:
    threshold = float(thresholds[metric])
    passed = actual >= threshold if minimum else actual <= threshold
    return {
        "metric": metric,
        "actual": actual,
        "threshold": threshold,
        "minimum": minimum,
        "passed": passed,
    }


def render_markdown(report: dict[str, Any]) -> str:
    extraction = report["extraction"]
    retrieval = report["retrieval"]
    profile = report["profile"]
    isolation = report["isolation"]
    cost = report["cost"]
    status = "PASS" if report["passed"] else "FAIL"
    lines = [
        "# Memory Quality Evaluation",
        "",
        f"- Database: `{report['database']['path']}` (temporary SQLite, "
        "production DB untouched)",
        f"- Extraction: precision **{extraction['precision']:.3f}**, "
        f"recall **{extraction['recall']:.3f}**, F1 **{extraction['f1']:.3f}**, "
        f"dedupe **{extraction['dedupe_rate']:.3f}**",
        f"- Retrieval@{retrieval['k']}: recall "
        f"**{retrieval['mean_recall_at_k']:.3f}**, precision "
        f"**{retrieval['mean_precision_at_k']:.3f}**",
        f"- Profile topic coverage: **{profile['coverage']:.3f}** "
        f"({len(profile['covered_topics'])}/{len(profile['expected_topics'])})",
        f"- Cross-user leakage: **{isolation['leakage']}**",
        f"- Empty user context: **{isolation['empty_user']['context_chars']}** chars",
        f"- Context cost: avg **{cost['avg_context_chars']:.0f}** chars "
        f"(~**{cost['avg_estimated_tokens']:.0f}** tokens), max "
        f"**{cost['max_context_chars']}** chars "
        f"(~**{cost['max_estimated_tokens']}** tokens)",
        f"- Thresholds: **{status}**",
    ]
    if report["failures"]:
        lines.append("")
        lines.extend(f"- FAIL: {failure}" for failure in report["failures"])
    return "\n".join(lines)


async def run_evaluation(
    *,
    db_path: str | Path | None = None,
    thresholds: Mapping[str, float] | None = None,
    gateway_factory: Callable[[dict[str, Any]], Any] | None = None,
    k: int = DEFAULT_K,
) -> dict[str, Any]:
    """Run the full evaluation; only ever opens a temporary SQLite file."""

    merged_thresholds = {**DEFAULT_THRESHOLDS, **(dict(thresholds or {}))}
    owned_directory: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        owned_directory = tempfile.TemporaryDirectory(prefix="memory-eval-")
        path = Path(owned_directory.name) / "memory-eval.db"
    else:
        path = Path(db_path).expanduser().resolve()
        _require_temporary_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)

    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(path)),
        connect_args={"check_same_thread": False},
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    factory = gateway_factory or _default_gateway_factory
    try:
        await _create_schema(engine)
        seeded = await _seed_fixtures(session_factory)
        service = MemoryService(session_factory)
        extraction = await _extraction_metrics(service, session_factory, factory)
        retrieval, retrieval_contexts = await _retrieval_metrics(service, k)
        profile, profile_context = await _profile_metrics(service)
        isolation, isolation_contexts = await _isolation_metrics(service)
        cost = _context_cost(
            [*retrieval_contexts, profile_context, *isolation_contexts]
        )
        report: dict[str, Any] = {
            "database": {
                "path": str(path),
                "temporary": True,
                "production": False,
            },
            "fixtures": {
                "extraction_cases": len(EXTRACTION_CASES),
                "retrieval_queries": len(RETRIEVAL_QUERIES),
                **seeded,
            },
            "extraction": extraction,
            "retrieval": retrieval,
            "profile": profile,
            "isolation": isolation,
            "cost": cost,
            "passed": False,
        }
        _apply_thresholds(report, merged_thresholds)
        return report
    finally:
        await engine.dispose()
        if owned_directory is not None:
            owned_directory.cleanup()


def _parse_thresholds(values: list[str]) -> dict[str, float]:
    thresholds = dict(DEFAULT_THRESHOLDS)
    for raw in values:
        key, separator, value = raw.partition("=")
        if not separator or key not in DEFAULT_THRESHOLDS:
            raise SystemExit(
                f"unknown threshold {raw!r}; allowed: {', '.join(DEFAULT_THRESHOLDS)}"
            )
        thresholds[key] = float(value)
    return thresholds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="retrieval cutoff")
    parser.add_argument(
        "--threshold",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="override a default threshold (repeatable)",
    )
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--markdown-out", type=Path, default=None)
    args = parser.parse_args(argv)
    thresholds = _parse_thresholds(list(args.threshold))
    report = asyncio.run(run_evaluation(thresholds=thresholds, k=args.k))
    markdown = render_markdown(report)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out is not None:
        args.json_out.write_text(payload + "\n", encoding="utf-8")
    if args.markdown_out is not None:
        args.markdown_out.write_text(markdown + "\n", encoding="utf-8")
    print(payload)
    print()
    print(markdown)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
