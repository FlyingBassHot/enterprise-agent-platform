"""Real long-term memory consolidation (``memory_consolidate`` job).

Candidate clustering uses structural keys and lexical overlap only to decide
*which rows the model looks at*. The action plan itself is structured
(candidate id + expected revision) and produced outside the transaction, then
applied with CAS; a stale plan is skipped, never written over a newer value.

Deleted rows (``status='deleted'``) never enter the candidate set, so a running
consolidation cannot resurrect user-deleted content. Expired rows are archived
because ``expires_at`` is a factual condition, not a similarity guess.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.contracts import ModelGateway
from app.infrastructure.database.session import get_session_factory
from app.modules.memory.lifecycle import MemoryLifecycleService, _row_candidate
from app.modules.memory.models import (
    MemoryConsolidationRun,
    UserMemory,
    agent_scope,
    scope_key_for,
)
from app.modules.memory.planner import (
    LLMRelationPlanner,
    MemoryCandidate,
    RelationPlanItem,
    RelationPlanner,
    token_similarity,
)

logger = logging.getLogger(__name__)

_MAX_CANDIDATES = 12
_MAX_GROUPS = 100
# Scheduled maintenance: every 50 new active memories or every 7 days.
CONSOLIDATION_MEMORY_THRESHOLD = 50
CONSOLIDATION_INTERVAL_DAYS = 7


class MemoryConsolidationService:
    """Owns pending runs; one CAS claim lets only one worker execute a run."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        planner: RelationPlanner | None = None,
        lifecycle: MemoryLifecycleService | None = None,
    ) -> None:
        self.session_factory = session_factory or get_session_factory()
        self._planner = planner
        self.lifecycle = lifecycle or MemoryLifecycleService(self.session_factory)

    def planner(self) -> RelationPlanner:
        if self._planner is None:
            self._planner = LLMRelationPlanner()
        return self._planner

    async def schedule_due_users(self, *, limit: int = 500) -> int:
        """Scan users with active memories and schedule due runs; best effort."""

        async with self.session_factory() as db:
            user_ids = list(
                (
                    await db.scalars(
                        select(UserMemory.user_id)
                        .where(UserMemory.status == "active")
                        .distinct()
                        .limit(max(1, limit))
                    )
                ).all()
            )
        created = 0
        for user_id in user_ids:
            try:
                run = await self.schedule_if_due(user_id)
            except Exception:  # noqa: BLE001 - one user must not block the sweep
                logger.warning(
                    "memory consolidation sweep failed for user %s",
                    user_id,
                    exc_info=True,
                )
                continue
            if run is not None:
                created += 1
        return created

    async def schedule_if_due(
        self,
        user_id: str,
        *,
        trigger: str = "scheduled",
        threshold: int = CONSOLIDATION_MEMORY_THRESHOLD,
        interval_days: int = CONSOLIDATION_INTERVAL_DAYS,
        force: bool = False,
    ) -> MemoryConsolidationRun | None:
        """Create a real run when >=threshold new memories or >=7 days passed.

        Skips when a pending/running run already exists, so frequent writes do
        not storm the queue. The run row and its outbox job commit together.
        """

        from sqlalchemy import func

        async with self.session_factory() as db:
            active = await db.scalar(
                select(func.count())
                .select_from(UserMemory)
                .where(
                    UserMemory.user_id == user_id,
                    UserMemory.status == "active",
                )
            )
            total = int(active or 0)
            if total <= 0 and not force:
                return None
            busy = await db.scalar(
                select(func.count())
                .select_from(MemoryConsolidationRun)
                .where(
                    MemoryConsolidationRun.user_id == user_id,
                    MemoryConsolidationRun.status.in_(("pending", "running")),
                )
            )
            if int(busy or 0) > 0:
                return None
            latest = await db.scalar(
                select(MemoryConsolidationRun)
                .where(MemoryConsolidationRun.user_id == user_id)
                .order_by(MemoryConsolidationRun.created_at.desc())
                .limit(1)
            )
            oldest = await db.scalar(
                select(func.min(UserMemory.created_at)).where(
                    UserMemory.user_id == user_id,
                    UserMemory.status == "active",
                )
            )
            now = datetime.now(UTC)
            growth = total - int((latest.candidate_count if latest else 0) or 0)
            due_count = total >= threshold and (latest is None or growth >= threshold)
            due_time = False
            if oldest is not None:
                oldest_utc = (
                    oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)
                )
                due_time = (now - oldest_utc).days >= interval_days
            if latest is not None and latest.created_at is not None:
                created = (
                    latest.created_at
                    if latest.created_at.tzinfo
                    else latest.created_at.replace(tzinfo=UTC)
                )
                due_time = due_time or (now - created).days >= interval_days
            if not force and not due_count and not due_time:
                return None
            run = await self._create_run(
                db,
                user_id,
                None,
                None,
                None,
                trigger,
            )
            await db.commit()
            await db.refresh(run)
            return run

    # ------------------------------------------------------------------
    # Run lifecycle
    # ------------------------------------------------------------------

    async def request_run(
        self,
        user_id: str,
        *,
        scope: str | None = None,
        agent_id: str | None = None,
        workspace_id: str | None = None,
        trigger: str = "manual",
        db: AsyncSession | None = None,
    ) -> MemoryConsolidationRun:
        if scope not in (None, "user", "workspace", "agent"):
            raise ValueError("invalid consolidation scope")
        if db is not None:
            run = await self._create_run(
                db, user_id, scope, agent_id, workspace_id, trigger
            )
            await db.commit()
            await db.refresh(run)
            return run
        async with self.session_factory() as own_db:
            run = await self._create_run(
                own_db, user_id, scope, agent_id, workspace_id, trigger
            )
            await own_db.commit()
            await own_db.refresh(run)
            return run

    @staticmethod
    async def _create_run(
        db: AsyncSession,
        user_id: str,
        scope: str | None,
        agent_id: str | None,
        workspace_id: str | None,
        trigger: str,
    ) -> MemoryConsolidationRun:
        run = MemoryConsolidationRun(
            user_id=user_id,
            trigger=trigger,
            status="pending",
            scope=scope,
            agent_id=agent_id if scope in (None, "agent") else None,
            workspace_id=workspace_id if scope in (None, "workspace") else None,
        )
        db.add(run)
        await db.flush()
        from app.modules.memory.jobs import enqueue_memory_consolidation

        await enqueue_memory_consolidation(db, run_id=run.id, user_id=user_id)
        return run

    async def list_runs(
        self, user_id: str, *, offset: int = 0, limit: int = 50
    ) -> list[MemoryConsolidationRun]:
        async with self.session_factory() as db:
            rows = await db.scalars(
                select(MemoryConsolidationRun)
                .where(MemoryConsolidationRun.user_id == user_id)
                .order_by(MemoryConsolidationRun.created_at.desc())
                .offset(max(0, offset))
                .limit(min(max(1, limit), 200))
            )
            return list(rows.all())

    async def get_run(
        self, user_id: str, run_id: str
    ) -> MemoryConsolidationRun | None:
        async with self.session_factory() as db:
            return await db.scalar(
                select(MemoryConsolidationRun).where(
                    MemoryConsolidationRun.id == run_id,
                    MemoryConsolidationRun.user_id == user_id,
                )
            )

    async def execute_run(
        self,
        run_id: str,
        user_id: str,
        *,
        planner: RelationPlanner | None = None,
        model_gateway: ModelGateway | None = None,
        model_config_id: str | None = None,
    ) -> dict[str, Any]:
        async with self.session_factory() as db:
            run = await db.scalar(
                select(MemoryConsolidationRun).where(
                    MemoryConsolidationRun.id == run_id,
                    MemoryConsolidationRun.user_id == user_id,
                )
            )
            if run is None:
                return {"status": "failed", "error": "run not found"}
            if run.status != "pending":
                return {"status": "skipped", "reason": f"status={run.status}"}
            claimed = await db.execute(
                update(MemoryConsolidationRun)
                .where(
                    MemoryConsolidationRun.id == run_id,
                    MemoryConsolidationRun.status == "pending",
                )
                .values(
                    status="running", started_at=datetime.now(UTC), error=None
                )
            )
            await db.commit()
            if not claimed.rowcount:
                return {"status": "skipped", "reason": "claimed by another worker"}
            await db.refresh(run)

        counts = {
            "candidate_count": 0,
            "added": 0,
            "merged": 0,
            "updated": 0,
            "skipped": 0,
            "archived": 0,
            "conflicted": 0,
        }
        try:
            groups, expired, considered = await self._load_groups(user_id, run)
            # Candidate count is the active baseline at run start; the scheduler
            # uses it to measure "50 new memories since last run".
            counts["candidate_count"] = considered
            plan_results: list[tuple[list[MemoryCandidate], list[RelationPlanItem]]] = []
            planner_impl = planner or self.planner()
            for group in groups:
                anchor = group[0]
                others = group[1:]
                if not others:
                    continue
                plan = await planner_impl.plan(
                    user_id=user_id,
                    agent_id=anchor.agent_id,
                    fact={
                        "content": anchor.content,
                        "kind": anchor.kind,
                        "confidence": anchor.confidence,
                        "subject_type": anchor.subject_type,
                        "subject_key": anchor.subject_key,
                        "attribute_key": anchor.attribute_key,
                    },
                    candidates=[_row_candidate(row, 0.0) for row in others],
                    model_gateway=model_gateway,
                    model_config_id=model_config_id,
                    conversation_id=None,
                )
                if plan is None:
                    await self._finish_run(
                        run_id,
                        user_id,
                        status="pending",
                        counts=counts,
                        error="relation planner unavailable; retry later",
                    )
                    return {
                        "status": "deferred",
                        "reason": "relation planner unavailable",
                        "counts": counts,
                    }
                plan_results.append(
                    ([_row_candidate(row, 0.0) for row in others], plan)
                )
            applied = await self._apply_plans(
                run_id=run_id,
                user_id=user_id,
                plan_results=plan_results,
                expired=expired,
                counts=counts,
            )
            counts = applied
            await self._finish_run(
                run_id, user_id, status="succeeded", counts=counts, error=None
            )
            return {"status": "succeeded", "counts": counts}
        except Exception as exc:  # noqa: BLE001 - job must report failure
            logger.exception("memory consolidation failed")
            await self._finish_run(
                run_id, user_id, status="failed", counts=counts, error=str(exc)[:2000]
            )
            return {"status": "failed", "error": str(exc)}

    # ------------------------------------------------------------------
    # Candidate selection
    # ------------------------------------------------------------------

    async def _load_groups(
        self, user_id: str, run: MemoryConsolidationRun
    ) -> tuple[list[list[UserMemory]], list[UserMemory], int]:
        async with self.session_factory() as db:
            statement = select(UserMemory).where(
                UserMemory.user_id == user_id,
                UserMemory.status == "active",
                UserMemory.content != "",
            )
            if run.scope:
                statement = statement.where(UserMemory.scope == run.scope)
            if run.scope == "agent":
                statement = statement.where(
                    agent_scope(UserMemory.agent_id, run.agent_id)
                )
            if run.scope == "workspace" and run.workspace_id:
                statement = statement.where(
                    UserMemory.workspace_id == run.workspace_id
                )
            rows = list(
                (
                    await db.scalars(
                        statement.order_by(UserMemory.updated_at.desc()).limit(2000)
                    )
                ).all()
            )
        now = datetime.now(UTC)
        expired: list[UserMemory] = []
        live: list[UserMemory] = []
        for row in rows:
            expires = row.expires_at
            if expires is not None:
                moment = expires if expires.tzinfo else expires.replace(tzinfo=UTC)
                if moment < now:
                    expired.append(row)
                    continue
            live.append(row)
        buckets: dict[tuple[str, str, str | None, str | None], list[UserMemory]] = (
            defaultdict(list)
        )
        for row in live:
            if row.subject_type == "unknown":
                continue
            if not row.attribute_key:
                continue
            buckets[
                (row.scope_key, row.subject_type, row.subject_key, row.attribute_key)
            ].append(row)
        groups: list[list[UserMemory]] = []
        for members in buckets.values():
            if len(members) < 2:
                continue
            ordered = sorted(
                members,
                key=lambda row: (row.updated_at, row.id),
                reverse=True,
            )
            groups.append(ordered[:_MAX_CANDIDATES])
        if len(groups) < _MAX_GROUPS:
            groups.extend(self._similarity_groups(live, groups))
        return groups[:_MAX_GROUPS], expired, len(rows)

    @staticmethod
    def _similarity_groups(
        rows: Sequence[UserMemory], existing: Sequence[Sequence[UserMemory]]
    ) -> list[list[UserMemory]]:
        """Selection only: rows with overlapping wording become candidates."""

        seen = {row.id for group in existing for row in group}
        candidates = [row for row in rows if row.id not in seen][:400]
        groups: list[list[UserMemory]] = []
        used: set[str] = set()
        for index, row in enumerate(candidates):
            if row.id in used:
                continue
            neighbours = [
                other
                for other in candidates[index + 1 :]
                if other.id not in used
                and other.scope_key == row.scope_key
                and token_similarity(row.content, other.content) > 0.0
            ]
            if neighbours:
                group = [row, *neighbours[:_MAX_CANDIDATES - 1]]
                used.update(item.id for item in group)
                groups.append(group)
        return groups

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------

    async def _apply_plans(
        self,
        *,
        run_id: str,
        user_id: str,
        plan_results: list[tuple[list[MemoryCandidate], list[RelationPlanItem]]],
        expired: Sequence[UserMemory],
        counts: dict[str, int],
    ) -> dict[str, int]:
        lifecycle = self.lifecycle
        index_jobs: list[tuple[str, str, int]] = []
        async with self.session_factory() as db:
            for detached in expired:
                row = await db.get(UserMemory, detached.id)
                if row is None or row.status != "active":
                    counts["skipped"] += 1
                    continue
                archived = await lifecycle._archive_row(
                    db, row, user_id=user_id, reason="expired"
                )
                if archived is not None:
                    counts["archived"] += 1
                    index_jobs.append(
                        (archived.id, user_id, int(archived.content_version or 1))
                    )
                    await lifecycle.record_consolidation_action(
                        db,
                        run_id=run_id,
                        memory_id=archived.id,
                        action="ARCHIVE",
                        before_revision=int(archived.revision or 1) - 1,
                        after_revision=int(archived.revision or 1),
                        detail={"reason": "expired"},
                    )
            for candidates, plan in plan_results:
                by_id = {candidate.id: candidate for candidate in candidates}
                for item in plan:
                    if item.relation == "ADD":
                        counts["skipped"] += 1
                        continue
                    if item.relation == "DEFER":
                        counts["skipped"] += 1
                        continue
                    if not item.candidate_id or item.candidate_id not in by_id:
                        counts["skipped"] += 1
                        continue
                    row = await db.scalar(
                        select(UserMemory).where(
                            UserMemory.id == item.candidate_id,
                            UserMemory.user_id == user_id,
                        )
                    )
                    if row is None or row.status not in {"active", "conflicted"}:
                        counts["skipped"] += 1
                        continue
                    before = int(row.revision or 1)
                    if item.relation == "SKIP":
                        counts["skipped"] += 1
                        continue
                    if item.relation == "ARCHIVE":
                        archived = await lifecycle._archive_row(
                            db, row, user_id=user_id, reason=item.reason or "consolidate"
                        )
                        if archived is None:
                            counts["skipped"] += 1
                            continue
                        counts["archived"] += 1
                        index_jobs.append(
                            (
                                archived.id,
                                user_id,
                                int(archived.content_version or 1),
                            )
                        )
                        await lifecycle.record_consolidation_action(
                            db,
                            run_id=run_id,
                            memory_id=archived.id,
                            action="ARCHIVE",
                            before_revision=before,
                            after_revision=int(archived.revision or 1),
                            detail={"reason": item.reason},
                        )
                        continue
                    if item.relation == "CONFLICT":
                        result = await db.execute(
                            update(UserMemory)
                            .where(
                                UserMemory.id == row.id,
                                UserMemory.user_id == user_id,
                                UserMemory.revision == before,
                                UserMemory.status == "active",
                            )
                            .values(status="conflicted", revision=before + 1)
                        )
                        if not result.rowcount:
                            counts["skipped"] += 1
                            continue
                        await db.refresh(row)
                        counts["conflicted"] += 1
                        await lifecycle.record_version(
                            db, row, action="CONFLICT", actor_type="consolidation"
                        )
                        await lifecycle.record_consolidation_action(
                            db,
                            run_id=run_id,
                            memory_id=row.id,
                            action="CONFLICT",
                            before_revision=before,
                            after_revision=int(row.revision or 1),
                            detail={"reason": item.reason},
                        )
                        continue
                    if item.relation == "MERGE":
                        merged = " ".join(
                            str(item.content or row.content).split()
                        )[:300]
                        from app.modules.memory.models import fingerprint_for

                        fingerprint = fingerprint_for(merged)
                        clash = await db.scalar(
                            select(UserMemory.id).where(
                                UserMemory.user_id == user_id,
                                UserMemory.scope_key == row.scope_key,
                                UserMemory.fingerprint == fingerprint,
                                UserMemory.id != row.id,
                                UserMemory.status != "deleted",
                            )
                        )
                        if clash is not None:
                            counts["skipped"] += 1
                            continue
                        result = await db.execute(
                            update(UserMemory)
                            .where(
                                UserMemory.id == row.id,
                                UserMemory.user_id == user_id,
                                UserMemory.revision == before,
                                UserMemory.status == "active",
                            )
                            .values(
                                content=merged,
                                fingerprint=fingerprint,
                                revision=before + 1,
                                content_version=int(row.content_version or 1) + 1,
                                observation_count=int(row.observation_count or 1) + 1,
                                index_status="pending",
                            )
                        )
                        if not result.rowcount:
                            counts["skipped"] += 1
                            continue
                        await db.refresh(row)
                        counts["merged"] += 1
                        index_jobs.append(
                            (row.id, user_id, int(row.content_version or 1))
                        )
                        await lifecycle.record_version(
                            db,
                            row,
                            action="MERGE",
                            actor_type="consolidation",
                        )
                        await lifecycle.record_consolidation_action(
                            db,
                            run_id=run_id,
                            memory_id=row.id,
                            action="MERGE",
                            before_revision=before,
                            after_revision=int(row.revision or 1),
                            detail={"reason": item.reason},
                        )
                        continue
                    if item.relation == "UPDATE":
                        content = " ".join(str(item.content or "").split())[:300]
                        if len(content) < 3:
                            counts["skipped"] += 1
                            continue
                        archived = await lifecycle._archive_row(
                            db, row, user_id=user_id, reason=item.reason or "update"
                        )
                        if archived is None:
                            counts["skipped"] += 1
                            continue
                        index_jobs.append(
                            (archived.id, user_id, int(archived.content_version or 1))
                        )
                        fact = {
                            "content": content,
                            "kind": row.kind,
                            "confidence": row.confidence,
                            "importance": row.importance,
                            "subject_type": row.subject_type,
                            "subject_key": row.subject_key,
                            "attribute_key": row.attribute_key,
                            "source_agent_id": row.source_agent_id,
                        }
                        new_row = await lifecycle._insert_row(
                            db,
                            user_id=user_id,
                            scope=row.scope,
                            agent_id=row.agent_id,
                            workspace_id=row.workspace_id,
                            key=row.scope_key
                            or scope_key_for(
                                row.scope, row.workspace_id, row.agent_id
                            ),
                            fact=fact,
                            action="UPDATE",
                            conversation_id=row.conversation_id,
                            source_message_ids=(),
                            source_type="consolidation",
                            verified=True,
                            status="active",
                        )
                        counts["updated"] += 1
                        index_jobs.append(
                            (new_row.id, user_id, int(new_row.content_version or 1))
                        )
                        await lifecycle.record_consolidation_action(
                            db,
                            run_id=run_id,
                            memory_id=new_row.id,
                            action="UPDATE",
                            before_revision=before,
                            after_revision=1,
                            detail={"reason": item.reason, "replaces": row.id},
                        )
                        continue
            if index_jobs:
                from app.modules.memory.jobs import enqueue_memory_index

                for memory_id, user, version in index_jobs:
                    await enqueue_memory_index(
                        db,
                        memory_id=memory_id,
                        user_id=user,
                        content_version=version,
                    )
            await db.commit()
        return counts

    async def _finish_run(
        self,
        run_id: str,
        user_id: str,
        *,
        status: str,
        counts: dict[str, int],
        error: str | None,
    ) -> None:
        async with self.session_factory() as db:
            await db.execute(
                update(MemoryConsolidationRun)
                .where(
                    MemoryConsolidationRun.id == run_id,
                    MemoryConsolidationRun.user_id == user_id,
                )
                .values(
                    status=status,
                    candidate_count=counts.get("candidate_count", 0),
                    added=counts.get("added", 0),
                    merged=counts.get("merged", 0),
                    updated=counts.get("updated", 0),
                    skipped=counts.get("skipped", 0),
                    archived=counts.get("archived", 0),
                    conflicted=counts.get("conflicted", 0),
                    error=error,
                    finished_at=None if status in {"pending", "running"} else datetime.now(UTC),
                )
            )
            await db.commit()


__all__ = ["MemoryConsolidationService"]
