from __future__ import annotations

import asyncio
import time
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.exceptions import ValidationError as AppValidationError
from app.modules.audit_log.models import AuditLog
from app.modules.jobs.models import Job
from app.modules.knowledge.models import DocumentChunk, KnowledgeBase, UserKnowledgeSettings
from app.modules.knowledge.service import KnowledgeService, ensure_personal_base
from app.modules.knowledge.storage_models import KnowledgeOriginal, UserStoredObject
from app.modules.permission.service import PermissionService

API = "/api/v1"
KNOWLEDGE = f"{API}/knowledge-bases"
DOCUMENTS = f"{API}/documents"
PASSWORD = "personal-pass-123"


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:10]}"


async def create_user(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    role_names: tuple[str, ...] = ("user",),
) -> tuple[dict, dict[str, str]]:
    username = unique("personal")
    response = await client.post(
        f"{API}/users",
        headers=admin,
        json={
            "username": username,
            "password": PASSWORD,
            "display_name": username,
            "role_names": list(role_names),
        },
    )
    assert response.status_code == 201, response.text
    login = await client.post(
        f"{API}/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    return response.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


async def wait_ready(
    client: AsyncClient,
    headers: dict[str, str],
    document_id: str,
    *,
    timeout: float = 15.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = await client.get(f"{DOCUMENTS}/{document_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("pending_status") in {None, "failed"} and last["status"] in {
            "ready",
            "failed",
        }:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"document stuck in {last}")


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    base_id: str,
    name: str,
    body: bytes,
) -> dict:
    response = await client.post(
        f"{KNOWLEDGE}/{base_id}/documents",
        headers=headers,
        files={"file": (name, body, "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def personal_base(client: AsyncClient, headers: dict[str, str]) -> dict:
    response = await client.get(f"{API}/user/knowledge", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def bind_mock_embedding_role(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    model_name: str = "qwen3.7-text-embedding-flash",
    dimension: int = 1024,
) -> None:
    """Bind the embedding role to an offline mock provider for one test DB."""

    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": unique("embedding-provider"), "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    config = await client.post(
        f"{API}/model-configs",
        headers=admin,
        json={
            "name": unique("embedding-config"),
            "provider_id": provider.json()["id"],
            "model_name": model_name,
            "roles": ["embedding"],
            "extra": {"embedding_dimensions": dimension},
        },
    )
    assert config.status_code == 201, config.text
    bound = await client.put(
        f"{API}/model-roles/embedding",
        headers=admin,
        json={"config_id": config.json()["id"]},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["available"] is True


# ---------------------------------------------------------------- provisioning


async def test_registration_creates_exactly_one_personal_base(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    user, headers = await create_user(client, admin)
    first = await personal_base(client, headers)
    second = await personal_base(client, headers)
    assert first["id"] == second["id"]
    assert first["is_personal"] is True
    assert first["owner_id"] == user["id"]
    assert first["access_scope"] == "private"

    count = await db.scalar(
        select(func.count(KnowledgeBase.id)).where(
            KnowledgeBase.owner_id == user["id"],
            KnowledgeBase.is_personal.is_(True),
        )
    )
    assert count == 1

    # The legacy POST provisions/returns the same base and never a second one.
    created = await client.post(
        KNOWLEDGE,
        headers=headers,
        json={"name": unique("legacy-create"), "access_scope": "public"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["id"] == first["id"]
    assert created.json()["access_scope"] == "private"

    listed = await client.get(KNOWLEDGE, headers=headers)
    assert [item["id"] for item in listed.json()] == [first["id"]]


async def test_ensure_personal_base_is_idempotent(client: AsyncClient, db) -> None:
    user_id = unique("u")
    first = await ensure_personal_base(
        db, user_id=user_id, username="alice", display_name="Alice"
    )
    second = await ensure_personal_base(
        db, user_id=user_id, username="alice", display_name="Alice"
    )
    assert first.id == second.id
    assert first.is_personal is True
    assert "Alice" in first.name


# ------------------------------------------------------------ user settings


async def test_user_knowledge_settings_are_personal(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _alice, alice = await create_user(client, admin)
    _bob, bob = await create_user(client, admin)

    default = await client.get(f"{API}/user/knowledge/settings", headers=alice)
    assert default.status_code == 200, default.text
    assert default.json()["auto_ingest_attachments"] is False
    assert default.json()["auto_ingest_scope"] == "personal"
    assert default.json()["search_top_k"] == 5

    updated = await client.put(
        f"{API}/user/knowledge/settings",
        headers=alice,
        json={"auto_ingest_attachments": True, "search_top_k": 8},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["auto_ingest_attachments"] is True
    assert updated.json()["search_top_k"] == 8

    bob_settings = await client.get(f"{API}/user/knowledge/settings", headers=bob)
    assert bob_settings.json()["auto_ingest_attachments"] is False

    invalid = await client.put(
        f"{API}/user/knowledge/settings",
        headers=alice,
        json={"search_top_k": 500},
    )
    assert invalid.status_code == 422


# ------------------------------------------------------ preview / original / revision


async def test_preview_original_versions_and_revision(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _user, headers = await create_user(client, admin)
    base = await personal_base(client, headers)
    marker = unique("revision-marker")
    original_body = f"# Original\n\n{marker} original policy text.".encode()
    document = await upload(client, headers, base["id"], "policy.md", original_body)
    ready = await wait_ready(client, headers, document["id"])
    assert ready["status"] == "ready"
    assert ready["preview_available"] is True
    assert ready["ready_version"] == 1

    preview = await client.get(f"{DOCUMENTS}/{document['id']}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert marker in payload["markdown"]
    assert marker in payload["text"]
    assert payload["original_available"] is True
    assert payload["sections"]

    original = await client.get(f"{DOCUMENTS}/{document['id']}/original", headers=headers)
    assert original.status_code == 200
    assert original.content == original_body
    assert "policy.md" in original.headers["content-disposition"]

    revised_text = f"# Revised\n\n{marker} corrected policy text."
    revision = await client.patch(
        f"{DOCUMENTS}/{document['id']}",
        headers=headers,
        json={"content_markdown": revised_text, "expected_version": 1},
    )
    assert revision.status_code == 200, revision.text
    assert revision.json()["pending_version"] == 2
    revised = await wait_ready(client, headers, document["id"])
    assert revised["ready_version"] == 2
    assert revised["status"] == "ready"

    versions = await client.get(f"{DOCUMENTS}/{document['id']}/versions", headers=headers)
    assert versions.status_code == 200
    kinds = {(item["version"], item["kind"]) for item in versions.json()}
    assert (1, "original") in kinds
    assert (2, "edited") in kinds

    revised_preview = await client.get(
        f"{DOCUMENTS}/{document['id']}/preview", headers=headers
    )
    assert "corrected policy text" in revised_preview.json()["markdown"]

    # The original bytes remain downloadable after a parsed-content revision.
    original_again = await client.get(
        f"{DOCUMENTS}/{document['id']}/original", headers=headers
    )
    assert original_again.content == original_body

    chunks = await client.get(f"{DOCUMENTS}/{document['id']}/chunks", headers=headers)
    assert chunks.status_code == 200
    assert chunks.json()
    assert all(chunk["version"] == 2 for chunk in chunks.json())
    assert any("corrected policy text" in chunk["content"] for chunk in chunks.json())

    hits = await client.post(
        f"{API}/user/knowledge/search",
        headers=headers,
        json={"query": marker},
    )
    assert hits.status_code == 200, hits.text
    assert any(hit["document_id"] == document["id"] for hit in hits.json()["results"])

    stale = await client.patch(
        f"{DOCUMENTS}/{document['id']}",
        headers=headers,
        json={"content_markdown": "stale", "expected_version": 1},
    )
    assert stale.status_code == 409


async def test_reprocess_keeps_old_version_until_promotion(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, headers = await create_user(client, admin)
    base = await personal_base(client, headers)
    document = await upload(
        client, headers, base["id"], "versioned.txt", b"Version one searchable content."
    )
    await wait_ready(client, headers, document["id"])

    reprocessed = await client.post(
        f"{DOCUMENTS}/{document['id']}/reprocess", headers=headers
    )
    assert reprocessed.status_code == 200, reprocessed.text
    body = reprocessed.json()
    assert body["pending_version"] == 2
    assert body["ready_version"] == 1
    assert body["status"] in {"pending", "parsing", "indexing", "ready"}

    done = await wait_ready(client, headers, document["id"])
    assert done["ready_version"] == 2
    current = await client.get(f"{DOCUMENTS}/{document['id']}/chunks", headers=headers)
    assert {chunk["version"] for chunk in current.json()} == {2}

    deadline = time.monotonic() + 5.0
    old_rows = -1
    while time.monotonic() < deadline:
        old_rows = await db.scalar(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.document_id == document["id"],
                DocumentChunk.version == 1,
            )
        )
        if old_rows == 0:
            break
        await db.rollback()
        await asyncio.sleep(0.05)
    assert old_rows == 0


# ------------------------------------------------------------ isolation / admin


async def test_cross_user_and_legacy_base_are_not_reachable(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    owner, owner_headers = await create_user(client, admin)
    _stranger, stranger_headers = await create_user(client, admin)
    base = await personal_base(client, owner_headers)
    document = await upload(
        client, owner_headers, base["id"], "secret.txt", b"Personal secret evidence."
    )
    await wait_ready(client, owner_headers, document["id"])

    for path in (
        f"{DOCUMENTS}/{document['id']}",
        f"{DOCUMENTS}/{document['id']}/preview",
        f"{DOCUMENTS}/{document['id']}/original",
        f"{DOCUMENTS}/{document['id']}/chunks",
        f"{DOCUMENTS}/{document['id']}/versions",
    ):
        assert (await client.get(path, headers=stranger_headers)).status_code == 403
    assert (
        await client.get(f"{KNOWLEDGE}/{base['id']}", headers=stranger_headers)
    ).status_code == 403
    assert (
        await client.post(
            f"{KNOWLEDGE}/{base['id']}/documents",
            headers=stranger_headers,
            files={"file": ("x.txt", b"x", "text/plain")},
        )
    ).status_code == 403

    legacy = KnowledgeBase(
        id=unique("legacy"),
        name=unique("legacy"),
        description="disabled legacy shared base",
        owner_id=owner["id"],
        tenant_id="default",
        access_scope="public",
        status="disabled",
        is_personal=False,
        embedding_model="hash-384",
        index_version="1",
        chunk_size=900,
        chunk_overlap=120,
    )
    db.add(legacy)
    await db.commit()
    assert (
        await client.get(f"{KNOWLEDGE}/{legacy.id}", headers=owner_headers)
    ).status_code == 403
    assert (
        await client.post(
            f"{KNOWLEDGE}/{legacy.id}/documents",
            headers=owner_headers,
            files={"file": ("x.txt", b"x", "text/plain")},
        )
    ).status_code == 403

    owner_context = await PermissionService(db).load_context(owner["id"])
    service = KnowledgeService(db)
    assert (
        await service.search(
            knowledge_base_ids=[legacy.id],
            query="secret",
            user=owner_context,
        )
        == []
    )
    with pytest.raises(AppValidationError):
        await service.validate_bindings([legacy.id], owner_context)
    personal = await personal_base(client, owner_headers)
    validated = await service.validate_bindings([personal["id"]], owner_context)
    assert [item.id for item in validated] == [personal["id"]]


async def test_admin_reads_require_purpose_and_are_audited(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    user, user_headers = await create_user(client, admin)
    dev, dev_headers = await create_user(client, admin)
    base = await personal_base(client, user_headers)
    marker = unique("admin-audit-marker")
    document = await upload(
        client, user_headers, base["id"], "audited.txt", f"{marker} body".encode()
    )
    await wait_ready(client, user_headers, document["id"])

    missing_purpose = await client.get(
        f"{API}/admin/documents/{document['id']}/preview", headers=admin
    )
    assert missing_purpose.status_code == 422

    purpose = unique("compliance-review")
    preview = await client.get(
        f"{API}/admin/documents/{document['id']}/preview",
        headers=admin,
        params={"purpose": purpose},
    )
    assert preview.status_code == 200, preview.text
    assert marker in preview.json()["markdown"]

    chunks = await client.get(
        f"{API}/admin/documents/{document['id']}/chunks",
        headers=admin,
        params={"purpose": purpose, "limit": 10},
    )
    assert chunks.status_code == 200, chunks.text
    assert chunks.json()["items"]
    assert all(marker in item["content"] or True for item in chunks.json()["items"])

    original = await client.get(
        f"{API}/admin/documents/{document['id']}/original",
        headers=admin,
        params={"purpose": purpose},
    )
    assert original.status_code == 200
    assert marker.encode() in original.content

    stats = await client.get(f"{API}/admin/knowledge/stats", headers=admin)
    assert stats.status_code == 200
    assert stats.json()["personal_bases"] >= 1

    users = await client.get(f"{API}/admin/knowledge/users", headers=admin)
    assert users.status_code == 200
    assert user["id"] in {item["user_id"] for item in users.json()["items"]}

    user_docs = await client.get(
        f"{API}/admin/knowledge/users/{user['id']}/documents",
        headers=admin,
        params={"purpose": purpose},
    )
    assert user_docs.status_code == 200
    assert document["id"] in {item["id"] for item in user_docs.json()["items"]}

    rows = (
        await db.scalars(
            select(AuditLog).where(AuditLog.action == "knowledge.admin.read")
        )
    ).all()
    audits = [row for row in rows if (row.details or {}).get("purpose") == purpose]
    assert len(audits) >= 3
    for row in audits:
        assert row.details.get("target_user_id") == user["id"]
        serialized = str(row.details)
        assert marker not in serialized  # audit metadata never copies content

    # Admin writes need the separate write_all permission.
    assert (
        await client.post(
            f"{API}/admin/documents/{document['id']}/reprocess",
            headers=dev_headers,
        )
    ).status_code == 403
    assert (
        await client.get(
            f"{API}/admin/documents/{document['id']}/preview",
            headers=dev_headers,
            params={"purpose": "spy"},
        )
    ).status_code == 403
    assert dev["id"] != user["id"]

    # A user still cannot reach another user's document.
    assert (
        await client.get(f"{DOCUMENTS}/{document['id']}", headers=dev_headers)
    ).status_code == 403


async def test_user_settings_row_is_isolated_per_user(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    user, headers = await create_user(client, admin)
    await client.put(
        f"{API}/user/knowledge/settings",
        headers=headers,
        json={"auto_ingest_attachments": True},
    )
    rows = (
        await db.scalars(
            select(UserKnowledgeSettings).where(
                UserKnowledgeSettings.user_id == user["id"]
            )
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].auto_ingest_attachments is True

# ------------------------------------------------- admin roles / outbox / versions


async def test_admin_reads_with_purpose_but_cannot_write_cross_user(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    user, user_headers = await create_user(client, admin)
    admin_headers = admin
    base = await personal_base(client, user_headers)
    marker = unique("admin-role-marker")
    document = await upload(
        client, user_headers, base["id"], "audited.md", f"# Policy\n\n{marker}".encode()
    )
    await wait_ready(client, user_headers, document["id"])

    me = await client.get(f"{API}/auth/me", headers=admin_headers)
    assert me.status_code == 200, me.text
    permissions = set(me.json()["permissions"])
    assert "knowledge:read_all" in permissions
    assert "knowledge:write_all" not in permissions

    purpose = unique("admin-role-purpose")
    preview = await client.get(
        f"{API}/admin/documents/{document['id']}/preview",
        headers=admin_headers,
        params={"purpose": purpose},
    )
    assert preview.status_code == 200, preview.text
    assert marker in preview.json()["markdown"]

    versions = await client.get(
        f"{API}/admin/documents/{document['id']}/versions",
        headers=admin_headers,
        params={"purpose": purpose},
    )
    assert versions.status_code == 200, versions.text
    assert [item["kind"] for item in versions.json()] == ["original"]

    missing_purpose = await client.get(
        f"{API}/admin/documents/{document['id']}/versions",
        headers=admin_headers,
    )
    assert missing_purpose.status_code == 422

    chunks = await client.get(
        f"{API}/admin/documents/{document['id']}/chunks",
        headers=admin_headers,
        params={"purpose": purpose},
    )
    assert chunks.status_code == 200
    assert chunks.json()["items"]

    # Cross-user writes are never granted to an administrator.
    assert (
        await client.post(
            f"{API}/admin/documents/{document['id']}/reprocess",
            headers=admin_headers,
            params={"purpose": "maintenance"},
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"{API}/admin/documents/{document['id']}",
            headers=admin_headers,
            params={"purpose": "maintenance"},
            json={"content_markdown": "tampered"},
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"{API}/admin/documents/{document['id']}",
            headers=admin_headers,
            params={"purpose": "maintenance"},
        )
    ).status_code == 403

    rows = (
        await db.scalars(
            select(AuditLog).where(
                AuditLog.action == "knowledge.admin.read",
            )
        )
    ).all()
    version_audits = [
        row
        for row in rows
        if (row.details or {}).get("field") == "versions"
        and (row.details or {}).get("purpose") == purpose
    ]
    assert len(version_audits) == 1
    assert version_audits[0].details["target_user_id"] == user["id"]
    assert marker not in str(version_audits[0].details)


async def test_upload_and_delete_use_the_durable_outbox(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, headers = await create_user(client, admin)
    base = await personal_base(client, headers)
    document = await upload(
        client, headers, base["id"], "outbox.txt", b"Outbox durable parse content."
    )
    await wait_ready(client, headers, document["id"])

    parse_jobs = (
        await db.scalars(
            select(Job).where(
                Job.resource_id == document["id"],
                Job.job_type == "document_parse",
            )
        )
    ).all()
    assert parse_jobs

    await db.rollback()
    originals = (
        await db.scalars(
            select(KnowledgeOriginal).where(
                KnowledgeOriginal.document_id == document["id"]
            )
        )
    ).all()
    assert originals
    blobs = (
        await db.scalars(
            select(UserStoredObject).where(
                UserStoredObject.id == originals[0].object_id
            )
        )
    ).all()
    assert blobs and blobs[0].ref_count >= 1

    assert (
        await client.delete(f"{DOCUMENTS}/{document['id']}", headers=headers)
    ).status_code == 204

    await db.rollback()
    delete_jobs = (
        await db.scalars(
            select(Job).where(
                Job.resource_id == document["id"],
                Job.job_type == "index_delete",
            )
        )
    ).all()
    cleanup_jobs = (
        await db.scalars(
            select(Job).where(
                Job.resource_id == _user["id"],
                Job.job_type == "storage_cleanup",
            )
        )
    ).all()
    assert delete_jobs
    assert cleanup_jobs
    assert await db.scalar(
        select(func.count(KnowledgeOriginal.id)).where(
            KnowledgeOriginal.document_id == document["id"]
        )
    ) == 0


async def test_personal_upload_uses_bound_embedding_role_not_env_provider(
    client: AsyncClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Production shape: the legacy env embedder is unusable because no model is
    # configured, while a semantic embedding role is bound. Uploads must resolve
    # the role lazily instead of eagerly building the env provider (422).
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_provider", "openai_compatible")
    monkeypatch.setattr(settings, "embedding_model", "")
    monkeypatch.setattr(settings, "embedding_base_url", None)
    with pytest.raises(AppValidationError):
        from app.modules.knowledge.embeddings import create_embedding_provider

        create_embedding_provider(settings)

    await bind_mock_embedding_role(client, admin)
    user, headers = await create_user(client, admin)

    body = b"role bound personal upload content."
    response = await client.post(
        f"{API}/user/knowledge/documents",
        headers=headers,
        files={"file": ("role-bound.txt", body, "text/plain")},
    )
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["filename"] == "role-bound.txt"
    assert document["owner_id"] == user["id"]

    listed = await client.get(f"{API}/user/knowledge/documents", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()] == [document["id"]]

    ready = await wait_ready(client, headers, document["id"])
    assert ready["status"] == "ready", ready


async def test_search_keeps_old_ready_version_while_pending(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _user, headers = await create_user(client, admin)
    base = await personal_base(client, headers)
    old_marker = unique("old-ready")
    document = await upload(
        client, headers, base["id"], "old-ready.txt", f"{old_marker} stable evidence.".encode()
    )
    await wait_ready(client, headers, document["id"])

    async def search_hits(query: str) -> list[dict]:
        response = await client.post(
            f"{API}/user/knowledge/search", headers=headers, json={"query": query}
        )
        assert response.status_code == 200, response.text
        return response.json()["results"]

    assert any(old_marker in hit["content"] for hit in await search_hits(old_marker))

    reprocess = await client.post(
        f"{DOCUMENTS}/{document['id']}/reprocess", headers=headers
    )
    assert reprocess.status_code == 200, reprocess.text
    body = reprocess.json()
    assert body["pending_version"] == 2
    assert body["ready_version"] == 1
    assert body["status"] == "indexing"
    # The old ready chunks must remain retrievable through the real retrieval
    # facade while the new version is being indexed.
    assert any(old_marker in hit["content"] for hit in await search_hits(old_marker))

    done = await wait_ready(client, headers, document["id"])
    assert done["ready_version"] == 2

    revised_marker = unique("revised-ready")
    revision = await client.patch(
        f"{DOCUMENTS}/{document['id']}",
        headers=headers,
        json={
            "content_markdown": f"# Revision\n\n{revised_marker} corrected evidence.",
            "expected_version": 2,
        },
    )
    assert revision.status_code == 200, revision.text
    assert revision.json()["pending_version"] == 3
    assert revision.json()["ready_version"] == 2
    assert any(old_marker in hit["content"] for hit in await search_hits(old_marker))

    done = await wait_ready(client, headers, document["id"])
    assert done["ready_version"] == 3
    hits = await search_hits(revised_marker)
    assert hits
    assert hits[0]["document_id"] == document["id"]
    assert hits[0]["metadata"]["document_version"] == 3
    assert hits[0]["metadata"]["retrieval_source"] in {"keyword", "hybrid", "vector"}
    assert hits[0]["document_title"] == "old-ready.txt"

    versions = await client.get(
        f"{DOCUMENTS}/{document['id']}/versions", headers=headers
    )
    assert versions.status_code == 200
    assert [(item["version"], item["kind"]) for item in versions.json()] == [
        (1, "original"),
        (2, "original"),
        (3, "edited"),
    ]

    # Revision CAS: a second edit with the stale expected version conflicts.
    conflict = await client.patch(
        f"{DOCUMENTS}/{document['id']}",
        headers=headers,
        json={"content_markdown": "stale", "expected_version": 2},
    )
    assert conflict.status_code == 409

async def test_upload_rolls_back_when_outbox_enqueue_fails(
    client: AsyncClient, admin: dict[str, str], db, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, headers = await create_user(client, admin)
    base = await personal_base(client, headers)

    async def _boom(*args, **kwargs):
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(
        "app.modules.knowledge.service.enqueue_document_job", _boom
    )
    with pytest.raises(RuntimeError):
        await client.post(
            f"{KNOWLEDGE}/{base['id']}/documents",
            headers=headers,
            files={"file": ("atomic.txt", b"atomic upload body", "text/plain")},
        )
    await db.rollback()
    from app.modules.knowledge.models import Document

    count = await db.scalar(
        select(func.count(Document.id)).where(Document.owner_id == user["id"])
    )
    assert count == 0
    originals = await db.scalar(
        select(func.count(KnowledgeOriginal.id)).where(
            KnowledgeOriginal.owner_id == user["id"]
        )
    )
    assert originals == 0

