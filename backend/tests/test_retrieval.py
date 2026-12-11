from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.contracts import RetrievalChunk, UserContext
from app.core.exceptions import ConflictError, ValidationError
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.modules.knowledge.embeddings import HashEmbeddingProvider
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    EmbeddingRecord,
    KnowledgeBase,
)
from app.modules.knowledge.vector_store import HeuristicReranker, cosine_similarity
from app.modules.memory.models import (
    UserMemory,
    UserMemorySettings,
    fingerprint_for,
    scope_key_for,
)
from app.modules.retrieval.generations import IndexGenerationService
from app.modules.retrieval.indexer import KnowledgeIndexer
from app.modules.retrieval.qdrant import QdrantUnavailable, VectorPoint
from app.modules.retrieval.service import RetrievalService
from app.modules.workspace.models import AgentFileRoot, FileRoot


class FakeQdrant:
    """In-memory stand-in for ``QdrantHttpClient`` (unit tests, no HTTP)."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, dict[str, Any]]] = {}
        self.aliases: dict[str, str] = {}
        self.fail_alias_switch = False
        self.fail_upsert = False
        self.search_calls: list[str] = []

    async def create_collection(
        self, name: str, *, dimension: int, distance: str = "Cosine"
    ) -> bool:
        self.collections.setdefault(name, {})
        return True

    async def create_payload_index(
        self, collection: str, field: str, schema: str
    ) -> None:
        return None

    async def collection_exists(self, name: str) -> bool:
        return name in self.collections

    async def count(self, collection: str) -> int:
        return len(self.collections.get(collection, {}))

    async def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        if self.fail_upsert:
            raise QdrantUnavailable("fake upsert failure")
        store = self.collections.setdefault(collection, {})
        for point in points:
            store[str(point.id)] = {
                "vector": list(point.vector),
                "payload": dict(point.payload),
            }

    async def search(
        self,
        collection: str,
        vector: list[float],
        *,
        limit: int = 20,
        query_filter: dict[str, Any] | None = None,
        score_threshold: float | None = None,
    ) -> list[Any]:
        from app.modules.retrieval.qdrant import VectorHit

        self.search_calls.append(collection)
        scored = []
        for point_id, stored in self.collections.get(collection, {}).items():
            if not _matches(stored["payload"], query_filter):
                continue
            score = cosine_similarity(vector, stored["vector"])
            if score_threshold is not None and score < score_threshold:
                continue
            scored.append(
                VectorHit(id=point_id, score=score, payload=dict(stored["payload"]))
            )
        scored.sort(key=lambda hit: (-hit.score, hit.id))
        return scored[:limit]

    async def delete_points(
        self, collection: str, query_filter: dict[str, Any]
    ) -> None:
        store = self.collections.get(collection, {})
        for point_id in [
            key
            for key, stored in store.items()
            if _matches(stored["payload"], query_filter)
        ]:
            store.pop(point_id, None)

    async def list_aliases(self) -> dict[str, str]:
        return dict(self.aliases)

    async def update_aliases(self, actions: list[dict[str, Any]]) -> None:
        for action in actions:
            if "create_alias" in action:
                item = action["create_alias"]
                self.aliases[item["alias_name"]] = item["collection_name"]
            elif "delete_alias" in action:
                self.aliases.pop(action["delete_alias"]["alias_name"], None)

    async def switch_alias(self, *, alias: str, collection: str) -> None:
        if self.fail_alias_switch:
            raise QdrantUnavailable("fake alias failure")
        self.aliases[alias] = collection

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "url": "fake", "aliases": self.aliases}


def _match_condition(payload: dict[str, Any], condition: dict[str, Any]) -> bool:
    if "must" in condition:
        return all(_match_condition(payload, item) for item in condition["must"])
    if "should" in condition:
        return any(_match_condition(payload, item) for item in condition["should"])
    if "must_not" in condition:
        return not any(_match_condition(payload, item) for item in condition["must_not"])
    key = condition.get("key")
    match = condition.get("match") or {}
    actual = payload.get(key)
    if "value" in match:
        return actual == match["value"]
    if "any" in match:
        return actual in match["any"]
    return True


def _matches(payload: dict[str, Any], query_filter: dict[str, Any] | None) -> bool:
    if not query_filter:
        return True
    for condition in query_filter.get("must", []):
        if not _match_condition(payload, condition):
            return False
    should = query_filter.get("should")
    if should and not any(_match_condition(payload, item) for item in should):
        return False
    for condition in query_filter.get("must_not", []):
        if _match_condition(payload, condition):
            return False
    return True


def _settings(name: str, **overrides: Any):
    base = get_settings()
    values = {
        "qdrant_knowledge_collection": f"test_kb_{name}",
        "qdrant_memory_collection": f"test_mem_{name}",
        "retrieval_metrics_enabled": False,
        "knowledge_adjacent_merge": False,
        "knowledge_relevance_threshold": 0.0,
        "retrieval_alias_check_seconds": 0,
    }
    values.update(overrides)
    return base.model_copy(update=values)


def _user(user_id: str, *, superuser: bool = False) -> UserContext:
    return UserContext(
        user_id=user_id,
        username=user_id,
        is_superuser=superuser,
        tenant_id="default",
    )


async def _seed_knowledge(
    db,
    *,
    owner_id: str,
    base_scope: str = "private",
    content: str = "audit revenue report",
    version: int = 1,
    with_chunk: bool = True,
) -> tuple[KnowledgeBase, Document, DocumentChunk | None]:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    base = KnowledgeBase(
        id=new_id(),
        name=f"kb-{new_id()}",
        description="",
        owner_id=owner_id,
        tenant_id="default",
        access_scope=base_scope,
        is_personal=False,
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
        filename="policy.txt",
        content_type="text/plain",
        size=len(content),
        storage_key=f"knowledge/{new_id()}/1.txt",
        status="ready",
        version=version,
        error="",
        doc_metadata={},
        access_scope="private",
    )
    db.add(base)
    await db.flush()
    db.add(document)
    await db.flush()
    chunk = None
    if with_chunk:
        chunk = DocumentChunk(
            id=new_id(),
            document_id=document.id,
            knowledge_base_id=base.id,
            version=version,
            chunk_index=0,
            content=content,
            char_count=len(content),
            chunk_metadata={"chunk_index": 0, "section": "Policy"},
        )
        db.add(chunk)
        await db.flush()
        vector = (await provider.embed([content]))[0]
        db.add(
            EmbeddingRecord(
                id=new_id(),
                chunk_id=chunk.id,
                model=provider.name,
                dim=len(vector),
                index_version=provider.index_version,
                vector=vector,
            )
        )
    await db.commit()
    return base, document, chunk


async def _complete_generation(
    db,
    *,
    settings,
    index: FakeQdrant,
    kind: str = "knowledge",
    physical_points: int = 1,
    model: str = "hash-384",
) -> str:
    service = IndexGenerationService(db, settings=settings, index=index)
    row = await service.create(
        kind=kind,
        provider="hash",
        model=model,
        dimension=384,
        index_version="1",
    )
    await db.commit()
    await index.create_collection(
        row.physical_collection, dimension=384
    )
    for offset in range(physical_points):
        await index.upsert(
            row.physical_collection,
            [
                VectorPoint(
                    id=f"point-{row.generation}-{offset}",
                    vector=[1.0] + [0.0] * 383,
                    payload={
                        "scope": "knowledge" if kind == "knowledge" else "agent",
                        "status": "ready" if kind == "knowledge" else "active",
                        "index_version": "1",
                        "content_version": 1,
                    },
                )
            ],
        )
    await service.set_stats(
        row.id,
        {
            "build_complete": True,
            "expected_points": physical_points,
            "indexed_points": physical_points,
            "points": physical_points,
            "pending_writes": 0,
        },
        commit=True,
    )
    return row.id


# ---------------------------------------------------------------------------
# Authorization: owner-only private personal libraries
# ---------------------------------------------------------------------------


async def test_retrieval_blocks_legacy_shared_scopes_and_cross_user(client, db) -> None:
    settings = _settings("auth")
    other_base, _, _ = await _seed_knowledge(
        db, owner_id="user-b", base_scope="public", content="other secret"
    )
    mine_base, _, _ = await _seed_knowledge(
        db, owner_id="user-a", base_scope="private", content="my private note"
    )
    service = RetrievalService(db, settings=settings, index=None)

    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[other_base.id, mine_base.id],
        query="private secret note",
        user=_user("user-a"),
    )
    assert [chunk.content for chunk in outcome.chunks] == ["my private note"]
    assert outcome.diagnostics.mode == "keyword"

    # A superuser running an agent still cannot read another user's library.
    admin = await service.search_with_diagnostics(
        knowledge_base_ids=[other_base.id],
        query="secret",
        user=_user("admin", superuser=True),
    )
    assert admin.chunks == []

    # Even the owner loses access when the legacy shared scope is not private.
    shared_base, _, _ = await _seed_knowledge(
        db, owner_id="user-a", base_scope="department", content="department note"
    )
    shared = await service.search_with_diagnostics(
        knowledge_base_ids=[shared_base.id],
        query="department note",
        user=_user("user-a"),
    )
    assert shared.chunks == []


# ---------------------------------------------------------------------------
# Generation pinning, stale-index SQL validation, RRF
# ---------------------------------------------------------------------------


async def test_generation_pinned_vector_retrieval_and_stale_index_not_recalled(client, db) -> None:
    settings = _settings("pin")
    index = FakeQdrant()
    base, document, chunk = await _seed_knowledge(
        db, owner_id="owner-1", content="quarterly audit revenue"
    )
    assert chunk is not None
    generations = IndexGenerationService(db, settings=settings, index=index)
    row = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    await db.commit()
    indexer = KnowledgeIndexer(db, settings=settings, index=index)
    stats = await indexer.rebuild(generation_id=row.id, document_ids=[document.id])
    assert stats["build_complete"] is True
    await generations.activate(row.id)
    await db.commit()

    service = RetrievalService(
        db, settings=settings, index=index, embedding_provider=HashEmbeddingProvider()
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_user("owner-1"),
    )
    assert outcome.chunks
    assert outcome.chunks[0].metadata["retrieval_source"] == "vector"
    assert outcome.diagnostics.generation == row.generation

    # A newer document version invalidates the old Qdrant payload; the SQL
    # second pass must drop it instead of serving superseded content.
    document.version = 2
    await db.commit()
    stale = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="quarterly audit revenue",
        user=_user("owner-1"),
    )
    assert stale.diagnostics.vector_hits == 0
    assert stale.chunks == []


async def test_generation_model_mismatch_never_queries_vectors(client, db) -> None:
    settings = _settings("model")
    index = FakeQdrant()
    base, _, _ = await _seed_knowledge(db, owner_id="owner-1", content="model pinned")
    generation_id = await _complete_generation(
        db, settings=settings, index=index, model="hash-384"
    )
    await IndexGenerationService(db, settings=settings, index=index).activate(
        generation_id
    )
    await db.commit()

    service = RetrievalService(
        db,
        settings=settings,
        index=index,
        embedding_provider=HashEmbeddingProvider(
            dimension=384, name="other-model"
        ),
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="model pinned",
        user=_user("owner-1"),
    )
    assert outcome.diagnostics.vector_hits == 0
    assert outcome.diagnostics.error_code == "embedding_or_dimension_error"
    assert all(
        chunk.metadata.get("retrieval_source") != "vector" for chunk in outcome.chunks
    )


def test_rrf_fusion_prefers_consensus_and_tracks_ranks() -> None:
    from app.core.contracts import RetrievalChunk
    from app.modules.knowledge.vector_store import rrf_fuse

    def hit(chunk_id: str, score: float) -> RetrievalChunk:
        return RetrievalChunk(
            chunk_id=chunk_id,
            document_id="doc",
            document_title="doc.txt",
            knowledge_base_id="kb",
            content=chunk_id,
            score=score,
        )

    fused = rrf_fuse(
        [hit("a", 0.9), hit("b", 0.8)],
        [hit("b", 0.5), hit("c", 0.4)],
        k=60,
        limit=3,
    )
    assert [item.chunk_id for item in fused] == ["b", "a", "c"]
    assert fused[0].metadata["vector_rank"] == 2
    assert fused[0].metadata["keyword_rank"] == 1
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)


# ---------------------------------------------------------------------------
# Activation state machine: completeness, CAS, alias failure, restart
# ---------------------------------------------------------------------------


async def test_activation_requires_full_build_and_matching_counts(client, db) -> None:
    settings = _settings("complete")
    index = FakeQdrant()
    generations = IndexGenerationService(db, settings=settings, index=index)
    row = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    await db.commit()

    with pytest.raises(ConflictError):
        await generations.activate(row.id)
    await db.rollback()

    await generations.set_stats(
        row.id,
        {
            "build_complete": True,
            "expected_points": 2,
            "indexed_points": 2,
            "pending_writes": 0,
        },
        commit=True,
    )
    # Qdrant has no points yet.
    with pytest.raises(ConflictError):
        await generations.activate(row.id)
    await db.rollback()

    await index.upsert(
        row.physical_collection,
        [
            VectorPoint(id="p1", vector=[1.0] * 384, payload={"status": "ready"}),
            VectorPoint(id="p2", vector=[1.0] * 384, payload={"status": "ready"}),
        ],
    )
    activated = await generations.activate(row.id)
    await db.commit()
    assert activated.status == "active"
    assert index.aliases[settings.qdrant_knowledge_collection] == row.physical_collection


async def test_concurrent_activation_keeps_single_active_and_survives_restart() -> None:
    """Dedicated engine so concurrent sessions are disposed inside the test."""

    import os
    import tempfile

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.infrastructure.database.base import Base

    settings = _settings("cas")
    index = FakeQdrant()
    path = tempfile.mktemp(suffix="-cas.db")
    url = f"sqlite+aiosqlite:///{path}"
    setup_engine = create_async_engine(url)
    engine_a = create_async_engine(url)
    engine_b = create_async_engine(url)
    factory_setup = async_sessionmaker(setup_engine, expire_on_commit=False)
    factory_a = async_sessionmaker(engine_a, expire_on_commit=False)
    factory_b = async_sessionmaker(engine_b, expire_on_commit=False)
    try:
        async with setup_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory_setup() as session:
            gen1 = await _complete_generation(session, settings=settings, index=index)
            gen2 = await _complete_generation(session, settings=settings, index=index)

        async def activate(factory, generation_id: str):
            async with factory() as session:
                return await IndexGenerationService(
                    session, settings=settings, index=index
                ).activate(generation_id)

        results = await asyncio.gather(
            activate(factory_a, gen1), activate(factory_b, gen2),
            return_exceptions=True,
        )
        assert any(not isinstance(result, Exception) for result in results)
        async with factory_setup() as session:
            rows = await IndexGenerationService(
                session, settings=settings, index=index
            ).list(collection=settings.qdrant_knowledge_collection)
            active = [row for row in rows if row.status == "active"]
            assert len(active) == 1
            assert index.aliases[settings.qdrant_knowledge_collection] == (
                active[0].physical_collection
            )
            # Simulated restart: a fresh session still resolves the committed
            # active generation and its physical collection.
            resolved = await IndexGenerationService(
                session, settings=settings, index=index
            ).active(settings.qdrant_knowledge_collection)
            assert resolved is not None
            assert resolved.id == active[0].id
    finally:
        await setup_engine.dispose()
        await engine_a.dispose()
        await engine_b.dispose()
        if os.path.exists(path):
            os.unlink(path)


async def test_alias_failure_rolls_sql_back_to_previous_generation(client, db) -> None:
    settings = _settings("alias")
    index = FakeQdrant()
    gen1 = await _complete_generation(db, settings=settings, index=index)
    gen2 = await _complete_generation(db, settings=settings, index=index)
    generations = IndexGenerationService(db, settings=settings, index=index)
    await generations.activate(gen1)
    await db.commit()

    index.fail_alias_switch = True
    with pytest.raises(ConflictError):
        await generations.activate(gen2)
    await db.rollback()

    active = await generations.active(settings.qdrant_knowledge_collection)
    assert active is not None and active.id == gen1
    failed_target = await generations.get(gen2)
    assert failed_target.status == "building"
    assert index.aliases[settings.qdrant_knowledge_collection] == (
        await generations.get(gen1)
    ).physical_collection

    index.fail_alias_switch = False
    activated = await generations.activate(gen2)
    await db.commit()
    assert activated.id == gen2


async def test_pending_incremental_write_blocks_activation(client, db) -> None:
    settings = _settings("pending")
    index = FakeQdrant()
    gen1 = await _complete_generation(db, settings=settings, index=index)
    gen2 = await _complete_generation(db, settings=settings, index=index)
    generations = IndexGenerationService(db, settings=settings, index=index)
    await generations.activate(gen1)
    await db.commit()

    await generations.mark_incremental_started(gen2)
    await db.commit()
    with pytest.raises(ConflictError):
        await generations.activate(gen2)
    await db.rollback()

    await generations.mark_incremental_finished(gen2, points=1)
    await db.commit()
    activated = await generations.activate(gen2)
    await db.commit()
    assert activated.id == gen2


async def test_failed_rebuild_marks_failed_and_previous_stays_active(client, db) -> None:
    settings = _settings("failure")
    index = FakeQdrant()
    gen1 = await _complete_generation(db, settings=settings, index=index)
    generations = IndexGenerationService(db, settings=settings, index=index)
    await generations.activate(gen1)
    await db.commit()

    _base, _document, chunk = await _seed_knowledge(
        db, owner_id="owner-1", content="failure rebuild"
    )
    row = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    await db.commit()
    # The seeded embedding record matches the new generation, so it would be
    # reused and the failing provider never called.  Remove it to exercise the
    # failure path this test is about.
    await db.execute(
        delete(EmbeddingRecord).where(EmbeddingRecord.chunk_id == chunk.id)
    )
    await db.commit()

    class FailingProvider(HashEmbeddingProvider):
        async def embed(self, texts):  # noqa: ANN001
            raise ValidationError("embedding service down")

    indexer = KnowledgeIndexer(
        db, settings=settings, index=index, embedding_provider=FailingProvider()
    )
    with pytest.raises(ValidationError):
        await indexer.rebuild(generation_id=row.id)

    refreshed = await generations.get(row.id)
    assert refreshed.status == "failed"
    with pytest.raises(ConflictError):
        await generations.activate(row.id)
    await db.rollback()

    active = await generations.active(settings.qdrant_knowledge_collection)
    assert active is not None and active.id == gen1


# ---------------------------------------------------------------------------
# Memory: switches and workspace/agent authorization come from SQL
# ---------------------------------------------------------------------------


async def _seed_memory(db, *, user_id: str, content: str, scope: str, **kwargs):
    row = UserMemory(
        id=new_id(),
        user_id=user_id,
        scope=scope,
        scope_key=scope_key_for(
            scope, kwargs.get("workspace_id"), kwargs.get("agent_id")
        ),
        agent_id=kwargs.get("agent_id"),
        workspace_id=kwargs.get("workspace_id"),
        content=content,
        kind="fact",
        fingerprint=fingerprint_for(content),
        confidence=0.9,
        importance=0.8,
    )
    db.add(row)
    await db.flush()
    return row


async def test_memory_scopes_respect_sql_switches_and_workspace_grants(client, db) -> None:
    settings = _settings("memory")
    user = _user("mem-user")
    other = _user("other-user")
    agent1 = "agent-1"
    agent2 = "agent-2"

    await _seed_memory(db, user_id=user.user_id, content="likes tea", scope="agent", agent_id=agent1)
    await _seed_memory(db, user_id=user.user_id, content="likes coffee", scope="agent", agent_id=agent2)
    await _seed_memory(db, user_id=user.user_id, content="name is Alice", scope="user")
    await _seed_memory(db, user_id=other.user_id, content="other secret", scope="user")
    root = FileRoot(
        id=new_id(),
        name=f"root-{new_id()}",
        owner_id=user.user_id,
        storage_path=f"roots/{new_id()}",
    )
    db.add(root)
    await db.flush()
    await _seed_memory(
        db,
        user_id=user.user_id,
        content="project Atlas",
        scope="workspace",
        workspace_id=root.id,
    )
    from app.modules.agent.models import Agent

    db.add(
        Agent(
            id=agent1,
            name=f"agent-{new_id()}",
            owner_id=user.user_id,
            draft_config={},
        )
    )
    await db.flush()
    db.add(UserMemorySettings(user_id=user.user_id, read_enabled=True))
    db.add(AgentFileRoot(agent_id=agent1, root_id=root.id, permission="read"))
    await db.commit()

    service = RetrievalService(db, settings=settings, index=None)
    agent_hits = await service.search_memories(
        user=user, agent_id=agent1, query="likes", limit=10
    )
    assert [hit.content for hit in agent_hits] == ["likes tea"]

    settings_row = await db.get(UserMemorySettings, user.user_id)
    settings_row.share_user = True
    settings_row.share_workspace = True
    await db.commit()

    expanded = await service.search_memories(
        user=user,
        agent_id=agent1,
        workspace_id=root.id,
        query="likes name project",
        limit=10,
    )
    contents = {hit.content for hit in expanded}
    assert "likes tea" in contents
    assert "name is Alice" in contents
    assert "project Atlas" in contents
    assert "other secret" not in contents
    assert "likes coffee" not in contents

    # Revoking the agent-root grant fails closed for workspace scope only.
    grants = list((await db.execute(__import__("sqlalchemy").select(AgentFileRoot))).scalars())
    for grant in grants:
        await db.delete(grant)
    await db.commit()
    without_grant = await service.search_memories(
        user=user,
        agent_id=agent1,
        workspace_id=root.id,
        query="project Atlas",
        limit=10,
    )
    assert "project Atlas" not in {hit.content for hit in without_grant}

    # SQL read switch dominates; callers cannot override it.
    settings_row.read_enabled = False
    await db.commit()
    assert (
        await service.search_memories(
            user=user, agent_id=agent1, query="likes", limit=10
        )
        == []
    )

# ---------------------------------------------------------------------------
# Persisted RAG roles: binding, env fallback, no secret leakage
# ---------------------------------------------------------------------------


async def test_embedding_role_binds_provider_and_never_leaks_secret(client, db) -> None:
    from app.core.security import encrypt_secret
    from app.modules.model.models import ModelConfig, ModelProvider
    from app.modules.model.rag_roles import RagRoleService
    from app.modules.retrieval.generations import IndexGenerationService
    from app.modules.retrieval.roles import resolve_embedding_binding

    settings = _settings("roles")
    provider = ModelProvider(
        id=new_id(),
        name=f"embed-provider-{new_id()}",
        provider_type="openai_compatible",
        base_url="http://secret-embedding-host:1234/v1",
        api_key_encrypted=encrypt_secret("super-secret-key"),
        enabled=True,
    )
    db.add(provider)
    await db.flush()
    config = ModelConfig(
        id=new_id(),
        name=f"embed-config-{new_id()}",
        provider_id=provider.id,
        model_name="bge-m3",
        enabled=True,
        extra={"embedding_dimensions": 8},
        capabilities={},
        roles=["embedding"],
    )
    db.add(config)
    await db.flush()
    await RagRoleService(db).set_role(
        "embedding", config_id=config.id, embedding_dimensions=8
    )

    binding = await resolve_embedding_binding(db, settings)
    assert binding.role_configured is True
    assert binding.model == "bge-m3"
    assert binding.dimension == 8
    identity = binding.identity()
    assert identity["config_id"] == config.id
    assert "secret-embedding-host" not in str(identity)
    assert "super-secret-key" not in str(identity)

    built = binding.build(settings)
    assert built.name == "bge-m3"
    assert built.dimension == 8

    row = await IndexGenerationService(db, settings=settings, index=FakeQdrant()).create(
        kind="knowledge",
        provider=binding.provider_name,
        model=binding.model,
        dimension=binding.dimension,
        index_version=binding.index_version,
        role_identity=identity,
    )
    await db.commit()
    stats_text = str(row.stats)
    assert "secret-embedding-host" not in stats_text
    assert "super-secret-key" not in stats_text
    assert row.stats["embedding_role"]["model"] == "bge-m3"


async def test_empty_embedding_role_falls_back_to_env_settings(client, db) -> None:
    from app.modules.model.rag_roles import RagRoleService
    from app.modules.retrieval.roles import resolve_embedding_binding

    await RagRoleService(db).reset("embedding")
    binding = await resolve_embedding_binding(db, _settings("envfallback"))
    assert binding.role_configured is False
    assert binding.provider_type == "env"
    assert binding.model == "hash-384"
    built = binding.build(_settings("envfallback"))
    assert isinstance(built, HashEmbeddingProvider)


async def test_optional_reranker_role_and_heuristic_fallback(client, db) -> None:
    from app.core.security import encrypt_secret
    from app.modules.model.models import ModelConfig, ModelProvider
    from app.modules.model.rag_roles import RagRoleService
    from app.modules.retrieval.roles import RoleReranker, resolve_reranker

    await RagRoleService(db).reset("reranker")
    base_settings = _settings("rerank")
    assert await resolve_reranker(db, base_settings) is None

    heuristic_settings = base_settings.model_copy(update={"knowledge_rerank": True})
    assert isinstance(await resolve_reranker(db, heuristic_settings), HeuristicReranker)

    provider = ModelProvider(
        id=new_id(),
        name=f"rerank-provider-{new_id()}",
        provider_type="openai_compatible",
        base_url="http://secret-rerank-host:9999/v1",
        api_key_encrypted=encrypt_secret("rerank-key"),
        enabled=True,
    )
    db.add(provider)
    await db.flush()
    config = ModelConfig(
        id=new_id(),
        name=f"rerank-config-{new_id()}",
        provider_id=provider.id,
        model_name="bge-reranker",
        enabled=True,
        extra={"rerank_endpoint": "/rerank"},
        capabilities={},
        roles=["reranker"],
    )
    db.add(config)
    await db.flush()
    await RagRoleService(db).set_role("reranker", config_id=config.id)
    reranker = await resolve_reranker(db, base_settings)
    assert isinstance(reranker, RoleReranker)
    assert reranker.api_key == "rerank-key"
    assert reranker.model == "bge-reranker"


async def test_reranker_selects_dialect_from_config_extra(client, db) -> None:
    import httpx

    from app.core.security import encrypt_secret
    from app.modules.model.models import ModelConfig, ModelProvider
    from app.modules.model.rag_roles import RagRoleService
    from app.modules.retrieval.roles import resolve_reranker

    provider = ModelProvider(
        id=new_id(),
        name=f"dashscope-provider-{new_id()}",
        provider_type="openai_compatible",
        base_url="https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        api_key_encrypted=encrypt_secret("dashscope-key"),
        enabled=True,
    )
    db.add(provider)
    await db.flush()
    native = ModelConfig(
        id=new_id(),
        name=f"dashscope-rerank-{new_id()}",
        provider_id=provider.id,
        model_name="qwen3.7-text-rerank",
        enabled=True,
        extra={"rerank_style": "dashscope"},
        capabilities={},
        roles=["reranker"],
    )
    db.add(native)
    await db.flush()
    await RagRoleService(db).set_role("reranker", config_id=native.id)

    reranker = await resolve_reranker(db, _settings("dashscope-rerank"))
    assert reranker is not None
    assert reranker.style == "dashscope"

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.9},
                        {"index": 0, "relevance_score": 0.2},
                    ]
                }
            },
        )

    reranker.transport = httpx.MockTransport(handler)
    chunks = [
        RetrievalChunk(
            chunk_id=chunk_id,
            document_id="doc",
            document_title="doc.txt",
            knowledge_base_id="kb",
            content=chunk_id,
        )
        for chunk_id in ("low", "high")
    ]
    ranked = await reranker.rerank("query", chunks, top_k=2)
    assert seen["url"] == (
        "https://ws-demo.cn-beijing.maas.aliyuncs.com"
        "/api/v1/services/rerank/text-rerank/text-rerank"
    )
    assert seen["body"] == {
        "model": "qwen3.7-text-rerank",
        "input": {"query": "query", "documents": ["low", "high"]},
        "parameters": {"top_n": 2, "return_documents": False},
    }
    assert [chunk.chunk_id for chunk in ranked] == ["high", "low"]
    assert ranked[0].score == pytest.approx(0.9)


# ---------------------------------------------------------------------------
# Config guard + durable index_rebuild handler
# ---------------------------------------------------------------------------


def test_production_rejects_hash_embeddings_unless_explicit() -> None:
    from app.core.config import Settings

    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            env="prod",
            secret_key="x" * 40,
            embedding_provider="hash",
            embedding_allow_hash_in_production=False,
        )
    allowed = Settings(
        _env_file=None,
        env="prod",
        secret_key="x" * 40,
        embedding_provider="hash",
        embedding_allow_hash_in_production=True,
    )
    assert allowed.embedding_allow_hash_in_production is True


def test_index_rebuild_job_handler_registers() -> None:
    from app.modules.jobs.handlers import registered_job_types
    from app.modules.retrieval.jobs import register_job_handlers

    registered = register_job_handlers()
    assert "index_rebuild" in registered
    assert "index_rebuild" in registered_job_types()


async def test_retrieval_admin_router_is_mountable(client, monkeypatch) -> None:
    """The ops router is self-contained; wiring is one include_router line."""

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.dependencies import require_superuser
    from app.infrastructure.database.session import get_db
    from app.modules.retrieval.router import router as retrieval_router

    app = FastAPI()
    app.include_router(retrieval_router, prefix="/api/v1")
    app.dependency_overrides[require_superuser] = lambda: _user(
        "admin", superuser=True
    )

    async def _db_override():
        async with get_session_factory()() as session:
            yield session

    app.dependency_overrides[get_db] = _db_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        generations = await http.get("/api/v1/admin/retrieval/generations")
        assert generations.status_code == 200
        assert isinstance(generations.json(), list)
        status = await http.get("/api/v1/admin/retrieval/status?probe=false")
        assert status.status_code == 200
        assert "generations" in status.json()


async def test_retrieval_metrics_are_recorded_best_effort(client, db) -> None:
    settings = _settings("metrics").model_copy(
        update={"retrieval_metrics_enabled": True}
    )
    base, _, _ = await _seed_knowledge(
        db, owner_id="metrics-user", content="metrics probe content"
    )
    service = RetrievalService(
        db, settings=settings, index=None, embedding_provider=HashEmbeddingProvider()
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="metrics probe",
        user=_user("metrics-user"),
    )
    assert outcome.chunks
    summary = await service.metrics_summary(minutes=60)
    assert any(group["kind"] == "knowledge" for group in summary["groups"])


async def test_ops_rebuild_enqueues_and_waits_on_persistent_job(client, db) -> None:
    from datetime import UTC, datetime

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.dependencies import require_superuser
    from app.core.ids import new_id
    from app.infrastructure.database.session import get_db
    from app.modules.jobs.models import Job
    from app.modules.jobs.outbox import build_job_key
    from app.modules.retrieval.models import IndexGeneration
    from app.modules.retrieval.router import router as retrieval_router

    row = IndexGeneration(
        id=new_id(),
        collection="ops_rebuild_kb",
        generation="gops",
        physical_collection="ops_rebuild_kb__gops",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
        status="building",
        stats={"kind": "knowledge", "build_complete": False},
    )
    db.add(row)
    await db.commit()
    key = build_job_key(
        "index_rebuild",
        row.id,
        f"g{row.generation}",
        f"s{int(row.updated_at.timestamp()) if row.updated_at else 0}",
    )
    existing = Job(
        id=new_id(),
        user_id="admin",
        job_type="index_rebuild",
        resource_id=row.id,
        status="succeeded",
        payload={"kind": "knowledge", "generation_id": row.id},
        result={"kind": "knowledge", "generation_id": row.id, "stats": {"points": 3}},
        idempotency_key=key,
        available_at=datetime.now(UTC),
    )
    db.add(existing)
    await db.commit()

    app = FastAPI()
    app.include_router(retrieval_router, prefix="/api/v1")
    app.dependency_overrides[require_superuser] = lambda: _user(
        "admin", superuser=True
    )

    async def _db_override():
        async with get_session_factory()() as session:
            yield session

    app.dependency_overrides[get_db] = _db_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        queued = await http.post(
            f"/api/v1/admin/retrieval/generations/{row.id}/rebuild"
        )
        assert queued.status_code == 200, queued.text
        payload = queued.json()
        assert payload["job_id"] == existing.id
        assert payload["status"] == "succeeded"

        waited = await http.post(
            f"/api/v1/admin/retrieval/generations/{row.id}/rebuild?wait=true"
        )
        assert waited.status_code == 200, waited.text
        body = waited.json()
        assert body["job_id"] == existing.id
        assert body["status"] == "succeeded"
        assert body["result"]["stats"]["points"] == 3


async def test_model_switch_generation_reembeds_source_not_old_records(client, db) -> None:
    settings = _settings("reembed", knowledge_relevance_threshold=0.0)
    index = FakeQdrant()
    base, document, chunk = await _seed_knowledge(
        db, owner_id="reembed-user", content="source text for re-embedding"
    )
    assert chunk is not None

    class EightDimProvider:
        name = "other-model"
        dimension = 8
        index_version = "1"
        semantic = True

        async def embed(self, texts):
            return [[0.125] * 8 for _ in texts]

        async def health(self):
            return {"ok": True, "provider": "test", "semantic": True}

    generations = IndexGenerationService(db, settings=settings, index=index)
    old = await generations.create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    await db.commit()
    new = await generations.create(
        kind="knowledge",
        provider="other",
        model="other-model",
        dimension=8,
        index_version="1",
    )
    await db.commit()

    indexer = KnowledgeIndexer(
        db, settings=settings, index=index, embedding_provider=EightDimProvider()
    )
    stats = await indexer.rebuild(
        generation_id=new.id, document_ids=[document.id]
    )
    assert stats["build_complete"] is True
    stored = next(iter(index.collections[new.physical_collection].values()))
    assert len(stored["vector"]) == 8
    assert stored["vector"] == [0.125] * 8  # source re-embedded with the new model
    assert stored["payload"]["content_version"] == 1

    await generations.activate(new.id)
    await db.commit()
    service = RetrievalService(
        db, settings=settings, index=index, embedding_provider=EightDimProvider()
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="source text",
        user=_user("reembed-user"),
    )
    assert outcome.chunks
    assert outcome.chunks[0].metadata["retrieval_source"] == "vector"
    assert outcome.diagnostics.generation == new.generation
    assert old.id != new.id


async def test_admin_retrieval_route_is_registered_on_app(client, admin) -> None:
    response = await client.get(
        "/api/v1/admin/retrieval/status?probe=false", headers=admin
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "generations" in body
    assert "config" in body
