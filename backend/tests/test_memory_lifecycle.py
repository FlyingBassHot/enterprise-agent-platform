"""Lifecycle tests: structured relations, versions, fences, consolidation, §7/§10 seams."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import get_session_factory, init_db
from app.modules.jobs.handlers import JobContext
from app.modules.memory.consolidation import MemoryConsolidationService
from app.modules.memory.jobs import (
    MEMORY_CONSOLIDATE_JOB,
    MEMORY_INDEX_JOB,
    MEMORY_RELATION_JOB,
    handle_memory_consolidate_job,
    handle_memory_index_job,
    register_memory_job_handlers,
)
from app.modules.memory.lifecycle import (
    MemoryLifecycleService,
    is_fenced,
    sensitive_reason,
)
from app.modules.memory.models import (
    MemoryConsolidationAction,
    MemoryConsolidationRun,
    MemoryDeletionFence,
    MemorySource,
    MemoryVersion,
    UserMemory,
    fingerprint_for,
)
from app.modules.memory.planner import (
    MemoryCandidate,
    RelationPlanItem,
    classify_subject,
    validate_plan,
)
from app.modules.memory.semantic import SemanticMemoryHit
from app.modules.memory.service import MemoryService
from app.modules.permission.models import Permission, RolePermission
from app.modules.permission.repository import PermissionRepository
from tests.test_agents import create_user

API = "/api/v1/memories"


async def _grant_memory_write_all(db: AsyncSession) -> None:
    """Give the admin role the independent cross-user write code.

    ``memory:write_all`` is never implied by the admin role or the superuser
    flag, so the grant has to be stored explicitly before the write succeeds.
    """

    role = await PermissionRepository(db).get_role_by_name("admin")
    assert role is not None
    permission = await db.scalar(select(Permission).where(Permission.code == "memory:write_all"))
    assert permission is not None
    db.add(RolePermission(role_id=role.id, permission_id=permission.id))
    await db.commit()


class ScriptedPlanner:
    """Deterministic planner that builds a plan from the real candidates."""

    def __init__(
        self,
        relation: str,
        *,
        content: str | None = None,
        pick: str = "first",
        revision_offset: int = 0,
    ) -> None:
        self.relation = relation
        self.content = content
        self.pick = pick
        self.revision_offset = revision_offset
        self.calls: list[dict[str, Any]] = []

    async def plan(
        self,
        *,
        user_id: str,
        agent_id: str | None,
        fact: dict[str, Any],
        candidates: Sequence[MemoryCandidate],
        **_: Any,
    ) -> list[RelationPlanItem] | None:
        self.calls.append({"fact": fact, "candidates": list(candidates)})
        if not candidates:
            return [
                RelationPlanItem(
                    relation="ADD",
                    candidate_id=None,
                    expected_revision=None,
                    content=fact["content"],
                    reason="no candidates",
                )
            ]
        if self.pick == "latest":
            candidate = max(candidates, key=lambda item: item.revision)
        else:
            candidate = candidates[0]
        return [
            RelationPlanItem(
                relation=self.relation,
                candidate_id=candidate.id,
                expected_revision=candidate.revision + self.revision_offset,
                content=self.content or fact["content"],
                reason="scripted",
            )
        ]


class FakeIndex:
    def __init__(self, hits: list[SemanticMemoryHit] | None = None) -> None:
        self.hits = hits or []
        self.upserted: list[str] = []
        self.deleted: list[str] = []

    async def search(self, **_kwargs: Any) -> list[SemanticMemoryHit]:
        return list(self.hits)

    async def upsert(self, **kwargs: Any) -> None:
        self.upserted.append(kwargs["memory_id"])

    async def delete(self, **kwargs: Any) -> None:
        self.deleted.append(kwargs["memory_id"])


async def _seed_memory(
    db: AsyncSession,
    *,
    user_id: str,
    content: str,
    agent_id: str | None = None,
    scope: str = "agent",
    workspace_id: str | None = None,
    subject_type: str = "user",
    subject_key: str | None = None,
    attribute_key: str | None = None,
    confidence: float = 0.7,
) -> UserMemory:
    key = (
        "user"
        if scope == "user"
        else f"workspace:{workspace_id}"
        if scope == "workspace"
        else f"agent:{agent_id or 'legacy'}"
    )
    row = UserMemory(
        user_id=user_id,
        agent_id=agent_id if scope == "agent" else None,
        scope=scope,
        workspace_id=workspace_id if scope == "workspace" else None,
        scope_key=key,
        status="active",
        kind="fact",
        content=content,
        fingerprint=fingerprint_for(content),
        confidence=confidence,
        subject_type=subject_type,
        subject_key=subject_key,
        attribute_key=attribute_key,
    )
    db.add(row)
    await db.flush()
    await db.commit()
    return row


def _lifecycle(**kwargs: Any) -> MemoryLifecycleService:
    return MemoryLifecycleService(get_session_factory(), **kwargs)


def _fact(content: str, confidence: float = 0.8) -> dict[str, Any]:
    return {"content": content, "kind": "fact", "confidence": confidence}


# ---------------------------------------------------------------------------
# Privacy / structured plan
# ---------------------------------------------------------------------------


def test_sensitive_filter_and_subject_classification() -> None:
    assert sensitive_reason("密码: hunter2") == "password"
    assert sensitive_reason("api_key=sk-abcdefghijklmnop") == "api_key"
    assert sensitive_reason("用户喜欢深色主题") is None
    subject_type, subject_key, attribute = classify_subject("项目 Atlas 使用 PostgreSQL")
    assert (subject_type, subject_key, attribute) == ("project", "atlas", "database")
    assert classify_subject("项目使用 PostgreSQL")[0] == "unknown"


def test_validate_plan_rejects_stale_revision_and_unknown_candidate() -> None:
    candidate = MemoryCandidate(
        id="m-1",
        content="项目 Atlas 使用 SQLite",
        kind="fact",
        confidence=0.8,
        status="active",
        revision=3,
        scope="agent",
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    good = validate_plan(
        '{"relations":[{"relation":"UPDATE","candidate_id":"m-1",'
        '"expected_revision":3,"content":"项目 Atlas 使用 PostgreSQL"}]}',
        candidates=[candidate],
    )
    assert good is not None and good[0].relation == "UPDATE"
    stale = validate_plan(
        '{"relations":[{"relation":"UPDATE","candidate_id":"m-1",'
        '"expected_revision":2,"content":"项目 Atlas 使用 PostgreSQL"}]}',
        candidates=[candidate],
    )
    assert stale is None
    unknown = validate_plan(
        '{"relations":[{"relation":"MERGE","candidate_id":"nope",'
        '"expected_revision":3,"content":"x"}]}',
        candidates=[candidate],
    )
    assert unknown is None


async def test_planner_merge_and_stale_cas_defer(db: AsyncSession) -> None:
    await init_db()
    user_id = "lifecycle-merge-user"
    agent_id = "agent-merge"
    anchor = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Atlas 使用 SQLite",
        agent_id=agent_id,
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    planner = ScriptedPlanner("MERGE", content="项目 Atlas 使用 SQLite 数据库")
    lifecycle = _lifecycle(planner=planner)
    outcome = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("项目 Atlas 使用数据库 SQLite 版本"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-merge",
        source_message_ids=["msg-merge"],
    )
    assert outcome.merged == 1
    assert planner.calls, "structured planner must be consulted"
    await db.refresh(anchor)
    assert anchor.content == "项目 Atlas 使用 SQLite 数据库"
    assert anchor.content_version == 2
    versions = list(
        (
            await db.scalars(
                select(MemoryVersion)
                .where(MemoryVersion.memory_id == anchor.id)
                .order_by(MemoryVersion.revision)
            )
        ).all()
    )
    assert [version.action for version in versions] == ["MERGE"]
    sources = list(
        (
            await db.scalars(
                select(MemorySource).where(MemorySource.memory_id == anchor.id)
            )
        ).all()
    )
    assert any(source.source_id == "msg-merge" and source.verified for source in sources)

    stale = _lifecycle(planner=ScriptedPlanner("UPDATE", revision_offset=-1))
    deferred = await stale.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("项目 Atlas 使用 PostgreSQL"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-stale",
        source_message_ids=["msg-stale"],
    )
    assert deferred.deferred == 1 and deferred.stored == 0
    job = await db.scalar(
        select(MemoryConsolidationRun).where(MemoryConsolidationRun.user_id == user_id)
    )
    assert job is None


# ---------------------------------------------------------------------------
# Deletion: purge + minimal tombstone + source fence
# ---------------------------------------------------------------------------


async def test_delete_purges_body_history_sources_and_blocks_old_messages(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-delete-user"
    agent_id = "agent-delete"
    lifecycle = _lifecycle()
    created = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("用户负责预算审批"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-delete",
        source_message_ids=["msg-old"],
    )
    assert created.added == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == user_id))
    assert row is not None
    await db.refresh(row)
    assert await db.scalar(
        select(func.count()).select_from(MemorySource).where(
            MemorySource.memory_id == row.id
        )
    ) == 1
    assert await db.scalar(
        select(func.count()).select_from(MemoryVersion).where(
            MemoryVersion.memory_id == row.id
        )
    ) == 1

    async with get_session_factory()() as write_db:
        live = await write_db.get(UserMemory, row.id)
        assert live is not None
        await MemoryLifecycleService(write_db).delete_with_fence(write_db, live)
        await write_db.commit()

    await db.refresh(row)
    assert row.status == "deleted"
    assert row.content == ""
    assert row.summary is None
    assert row.fingerprint == fingerprint_for("用户负责预算审批")
    assert await db.scalar(
        select(func.count()).select_from(MemorySource).where(
            MemorySource.memory_id == row.id
        )
    ) == 0
    assert await db.scalar(
        select(func.count()).select_from(MemoryVersion).where(
            MemoryVersion.memory_id == row.id
        )
    ) == 0
    fence = await db.scalar(
        select(MemoryDeletionFence).where(
            MemoryDeletionFence.user_id == user_id,
            MemoryDeletionFence.source_id == "msg-old",
        )
    )
    assert fence is not None

    # Same wording: tombstone fast path.
    same = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("用户负责预算审批"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-delete",
        source_message_ids=["msg-new"],
    )
    assert same.skipped == 1 and same.stored == 0

    # Old message with different wording: deletion fence blocks re-creation.
    rewritten = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("用户主管预算审批流程"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-delete",
        source_message_ids=["msg-old"],
    )
    assert rewritten.stored == 0
    assert rewritten.reasons == ["deletion_fence"]

    # A genuinely new message may restate the fact.
    fresh = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("用户主管预算审批流程"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-delete",
        source_message_ids=["msg-new"],
    )
    assert fresh.added == 1
    async with get_session_factory()() as check_db:
        assert await is_fenced(
            check_db,
            user_id=user_id,
            message_ids=["msg-old"],
            conversation_id=None,
            observed_at=None,
        )
        assert not await is_fenced(
            check_db,
            user_id=user_id,
            message_ids=["msg-new"],
            conversation_id=None,
            observed_at=None,
        )


# ---------------------------------------------------------------------------
# Consolidation: real run with structured plan, CAS, idempotent claim
# ---------------------------------------------------------------------------


async def test_consolidation_run_applies_merge_plan_and_is_idempotent(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-consolidate-user"
    agent_id = "agent-consolidate"
    first = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Atlas 使用 SQLite",
        agent_id=agent_id,
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    second = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Atlas 数据库是 SQLite",
        agent_id=agent_id,
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    planner = ScriptedPlanner(
        "MERGE",
        content="项目 Atlas 使用 SQLite 数据库",
        pick="latest",
    )
    factory = get_session_factory()
    lifecycle = MemoryLifecycleService(factory, planner=planner)
    service = MemoryConsolidationService(factory, planner=planner, lifecycle=lifecycle)
    run = await service.request_run(user_id, scope="agent", agent_id=agent_id)
    assert run.status == "pending"

    outcome = await service.execute_run(run.id, user_id, planner=planner)
    assert outcome["status"] == "succeeded"
    assert outcome["counts"]["merged"] == 1
    await db.refresh(first)
    await db.refresh(second)
    contents = {first.content, second.content}
    assert "项目 Atlas 使用 SQLite 数据库" in contents
    actions = list(
        (
            await db.scalars(
                select(MemoryConsolidationAction).where(
                    MemoryConsolidationAction.run_id == run.id
                )
            )
        ).all()
    )
    assert [action.action for action in actions] == ["MERGE"]

    repeated = await service.execute_run(run.id, user_id, planner=planner)
    assert repeated["status"] == "skipped"

    # Concurrent claim: a second worker sees a non-pending run.
    run2 = await service.request_run(user_id, scope="agent", agent_id=agent_id)
    first_result = await service.execute_run(run2.id, user_id, planner=planner)
    second_result = await service.execute_run(run2.id, user_id, planner=planner)
    assert first_result["status"] in {"succeeded", "deferred"}
    assert second_result["status"] == "skipped"


async def test_consolidation_does_not_resurrect_deleted_and_defers_without_plan(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-consolidate-deleted"
    agent_id = "agent-cd"
    row = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Beta 使用 MySQL",
        agent_id=agent_id,
        subject_type="project",
        subject_key="beta",
        attribute_key="database",
    )
    await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Beta 的数据库是 MySQL",
        agent_id=agent_id,
        subject_type="project",
        subject_key="beta",
        attribute_key="database",
    )
    await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Beta 数据库采用 MySQL 8",
        agent_id=agent_id,
        subject_type="project",
        subject_key="beta",
        attribute_key="database",
    )
    async with get_session_factory()() as write_db:
        live = await write_db.get(UserMemory, row.id)
        assert live is not None
        await MemoryLifecycleService(write_db).delete_with_fence(write_db, live)
        await write_db.commit()

    class NoPlan:
        async def plan(self, **_kwargs: Any) -> None:
            return None

    factory = get_session_factory()
    service = MemoryConsolidationService(factory, planner=NoPlan())
    run = await service.request_run(user_id)
    outcome = await service.execute_run(run.id, user_id, planner=NoPlan())
    assert outcome["status"] == "deferred"
    await db.refresh(row)
    assert row.status == "deleted" and row.content == ""
    refreshed_run = await db.get(MemoryConsolidationRun, run.id)
    assert refreshed_run is not None and refreshed_run.status == "pending"


async def test_consolidation_archives_expired_rows_with_cas(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-expired-user"
    row = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Gamma 使用 Oracle",
        agent_id="agent-exp",
        subject_type="project",
        subject_key="gamma",
        attribute_key="database",
    )
    row.expires_at = datetime.now(UTC) - timedelta(days=1)
    await db.commit()

    class NoPlan:
        async def plan(self, **_kwargs: Any) -> None:
            return None

    factory = get_session_factory()
    service = MemoryConsolidationService(
        factory, planner=NoPlan(), lifecycle=MemoryLifecycleService(factory)
    )
    run = await service.request_run(user_id, scope="agent", agent_id="agent-exp")
    outcome = await service.execute_run(run.id, user_id, planner=NoPlan())
    assert outcome["status"] == "succeeded"
    assert outcome["counts"]["archived"] == 1
    await db.refresh(row)
    assert row.status == "archived"
    assert row.content_version == 2


# ---------------------------------------------------------------------------
# §7 semantic recall: index is a candidate source, SQLite verifies versions
# ---------------------------------------------------------------------------


async def test_semantic_hits_are_version_checked_and_user_scoped(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-semantic-user"
    agent_id = "agent-semantic"
    stale = await _seed_memory(
        db, user_id=user_id, content="旧版本内容", agent_id=agent_id
    )
    target = await _seed_memory(
        db, user_id=user_id, content="语义命中的目标记忆", agent_id=agent_id
    )
    foreign = await _seed_memory(
        db, user_id="lifecycle-semantic-other", content="别人的记忆", agent_id=agent_id
    )
    index = FakeIndex(
        [
            SemanticMemoryHit(
                memory_id=stale.id, score=0.99, content_version=99
            ),
            SemanticMemoryHit(
                memory_id=target.id,
                score=0.8,
                content_version=int(target.content_version or 1),
            ),
            SemanticMemoryHit(
                memory_id=foreign.id, score=0.95, content_version=1
            ),
        ]
    )
    service = MemoryService(semantic_index=index)
    hits = await service.retrieve_items(user_id, agent_id, "zzz-semantic-only", limit=1)
    assert [hit.id for hit in hits] == [target.id]
    await db.refresh(target)
    assert target.access_count == 1
    assert target.last_accessed_at is not None


# ---------------------------------------------------------------------------
# §10 job handler seams
# ---------------------------------------------------------------------------


def _job_context(
    *,
    payload: dict[str, Any],
    user_id: str,
    job_type: str = "",
    job_id: str = "job-1",
) -> JobContext:
    return JobContext(
        job_id=job_id,
        user_id=user_id,
        job_type=job_type,
        resource_id=None,
        payload=payload,
        attempt=1,
        max_attempts=3,
        worker_id="test",
        lease_token="lease",
        session_factory=get_session_factory(),
    )


async def test_index_handler_upserts_only_current_active_version(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-index-user"
    row = await _seed_memory(
        db, user_id=user_id, content="用户偏好表格", agent_id="agent-i"
    )
    index = FakeIndex()
    ctx = _job_context(
        payload={
            "memory_id": row.id,
            "user_id": user_id,
            "content_version": int(row.content_version or 1),
        },
        user_id=user_id,
    )
    result = await handle_memory_index_job(ctx, index=index)
    assert result["status"] == "succeeded"
    assert index.upserted == [row.id]
    await db.refresh(row)
    assert row.index_status == "indexed"

    stale_ctx = _job_context(
        payload={
            "memory_id": row.id,
            "user_id": user_id,
            "content_version": 999,
        },
        user_id=user_id,
    )
    stale = await handle_memory_index_job(stale_ctx, index=index)
    assert stale["status"] == "stale"
    assert index.upserted == [row.id]

    async with get_session_factory()() as write_db:
        live = await write_db.get(UserMemory, row.id)
        assert live is not None
        await MemoryLifecycleService(write_db).delete_with_fence(write_db, live)
        await write_db.commit()
    deleted_ctx = _job_context(
        payload={
            "memory_id": row.id,
            "user_id": user_id,
            "content_version": int(row.content_version or 1) + 1,
        },
        user_id=user_id,
    )
    deleted = await handle_memory_index_job(deleted_ctx, index=index)
    assert deleted["status"] == "deleted"
    assert index.deleted == [row.id]


def test_registered_handler_types() -> None:
    registered = register_memory_job_handlers()
    assert registered == frozenset(
        {MEMORY_INDEX_JOB, MEMORY_CONSOLIDATE_JOB, MEMORY_RELATION_JOB}
    )


# ---------------------------------------------------------------------------
# HTTP surfaces
# ---------------------------------------------------------------------------


async def test_memory_lifecycle_api_versions_sources_patch_and_archive(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, headers, _ = await create_user(client, admin)
    created = await client.post(
        API, json={"content": "用户偏好简洁回答", "kind": "preference"}, headers=headers
    )
    assert created.status_code == 201, created.text
    memory = created.json()
    memory_id = memory["id"]

    detail = await client.get(f"{API}/{memory_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["content_version"] == 1
    assert detail.json()["index_status"] == "pending"

    versions = await client.get(f"{API}/{memory_id}/versions", headers=headers)
    assert versions.status_code == 200
    actions = [item["action"] for item in versions.json()]
    assert actions == ["ADD"]

    sources = await client.get(f"{API}/{memory_id}/sources", headers=headers)
    assert sources.status_code == 200
    assert sources.json()[0]["source_type"] == "manual"
    assert sources.json()[0]["verified"] is True

    stale = await client.patch(
        f"{API}/{memory_id}",
        json={"content": "用户偏好极简回答", "expected_revision": 99},
        headers=headers,
    )
    assert stale.status_code == 409, stale.text

    updated = await client.patch(
        f"{API}/{memory_id}",
        json={"content": "用户偏好极简回答", "expected_revision": 1},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    updated_detail = await client.get(f"{API}/{memory_id}", headers=headers)
    assert updated_detail.status_code == 200
    assert updated_detail.json()["content_version"] == 2

    archived = await client.post(f"{API}/{memory_id}/archive", headers=headers)
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
    listed = await client.get(API, headers=headers)
    archived_row = next(
        item for item in listed.json() if item["id"] == memory_id
    )
    assert archived_row["status"] == "archived"
    active_only = await client.get(API, params={"status": "active"}, headers=headers)
    assert memory_id not in [item["id"] for item in active_only.json()]


async def test_conflict_resolution_and_consolidation_api(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    await init_db()
    _, headers, user_id = await create_user(client, admin)
    conflict = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Atlas 使用 SQLite",
        agent_id="agent-api",
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    conflict.status = "conflicted"
    await db.commit()

    conflicts = await client.get(f"{API}/conflicts", headers=headers)
    assert conflicts.status_code == 200
    assert [item["id"] for item in conflicts.json()] == [conflict.id]

    resolved = await client.post(
        f"{API}/{conflict.id}/resolve",
        json={"resolution": "accept", "merged_content": "项目 Atlas 使用 PostgreSQL"},
        headers=headers,
    )
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["status"] == "active"
    assert body["content"] == "项目 Atlas 使用 PostgreSQL"

    run = await client.post(
        f"{API}/consolidate", json={"scope": "agent", "agent_id": "agent-api"},
        headers=headers,
    )
    assert run.status_code == 200, run.text
    assert run.json()["status"] == "pending"

    runs = await client.get(f"{API}/consolidation-runs", headers=headers)
    assert runs.status_code == 200
    assert run.json()["id"] in [item["id"] for item in runs.json()]


async def test_consolidate_handler_rejects_foreign_user(db: AsyncSession) -> None:
    await init_db()
    ctx = _job_context(
        payload={"run_id": "run-x", "user_id": "someone-else"},
        user_id="owner-user",
        job_type=MEMORY_CONSOLIDATE_JOB,
    )
    result = await handle_memory_consolidate_job(ctx, model_gateway=object())
    assert result["status"] == "skipped"


# ---------------------------------------------------------------------------
# Migration metadata (full upgrade is covered by the shared chain once
# rag001/rag003 land from their owners).
# ---------------------------------------------------------------------------


def test_rag005_revision_metadata() -> None:
    import importlib

    migration = importlib.import_module("migrations.versions.rag005_memory")
    assert migration.revision == "rag005"
    assert migration.down_revision == "rag004"


# ---------------------------------------------------------------------------
# Production path: extract_and_store -> lifecycle (no bypass), provenance
# ---------------------------------------------------------------------------


class _RecordingGateway:
    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.messages: list[list[Any]] = []

    async def chat(self, **kwargs: Any) -> Any:
        from app.core.contracts import ChatMessage, ChatResult, Usage

        self.messages.append(list(kwargs["messages"]))
        return ChatResult(
            message=ChatMessage(role="assistant", content=self.payload),
            finish_reason="stop",
            usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )


async def test_production_extract_uses_lifecycle_plan(db: AsyncSession) -> None:
    await init_db()
    user_id = "lifecycle-prod-user"
    agent_id = "agent-prod"
    anchor = await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Atlas 使用 SQLite",
        agent_id=agent_id,
        subject_type="project",
        subject_key="atlas",
        attribute_key="database",
    )
    gateway = _RecordingGateway(
        '[{"kind":"fact","content":"项目 Atlas 使用 PostgreSQL",'
        '"confidence":0.9}]'
    )
    planner = ScriptedPlanner("UPDATE", content="项目 Atlas 使用 PostgreSQL")
    service = MemoryService(planner=planner)
    stored = await service.extract_and_store(
        user_id=user_id,
        agent_id=agent_id,
        conversation_id="conv-prod",
        user_text="项目 Atlas 数据库改成 PostgreSQL 了",
        assistant_text="已记录",
        model_gateway=gateway,
    )
    assert stored == 1
    assert planner.calls, "production extraction must consult the structured planner"
    await db.refresh(anchor)
    assert anchor.status == "archived"
    new_row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == user_id,
            UserMemory.content == "项目 Atlas 使用 PostgreSQL",
        )
    )
    assert new_row is not None and new_row.status == "active"
    assert new_row.superseded_by is None
    assert anchor.superseded_by == new_row.id


async def test_completed_task_provenance_and_execution_fence(
    db: AsyncSession,
) -> None:
    await init_db()
    from app.modules.execution.models import (
        AgentExecution,
        AgentTask,
        Conversation,
        Message,
        TaskStep,
    )

    user_id = "lifecycle-provenance-user"
    agent_id = "agent-prov"
    conversation = Conversation(
        agent_id=agent_id, user_id=user_id, title="预算审批会话"
    )
    db.add(conversation)
    await db.flush()
    task = AgentTask(
        agent_id=agent_id,
        user_id=user_id,
        conversation_id=conversation.id,
        goal="完成预算审批",
    )
    db.add(task)
    await db.flush()
    step = TaskStep(
        task_id=task.id,
        step_key="s1",
        title="审批预算",
        status="done",
        result="预算审批已完成，审批人=财务部",
    )
    db.add(step)
    execution = AgentExecution(
        agent_id=agent_id,
        user_id=user_id,
        conversation_id=conversation.id,
        status="completed",
        input_text="请完成预算审批",
        output_text="已审批",
        task_id=task.id,
        finished_at=datetime.now(UTC),
    )
    db.add(execution)
    await db.flush()
    message = Message(
        conversation_id=conversation.id,
        role="user",
        content="请完成预算审批",
        execution_id=execution.id,
    )
    db.add(message)
    await db.commit()

    gateway = _RecordingGateway(
        '[{"kind":"fact","content":"预算审批由财务部完成","confidence":0.9}]'
    )
    service = MemoryService()
    stored = await service.extract_and_store(
        user_id=user_id,
        agent_id=agent_id,
        conversation_id=conversation.id,
        user_text="请完成预算审批",
        assistant_text="已审批",
        model_gateway=gateway,
        execution_id=execution.id,
    )
    assert stored == 1
    prompt = gateway.messages[0][-1].content
    assert "审批人=财务部" in prompt

    memory = await db.scalar(
        select(UserMemory).where(UserMemory.user_id == user_id)
    )
    assert memory is not None
    sources = list(
        (
            await db.scalars(
                select(MemorySource).where(MemorySource.memory_id == memory.id)
            )
        ).all()
    )
    source_ids = {(source.source_type, source.source_id) for source in sources}
    assert ("message", message.id) in source_ids
    assert ("task_result", execution.id) in source_ids
    assert ("task_result", step.id) in source_ids
    assert all(source.verified for source in sources)

    async with get_session_factory()() as write_db:
        live = await write_db.get(UserMemory, memory.id)
        assert live is not None
        await MemoryLifecycleService(write_db).delete_with_fence(write_db, live)
        await write_db.commit()
    # Old execution cannot recreate the fact with different wording.
    retried = await service.extract_and_store(
        user_id=user_id,
        agent_id=agent_id,
        conversation_id=conversation.id,
        user_text="预算审批由财务部完成",
        assistant_text="已审批",
        model_gateway=gateway,
    )
    assert retried == 0


# ---------------------------------------------------------------------------
# Automatic consolidation schedule (>=50 active memories or >=7 days)
# ---------------------------------------------------------------------------


async def test_schedule_if_due_threshold_and_interval(db: AsyncSession) -> None:
    await init_db()
    user_id = "lifecycle-scheduler-user"
    service = MemoryConsolidationService(get_session_factory())
    for index in range(2):
        await _seed_memory(
            db, user_id=user_id, content=f"项目 Delta 事实 {index}", agent_id="agent-s"
        )
    run = await service.schedule_if_due(user_id, threshold=2)
    assert run is not None and run.status == "pending"
    again = await service.schedule_if_due(user_id, threshold=2)
    assert again is None, "pending run must not be duplicated"

    from sqlalchemy import update as sa_update

    await db.execute(
        sa_update(MemoryConsolidationRun)
        .where(MemoryConsolidationRun.id == run.id)
        .values(status="succeeded")
    )
    await db.execute(
        sa_update(UserMemory)
        .where(UserMemory.user_id == user_id, UserMemory.status == "active")
        .values(created_at=datetime.now(UTC) - timedelta(days=8))
    )
    await db.commit()
    due_by_time = await service.schedule_if_due(user_id, threshold=99)
    assert due_by_time is not None


async def test_retrieval_memory_index_adapter_production_search(
    db: AsyncSession,
) -> None:
    await init_db()
    from app.modules.memory.semantic import RetrievalMemoryIndex

    user_id = "lifecycle-retrieval-user"
    await _seed_memory(
        db,
        user_id=user_id,
        content="user owns budget approval",
        agent_id="agent-ret",
    )
    index = RetrievalMemoryIndex()
    hits = await index.search(
        user_id=user_id,
        query="budget approval",
        agent_id="agent-ret",
        workspace_id=None,
        limit=5,
    )
    assert hits and hits[0].memory_id
    assert hits[0].content_version == 0  # §7 validated the version in SQL


async def test_runtime_retrieve_uses_unified_retrieval_chain(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-runtime-chain-user"
    agent_id = "agent-chain"
    row = await _seed_memory(
        db,
        user_id=user_id,
        content="quarterly audit revenue marker",
        agent_id=agent_id,
    )
    hits = await MemoryService().retrieve_items(
        user_id, agent_id, "audit revenue", limit=5
    )
    assert any(hit.id == row.id for hit in hits)


async def test_retrieval_adapter_index_fails_without_generation(
    db: AsyncSession,
) -> None:
    await init_db()
    from app.modules.memory.semantic import RetrievalMemoryIndex

    with pytest.raises(RuntimeError, match="no active memory index generation"):
        await RetrievalMemoryIndex().upsert(
            memory_id="missing-generation",
            user_id="user-x",
            content="x",
            content_version=1,
            scope="agent",
            agent_id="agent-x",
            workspace_id=None,
        )


# ---------------------------------------------------------------------------
# Concurrent PATCH with expected_revision
# ---------------------------------------------------------------------------


async def test_concurrent_patch_one_wins(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    import asyncio

    _, headers, _ = await create_user(client, admin)
    created = await client.post(
        API, json={"content": "用户偏好并发测试"}, headers=headers
    )
    assert created.status_code == 201
    memory_id = created.json()["id"]

    async def patch(content: str) -> Any:
        return await client.patch(
            f"{API}/{memory_id}",
            json={"content": content, "expected_revision": 1},
            headers=headers,
        )

    first, second = await asyncio.gather(
        patch("用户偏好并发测试甲"), patch("用户偏好并发测试乙")
    )
    statuses = sorted([first.status_code, second.status_code])
    assert statuses == [200, 409], (first.text, second.text)


async def test_write_at_threshold_schedules_real_consolidation_job(
    db: AsyncSession,
) -> None:
    await init_db()
    from app.modules.jobs.models import Job

    user_id = "lifecycle-auto-schedule-user"
    agent_id = "agent-auto"
    for index in range(49):
        await _seed_memory(
            db,
            user_id=user_id,
            content=f"note item{index} unique{index}",
            agent_id=agent_id,
        )
    lifecycle = _lifecycle()
    outcome = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("zebra quota policy stored"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-auto",
        source_message_ids=["msg-auto"],
    )
    assert outcome.added == 1
    run = await db.scalar(
        select(MemoryConsolidationRun).where(
            MemoryConsolidationRun.user_id == user_id,
            MemoryConsolidationRun.trigger == "scheduled",
        )
    )
    assert run is not None and run.status == "pending"
    job = await db.scalar(
        select(Job).where(
            Job.user_id == user_id,
            Job.job_type == MEMORY_CONSOLIDATE_JOB,
            Job.resource_id == run.id,
        )
    )
    assert job is not None and job.idempotency_key


# ---------------------------------------------------------------------------
# Empty agent namespace + admin read/write split
# ---------------------------------------------------------------------------


async def test_empty_agent_does_not_write_legacy_scope_key(
    db: AsyncSession,
) -> None:
    await init_db()
    user_id = "lifecycle-empty-agent-user"
    outcome = await _lifecycle().observe(
        user_id=user_id,
        agent_id=None,
        fact=_fact("用户偏好表格呈现"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-empty-agent",
        source_message_ids=["msg-empty-agent"],
    )
    assert outcome.added == 1
    row = await db.scalar(select(UserMemory).where(UserMemory.user_id == user_id))
    assert row is not None
    assert row.scope == "agent" and row.agent_id is None
    assert row.scope_key == "agent:unscoped"
    legacy_view = await MemoryService().retrieve_items(
        user_id, None, "表格呈现"
    )
    assert any(hit.id == row.id for hit in legacy_view)
    # Explicit legacy seeding API keeps its historical key.
    assert await MemoryService().add_fact(
        user_id, None, "遗留偏好：表格", kind="preference", confidence=0.8
    )
    legacy = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == user_id,
            UserMemory.content == "遗留偏好：表格",
        )
    )
    assert legacy is not None and legacy.scope_key == "agent:legacy"


async def test_admin_memory_read_vs_write_permissions() -> None:
    from app.core.contracts import UserContext
    from app.core.exceptions import PermissionDeniedError
    from app.modules.memory.router import (
        MEMORY_ADMIN_WRITE,
        require_memory_admin_read,
        require_memory_admin_write,
    )

    admin = UserContext(user_id="u1", username="admin", roles=["admin"])
    assert (await require_memory_admin_read(admin)).user_id == "u1"
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_write(admin)
    privileged = UserContext(
        user_id="u1",
        username="admin",
        roles=["admin"],
        permissions={MEMORY_ADMIN_WRITE},
    )
    assert (await require_memory_admin_write(privileged)).user_id == "u1"
    member = UserContext(user_id="u2", username="member", roles=["user"])
    with pytest.raises(PermissionDeniedError):
        await require_memory_admin_read(member)


async def test_retrieval_adapter_adds_and_deletes_qdrant_points(
    db: AsyncSession,
) -> None:
    await init_db()
    from app.core.config import get_settings
    from app.modules.knowledge.embeddings import HashEmbeddingProvider
    from app.modules.memory.semantic import RetrievalMemoryIndex
    from app.modules.retrieval.generations import IndexGenerationService
    from tests.test_retrieval import FakeQdrant

    settings = get_settings()
    fake = FakeQdrant()
    user_id = "lifecycle-qdrant-user"
    agent_id = "agent-qdrant"
    row = await _seed_memory(
        db,
        user_id=user_id,
        content="quarterly audit revenue marker",
        agent_id=agent_id,
    )
    generations = IndexGenerationService(db, settings=settings, index=fake)
    generation = await generations.create(
        kind="memory",
        provider="hash-384",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    generation.status = "active"
    await db.commit()

    adapter = RetrievalMemoryIndex(
        index=fake,
        settings=settings,
        embedding_provider=HashEmbeddingProvider(dimension=384),
    )
    await adapter.upsert(
        memory_id=row.id,
        user_id=user_id,
        content=row.content,
        content_version=int(row.content_version or 1),
        scope="agent",
        agent_id=agent_id,
        workspace_id=None,
    )
    stored = fake.collections.get(generation.physical_collection, {})
    assert any(
        point["payload"].get("memory_id") == row.id for point in stored.values()
    )
    hits = await adapter.search(
        user_id=user_id,
        query="audit revenue marker",
        agent_id=agent_id,
        workspace_id=None,
        limit=5,
    )
    assert any(hit.memory_id == row.id for hit in hits)

    await adapter.delete(memory_id=row.id, user_id=user_id)
    assert not fake.collections.get(generation.physical_collection)


async def test_admin_cross_user_write_requires_purpose_and_audits(
    client: AsyncClient, admin: dict[str, str], db: AsyncSession
) -> None:
    await init_db()
    from app.modules.audit_log.models import AuditLog

    _, headers, user_id = await create_user(client, admin)
    created = await client.post(API, json={"content": "跨用户写入原文"}, headers=headers)
    assert created.status_code == 201
    memory_id = created.json()["id"]
    admin_api = f"/api/v1/admin/memories/{user_id}/{memory_id}"

    # No implicit grant: the admin role (and superuser flag) alone may not write
    # another user's memory, and the refusal must not mutate the row.
    denied = await client.patch(
        admin_api,
        params={"purpose": "support_fix"},
        json={"content": "未授权修订", "expected_revision": 1},
        headers=admin,
    )
    assert denied.status_code == 403, denied.text
    unchanged = await db.scalar(select(UserMemory).where(UserMemory.id == memory_id))
    assert unchanged is not None
    assert unchanged.content == "跨用户写入原文"
    assert unchanged.revision == 1

    await _grant_memory_write_all(db)

    missing_purpose = await client.patch(admin_api, json={"content": "管理员修订"}, headers=admin)
    assert missing_purpose.status_code == 422, missing_purpose.text
    updated = await client.patch(
        admin_api,
        params={"purpose": "support_fix"},
        json={"content": "管理员修订", "expected_revision": 1},
        headers=admin,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["content"] == "管理员修订"
    audit = await db.scalar(
        select(AuditLog).where(AuditLog.action == "memory.admin.write")
    )
    assert audit is not None


async def test_deferred_semantic_write_persists_retry_job(db: AsyncSession) -> None:
    await init_db()
    from app.modules.jobs.handlers import JobError
    from app.modules.jobs.models import Job
    from app.modules.memory.jobs import handle_memory_relation_retry_job

    user_id = "lifecycle-retry-user"
    agent_id = "agent-r"
    await _seed_memory(
        db,
        user_id=user_id,
        content="项目 Zeta 使用 SQLite",
        agent_id=agent_id,
        subject_type="project",
        subject_key="zeta",
        attribute_key="database",
    )

    class NoPlan:
        async def plan(self, **_kwargs: Any) -> None:
            return None

    lifecycle = MemoryLifecycleService(get_session_factory(), planner=NoPlan())
    outcome = await lifecycle.observe(
        user_id=user_id,
        agent_id=agent_id,
        fact=_fact("项目 Zeta 使用 PostgreSQL"),
        scope="agent",
        workspace_id=None,
        conversation_id="conv-retry",
        source_message_ids=["msg-retry"],
    )
    assert outcome.deferred == 1
    job = await db.scalar(
        select(Job).where(
            Job.user_id == user_id, Job.job_type == MEMORY_RELATION_JOB
        )
    )
    assert job is not None and job.status == "pending"

    ctx = _job_context(
        payload={
            "fact": {"content": "项目 Zeta 使用 PostgreSQL", "kind": "fact"},
            "scope": "agent",
            "agent_id": agent_id,
            "conversation_id": "conv-retry",
            "source_message_ids": ["msg-retry"],
        },
        user_id=user_id,
        job_type=MEMORY_RELATION_JOB,
    )
    with pytest.raises(JobError) as excinfo:
        await handle_memory_relation_retry_job(
            ctx, planner=NoPlan(), model_gateway=object(), model_config_id="cfg"
        )
    assert excinfo.value.retryable is True


async def test_durable_seven_day_sweep_is_rescheduled(db: AsyncSession) -> None:
    await init_db()
    from app.modules.jobs.models import Job
    from app.modules.memory.jobs import (
        ensure_memory_sweep_scheduled,
        handle_memory_consolidate_job,
    )

    first = await ensure_memory_sweep_scheduled(get_session_factory())
    assert first is not None and first.payload.get("kind") == "due_sweep"
    again = await ensure_memory_sweep_scheduled(get_session_factory())
    assert again.id == first.id, "waiting sweep must be reused"
    first_row = await db.get(Job, first.id)
    assert first_row is not None and first_row.available_at is not None

    ctx = _job_context(
        payload={"kind": "due_sweep"},
        user_id="",
        job_type=MEMORY_CONSOLIDATE_JOB,
        job_id=first.id,
    )
    outcome = await handle_memory_consolidate_job(ctx)
    assert outcome["status"] == "succeeded"
    waiting = list(
        (
            await db.scalars(
                select(Job).where(
                    Job.job_type == MEMORY_CONSOLIDATE_JOB,
                    Job.status.in_(("pending", "retry_waiting")),
                )
            )
        ).all()
    )
    sweep_jobs = [job for job in waiting if job.payload.get("kind") == "due_sweep"]
    assert any(job.id != first.id for job in sweep_jobs)
