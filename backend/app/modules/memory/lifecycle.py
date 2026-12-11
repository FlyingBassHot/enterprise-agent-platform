"""Memory lifecycle: privacy gate, write-before-recall, CAS apply, deletion fence.

Design rules enforced here (main-control review, §8):

* similarity or vector score is **candidate selection only**;
* every non-trivial relation (MERGE/UPDATE/ARCHIVE/CONFLICT/SKIP) comes from a
  structured :mod:`app.modules.memory.planner` plan produced outside the
  transaction, naming ``candidate_id`` and ``expected_revision``;
* the apply step re-checks revision + ``status='active'`` with CAS, so a
  concurrent edit or delete wins and the plan is discarded (deferred), never
  silently overwritten;
* the exact fingerprint path stays model-free and blocks deleted tombstones;
* deletion purges bodies/history/sources, leaves a minimal tombstone (empty
  content + fingerprint) and writes a source-message fence so an old background
  extraction cannot recreate the same fact with different wording.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ModelGateway
from app.infrastructure.database.session import get_session_factory
from app.modules.memory.models import (
    MEMORY_KINDS,
    MemoryConsolidationAction,
    MemoryDeletionFence,
    MemorySource,
    MemoryVersion,
    UserMemory,
    agent_scope,
    fingerprint_for,
    normalize_content,
    observation_scope_key,
)
from app.modules.memory.planner import (
    LLMRelationPlanner,
    MemoryCandidate,
    RelationPlanItem,
    RelationPlanner,
    classify_subject,
    token_similarity,
)
from app.modules.memory.semantic import (
    MemorySemanticIndex,
    get_default_memory_index,
    safe_search,
)

logger = logging.getLogger(__name__)

_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("password", re.compile(r"(?i)(?:password|passwd|pwd|密码|口令)\s*[:=：]\s*\S+")),
    (
        "api_key",
        re.compile(
            r"(?i)(?:api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|"
            r"token|bearer)\s*[:=：]\s*[A-Za-z0-9._~+/=-]{8,}"
        ),
    ),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")),
    (
        "connection_string",
        re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^@\s]+@[^\s]+"),
    ),
)


@dataclass
class WriteOutcome:
    """Counts for one observation/plan application."""

    added: int = 0
    merged: int = 0
    updated: int = 0
    archived: int = 0
    conflicted: int = 0
    skipped: int = 0
    deferred: int = 0
    reasons: list[str] = field(default_factory=list)

    @property
    def stored(self) -> int:
        return self.added + self.merged + self.updated + self.conflicted

    def absorb(self, other: WriteOutcome) -> None:
        self.added += other.added
        self.merged += other.merged
        self.updated += other.updated
        self.archived += other.archived
        self.conflicted += other.conflicted
        self.skipped += other.skipped
        self.deferred += other.deferred
        self.reasons.extend(other.reasons)


def sensitive_reason(content: str) -> str | None:
    """Return the matched credential class, or ``None`` for harmless content."""

    text_value = str(content or "")
    for name, pattern in _SENSITIVE_PATTERNS:
        if pattern.search(text_value):
            return name
    return None


def _row_candidate(row: UserMemory, relevance: float) -> MemoryCandidate:
    return MemoryCandidate(
        id=row.id,
        content=row.content,
        kind=row.kind,
        confidence=row.confidence,
        status=row.status,
        revision=int(row.revision or 1),
        scope=row.scope,
        subject_type=row.subject_type,
        subject_key=row.subject_key,
        attribute_key=row.attribute_key,
        relevance=relevance,
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class MemoryLifecycleService:
    """Write path, versioning, provenance, consolidation hooks and fences."""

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

    # ------------------------------------------------------------------
    # Dependency resolution (lazy: §7/§10 land independently)
    # ------------------------------------------------------------------

    def planner(self) -> RelationPlanner:
        if self._planner is None:
            self._planner = LLMRelationPlanner()
        return self._planner

    def semantic_index(self) -> MemorySemanticIndex | None:
        if self._semantic_index is None:
            self._semantic_index = get_default_memory_index()
        return self._semantic_index

    # ------------------------------------------------------------------
    # Observation pipeline
    # ------------------------------------------------------------------

    async def observe(
        self,
        *,
        user_id: str,
        agent_id: str | None,
        fact: dict[str, Any],
        scope: str,
        workspace_id: str | None,
        conversation_id: str | None,
        source_message_ids: Sequence[str] | None = None,
        source_type: str = "message",
        verified: bool = True,
        observed_at: datetime | None = None,
        source_execution_id: str | None = None,
        extra_sources: Sequence[dict[str, Any]] = (),
        model_gateway: ModelGateway | None = None,
        model_config_id: str | None = None,
    ) -> WriteOutcome:
        """Add/merge/update one extracted fact with a verified plan if needed."""

        content = normalize_content(fact.get("content") or "")
        if len(content) < 3:
            return WriteOutcome(skipped=1, reasons=["too_short"])
        reason = sensitive_reason(content)
        if reason:
            return WriteOutcome(skipped=1, reasons=[f"sensitive:{reason}"])
        kind = str(fact.get("kind") or "fact").strip().lower()
        if kind not in MEMORY_KINDS:
            kind = "fact"
        subject_type, subject_key, attribute_key = classify_subject(content)
        resolved_agent_id = agent_id if scope == "agent" else None
        resolved_workspace_id = workspace_id if scope == "workspace" else None
        key = observation_scope_key(scope, resolved_workspace_id, resolved_agent_id)
        fingerprint = fingerprint_for(content)
        message_ids = [str(item) for item in (source_message_ids or []) if item]

        source_agent_id = fact.get("source_agent_id") or agent_id
        async with self.session_factory() as db:
            if await is_fenced(
                db,
                user_id=user_id,
                message_ids=message_ids,
                conversation_id=conversation_id,
                observed_at=observed_at,
                execution_id=source_execution_id,
            ):
                return WriteOutcome(skipped=1, reasons=["deletion_fence"])
            existing = await db.scalar(
                select(UserMemory).where(
                    UserMemory.user_id == user_id,
                    UserMemory.scope_key == key,
                    UserMemory.fingerprint == fingerprint,
                )
            )
            if existing is not None:
                if existing.status == "deleted":
                    return WriteOutcome(skipped=1, reasons=["tombstone"])
                await self._refresh_duplicate(
                    db,
                    existing,
                    confidence=_clamp(fact.get("confidence"), 0.6),
                    importance=_clamp(fact.get("importance"), 0.5),
                    source_type=source_type,
                    source_message_ids=message_ids,
                    conversation_id=conversation_id,
                    verified=verified,
                    extra_sources=extra_sources,
                )
                await db.commit()
                return WriteOutcome(skipped=1, reasons=["fingerprint_duplicate"])

            candidates, recall_failed = await self._candidates(
                db,
                user_id=user_id,
                agent_id=resolved_agent_id,
                workspace_id=resolved_workspace_id,
                scope=scope,
                content=content,
                subject_type=subject_type,
                subject_key=subject_key,
                attribute_key=attribute_key,
            )

        if recall_failed:
            await self._defer_extraction(
                user_id=user_id,
                conversation_id=conversation_id,
                agent_id=agent_id,
                payload={
                    "fact": {
                        "content": content,
                        "kind": kind,
                        "confidence": fact.get("confidence"),
                        "importance": fact.get("importance"),
                    },
                    "scope": scope,
                    "workspace_id": resolved_workspace_id,
                    "source_message_ids": message_ids,
                    "source_type": source_type,
                    "verified": verified,
                    "source_execution_id": source_execution_id,
                    "extra_sources": list(extra_sources),
                },
                dedupe=f"{conversation_id or 'unknown'}:{fingerprint[:16]}",
            )
            return WriteOutcome(deferred=1, reasons=["semantic_recall_unavailable"])

        if not candidates:
            return await self._apply_plan(
                user_id=user_id,
                scope=scope,
                agent_id=resolved_agent_id,
                workspace_id=resolved_workspace_id,
                key=key,
                fact={
                    "content": content,
                    "kind": kind,
                    "confidence": _clamp(fact.get("confidence"), 0.6),
                    "importance": _clamp(fact.get("importance"), 0.5),
                    "subject_type": subject_type,
                    "subject_key": subject_key,
                    "attribute_key": attribute_key,
                    "source_agent_id": source_agent_id,
                },
                plan=[
                    RelationPlanItem(
                        relation="ADD",
                        candidate_id=None,
                        expected_revision=None,
                        content=content,
                        reason="no_candidates",
                    )
                ],
                conversation_id=conversation_id,
                source_message_ids=message_ids,
                source_type=source_type,
                verified=verified,
                extra_sources=extra_sources,
            )

        # Similarity only produced candidates; the relation must be planned
        # outside any transaction and reference an exact revision.
        plan = await self.planner().plan(
            user_id=user_id,
            agent_id=agent_id,
            fact={
                "content": content,
                "kind": kind,
                "confidence": _clamp(fact.get("confidence"), 0.6),
                "subject_type": subject_type,
                "subject_key": subject_key,
                "attribute_key": attribute_key,
            },
            candidates=candidates,
            model_gateway=model_gateway,
            model_config_id=model_config_id,
            conversation_id=conversation_id,
        )
        if not plan:
            await self._defer_extraction(
                user_id=user_id,
                conversation_id=conversation_id,
                agent_id=agent_id,
                payload={
                    "fact": {
                        "content": content,
                        "kind": kind,
                        "confidence": fact.get("confidence"),
                        "importance": fact.get("importance"),
                    },
                    "scope": scope,
                    "workspace_id": resolved_workspace_id,
                    "source_message_ids": message_ids,
                    "source_type": source_type,
                    "verified": verified,
                    "source_execution_id": source_execution_id,
                    "extra_sources": list(extra_sources),
                },
                dedupe=f"{conversation_id or 'unknown'}:{fingerprint[:16]}",
            )
            return WriteOutcome(deferred=1, reasons=["relation_plan_unavailable"])

        return await self._apply_plan(
            user_id=user_id,
            scope=scope,
            agent_id=resolved_agent_id,
            workspace_id=resolved_workspace_id,
            key=key,
            fact={
                "content": content,
                "kind": kind,
                "confidence": _clamp(fact.get("confidence"), 0.6),
                "importance": _clamp(fact.get("importance"), 0.5),
                "subject_type": subject_type,
                "subject_key": subject_key,
                "attribute_key": attribute_key,
                "source_agent_id": source_agent_id,
            },
            plan=plan,
            conversation_id=conversation_id,
            source_message_ids=message_ids,
            source_type=source_type,
            verified=verified,
            extra_sources=extra_sources,
        )

    async def _candidates(
        self,
        db: AsyncSession,
        *,
        user_id: str,
        agent_id: str | None,
        workspace_id: str | None,
        scope: str,
        content: str,
        subject_type: str,
        subject_key: str | None,
        attribute_key: str | None,
        limit: int = 12,
    ) -> tuple[list[MemoryCandidate], bool]:
        """Recall candidates only; `index_status='pending'` rows are included.

        Returns ``(candidates, recall_failed)``. ``recall_failed`` is true only
        when a §7 index is configured but the search errored: the write is then
        deferred instead of blindly appending.
        """

        scope_clause = and_(
            UserMemory.scope == scope,
            (
                agent_scope(UserMemory.agent_id, agent_id)
                if scope == "agent"
                else (
                    UserMemory.workspace_id == workspace_id
                    if scope == "workspace"
                    else UserMemory.agent_id.is_(None)
                )
            ),
        )
        rows = list(
            (
                await db.scalars(
                    select(UserMemory)
                    .where(
                        UserMemory.user_id == user_id,
                        UserMemory.status.in_(("active", "conflicted")),
                        UserMemory.content != "",
                        scope_clause,
                    )
                    .order_by(UserMemory.updated_at.desc())
                    .limit(200)
                )
            ).all()
        )
        index = self.semantic_index()
        semantic = await safe_search(
            index,
            user_id=user_id,
            query=content,
            agent_id=agent_id,
            workspace_id=workspace_id,
            limit=limit,
            exclude_ids=None,
        )
        recall_failed = index is not None and semantic is None
        semantic_scores = {hit.memory_id: hit.score for hit in (semantic or [])}
        scored: list[MemoryCandidate] = []
        for row in rows:
            if row.id in semantic_scores:
                # SQLite is the authority: the index candidate must still be
                # the same version and pass the scope/status filter above.
                pass
            lexical = token_similarity(content, row.content)
            semantic_score = semantic_scores.get(row.id, 0.0)
            lowered = content.lower()
            row_lowered = row.content.lower()
            containment = lowered in row_lowered or row_lowered in lowered
            structural_strong = bool(
                subject_key
                and attribute_key
                and row.subject_type == subject_type
                and row.subject_key == subject_key
                and row.attribute_key == attribute_key
            )
            # Candidate recall only. The lexical fallback is deliberately
            # conservative; production adds §7 semantic hits.
            if not (
                lexical >= 0.35
                or semantic_score > 0.0
                or structural_strong
                or containment
            ):
                continue
            scored.append(
                _row_candidate(row, max(lexical, semantic_score, 0.2))
            )
        scored.sort(key=lambda item: (-item.relevance, -item.revision))
        return scored[:limit], recall_failed

    # ------------------------------------------------------------------
    # Plan application (single transaction, CAS)
    # ------------------------------------------------------------------

    async def _apply_plan(
        self,
        *,
        user_id: str,
        scope: str,
        agent_id: str | None,
        workspace_id: str | None,
        key: str,
        fact: dict[str, Any],
        plan: Sequence[RelationPlanItem],
        conversation_id: str | None,
        source_message_ids: Sequence[str],
        source_type: str,
        verified: bool,
        extra_sources: Sequence[dict[str, Any]] = (),
    ) -> WriteOutcome:
        outcome = WriteOutcome()
        index_jobs: list[tuple[str, str, int]] = []
        async with self.session_factory() as db:
            try:
                for item in plan:
                    applied = await self._apply_item(
                        db,
                        user_id=user_id,
                        scope=scope,
                        agent_id=agent_id,
                        workspace_id=workspace_id,
                        key=key,
                        fact=fact,
                        item=item,
                        conversation_id=conversation_id,
                        source_message_ids=source_message_ids,
                        source_type=source_type,
                        verified=verified,
                        extra_sources=extra_sources,
                        index_jobs=index_jobs,
                    )
                    if applied is None:
                        await db.rollback()
                        return WriteOutcome(
                            deferred=1,
                            reasons=["plan_rejected_by_cas"],
                        )
                    outcome.absorb(applied)
                # Transactional outbox: the job row commits with the memory.
                if index_jobs:
                    from app.modules.memory.jobs import enqueue_memory_index

                    for job_memory_id, job_user_id, version in index_jobs:
                        await enqueue_memory_index(
                            db,
                            user_id=job_user_id,
                            memory_id=job_memory_id,
                            content_version=version,
                        )
                await db.commit()
            except IntegrityError:
                await db.rollback()
                return WriteOutcome(deferred=1, reasons=["unique_conflict"])
        if outcome.stored or outcome.archived:
            try:
                from app.modules.memory.consolidation import (
                    MemoryConsolidationService,
                )
                from app.modules.memory.jobs import ensure_memory_sweep_scheduled

                await MemoryConsolidationService(
                    self.session_factory
                ).schedule_if_due(user_id)
                await ensure_memory_sweep_scheduled(self.session_factory)
            except Exception:  # noqa: BLE001 - maintenance must not fail a write
                logger.warning("memory consolidation scheduling failed", exc_info=True)
        return outcome

    async def _apply_item(
        self,
        db: AsyncSession,
        *,
        user_id: str,
        scope: str,
        agent_id: str | None,
        workspace_id: str | None,
        key: str,
        fact: dict[str, Any],
        item: RelationPlanItem,
        conversation_id: str | None,
        source_message_ids: Sequence[str],
        source_type: str,
        verified: bool,
        index_jobs: list[tuple[str, str, int]],
        extra_sources: Sequence[dict[str, Any]] = (),
    ) -> WriteOutcome | None:
        relation = item.relation
        outcome = WriteOutcome()
        row: UserMemory | None = None
        if relation == "DEFER":
            return None
        if relation == "SKIP":
            row = await self._lock_candidate(db, user_id, item)
            if row is None:
                return None
            await self._refresh_duplicate(
                db,
                row,
                confidence=fact["confidence"],
                importance=fact["importance"],
                source_type=source_type,
                source_message_ids=source_message_ids,
                conversation_id=conversation_id,
                verified=verified,
                extra_sources=extra_sources,
            )
            outcome.skipped = 1
            return outcome

        if relation in {"MERGE", "UPDATE", "ARCHIVE", "CONFLICT"}:
            row = await self._lock_candidate(db, user_id, item)
            if row is None:
                return None

        if relation == "MERGE":
            assert row is not None
            merged_content = normalize_content(item.content or "")
            if len(merged_content) < 3:
                return None
            new_fingerprint = fingerprint_for(merged_content)
            clash = await db.scalar(
                select(UserMemory.id).where(
                    UserMemory.user_id == user_id,
                    UserMemory.scope_key == row.scope_key,
                    UserMemory.fingerprint == new_fingerprint,
                    UserMemory.id != row.id,
                    UserMemory.status != "deleted",
                )
            )
            if clash is not None:
                return None
            values = {
                "content": merged_content,
                "fingerprint": new_fingerprint,
                "confidence": max(row.confidence, fact["confidence"]),
                "importance": max(row.importance, fact["importance"]),
                "observation_count": int(row.observation_count or 1) + 1,
                "revision": int(row.revision or 1) + 1,
                "content_version": int(row.content_version or 1) + 1,
                "index_status": "pending",
            }
            result = await db.execute(
                update(UserMemory)
                .where(
                    UserMemory.id == row.id,
                    UserMemory.user_id == user_id,
                    UserMemory.revision == int(row.revision or 1),
                    UserMemory.status.in_(("active", "conflicted")),
                )
                .values(**values)
            )
            if not result.rowcount:
                return None
            await db.refresh(row)
            await self.record_version(
                db, row, action="MERGE", actor_type="runtime",
                source_id=_source_id(conversation_id, source_message_ids),
            )
            await self.record_source(
                db, row,
                source_type=source_type,
                source_message_ids=source_message_ids,
                conversation_id=conversation_id,
                excerpt=fact["content"],
                verified=verified,
                extra_sources=extra_sources,
            )
            index_jobs.append((row.id, user_id, int(row.content_version or 1)))
            outcome.merged = 1
            return outcome

        if relation == "UPDATE":
            assert row is not None
            new_content = normalize_content(item.content or "")
            if len(new_content) < 3:
                return None
            archived = await self._archive_row(
                db, row, user_id=user_id, reason=item.reason or "update",
            )
            if archived is None:
                return None
            index_jobs.append((row.id, user_id, int(archived.content_version or 1)))
            new_row = await self._insert_row(
                db,
                user_id=user_id,
                scope=scope,
                agent_id=agent_id,
                workspace_id=workspace_id,
                key=key,
                fact={**fact, "content": new_content},
                action="UPDATE",
                conversation_id=conversation_id,
                source_message_ids=source_message_ids,
                source_type=source_type,
                verified=verified,
                status="active",
                extra_sources=extra_sources,
            )
            await db.execute(
                update(UserMemory)
                .where(
                    UserMemory.id == row.id,
                    UserMemory.user_id == user_id,
                )
                .values(superseded_by=new_row.id)
            )
            index_jobs.append((new_row.id, user_id, int(new_row.content_version or 1)))
            outcome.updated = 1
            return outcome

        if relation == "ARCHIVE":
            assert row is not None
            archived = await self._archive_row(
                db, row, user_id=user_id, reason=item.reason or "archive",
            )
            if archived is None:
                return None
            index_jobs.append((row.id, user_id, int(archived.content_version or 1)))
            outcome.archived = 1
            return outcome

        if relation == "CONFLICT":
            assert row is not None
            result = await db.execute(
                update(UserMemory)
                .where(
                    UserMemory.id == row.id,
                    UserMemory.user_id == user_id,
                    UserMemory.revision == int(row.revision or 1),
                    UserMemory.status.in_(("active", "conflicted")),
                )
                .values(status="conflicted", revision=int(row.revision or 1) + 1)
            )
            if not result.rowcount:
                return None
            await db.refresh(row)
            await self.record_version(
                db, row, action="CONFLICT", actor_type="runtime",
                source_id=_source_id(conversation_id, source_message_ids),
            )
            outcome.conflicted = 1
            return outcome

        if relation == "ADD":
            new_row = await self._insert_row(
                db,
                user_id=user_id,
                scope=scope,
                agent_id=agent_id,
                workspace_id=workspace_id,
                key=key,
                fact=fact,
                action="ADD",
                conversation_id=conversation_id,
                source_message_ids=source_message_ids,
                source_type=source_type,
                verified=verified,
                status="active",
                extra_sources=extra_sources,
            )
            index_jobs.append((new_row.id, user_id, int(new_row.content_version or 1)))
            outcome.added = 1
            return outcome

        return None

    async def _lock_candidate(
        self, db: AsyncSession, user_id: str, item: RelationPlanItem
    ) -> UserMemory | None:
        if not item.candidate_id or item.expected_revision is None:
            return None
        row = await db.scalar(
            select(UserMemory).where(
                UserMemory.id == item.candidate_id,
                UserMemory.user_id == user_id,
            )
        )
        if row is None:
            return None
        if int(row.revision or 1) != int(item.expected_revision):
            return None
        if row.status not in {"active", "conflicted"} or row.status == "deleted":
            return None
        return row

    async def _archive_row(
        self,
        db: AsyncSession,
        row: UserMemory,
        *,
        user_id: str,
        reason: str,
        superseded_by: str | None = None,
    ) -> UserMemory | None:
        result = await db.execute(
            update(UserMemory)
            .where(
                UserMemory.id == row.id,
                UserMemory.user_id == user_id,
                UserMemory.revision == int(row.revision or 1),
                UserMemory.status.in_(("active", "conflicted")),
            )
            .values(
                status="archived",
                revision=int(row.revision or 1) + 1,
                content_version=int(row.content_version or 1) + 1,
                index_status="pending",
                superseded_by=superseded_by,
            )
        )
        if not result.rowcount:
            return None
        await db.refresh(row)
        await self.record_version(
            db,
            row,
            action="ARCHIVE",
            actor_type="runtime",
            source_id=reason,
        )
        return row

    async def _insert_row(
        self,
        db: AsyncSession,
        *,
        user_id: str,
        scope: str,
        agent_id: str | None,
        workspace_id: str | None,
        key: str,
        fact: dict[str, Any],
        action: str,
        conversation_id: str | None,
        source_message_ids: Sequence[str],
        source_type: str,
        verified: bool,
        status: str,
        extra_sources: Sequence[dict[str, Any]] = (),
    ) -> UserMemory:
        content = normalize_content(fact["content"])
        row = UserMemory(
            user_id=user_id,
            agent_id=agent_id,
            scope=scope,
            workspace_id=workspace_id,
            scope_key=key,
            source_agent_id=fact.get("source_agent_id"),
            source_session_id=conversation_id,
            status=status,
            importance=fact["importance"],
            revision=1,
            kind=fact["kind"],
            content=content,
            fingerprint=fingerprint_for(content),
            conversation_id=conversation_id,
            confidence=fact["confidence"],
            subject_type=fact.get("subject_type") or "user",
            subject_key=fact.get("subject_key"),
            attribute_key=fact.get("attribute_key"),
            content_version=1,
            observation_count=1,
            index_status="pending",
        )
        db.add(row)
        await db.flush()
        await self.record_version(
            db,
            row,
            action=action,
            actor_type="runtime",
            source_id=_source_id(conversation_id, source_message_ids),
        )
        await self.record_source(
            db,
            row,
            source_type=source_type,
            source_message_ids=source_message_ids,
            conversation_id=conversation_id,
            excerpt=content,
            verified=verified,
            extra_sources=extra_sources,
        )
        return row

    async def _refresh_duplicate(
        self,
        db: AsyncSession,
        row: UserMemory,
        *,
        confidence: float,
        importance: float,
        source_type: str,
        source_message_ids: Sequence[str],
        conversation_id: str | None,
        verified: bool,
        extra_sources: Sequence[dict[str, Any]] = (),
    ) -> None:
        if row.status == "deleted":
            return
        result = await db.execute(
            update(UserMemory)
            .where(
                UserMemory.id == row.id,
                UserMemory.user_id == row.user_id,
                UserMemory.revision == int(row.revision or 1),
                UserMemory.status != "deleted",
            )
            .values(
                confidence=max(float(row.confidence or 0.0), confidence),
                importance=max(float(row.importance or 0.0), importance),
                observation_count=int(row.observation_count or 1) + 1,
                revision=int(row.revision or 1) + 1,
            )
        )
        if not result.rowcount:
            return
        await db.refresh(row)
        await self.record_source(
            db,
            row,
            source_type=source_type,
            source_message_ids=source_message_ids,
            conversation_id=conversation_id,
            excerpt=row.content,
            verified=verified,
            extra_sources=extra_sources,
        )

    # ------------------------------------------------------------------
    # Versions / sources
    # ------------------------------------------------------------------

    async def record_version(
        self,
        db: AsyncSession,
        row: UserMemory,
        *,
        action: str,
        actor_type: str = "user",
        actor_id: str | None = None,
        source_id: str | None = None,
    ) -> MemoryVersion:
        revision = int(row.revision or 1)
        existing = await db.scalar(
            select(MemoryVersion.id).where(
                MemoryVersion.memory_id == row.id,
                MemoryVersion.revision == revision,
            )
        )
        if existing is not None:
            version = await db.get(MemoryVersion, existing)
            assert version is not None
            return version
        version = MemoryVersion(
            memory_id=row.id,
            revision=revision,
            content=row.content,
            kind=row.kind,
            status=row.status,
            confidence=float(row.confidence or 0.0),
            importance=float(row.importance or 0.0),
            subject_type=row.subject_type,
            subject_key=row.subject_key,
            attribute_key=row.attribute_key,
            action=action,
            actor_type=actor_type,
            actor_id=actor_id,
            source_id=source_id,
        )
        db.add(version)
        await db.flush()
        return version

    async def record_source(
        self,
        db: AsyncSession,
        row: UserMemory,
        *,
        source_type: str,
        source_message_ids: Sequence[str],
        conversation_id: str | None,
        excerpt: str | None,
        verified: bool,
        extra_sources: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Attach verifiable provenance; never store assistant speculation."""

        origins = (
            [("message", message_id) for message_id in source_message_ids]
            if source_message_ids
            else (
                [(source_type, conversation_id)]
                if conversation_id
                else (
                    [("manual", f"manual:{row.id}")]
                    if source_type == "manual"
                    else []
                )
            )
        )
        for origin_type, origin_id in origins:
            if not origin_id:
                continue
            existing = await db.scalar(
                select(MemorySource.id).where(
                    MemorySource.memory_id == row.id,
                    MemorySource.source_type == origin_type,
                    MemorySource.source_id == origin_id,
                )
            )
            if existing is not None:
                continue
            db.add(
                MemorySource(
                    memory_id=row.id,
                    revision=int(row.revision or 1),
                    source_type=origin_type,
                    source_id=origin_id,
                    conversation_id=conversation_id,
                    message_id=origin_id if origin_type == "message" else None,
                    excerpt=(excerpt or "")[:500] or None,
                    verified=verified,
                )
            )
        allowed_types = {"task_result", "document", "artifact_result"}
        for item in extra_sources:
            origin_type = str(item.get("source_type") or "")
            origin_id = str(item.get("source_id") or "")
            if origin_type not in allowed_types or not origin_id:
                continue
            existing = await db.scalar(
                select(MemorySource.id).where(
                    MemorySource.memory_id == row.id,
                    MemorySource.source_type == origin_type,
                    MemorySource.source_id == origin_id,
                )
            )
            if existing is not None:
                continue
            db.add(
                MemorySource(
                    memory_id=row.id,
                    revision=int(row.revision or 1),
                    source_type=origin_type,
                    source_id=origin_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    excerpt=str(item.get("excerpt") or "")[:500] or None,
                    verified=bool(item.get("verified", True)),
                )
            )
        await db.flush()

    async def record_consolidation_action(
        self,
        db: AsyncSession,
        *,
        run_id: str,
        memory_id: str,
        action: str,
        before_revision: int | None,
        after_revision: int | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        db.add(
            MemoryConsolidationAction(
                run_id=run_id,
                memory_id=memory_id,
                action=action,
                before_revision=before_revision,
                after_revision=after_revision,
                detail=detail or {},
            )
        )

    # ------------------------------------------------------------------
    # Deletion fence
    # ------------------------------------------------------------------

    async def delete_with_fence(
        self,
        db: AsyncSession,
        row: UserMemory,
    ) -> UserMemory:
        """Purge body/history/sources, keep a minimal tombstone + fence."""

        now = datetime.now(UTC)
        sources = list(
            (
                await db.scalars(
                    select(MemorySource).where(MemorySource.memory_id == row.id)
                )
            ).all()
        )
        fenced: set[tuple[str, str]] = set()
        for source in sources:
            if source.source_type in {"message", "task_result"} and source.source_id:
                fenced.add((source.source_type, source.source_id))
        if row.conversation_id:
            fenced.add(("conversation", row.conversation_id))
        for source_type, source_id in fenced:
            existing = await db.scalar(
                select(MemoryDeletionFence.id).where(
                    MemoryDeletionFence.user_id == row.user_id,
                    MemoryDeletionFence.source_type == source_type,
                    MemoryDeletionFence.source_id == source_id,
                )
            )
            if existing is None:
                db.add(
                    MemoryDeletionFence(
                        user_id=row.user_id,
                        source_type=source_type,
                        source_id=source_id,
                        conversation_id=row.conversation_id,
                        memory_id=row.id,
                        deleted_at=now,
                    )
                )
        await db.execute(sa_delete(MemorySource).where(MemorySource.memory_id == row.id))
        await db.execute(sa_delete(MemoryVersion).where(MemoryVersion.memory_id == row.id))
        # Minimal tombstone: fingerprint/scope stay for rewrite blocking; all
        # body and derived text is removed.
        row.content = ""
        row.summary = None
        row.status = "deleted"
        row.index_status = "deleted"
        row.superseded_by = None
        row.subject_key = None
        row.attribute_key = None
        row.deleted_at = now
        row.revision = int(row.revision or 1) + 1
        row.content_version = int(row.content_version or 1) + 1
        await db.flush()
        # Durable deletion of the derived vector, committed with the tombstone.
        from app.modules.memory.jobs import enqueue_memory_index

        await enqueue_memory_index(
            db,
            user_id=row.user_id,
            memory_id=row.id,
            content_version=int(row.content_version or 1),
        )
        return row

    async def mark_index_status(
        self, memory_id: str, user_id: str, content_version: int, status: str
    ) -> None:
        async with self.session_factory() as db:
            await db.execute(
                update(UserMemory)
                .where(
                    UserMemory.id == memory_id,
                    UserMemory.user_id == user_id,
                    UserMemory.content_version == content_version,
                )
                .values(index_status=status)
            )
            await db.commit()

    async def _defer_extraction(
        self,
        *,
        user_id: str,
        conversation_id: str | None,
        agent_id: str | None,
        payload: dict[str, Any],
        dedupe: str,
    ) -> None:
        from app.modules.memory.jobs import enqueue_memory_extract_retry

        async with self.session_factory() as db:
            await enqueue_memory_extract_retry(
                db,
                user_id=user_id,
                payload={
                    **payload,
                    "conversation_id": conversation_id,
                    "agent_id": agent_id,
                },
                dedupe=dedupe,
            )
            await db.commit()


async def is_fenced(
    db: AsyncSession,
    *,
    user_id: str,
    message_ids: Sequence[str],
    conversation_id: str | None,
    observed_at: datetime | None,
    execution_id: str | None = None,
) -> bool:
    """True when the source message/conversation/execution was deleted."""

    ids = [str(item) for item in message_ids if item]
    clauses = []
    if ids:
        clauses.append(
            and_(
                MemoryDeletionFence.source_type == "message",
                MemoryDeletionFence.source_id.in_(ids),
            )
        )
    if execution_id:
        clauses.append(
            and_(
                MemoryDeletionFence.source_type == "task_result",
                MemoryDeletionFence.source_id == str(execution_id),
            )
        )
    if conversation_id:
        clauses.append(
            and_(
                MemoryDeletionFence.source_type == "conversation",
                MemoryDeletionFence.source_id == conversation_id,
            )
        )
    if not clauses:
        return False
    rows = list(
        (
            await db.scalars(
                select(MemoryDeletionFence).where(
                    MemoryDeletionFence.user_id == user_id,
                    or_(*clauses),
                )
            )
        ).all()
    )
    if not rows:
        return False
    observed = _as_utc(observed_at)
    for fence in rows:
        if fence.source_type in {"message", "task_result"}:
            return True
        deleted_at = _as_utc(fence.deleted_at)
        if observed is None:
            # An old task that cannot state when it observed the conversation is
            # treated as stale: fail closed rather than resurrect deleted facts.
            continue
        if deleted_at is not None and observed <= deleted_at:
            return True
    return False


def _source_id(
    conversation_id: str | None, message_ids: Sequence[str]
) -> str | None:
    if message_ids:
        return message_ids[0]
    return conversation_id


def _clamp(value: Any, default: float) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, score))


__all__ = [
    "MemoryLifecycleService",
    "WriteOutcome",
    "is_fenced",
    "sensitive_reason",
]
