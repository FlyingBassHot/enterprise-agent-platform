from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.modules.jobs.handlers import JobContext
from app.modules.knowledge.document_jobs import handle_index_delete
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    EmbeddingRecord,
    KnowledgeBase,
)
from app.modules.retrieval.models import IndexGeneration
from app.modules.retrieval.qdrant import VectorPoint
from tests.test_retrieval import FakeQdrant


async def _active_generation(db: AsyncSession) -> IndexGeneration:
    settings = get_settings()
    generation = f"g{uuid4().hex[:12]}"
    row = IndexGeneration(
        id=new_id(),
        collection=settings.qdrant_knowledge_collection,
        generation=generation,
        physical_collection=f"{settings.qdrant_knowledge_collection}__{generation}",
        provider="hash",
        model="hash-384",
        dimension=384,
        index_version="1",
        status="active",
        stats={
            "build_complete": True,
            "expected_points": 1,
            "indexed_points": 1,
            "pending_writes": 0,
        },
    )
    db.add(row)
    await db.commit()
    return row


async def _seed_document(
    db: AsyncSession, *, versions: tuple[int, ...] = (1,), owner_id: str = "owner-delete"
) -> str:
    base = KnowledgeBase(
        id=new_id(),
        name=f"kb-{uuid4().hex[:8]}",
        owner_id=owner_id,
        tenant_id="default",
        access_scope="private",
        status="active",
        embedding_model="hash-384",
        index_version="1",
        chunk_size=120,
        chunk_overlap=20,
    )
    db.add(base)
    await db.flush()
    document = Document(
        id=new_id(),
        knowledge_base_id=base.id,
        owner_id=owner_id,
        tenant_id="default",
        filename="delete.txt",
        content_type="text/plain",
        size=10,
        storage_key="",
        status="ready",
        version=max(versions),
        error="",
        doc_metadata={},
        access_scope="private",
    )
    db.add(document)
    await db.flush()
    for version in versions:
        chunk = DocumentChunk(
            id=new_id(),
            document_id=document.id,
            knowledge_base_id=base.id,
            version=version,
            chunk_index=0,
            content=f"chunk version {version}",
            char_count=18,
            chunk_metadata={},
        )
        db.add(chunk)
        await db.flush()
        db.add(
            EmbeddingRecord(
                id=new_id(),
                chunk_id=chunk.id,
                model="hash-384",
                dim=384,
                index_version="1",
                vector=[0.1] * 384,
            )
        )
    await db.commit()
    return document.id


def _points(document_id: str, versions: tuple[int, ...]) -> list[VectorPoint]:
    return [
        VectorPoint(
            id=str(uuid4()),
            vector=[0.1] * 384,
            payload={
                "kind": "knowledge",
                "document_id": document_id,
                "chunk_id": new_id(),
                "content_version": version,
                "index_version": "1",
                "generation": "gtest",
            },
        )
        for version in versions
    ]


def _ctx(document_id: str, *, version: int | None = None) -> JobContext:
    payload: dict[str, object] = {"document_id": document_id}
    if version is not None:
        payload["version"] = version
    return JobContext(
        job_id="job-index-delete",
        user_id="owner-delete",
        job_type="index_delete",
        resource_id=document_id,
        payload=payload,
        attempt=1,
        max_attempts=3,
        worker_id="test-worker",
        lease_token="lease-1",
        session_factory=get_session_factory(),
    )


def _points_for(fake: FakeQdrant, collection: str, document_id: str) -> list[dict]:
    return [
        stored
        for stored in fake.collections.get(collection, {}).values()
        if stored["payload"].get("document_id") == document_id
    ]


async def _chunk_count(db: AsyncSession, document_id: str) -> int:
    return int(
        await db.scalar(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.document_id == document_id
            )
        )
        or 0
    )


async def _embedding_count(db: AsyncSession, document_id: str) -> int:
    return int(
        await db.scalar(
            select(func.count(EmbeddingRecord.id))
            .join(DocumentChunk, DocumentChunk.id == EmbeddingRecord.chunk_id)
            .where(DocumentChunk.document_id == document_id)
        )
        or 0
    )


async def test_delete_document_removes_all_qdrant_points_and_is_idempotent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    generation = await _active_generation(db)
    physical = generation.physical_collection
    document_id = await _seed_document(db, versions=(1, 2))
    other_id = await _seed_document(db, versions=(1,))
    fake = FakeQdrant()
    await fake.upsert(physical, _points(document_id, (1, 2)))
    await fake.upsert(physical, _points(other_id, (1,)))
    monkeypatch.setattr(
        "app.modules.retrieval.indexer.build_qdrant_client", lambda settings: fake
    )

    result = await handle_index_delete(_ctx(document_id))

    assert result["status"] == "deleted"
    assert result["deleted_chunks"] == 2
    assert result["qdrant"]["collection"] == physical
    db.expire_all()
    assert await _chunk_count(db, document_id) == 0
    assert await _embedding_count(db, document_id) == 0
    assert _points_for(fake, physical, document_id) == []
    assert len(_points_for(fake, physical, other_id)) == 1

    again = await handle_index_delete(_ctx(document_id))
    assert again["status"] == "deleted"
    assert again["deleted_chunks"] == 0
    assert _points_for(fake, physical, document_id) == []


async def test_delete_document_with_version_keeps_other_versions(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    generation = await _active_generation(db)
    physical = generation.physical_collection
    document_id = await _seed_document(db, versions=(2, 3))
    fake = FakeQdrant()
    await fake.upsert(physical, _points(document_id, (2, 3)))
    monkeypatch.setattr(
        "app.modules.retrieval.indexer.build_qdrant_client", lambda settings: fake
    )

    result = await handle_index_delete(_ctx(document_id, version=2))

    assert result["status"] == "deleted"
    assert result["deleted_chunks"] == 1
    db.expire_all()
    versions = sorted(
        (
            await db.scalars(
                select(DocumentChunk.version).where(
                    DocumentChunk.document_id == document_id
                )
            )
        ).all()
    )
    assert versions == [3]
    remaining = _points_for(fake, physical, document_id)
    assert [point["payload"]["content_version"] for point in remaining] == [3]


async def test_delete_without_active_generation_skips_qdrant_but_clears_sql(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    collection = f"{settings.qdrant_knowledge_collection}__orphan"
    document_id = await _seed_document(db, versions=(1,))
    fake = FakeQdrant()
    await fake.upsert(collection, _points(document_id, (1,)))
    monkeypatch.setattr(
        "app.modules.retrieval.indexer.build_qdrant_client", lambda settings: fake
    )

    result = await handle_index_delete(_ctx(document_id))

    assert result["status"] == "skipped"
    assert result["reason"] == "no_active_generation"
    assert result["deleted_chunks"] == 1
    db.expire_all()
    assert await _chunk_count(db, document_id) == 0
    assert len(_points_for(fake, collection, document_id)) == 1


async def test_delete_without_qdrant_skips_and_keeps_job_successful(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = await _seed_document(db, versions=(1,))
    monkeypatch.setattr(
        "app.modules.retrieval.indexer.build_qdrant_client", lambda settings: None
    )

    result = await handle_index_delete(_ctx(document_id))

    assert result["status"] == "skipped"
    assert result["reason"] == "qdrant_not_configured"
    assert result["deleted_chunks"] == 1
    db.expire_all()
    assert await _chunk_count(db, document_id) == 0
