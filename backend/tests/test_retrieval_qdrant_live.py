"""LIVE Qdrant integration tests through the real REST adapter.

Distinct from ``tests/test_retrieval.py`` (in-memory fake index, no HTTP):

* starts a temporary standalone ``qdrant/qdrant`` Docker container on a random
  loopback port, never touching the running platform services;
* exercises the normal entry points: ``KnowledgeIndexer.rebuild`` ->
  ``IndexGenerationService.activate`` -> ``RetrievalService.search`` ->
  ``rollback``;
* verifies the SQL second pass drops stale payload versions.

Run explicitly:

    RUN_QDRANT_LIVE_TESTS=1 uv run pytest tests/test_retrieval_qdrant_live.py -q

Skips when the flag is absent, Docker is unavailable, or the image is missing
(no implicit pull).
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.modules.knowledge.embeddings import HashEmbeddingProvider
from app.modules.knowledge.models import Document, DocumentChunk, KnowledgeBase
from app.modules.knowledge.service import KnowledgeService
from app.modules.retrieval.generations import IndexGenerationService
from app.modules.retrieval.indexer import KnowledgeIndexer
from app.modules.retrieval.qdrant import QdrantOfficialClient, VectorPoint
from app.modules.retrieval.service import RetrievalService

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_QDRANT_LIVE_TESTS") != "1",
    reason="set RUN_QDRANT_LIVE_TESTS=1 to run the standalone Qdrant integration",
)

IMAGE = os.environ.get("QDRANT_TEST_IMAGE", "qdrant/qdrant:v1.12.4")


def _docker(*args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@dataclass(frozen=True)
class LiveQdrant:
    url: str
    container: str


def _start_qdrant(*, api_key: str = "", image: str = IMAGE) -> tuple[str, str]:
    env_args = ["-e", "QDRANT__TELEMETRY_DISABLED=true"]
    if api_key:
        env_args += ["-e", f"QDRANT__SERVICE__API_KEY={api_key}"]
    container = _docker(
        "run",
        "-d",
        "--rm",
        "-p",
        "127.0.0.1::6333",
        *env_args,
        image,
        timeout=60.0,
    ).stdout.strip()
    port_output = _docker("port", container, "6333/tcp").stdout.strip()
    port = int(port_output.rsplit(":", 1)[-1])
    url = f"http://127.0.0.1:{port}"
    headers = {"api-key": api_key} if api_key else {}
    deadline = time.time() + 90
    last_error = ""
    while time.time() < deadline:
        try:
            response = httpx.get(f"{url}/collections", headers=headers, timeout=2.0)
            if response.status_code == 200:
                return url, container
        except httpx.HTTPError as exc:
            last_error = type(exc).__name__
        time.sleep(0.5)
    subprocess.run(
        ["docker", "rm", "-f", container],
        capture_output=True,
        text=True,
        timeout=30,
    )
    pytest.fail(f"Qdrant did not become healthy: {last_error}")


@pytest.fixture(scope="module")
def qdrant_live() -> Iterator[LiveQdrant]:
    if not os.environ.get("RUN_QDRANT_LIVE_TESTS") == "1":
        pytest.skip("live tests disabled")
    try:
        _docker("version", "--format", "{{.Server.Version}}")
        _docker("image", "inspect", IMAGE)
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        pytest.skip(f"Docker image {IMAGE} is not available locally")
    url, container = _start_qdrant()
    try:
        yield LiveQdrant(url=url, container=container)
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container],
            capture_output=True,
            text=True,
            timeout=30,
        )


@pytest.fixture(scope="module")
def qdrant_url(qdrant_live: LiveQdrant) -> str:
    return qdrant_live.url


def _settings(**overrides):
    suffix = uuid.uuid4().hex[:8]
    values = {
            "qdrant_knowledge_collection": f"live_kb_{suffix}",
            "qdrant_memory_collection": f"live_mem_{suffix}",
            "retrieval_metrics_enabled": False,
            "knowledge_adjacent_merge": False,
            "knowledge_relevance_threshold": 0.0,
            "retrieval_alias_check_seconds": 0,
    }
    values.update(overrides)
    return get_settings().model_copy(update=values)


async def _seed(db, *, owner_id: str) -> tuple[KnowledgeBase, Document]:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    base = KnowledgeBase(
        id=new_id(),
        name=f"live-kb-{new_id()}",
        description="",
        owner_id=owner_id,
        tenant_id="default",
        access_scope="private",
        is_personal=True,
        status="active",
        embedding_model=provider.name,
        index_version=provider.index_version,
        chunk_size=900,
        chunk_overlap=120,
    )
    document = Document(
        id=new_id(),
        knowledge_base_id=base.id,
        owner_id=owner_id,
        tenant_id="default",
        filename="live.txt",
        content_type="text/plain",
        size=64,
        storage_key=f"knowledge/{new_id()}/1.txt",
        status="ready",
        version=1,
        error="",
        doc_metadata={},
        access_scope="private",
    )
    db.add(base)
    await db.flush()
    db.add(document)
    await db.flush()
    for index, content in enumerate(
        ("quarterly audit revenue report", "vendor payment approval policy")
    ):
        db.add(
            DocumentChunk(
                id=new_id(),
                document_id=document.id,
                knowledge_base_id=base.id,
                version=1,
                chunk_index=index,
                content=content,
                char_count=len(content),
                chunk_metadata={"chunk_index": index, "section": "Live"},
            )
        )
    await db.commit()
    return base, document


def _user(owner_id: str) -> UserContext:
    return UserContext(user_id=owner_id, username=owner_id, tenant_id="default")


async def test_live_qdrant_generation_index_retrieval_and_rollback(client, db, qdrant_url) -> None:  # noqa: ANN001
    settings = _settings(qdrant_url=qdrant_url, qdrant_client_mode="official")
    index = QdrantOfficialClient(url=qdrant_url, timeout=10.0)
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    owner = f"live-owner-{uuid.uuid4().hex[:8]}"
    base, document = await _seed(db, owner_id=owner)
    generations = IndexGenerationService(db, settings=settings, index=index)
    indexer = KnowledgeIndexer(
        db, settings=settings, index=index, embedding_provider=provider
    )
    service = RetrievalService(
        db, settings=settings, index=index, embedding_provider=provider
    )

    gen1 = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
        role_identity={"provider": "hash", "model": "hash-384", "dimension": 384},
    )
    await db.commit()
    stats1 = await indexer.rebuild(generation_id=gen1.id, document_ids=[document.id])
    assert stats1["build_complete"] is True
    await generations.activate(gen1.id)
    await db.commit()
    aliases = await index.list_aliases()
    assert aliases[settings.qdrant_knowledge_collection] == gen1.physical_collection
    assert await index.count(gen1.physical_collection) == 2

    first = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_user(owner),
    )
    assert first.chunks
    assert first.chunks[0].metadata["retrieval_source"] == "vector"
    assert first.diagnostics.mode == "hybrid"

    # w41a normal entry: KnowledgeService.search must delegate to the same
    # generation-pinned vector path when Qdrant is configured.
    normal = await KnowledgeService(
        db, settings=settings, embedding_provider=provider
    ).search(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_user(owner),
    )
    assert normal
    assert normal[0].metadata["retrieval_source"] == "vector"

    gen2 = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
        role_identity={"provider": "hash", "model": "hash-384", "dimension": 384},
    )
    await db.commit()
    stats2 = await indexer.rebuild(generation_id=gen2.id, document_ids=[document.id])
    assert stats2["build_complete"] is True
    await generations.activate(gen2.id)
    await db.commit()
    assert (await index.list_aliases())[settings.qdrant_knowledge_collection] == (
        gen2.physical_collection
    )
    assert (
        await service.search_with_diagnostics(
            knowledge_base_ids=[base.id],
            query="audit revenue",
            user=_user(owner),
        )
    ).chunks

    rolled = await generations.rollback(kind="knowledge")
    await db.commit()
    assert rolled.id == gen1.id
    assert (await index.list_aliases())[settings.qdrant_knowledge_collection] == (
        gen1.physical_collection
    )
    assert (
        await service.search_with_diagnostics(
            knowledge_base_ids=[base.id],
            query="audit revenue",
            user=_user(owner),
        )
    ).chunks

    # Stale payload version: SQL current version is 2 but Qdrant still holds v1.
    document.version = 2
    await db.commit()
    stale = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="quarterly audit revenue",
        user=_user(owner),
    )
    assert stale.diagnostics.vector_hits == 0
    assert stale.chunks == []


async def test_live_memory_collection_index_search_delete(client, db, qdrant_url) -> None:  # noqa: ANN001
    from app.modules.memory.models import (
        UserMemory,
        UserMemorySettings,
        fingerprint_for,
        scope_key_for,
    )
    from app.modules.retrieval.indexer import MemoryIndexer

    settings = _settings(qdrant_url=qdrant_url, qdrant_client_mode="official")
    index = QdrantOfficialClient(url=qdrant_url, timeout=10.0)
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    owner = f"live-mem-{uuid.uuid4().hex[:8]}"
    agent_id = f"agent-{uuid.uuid4().hex[:8]}"
    content = f"likes green tea {uuid.uuid4().hex[:6]}"
    memory = UserMemory(
        id=new_id(),
        user_id=owner,
        agent_id=agent_id,
        scope="agent",
        scope_key=scope_key_for("agent", agent_id=agent_id),
        content=content,
        kind="preference",
        fingerprint=fingerprint_for(content),
        confidence=0.9,
        importance=0.8,
        content_version=1,
    )
    db.add(memory)
    db.add(UserMemorySettings(user_id=owner, read_enabled=True))
    await db.commit()

    generations = IndexGenerationService(db, settings=settings, index=index)
    generation = await generations.create(
        kind="memory",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
        role_identity={"provider": "hash", "model": "hash-384", "dimension": 384},
    )
    await db.commit()
    indexer = MemoryIndexer(
        db, settings=settings, index=index, embedding_provider=provider
    )
    stats = await indexer.rebuild(generation_id=generation.id, user_id=owner)
    assert stats["build_complete"] is True
    await generations.activate(generation.id)
    await db.commit()
    assert await index.count(generation.physical_collection) == 1

    service = RetrievalService(
        db, settings=settings, index=index, embedding_provider=provider
    )
    hits = await service.search_memories(
        user=_user(owner), agent_id=agent_id, query="green tea", limit=5
    )
    assert [hit.content for hit in hits] == [content]

    # w43a lifecycle: SQL tombstone is authoritative, then the derived vector
    # is deleted. Keyword fallback also stops because the row is no longer
    # active; the index delete alone must not be the only fence.
    memory.status = "deleted"
    memory.index_status = "deleted"
    await db.commit()
    await indexer.delete_memory(memory.id, generation_id=generation.id)
    assert await index.count(generation.physical_collection) == 0
    after_delete = await service.search_memories(
        user=_user(owner), agent_id=agent_id, query="green tea", limit=5
    )
    assert after_delete == []


async def test_live_default_upload_to_vector_retrieval(client, db, admin, qdrant_url) -> None:  # noqa: ANN001
    """Default upload -> parsing/index job -> live Qdrant -> normal search.

    This is the acceptance path: no direct indexer call for the uploaded
    document; the API upload enqueues the default document_parse/document_index
    jobs, which use the active generation and write into the live container.
    """

    import asyncio

    from app.modules.knowledge import ingestion as ingestion_module
    from app.modules.knowledge import service as knowledge_module
    from app.modules.knowledge.models import Document

    settings = _settings(qdrant_url=qdrant_url, qdrant_client_mode="official")
    index = QdrantOfficialClient(url=qdrant_url, timeout=10.0)
    monkeypatch_targets = [
        (knowledge_module, "get_settings", lambda: settings),
        (ingestion_module, "get_settings", lambda: settings),
    ]
    originals = [(module, name, getattr(module, name)) for module, name, _ in monkeypatch_targets]
    try:
        for module, name, value in monkeypatch_targets:
            setattr(module, name, value)

        provisioned = await client.get("/api/v1/user/knowledge", headers=admin)
        assert provisioned.status_code == 200, provisioned.text
        base_id = provisioned.json()["id"]

        generations = IndexGenerationService(db, settings=settings, index=index)
        generation = await generations.create(
            kind="knowledge",
            provider="hash",
            model="hash-384",
            dimension=384,
            index_version="1",
        )
        await db.commit()
        await generations.set_stats(
            generation.id,
            {
                "build_complete": True,
                "expected_points": 0,
                "indexed_points": 0,
                "points": 0,
                "pending_writes": 0,
            },
            commit=True,
        )
        await generations.activate(generation.id)
        await db.commit()

        body = (
            "Quarterly audit revenue report.\n\n"
            "Vendor payment approval policy requires two approvals.\n"
        )
        uploaded = await client.post(
            "/api/v1/user/knowledge/documents",
            headers=admin,
            files={"file": ("acceptance.txt", body.encode(), "text/plain")},
        )
        assert uploaded.status_code == 201, uploaded.text
        document_id = uploaded.json()["id"]

        deadline = asyncio.get_running_loop().time() + 40
        ready = False
        while asyncio.get_running_loop().time() < deadline:
            async with get_session_factory()() as probe:
                document = await probe.get(Document, document_id)
                if (
                    document is not None
                    and document.status == "ready"
                    and int(document.version) >= 1
                ):
                    from sqlalchemy import func, select

                    from app.modules.knowledge.models import DocumentChunk

                    chunk_count = await probe.scalar(
                        select(func.count(DocumentChunk.id)).where(
                            DocumentChunk.document_id == document_id,
                            DocumentChunk.version == document.version,
                        )
                    )
                    ready = bool(chunk_count)
            if ready and await index.count(generation.physical_collection) > 0:
                break
            await asyncio.sleep(0.2)
        assert ready, "upload document was not parsed/indexed"
        assert await index.count(generation.physical_collection) > 0

        searched = await client.post(
            "/api/v1/user/knowledge/search",
            headers=admin,
            json={"query": "audit revenue"},
        )
        assert searched.status_code == 200, searched.text
        results = searched.json()["results"]
        assert results
        assert any(
            item["metadata"].get("retrieval_source") == "vector" for item in results
        ), results
        # The same chunk id must exist in the generation physical collection.
        point_hits = await index.search(
            generation.physical_collection,
            (await HashEmbeddingProvider().embed(["audit revenue"]))[0],
            limit=10,
            query_filter={
                "must": [
                    {"key": "document_id", "match": {"value": document_id}},
                ]
            },
        )
        assert point_hits
        assert results[0]["chunk_id"] in {hit.payload["chunk_id"] for hit in point_hits}
        assert base_id
    finally:
        for module, name, original in originals:
            setattr(module, name, original)


async def test_live_qdrant_api_key_auth(admin) -> None:  # noqa: ANN001
    """Deployment auth: the official client must send the configured api-key."""

    from app.modules.retrieval.qdrant import QdrantError

    url, container = _start_qdrant(api_key="live-secret")
    try:
        wrong = QdrantOfficialClient(url=url, api_key="wrong", max_retries=0)
        health = await wrong.health()
        assert health["ok"] is False
        with pytest.raises(QdrantError):
            await wrong.create_collection("auth_denied", dimension=4)

        good = QdrantOfficialClient(url=url, api_key="live-secret", max_retries=0)
        assert await good.create_collection("auth_ok", dimension=4)
        await good.upsert(
            "auth_ok",
            [
                VectorPoint(
                    id=str(uuid.uuid4()), vector=[1.0, 0.0, 0.0, 0.0], payload={}
                )
            ],
        )
        assert await good.count("auth_ok") == 1
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container],
            capture_output=True,
            text=True,
            timeout=30,
        )


async def test_live_qdrant_snapshot_backup_restore(qdrant_live: LiveQdrant) -> None:
    """Backup/restore drill on a temporary container; never the real volume."""

    from qdrant_client import AsyncQdrantClient
    from qdrant_client.http import models as qmodels

    collection = f"backup_{uuid.uuid4().hex[:10]}"
    point_id = str(uuid.uuid4())
    local_path = f"/tmp/{collection}.snapshot"
    client = AsyncQdrantClient(
        url=qdrant_live.url, check_compatibility=False, timeout=20
    )
    try:
        await client.create_collection(
            collection,
            vectors_config=qmodels.VectorParams(
                size=4, distance=qmodels.Distance.COSINE
            ),
        )
        await client.upsert(
            collection,
            points=[
                qmodels.PointStruct(
                    id=point_id,
                    vector=[1.0, 0.0, 0.0, 0.0],
                    payload={"marker": "backup-restore"},
                )
            ],
            wait=True,
        )
        snapshot = await client.create_snapshot(collection, wait=True)
        assert snapshot is not None
        remote_path = f"/qdrant/snapshots/{collection}/{snapshot.name}"
        _docker("cp", f"{qdrant_live.container}:{remote_path}", local_path)
        assert os.path.getsize(local_path) > 0

        await client.delete_collection(collection)
        assert await client.collection_exists(collection) is False

        _docker("exec", qdrant_live.container, "mkdir", "-p", f"/qdrant/snapshots/{collection}")
        _docker(
            "cp",
            local_path,
            f"{qdrant_live.container}:{remote_path}",
        )
        # qdrant-client 1.20 requires a URL location. Recreate the collection
        # shell, then let the server fetch the restored snapshot over its own
        # internal port (6333 inside the container).
        await client.create_collection(
            collection,
            vectors_config=qmodels.VectorParams(
                size=4, distance=qmodels.Distance.COSINE
            ),
        )
        await client.recover_snapshot(
            collection,
            location=(
                f"http://127.0.0.1:6333/collections/{collection}/snapshots/"
                f"{snapshot.name}"
            ),
            wait=True,
        )
        assert await client.collection_exists(collection) is True
        assert int((await client.count(collection, exact=True)).count) == 1
        points, _ = await client.scroll(collection, limit=10, with_payload=True)
        assert points and points[0].payload["marker"] == "backup-restore"
    finally:
        await client.close()
        if os.path.exists(local_path):
            os.unlink(local_path)
