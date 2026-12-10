"""Memory index status synchronization with the Qdrant generation rebuild."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ValidationError
from app.infrastructure.database.session import get_session_factory, init_db
from app.modules.jobs.models import Job
from app.modules.knowledge.embeddings import HashEmbeddingProvider
from app.modules.memory.models import UserMemory, fingerprint_for
from app.modules.retrieval.generations import IndexGenerationService
from app.modules.retrieval.indexer import MemoryIndexer
from app.modules.retrieval.jobs import enqueue_memory_index_rebuild
from app.modules.retrieval.qdrant import QdrantUnavailable, VectorPoint
from tests.test_retrieval import FakeQdrant


def _settings(**overrides: Any):
    values = {"qdrant_batch_size": 64}
    values.update(overrides)
    return get_settings().model_copy(update=values)


class FlakyQdrant(FakeQdrant):
    """Fail one point batch so a retry can be observed."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_memory_id: str | None = None

    async def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        if self.fail_memory_id and any(
            point.payload.get("memory_id") == self.fail_memory_id for point in points
        ):
            raise QdrantUnavailable("injected memory upsert failure")
        await super().upsert(collection, points)


class MutatingProvider(HashEmbeddingProvider):
    """Run a concurrent write between the SQL read and the index write."""

    def __init__(self, mutate: Callable[[], Awaitable[None]]) -> None:
        super().__init__(dimension=384)
        self._mutate = mutate

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = await super().embed(texts)
        await self._mutate()
        return vectors


async def _seed_memory(
    db: AsyncSession,
    *,
    user_id: str = "memory-index-user",
    content: str,
    status: str = "active",
    index_status: str = "pending",
    agent_id: str = "agent-index",
    content_version: int = 1,
    revision: int = 1,
) -> UserMemory:
    row = UserMemory(
        user_id=user_id,
        agent_id=agent_id,
        scope="agent",
        scope_key=f"agent:{agent_id}",
        status=status,
        kind="fact",
        content=content,
        fingerprint=fingerprint_for(content),
        content_version=content_version,
        revision=revision,
        index_status=index_status,
    )
    db.add(row)
    await db.commit()
    return row


async def _generation(db: AsyncSession, index: FakeQdrant, *, status: str = "building"):
    generations = IndexGenerationService(db, settings=_settings(), index=index)
    row = await generations.create(
        kind="memory",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    row.status = status
    await db.commit()
    return row


def _indexer(
    db: AsyncSession,
    index: FakeQdrant,
    *,
    settings: Any = None,
    provider: Any = None,
) -> MemoryIndexer:
    return MemoryIndexer(
        db,
        settings=settings or _settings(),
        index=index,
        embedding_provider=provider or HashEmbeddingProvider(dimension=384),
    )


async def _index_status(db: AsyncSession, memory_id: str) -> tuple[str, str, int]:
    row = await db.get(UserMemory, memory_id, populate_existing=True)
    assert row is not None
    return row.status, row.index_status, int(row.content_version)


async def test_rebuild_marks_active_rows_indexed_and_is_idempotent(
    db: AsyncSession,
) -> None:
    await init_db()
    fake = FakeQdrant()
    first = await _seed_memory(db, content="first durable fact")
    second = await _seed_memory(db, content="second durable fact")
    conflicted = await _seed_memory(
        db, content="conflicting durable fact", status="conflicted"
    )
    generation = await _generation(db, fake)
    indexer = _indexer(db, fake)

    stats = await indexer.rebuild(generation_id=generation.id)
    assert stats["build_complete"] is True
    assert stats["points"] == 2
    assert await fake.count(generation.physical_collection) == 2
    for memory in (first, second):
        assert await _index_status(db, memory.id) == ("active", "indexed", 1)
    # Conflicted rows are neither indexed nor activated.
    assert await _index_status(db, conflicted.id) == ("conflicted", "pending", 1)
    assert all(
        point["payload"].get("memory_id") != conflicted.id
        for point in fake.collections[generation.physical_collection].values()
    )

    # Re-entrant second pass: same versioned point ids, no duplicate points.
    again = await indexer.rebuild(generation_id=generation.id)
    assert again["build_complete"] is True
    assert again["points"] == 2
    assert await fake.count(generation.physical_collection) == 2
    for memory in (first, second):
        assert await _index_status(db, memory.id) == ("active", "indexed", 1)


async def test_failed_batch_keeps_rows_pending_and_retry_indexes_them(
    db: AsyncSession,
) -> None:
    await init_db()
    fake = FlakyQdrant()
    first = await _seed_memory(db, content="retry alpha")
    second = await _seed_memory(db, content="retry beta")
    generation = await _generation(db, fake)
    indexer = _indexer(
        db, fake, settings=_settings(qdrant_batch_size=1)
    )

    fake.fail_memory_id = second.id
    with pytest.raises(QdrantUnavailable):
        await indexer.index_memories(
            [first.id, second.id], generation_id=generation.id
        )
    # The SQLite transition only runs after every write succeeds.
    assert await _index_status(db, first.id) == ("active", "pending", 1)
    assert await _index_status(db, second.id) == ("active", "pending", 1)
    assert await fake.count(generation.physical_collection) <= 1

    fake.fail_memory_id = None
    await indexer.index_memories([first.id, second.id], generation_id=generation.id)
    await db.commit()
    assert await _index_status(db, first.id) == ("active", "indexed", 1)
    assert await _index_status(db, second.id) == ("active", "indexed", 1)
    assert await fake.count(generation.physical_collection) == 2


async def test_concurrent_version_change_keeps_pending_and_retry_recovers(
    db: AsyncSession,
) -> None:
    await init_db()
    fake = FakeQdrant()
    memory = await _seed_memory(db, content="stale version fact")
    generation = await _generation(db, fake)

    async def bump_version() -> None:
        async with get_session_factory()() as other:
            live = await other.get(UserMemory, memory.id)
            assert live is not None
            live.content = "newer version fact"
            live.fingerprint = fingerprint_for(live.content)
            live.content_version = 2
            live.revision = 2
            live.index_status = "pending"
            await other.commit()

    indexer = _indexer(
        db, fake, provider=MutatingProvider(bump_version)
    )
    await indexer.index_memories([memory.id], generation_id=generation.id)
    await db.commit()
    # The point was written for v1, but the fence refused to mark the new row.
    assert await _index_status(db, memory.id) == ("active", "pending", 2)

    retry = _indexer(db, fake)
    await retry.index_memories([memory.id], generation_id=generation.id)
    await db.commit()
    assert await _index_status(db, memory.id) == ("active", "indexed", 2)
    points = list(fake.collections[generation.physical_collection].values())
    assert len(points) == 1
    assert points[0]["payload"]["content_version"] == 2

    # Deletion tombstones the row and removes every derived point.
    live = await db.get(UserMemory, memory.id)
    assert live is not None
    live.status = "deleted"
    live.index_status = "deleted"
    live.content = ""
    live.content_version = 3
    live.revision = 3
    await db.commit()
    assert await retry.delete_memory(memory.id, generation_id=generation.id) is True
    assert await fake.count(generation.physical_collection) == 0
    assert await _index_status(db, memory.id) == ("deleted", "deleted", 3)
    # A late index job cannot resurrect a deleted row.
    skipped = await retry.index_memories([memory.id], generation_id=generation.id)
    assert skipped == {"memories": 0, "points": 0}


async def test_active_generation_backfill_failure_does_not_fail_generation(
    db: AsyncSession,
) -> None:
    await init_db()
    fake = FakeQdrant()
    memory = await _seed_memory(db, content="live generation fact")
    generation = await _generation(db, fake, status="active")
    memory_id = memory.id
    generation_id = generation.id
    indexer = _indexer(db, fake)

    fake.fail_upsert = True
    with pytest.raises(QdrantUnavailable):
        await indexer.rebuild(generation_id=generation_id)
    await db.refresh(generation)
    assert generation.status == "active"
    assert await _index_status(db, memory_id) == ("active", "pending", 1)

    fake.fail_upsert = False
    stats = await indexer.rebuild(generation_id=generation_id)
    await db.refresh(generation)
    assert generation.status == "active"
    assert stats["build_complete"] is True
    assert await _index_status(db, memory_id) == ("active", "indexed", 1)


async def test_backfill_enqueue_reuses_inflight_and_repeats_after_success(
    db: AsyncSession,
) -> None:
    await init_db()
    with pytest.raises(ValidationError):
        await enqueue_memory_index_rebuild(db)

    fake = FakeQdrant()
    generation = await _generation(db, fake, status="active")
    first = await enqueue_memory_index_rebuild(db)
    await db.commit()
    second = await enqueue_memory_index_rebuild(db)
    await db.commit()
    assert first.id == second.id
    assert first.payload == {"kind": "memory", "generation_id": generation.id}

    live = await db.get(Job, first.id)
    assert live is not None
    live.status = "succeeded"
    await db.commit()
    third = await enqueue_memory_index_rebuild(db)
    await db.commit()
    assert third.id != first.id
    assert third.payload["generation_id"] == generation.id

    knowledge = await IndexGenerationService(
        db, settings=_settings(), index=fake
    ).create(
        kind="knowledge",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
    )
    await db.commit()
    with pytest.raises(ValidationError):
        await enqueue_memory_index_rebuild(db, generation_id=knowledge.id)
