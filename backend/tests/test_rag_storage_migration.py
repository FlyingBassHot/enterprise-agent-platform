"""Owner-scoped storage migration: precheck, copy/verify/switch, rollback, abuse."""

from __future__ import annotations

import hashlib
import time

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.storage.local import get_storage
from app.modules.execution.models import Artifact
from app.modules.jobs.handlers import JobContext, JobError
from app.modules.knowledge.models import Document, DocumentVersion, KnowledgeBase
from app.modules.knowledge.storage_migration import (
    ALREADY,
    CHANGED,
    JOB_TYPE,
    MIGRATED,
    SHARED,
    UNOWNED,
    journal_key_for,
    precheck,
    rollback_migration,
    run_migration,
    storage_migrate_handler,
)
from app.modules.knowledge.storage_models import KnowledgeOriginal
from tests.test_agents import create_user

API = "/api/v1"


def sessions():
    return get_session_factory()


def unique(prefix: str) -> str:
    return f"{prefix}-{time.time_ns()}"


async def _admin_id(client: AsyncClient, admin: dict[str, str]) -> str:
    response = await client.get(f"{API}/auth/me", headers=admin)
    if response.status_code == 404:
        response = await client.get(f"{API}/users/me", headers=admin)
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _legacy_document(
    owner_id: str,
    body: bytes,
    *,
    filename: str = "legacy.txt",
    document_key: str | None = None,
    version_key: str | None = None,
    document_id: str | None = None,
) -> tuple[str, str, str]:
    """Seed a pre-migration document row plus both legacy blobs."""

    storage = get_storage()
    document_id = document_id or new_id()
    key = document_key or f"knowledge/{document_id}/1.txt"
    async with sessions()() as db:
        base = KnowledgeBase(
            id=new_id(),
            name=unique("migrate-kb"),
            owner_id=owner_id,
            tenant_id="default",
            access_scope="private",
        )
        db.add(base)
        await db.flush()
        db.add(
            Document(
                id=document_id,
                knowledge_base_id=base.id,
                owner_id=owner_id,
                tenant_id="default",
                filename=filename,
                content_type="text/plain",
                size=len(body),
                storage_key=key,
                status="ready",
                version=1,
                access_scope="private",
            )
        )
        db.add(
            DocumentVersion(
                id=new_id(),
                document_id=document_id,
                version=1,
                storage_key=version_key or key,
                size=len(body),
                checksum=hashlib.sha256(body).hexdigest(),
            )
        )
        await db.commit()
    await storage.put(key, body, "text/plain")
    if version_key and version_key != key:
        await storage.put(version_key, body, "text/plain")
    return document_id, key, version_key or key


async def _legacy_artifact(owner_id: str, body: bytes, filename: str) -> tuple[str, str]:
    storage = get_storage()
    artifact_id = new_id()
    key = f"artifacts/{artifact_id}.txt"
    await storage.put(key, body, "text/plain")
    async with sessions()() as db:
        db.add(
            Artifact(
                id=artifact_id,
                owner_id=owner_id,
                filename=filename,
                content_type="text/plain",
                size=len(body),
                storage_key=key,
                status="ready",
            )
        )
        await db.commit()
    return artifact_id, key


async def _originals(document_id: str) -> list[KnowledgeOriginal]:
    async with sessions()() as db:
        return list(
            (
                await db.scalars(
                    select(KnowledgeOriginal).where(
                        KnowledgeOriginal.document_id == document_id
                    )
                )
            ).all()
        )


def _ctx(*, user_id: str, payload: dict) -> JobContext:
    return JobContext(
        job_id=unique("job"),
        user_id=user_id,
        job_type=JOB_TYPE,
        resource_id=None,
        payload=payload,
        attempt=1,
        max_attempts=1,
        worker_id="test-worker",
        lease_token=unique("lease"),
        session_factory=sessions(),
    )


async def test_migrate_copies_verifies_and_switches_knowledge(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, member, member_id = await create_user(client, admin)
    body = unique("legacy knowledge body").encode()
    document_id, legacy_key, _ = await _legacy_document(member_id, body)

    dry = await precheck(sessions(), get_storage())
    item = next(row for row in dry["items"] if row["resource_id"] == document_id)
    assert item["owner_id"] == member_id
    assert item["sha256"] == hashlib.sha256(body).hexdigest()
    assert item["target_key"].startswith(f"users/{member_id}/objects/")

    result = await run_migration(
        sessions(), get_storage(), document_ids=[document_id]
    )
    migrated = next(row for row in result["items"] if row["resource_id"] == document_id)
    assert migrated["status"] == MIGRATED, migrated
    async with sessions()() as db:
        document_row = await db.get(Document, document_id)
        version = await db.scalar(
            select(DocumentVersion).where(DocumentVersion.document_id == document_id)
        )
        assert document_row.storage_key == migrated["target_key"]
        assert version.storage_key == migrated["target_key"]
    originals = await _originals(document_id)
    assert len(originals) == 1 and originals[0].storage_key == migrated["target_key"]
    storage = get_storage()
    assert await storage.get(legacy_key) == body
    assert await storage.get(migrated["target_key"]) == body

    again = await run_migration(
        sessions(), get_storage(), document_ids=[document_id]
    )
    rerun = next(row for row in again["items"] if row["resource_id"] == document_id)
    assert rerun["status"] == ALREADY
    assert again["remaining"].get("documents") == 0
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == migrated["target_key"]


async def test_artifact_migration_and_rollback(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, member, member_id = await create_user(client, admin)
    body = unique("artifact body").encode()
    artifact_id, legacy_key = await _legacy_artifact(member_id, body, f"{unique('f')}.txt")

    result = await run_migration(sessions(), get_storage(), kinds=["artifacts"])
    migrated = next(row for row in result["items"] if row["resource_id"] == artifact_id)
    assert migrated["status"] == MIGRATED, migrated
    assert migrated["target_key"].startswith(f"users/{member_id}/artifacts/")

    rollback = await rollback_migration(sessions(), get_storage(), result["journal_key"])
    assert rollback["ok"] is True, rollback
    async with sessions()() as db:
        artifact = await db.get(Artifact, artifact_id)
        assert artifact.storage_key == legacy_key
    storage = get_storage()
    assert await storage.get(legacy_key) == body
    assert await storage.get(migrated["target_key"]) == body


async def test_unowned_blob_is_quarantined(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, _, real_owner = await create_user(client, admin)
    body = unique("orphan body").encode()
    document_id, legacy_key, _ = await _legacy_document(real_owner, body)
    async with sessions()() as db:
        document = await db.get(Document, document_id)
        document.owner_id = f"missing-{time.time_ns()}"
        await db.commit()

    result = await run_migration(
        sessions(), get_storage(), document_ids=[document_id]
    )
    item = next(row for row in result["items"] if row["resource_id"] == document_id)
    assert item["status"] == UNOWNED, item
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == legacy_key
    assert await get_storage().get(legacy_key) == body
    assert await _originals(document_id) == []
    assert any(row["resource_id"] == document_id for row in result["needs_review"])


async def test_shared_content_is_blocked_unless_allowed(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, _, owner_id = await create_user(client, admin)
    body = unique("duplicate content").encode()
    first_id, _, _ = await _legacy_document(owner_id, body, filename="a.txt")
    second_id, _, _ = await _legacy_document(owner_id, body, filename="b.txt")

    blocked = await run_migration(
        sessions(), get_storage(), document_ids=[first_id, second_id]
    )
    statuses = {
        row["resource_id"]: row["status"]
        for row in blocked["items"]
        if row["resource_id"] in {first_id, second_id}
    }
    assert set(statuses.values()) == {SHARED}

    forced = await run_migration(
        sessions(),
        get_storage(),
        document_ids=[first_id, second_id],
        allow_shared=True,
    )
    migrated = {
        row["resource_id"]: row
        for row in forced["items"]
        if row["resource_id"] in {first_id, second_id}
    }
    assert all(row["status"] == MIGRATED for row in migrated.values())
    assert len({row["target_key"] for row in migrated.values()}) == 1


async def test_diverged_reference_leaves_original_untouched(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, _, owner_id = await create_user(client, admin)
    body = unique("diverged body").encode()
    document_id = new_id()
    document_key = f"knowledge/{document_id}/1.txt"
    other_key = f"knowledge/{document_id}/9-copy.txt"
    await _legacy_document(
        owner_id,
        body,
        document_key=document_key,
        version_key=other_key,
        document_id=document_id,
    )

    result = await run_migration(
        sessions(), get_storage(), document_ids=[document_id]
    )
    item = next(row for row in result["items"] if row["resource_id"] == document_id)
    assert item["status"] == CHANGED, item
    async with sessions()() as db:
        document = await db.get(Document, document_id)
        version = await db.scalar(
            select(DocumentVersion).where(DocumentVersion.document_id == document_id)
        )
        assert document.storage_key == document_key
        assert version.storage_key == other_key
    assert await _originals(document_id) == []


async def test_limit_batches_make_progress(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, _, owner_id = await create_user(client, admin)
    document_ids = []
    for index in range(3):
        document_id, _, _ = await _legacy_document(
            owner_id, unique(f"batch body {index}").encode(), filename=f"batch-{index}.txt"
        )
        document_ids.append(document_id)

    batches = []
    for _ in range(5):
        batch = await run_migration(
            sessions(),
            get_storage(),
            kinds=["knowledge"],
            document_ids=document_ids,
            limit=2,
        )
        batches.append(batch)
        assert batch["counts"].get(MIGRATED, 0) <= 2
        if batch["remaining"].get("documents") == 0:
            break
    assert batches[0]["counts"].get(MIGRATED, 0) == 2
    assert batches[-1]["remaining"].get("documents") == 0
    assert sum(batch["counts"].get(MIGRATED, 0) for batch in batches) == 3
    async with sessions()() as db:
        keys = [
            (await db.get(Document, document_id)).storage_key for document_id in document_ids
        ]
    assert all(key.startswith(f"users/{owner_id}/") for key in keys)


async def test_handler_requires_superuser_whitelisted_mode_and_own_journal(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    admin_id = await _admin_id(client, admin)
    _, member, member_id = await create_user(client, admin, role="developer")
    body = unique("handler body").encode()
    document_id, legacy_key, _ = await _legacy_document(member_id, body)

    with pytest.raises(JobError) as forbidden:
        await storage_migrate_handler(
            _ctx(user_id=member_id, payload={"mode": "migrate"})
        )
    assert forbidden.value.code == "storage_migrate_forbidden"
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == legacy_key

    with pytest.raises(JobError) as bad_mode:
        await storage_migrate_handler(
            _ctx(user_id=admin_id, payload={"mode": "destroy-everything"})
        )
    assert bad_mode.value.code == "storage_migrate_payload"
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == legacy_key

    with pytest.raises(JobError):
        await storage_migrate_handler(
            _ctx(
                user_id=admin_id,
                payload={"mode": "rollback", "journal_key": "/etc/passwd"},
            )
        )
    with pytest.raises(JobError):
        await storage_migrate_handler(
            _ctx(
                user_id=admin_id,
                payload={
                    "mode": "rollback",
                    "journal_key": f"system/storage_migration/../../{time.time_ns()}.json",
                },
            )
        )

    migrated = await storage_migrate_handler(
        _ctx(
            user_id=admin_id,
            payload={"mode": "migrate", "document_ids": [document_id]},
        )
    )
    assert migrated["counts"].get(MIGRATED, 0) == 1
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key != legacy_key

    rolled = await storage_migrate_handler(
        _ctx(
            user_id=admin_id,
            payload={"mode": "rollback", "run_id": migrated["run_id"]},
        )
    )
    assert rolled["ok"] is True, rolled
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == legacy_key


async def test_precheck_reports_remaining_and_no_writes(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, _, owner_id = await create_user(client, admin)
    body = unique("precheck body").encode()
    document_id, legacy_key, _ = await _legacy_document(owner_id, body)
    report = await precheck(sessions(), get_storage(), kinds=["knowledge"])
    assert report["mode"] == "precheck"
    assert report["remaining"]["documents"] >= 1
    assert report["journal_key"] == ""
    async with sessions()() as db:
        assert (await db.get(Document, document_id)).storage_key == legacy_key
        assert await db.scalar(
            select(func.count(KnowledgeOriginal.id)).where(
                KnowledgeOriginal.document_id == document_id
            )
        ) == 0
    assert await get_storage().get(legacy_key) == body


def test_journal_key_requires_uuid() -> None:
    with pytest.raises(ValueError):
        journal_key_for("../../etc/passwd")
    assert journal_key_for("0f0e0d0c-0b0a-4908-8706-050403020100").startswith(
        "system/storage_migration/"
    )
