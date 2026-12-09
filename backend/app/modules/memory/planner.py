"""Structured relationship planning for long-term memory writes.

Similarity (lexical or vector) is only used to *find candidate rows*. The
relation itself (SKIP / MERGE / UPDATE / ARCHIVE / CONFLICT / ADD) always comes
from a verifiable, structured plan produced outside the database transaction:

* every non-ADD decision names a ``candidate_id`` from the supplied set and the
  ``expected_revision`` it was based on;
* the applied transaction re-checks that revision/status with a CAS update;
* when no valid plan can be obtained (model error, timeout, malformed JSON or
  stale revision) the write is deferred, never guessed.

The exact fingerprint match is a separate fast path handled by
``MemoryLifecycleService`` (no model call, no similarity).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.core.contracts import ChatMessage, ModelGateway

logger = logging.getLogger(__name__)

Relation = Literal["ADD", "SKIP", "MERGE", "UPDATE", "ARCHIVE", "CONFLICT", "DEFER"]
PLAN_RELATIONS: frozenset[str] = frozenset(
    {"ADD", "SKIP", "MERGE", "UPDATE", "ARCHIVE", "CONFLICT", "DEFER"}
)
_REQUIRES_CANDIDATE = frozenset({"SKIP", "MERGE", "UPDATE", "ARCHIVE", "CONFLICT"})
_CONTENT_REQUIRED = frozenset({"ADD", "UPDATE", "MERGE"})

_PLAN_PROMPT = (
    "你是长期记忆关系判定器。你只根据给定候选记忆和新的候选事实输出关系计划，"
    "不得凭空猜测。输入 JSON 含 fact、candidates、allowed_relations。\n"
    "规则：\n"
    "1) 指纹相同或语义完全等价 -> SKIP；\n"
    "2) 候选与新事实是同一主体、同一属性的补充或同义改写 -> MERGE，"
    "content 给出合并后的自包含陈述（不超过300字）；\n"
    "3) 同一主体同一属性、新事实明确替代旧事实 -> UPDATE，content 为新陈述；\n"
    "4) 旧事实已过期且被新事实替代 -> ARCHIVE（只归档 candidate_id）；\n"
    "5) 同一主体同一属性但证据不足/相互矛盾、无法确认哪个正确 -> CONFLICT；\n"
    "6) 不同项目/不同主体/不同属性，或候选只是字面相似 -> ADD，不要合并；\n"
    "7) 主体不确定（例如只说“这个项目”而没有名称）时不得与已有项目记忆合并，"
    "使用 CONFLICT 或 DEFER。\n"
    '只输出 JSON：{"relations":[{"relation":"ADD|SKIP|MERGE|UPDATE|ARCHIVE|CONFLICT|DEFER",'
    '"candidate_id":null|"候选id","expected_revision":null|整数,'
    '"content":null|"陈述","reason":"一句话","evidence":["候选id或原文片段"]}]}。'
    "非 ADD 的 candidate_id 必须来自 candidates，expected_revision 必须等于该候选当前 revision。"
)

_SUBJECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "project",
        re.compile(
            r"(?:项目|产品|系统|project|product)\s*[「『\"'《:：]?\s*"
            r"([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,23})",
            re.IGNORECASE,
        ),
    ),
)

_SUBJECT_STOPWORDS = frozenset(
    {"使用", "用", "采用", "需要", "是", "的", "项目", "产品", "系统"}
)

_ATTRIBUTE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("database", re.compile(r"数据库|database|postgres|mysql|sqlite|mongodb|redis", re.I)),
    ("stack", re.compile(r"语言|框架|技术栈|language|framework|python|fastapi|vue|react|node", re.I)),
    ("deploy", re.compile(r"部署|上线|环境|deploy|kubernetes|docker|k8s", re.I)),
    ("timezone", re.compile(r"时区|timezone|utc|gmt", re.I)),
    ("preference", re.compile(r"偏好|喜欢|习惯|prefer|preference", re.I)),
    ("goal", re.compile(r"目标|计划|打算|goal|okr", re.I)),
    ("name", re.compile(r"称呼|名字|姓名|name|call me", re.I)),
)


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """One existing row presented to the planner (id, key, revision, body)."""

    id: str
    content: str
    kind: str
    confidence: float
    status: str
    revision: int
    scope: str
    subject_type: str
    subject_key: str | None
    attribute_key: str | None
    relevance: float = 0.0


@dataclass(frozen=True, slots=True)
class RelationPlanItem:
    relation: str
    candidate_id: str | None
    expected_revision: int | None
    content: str | None
    reason: str = ""
    evidence: tuple[str, ...] = ()


class RelationPlanner(Protocol):
    """Produces a structured plan; ``None`` means defer, never guess."""

    async def plan(
        self,
        *,
        user_id: str,
        agent_id: str | None,
        fact: dict[str, Any],
        candidates: Sequence[MemoryCandidate],
        model_gateway: ModelGateway | None = None,
        model_config_id: str | None = None,
        conversation_id: str | None = None,
    ) -> list[RelationPlanItem] | None: ...


class LLMRelationPlanner:
    """Model-backed planner; output is strictly validated against candidates."""

    def __init__(self, *, timeout: float = 20.0) -> None:
        self.timeout = timeout

    async def plan(
        self,
        *,
        user_id: str,
        agent_id: str | None,
        fact: dict[str, Any],
        candidates: Sequence[MemoryCandidate],
        model_gateway: ModelGateway | None = None,
        model_config_id: str | None = None,
        conversation_id: str | None = None,
    ) -> list[RelationPlanItem] | None:
        if model_gateway is None:
            return None
        payload = {
            "fact": {
                "content": fact.get("content"),
                "kind": fact.get("kind"),
                "confidence": fact.get("confidence"),
                "subject_type": fact.get("subject_type"),
                "subject_key": fact.get("subject_key"),
                "attribute_key": fact.get("attribute_key"),
            },
            "candidates": [
                {
                    "id": item.id,
                    "content": item.content,
                    "kind": item.kind,
                    "status": item.status,
                    "revision": item.revision,
                    "scope": item.scope,
                    "subject_type": item.subject_type,
                    "subject_key": item.subject_key,
                    "attribute_key": item.attribute_key,
                }
                for item in candidates
            ],
            "allowed_relations": sorted(PLAN_RELATIONS),
        }
        try:
            response = await asyncio.wait_for(
                model_gateway.chat(
                    model_config_id=model_config_id,
                    messages=[
                        ChatMessage(role="system", content=_PLAN_PROMPT),
                        ChatMessage(
                            role="user",
                            content=json.dumps(payload, ensure_ascii=False),
                        ),
                    ],
                    tools=[],
                    temperature=0.0,
                    max_tokens=700,
                    execution_id=None,
                ),
                timeout=self.timeout,
            )
        except Exception:  # noqa: BLE001 - planner failure must defer, not guess
            logger.warning("memory relation planner unavailable", exc_info=True)
            return None
        return validate_plan(
            getattr(getattr(response, "message", None), "content", ""),
            candidates=candidates,
        )


def validate_plan(
    raw: str, *, candidates: Sequence[MemoryCandidate]
) -> list[RelationPlanItem] | None:
    """Parse and validate a plan; any invalid item invalidates the whole plan."""

    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    items = payload.get("relations")
    if not isinstance(items, list) or not items:
        return None
    by_id = {candidate.id: candidate for candidate in candidates}
    planned: list[RelationPlanItem] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        relation = str(item.get("relation") or "").strip().upper()
        if relation not in PLAN_RELATIONS:
            return None
        candidate_id = item.get("candidate_id")
        candidate_id = str(candidate_id) if candidate_id else None
        expected = item.get("expected_revision")
        try:
            expected_revision = int(expected) if expected is not None else None
        except (TypeError, ValueError):
            return None
        content = item.get("content")
        content = " ".join(str(content).split())[:300] if content else None
        if relation in _REQUIRES_CANDIDATE:
            candidate = by_id.get(candidate_id or "")
            if candidate is None:
                return None
            if expected_revision != candidate.revision:
                return None
            if candidate.status not in {"active", "conflicted"}:
                return None
        else:
            if candidate_id is not None:
                return None
            expected_revision = None
        if relation in _CONTENT_REQUIRED:
            if content is None or len(content) < 3:
                return None
        if relation == "ADD" and candidates:
            # ADD is legal next to candidates only when the model consciously
            # decided they are unrelated; keep it but require a reason.
            if not str(item.get("reason") or "").strip():
                return None
        evidence_raw = item.get("evidence") or []
        evidence = tuple(
            str(entry)[:120] for entry in evidence_raw if isinstance(entry, str)
        )
        planned.append(
            RelationPlanItem(
                relation=relation,
                candidate_id=candidate_id,
                expected_revision=expected_revision,
                content=content,
                reason=str(item.get("reason") or "")[:300],
                evidence=evidence,
            )
        )
    return planned


def classify_subject(content: str) -> tuple[str, str | None, str | None]:
    """Derive structural subject/attribute keys (never a merge decision)."""

    text_value = " ".join(str(content or "").split())
    subject_type = "user"
    subject_key: str | None = None
    for kind, pattern in _SUBJECT_PATTERNS:
        match = pattern.search(text_value)
        if match:
            captured = match.group(1).strip().lower()
            if captured in _SUBJECT_STOPWORDS:
                subject_type = "unknown"
                subject_key = None
            else:
                subject_type = kind
                subject_key = captured
            break
    if subject_type == "project" and not subject_key:
        subject_type = "unknown"
    attribute_key: str | None = None
    for key, pattern in _ATTRIBUTE_PATTERNS:
        if pattern.search(text_value):
            attribute_key = key
            break
    return subject_type, subject_key, attribute_key


def token_similarity(left: str, right: str) -> float:
    """Candidate-selection overlap only; never used as a relation decision."""

    from app.modules.memory.service import _terms

    left_terms = set(_terms(left))
    right_terms = set(_terms(right))
    if not left_terms or not right_terms:
        return 0.0
    return len(left_terms & right_terms) / len(left_terms | right_terms)


__all__ = [
    "LLMRelationPlanner",
    "MemoryCandidate",
    "PLAN_RELATIONS",
    "RelationPlanItem",
    "RelationPlanner",
    "classify_subject",
    "token_similarity",
    "validate_plan",
]
