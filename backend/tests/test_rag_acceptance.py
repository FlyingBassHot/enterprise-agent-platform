"""Independent cross-layer acceptance checks for the RAG delivery (w44b).

These tests are intentionally written from the task book (知识库改进策划书
§13-15) instead of the implementation: they only rely on public HTTP surfaces
and on the migration/backup tooling in ``scripts/rag_verify.py``.

Scope covered here:

* cross-user isolation for knowledge bases, documents, chunks and search;
* cross-user isolation for long-term memory reads, updates and deletes;
* admin-only surfaces staying admin-only;
* read-only inspection, data-loss detection and the migration/backup drills
  (upgrade head -> downgrade one step -> re-upgrade, backup -> restore digest).

Not covered here (needs the feature workers to land first, tracked in
``reports/rag-delivery/w44b.md``): personal-base auto-provisioning, Qdrant
filtering, job lease recovery, front-end flows.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from httpx import AsyncClient

from tests.test_agents import create_user

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "rag_verify.py"
API = "/api/v1"


def _load_tool():
    spec = importlib.util.spec_from_file_location("rag_verify_tool", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rag_verify = _load_tool()


async def _create_base(
    client: AsyncClient, headers: dict[str, str], *, access_scope: str = "private"
) -> dict:
    response = await client.post(
        f"{API}/knowledge-bases",
        headers=headers,
        json={
            "name": f"acceptance-kb-{time.time_ns()}",
            "description": "w44b acceptance",
            "access_scope": access_scope,
            "chunk_size": 200,
            "chunk_overlap": 20,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _upload_text(
    client: AsyncClient, headers: dict[str, str], base_id: str, body: bytes
) -> dict:
    response = await client.post(
        f"{API}/knowledge-bases/{base_id}/documents",
        headers=headers,
        files={"file": ("acceptance.txt", body, "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _wait_ready(
    client: AsyncClient, headers: dict[str, str], document_id: str, timeout: float = 15.0
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = await client.get(f"{API}/documents/{document_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"ready", "failed"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"document {document_id} stuck in {last.get('status')}")


@pytest.mark.parametrize("method", ["get", "delete"])
async def test_private_base_membership_is_not_shared(
    client: AsyncClient, admin: dict[str, str], method: str
) -> None:
    _, owner, _ = await create_user(client, admin)
    _, stranger, _ = await create_user(client, admin)
    base = await _create_base(client, owner)

    response = await getattr(client, method)(f"{API}/knowledge-bases/{base['id']}", headers=stranger)
    assert response.status_code in {403, 404}, response.text

    listed = await client.get(f"{API}/knowledge-bases", headers=stranger)
    assert listed.status_code == 200, listed.text
    assert base["id"] not in {item["id"] for item in listed.json()}

    own = await client.get(f"{API}/knowledge-bases/{base['id']}", headers=owner)
    assert own.status_code == 200, own.text


async def test_document_chunks_and_search_deny_other_user(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, owner, _ = await create_user(client, admin)
    _, stranger, _ = await create_user(client, admin)
    base = await _create_base(client, owner)
    marker = f"acceptance-marker-{time.time_ns()}"
    document = await _upload_text(
        client, owner, base["id"], f"{marker}: quarterly controls and audit evidence.".encode()
    )
    ready = await _wait_ready(client, owner, document["id"])
    assert ready["status"] == "ready", ready

    for suffix in (document["id"], f"{document['id']}/chunks"):
        denied = await client.get(f"{API}/documents/{suffix}", headers=stranger)
        assert denied.status_code in {403, 404}, denied.text
        assert denied.status_code != 200

    denied_delete = await client.delete(f"{API}/documents/{document['id']}", headers=stranger)
    assert denied_delete.status_code in {403, 404}, denied_delete.text

    denied_search = await client.post(
        f"{API}/knowledge-bases/{base['id']}/search",
        headers=stranger,
        json={"query": marker},
    )
    assert denied_search.status_code in {403, 404}, denied_search.text

    # The owner still gets the evidence, and unicoded content round-trips.
    search = await client.post(
        f"{API}/knowledge-bases/{base['id']}/search",
        headers=owner,
        json={"query": marker},
    )
    assert search.status_code == 200, search.text
    assert any(marker in item["content"] for item in search.json()["results"])

    chunks = await client.get(f"{API}/documents/{document['id']}/chunks", headers=owner)
    assert chunks.status_code == 200, chunks.text
    assert chunks.json()


async def test_memory_write_is_owner_only(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, owner, _ = await create_user(client, admin)
    _, stranger, _ = await create_user(client, admin)
    content = f"acceptance memory {time.time_ns()}"
    created = await client.post(f"{API}/memories", headers=owner, json={"content": content})
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    foreign_patch = await client.patch(
        f"{API}/memories/{memory_id}", headers=stranger, json={"content": "hijacked content"}
    )
    assert foreign_patch.status_code in {403, 404}, foreign_patch.text
    foreign_delete = await client.delete(f"{API}/memories/{memory_id}", headers=stranger)
    assert foreign_delete.status_code in {403, 404}, foreign_delete.text

    stranger_list = await client.get(f"{API}/memories", headers=stranger)
    assert memory_id not in {item["id"] for item in stranger_list.json()}

    owner_list = await client.get(f"{API}/memories", headers=owner)
    assert memory_id in {item["id"] for item in owner_list.json()}


async def test_admin_memory_surface_is_superuser_only(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _, member, member_id = await create_user(client, admin)
    content = f"admin-visible memory {time.time_ns()}"
    created = await client.post(f"{API}/memories", headers=member, json={"content": content})
    assert created.status_code == 201, created.text

    denied = await client.get(f"{API}/admin/memories/{member_id}", headers=member)
    assert denied.status_code == 403, denied.text

    allowed = await client.get(
        f"{API}/admin/memories/{member_id}",
        headers=admin,
        params={"purpose": "acceptance_review"},
    )
    assert allowed.status_code == 200, allowed.text
    assert any(item["content"] == content for item in allowed.json())


# ------------------------------------------------------------------ drill tooling


def test_inspect_is_read_only_and_counts_are_stable(tmp_path: Path) -> None:
    database = tmp_path / "sample.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32))")
    connection.execute("INSERT INTO alembic_version VALUES ('deadbeef')")
    connection.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO users VALUES ('u1')")
    connection.commit()
    connection.close()
    digest_before = rag_verify.sha256_file(database)

    report = rag_verify.inspect_database(database)
    assert report["schema_revision"] == "deadbeef"
    assert report["quick_check"] == "ok"
    assert report["counts"]["users"] == 1
    assert rag_verify.sha256_file(database) == digest_before


def test_compare_counts_flags_data_loss() -> None:
    comparison = rag_verify.compare_counts(
        {"users": 3, "documents": 2, "jobs": None},
        {"users": 2, "documents": 0, "jobs": 4},
    )
    assert "users" in comparison["data_loss"]
    assert "documents" in comparison["data_loss"]
    assert comparison["changed"]["jobs"] == [None, 4]


def test_migration_and_backup_drill_on_scratch_database(tmp_path: Path) -> None:
    """Upgrade/downgrade/re-upgrade and backup/restore on copies, not on source."""

    database = tmp_path / "source.db"
    database.write_bytes(b"")
    storage = tmp_path / "files"
    storage.mkdir()
    (storage / "keep.txt").write_text("acceptance payload")
    workdir = tmp_path / "drill"
    workdir.mkdir()
    before = rag_verify.sha256_file(database)

    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "all",
            "--db",
            str(database),
            "--storage-dir",
            str(storage),
            "--workdir",
            str(workdir),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    evidence = json.loads(completed.stdout[completed.stdout.index("{") :])
    assert evidence["ok"] is True
    assert evidence["migrate_drill"]["ok"] is True
    assert evidence["migrate_drill"]["source_unchanged"] is True
    assert evidence["migrate_drill"]["after_quick_check"] == "ok"
    assert evidence["migrate_drill"]["count_comparison"]["data_loss"] == []
    assert evidence["backup_drill"]["ok"] is True
    assert evidence["backup_drill"]["database_digest_match"] is True
    assert evidence["backup_drill"]["source_unchanged"] is True
    assert evidence["backup_drill"]["storage_file_count"] == 1
    assert evidence["backup_drill"]["storage_files_checked"] == 1
    assert evidence["backup_drill"]["storage_hashes_match"] is True
    assert rag_verify.sha256_file(database) == before


def test_drill_paths_cannot_touch_the_source(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    database.write_bytes(b"")
    storage = tmp_path / "files"
    storage.mkdir()

    with pytest.raises(SystemExit):
        rag_verify.guard_paths(database, storage, database, None)
    with pytest.raises(SystemExit):
        rag_verify.guard_paths(database, storage, database.parent, None)
    with pytest.raises(SystemExit):
        rag_verify.guard_paths(database, storage, storage / "work", None)
    with pytest.raises(SystemExit):
        rag_verify.guard_paths(database, storage, tmp_path / "work", database)
    with pytest.raises(SystemExit):
        rag_verify.guard_paths(database, storage, tmp_path / "work", storage / "evidence.json")

    isolated = tmp_path / "work"
    rag_verify.guard_paths(database, storage, isolated, tmp_path / "evidence.json")


# ------------------------------------------------------------ model role read-back


async def test_model_role_bindings_read_back_and_probe(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    """w44a reported PUT /model-roles not visible on GET; pin the real contract."""

    suffix = time.time_ns()
    provider = await client.post(
        f"{API}/model-providers",
        headers=admin,
        json={"name": f"acceptance-provider-{suffix}", "provider_type": "mock"},
    )
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["id"]

    async def create_config(
        name: str, extra: dict | None = None, roles: list[str] | None = None
    ) -> str:
        response = await client.post(
            f"{API}/model-configs",
            headers=admin,
            json={
                "name": f"{name}-{suffix}",
                "provider_id": provider_id,
                "model_name": "mock-agent",
                "roles": roles or [name],
                "is_default": name == "chat",
                "extra": extra or {},
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    chat_config = await create_config("chat")
    memory_config = await create_config("memory")
    embedding_config = await create_config(
        "embedding", {"embedding_dimensions": 8}, ["embedding"]
    )

    bound = await client.put(
        f"{API}/model-roles/chat", headers=admin, json={"config_id": chat_config}
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["direct_config_id"] == chat_config

    roles = (await client.get(f"{API}/model-roles", headers=admin)).json()
    by_role = {row["role"]: row for row in roles}
    assert by_role["chat"]["direct_config_id"] == chat_config
    assert by_role["chat"]["config_id"] == chat_config
    assert by_role["chat"]["inherited_from"] is None
    assert by_role["memory"]["config_id"] == chat_config
    assert by_role["memory"]["inherited_from"] == "chat"

    memory_bound = await client.put(
        f"{API}/model-roles/memory", headers=admin, json={"config_id": memory_config}
    )
    assert memory_bound.status_code == 200, memory_bound.text
    assert memory_bound.json()["direct_config_id"] == memory_config
    assert memory_bound.json()["inherited_from"] is None

    reset_memory = await client.delete(f"{API}/model-roles/memory", headers=admin)
    assert reset_memory.status_code == 204, reset_memory.text
    inherited = {
        row["role"]: row
        for row in (await client.get(f"{API}/model-roles", headers=admin)).json()
    }["memory"]
    assert inherited["direct_config_id"] is None
    assert inherited["config_id"] == chat_config
    assert inherited["inherited_from"] == "chat"

    embedding_bound = await client.put(
        f"{API}/model-roles/embedding",
        headers=admin,
        json={"config_id": embedding_config},
    )
    assert embedding_bound.status_code == 200, embedding_bound.text
    assert embedding_bound.json()["embedding_dimensions"] == 8
    read_back = {
        row["role"]: row
        for row in (await client.get(f"{API}/model-roles", headers=admin)).json()
    }["embedding"]
    assert read_back["direct_config_id"] == embedding_config
    assert read_back["embedding_dimensions"] == 8
    assert read_back["available"] is True

    chat_probe = await client.post(f"{API}/model-roles/chat/probe", headers=admin)
    assert chat_probe.status_code == 200, chat_probe.text
    assert chat_probe.json()["ok"] is True
    embedding_probe = await client.post(
        f"{API}/model-roles/embedding/probe", headers=admin
    )
    assert embedding_probe.status_code == 200, embedding_probe.text
    assert embedding_probe.json()["ok"] is True
    assert embedding_probe.json()["dimension"] == 8
