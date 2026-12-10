from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ValidationError
from app.core.logging import get_logger
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.knowledge.models import Document, DocumentChunk, EmbeddingRecord
from app.modules.memory.models import UserMemory
from app.modules.retrieval.generations import IndexGenerationService
from app.modules.retrieval.models import IndexGeneration
from app.modules.retrieval.qdrant import QdrantHttpClient, VectorPoint, build_qdrant_client
from app.modules.retrieval.roles import resolve_embedding_binding

logger = get_logger(__name__)

_POINT_NAMESPACE = uuid.UUID("6f1c2f6e-5a2b-4c75-9d7e-3f7c1a2b4c5d")


def knowledge_point_id(generation: str, chunk_id: str, version: int) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"knowledge:{generation}:{chunk_id}:v{version}"))


def memory_point_id(generation: str, memory_id: str, version: int) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"memory:{generation}:{memory_id}:v{version}"))


def _chunks(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    step = max(1, int(size))
    for start in range(0, len(values), step):
        yield values[start : start + step]


class KnowledgeIndexer:
    """Synchronise SQL knowledge chunks into one generation's Qdrant collection."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        index: QdrantHttpClient | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.index = index if index is not None else build_qdrant_client(self.settings)
        self._embedding_provider = embedding_provider
        self.generations = IndexGenerationService(
            db, settings=self.settings, index=self.index
        )

    async def _embeddings(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            binding = await resolve_embedding_binding(self.db, self.settings)
            self._embedding_provider = binding.build(self.settings)
        return self._embedding_provider

    def _require_index(self) -> QdrantHttpClient:
        if self.index is None:
            raise ValidationError("Qdrant is not configured (APP_QDRANT_URL is empty)")
        return self.index

    async def _check_provider(self, generation: IndexGeneration) -> EmbeddingProvider:
        provider = await self._embeddings()
        if generation.dimension and provider.dimension != generation.dimension:
            raise ValidationError(
                "Embedding dimension differs from the target index generation "
                f"({provider.dimension} != {generation.dimension}); create a new generation",
                details={"generation": generation.generation},
            )
        if generation.model and provider.name != generation.model:
            raise ValidationError(
                "Embedding model differs from the target index generation "
                f"({provider.name} != {generation.model}); create a new generation",
                details={"generation": generation.generation},
            )
        return provider

    async def index_documents(
        self, document_ids: Sequence[str], *, generation_id: str
    ) -> dict[str, Any]:
        index = self._require_index()
        generation = await self.generations.get(generation_id)
        provider = await self._check_provider(generation)
        ids = [str(item) for item in document_ids if item]
        if not ids:
            return {"documents": 0, "chunks": 0, "points": 0}
        incremental = bool((generation.stats or {}).get("build_complete"))
        if incremental:
            # Activation must wait for in-flight incremental writes; a failed
            # write leaves pending_writes > 0 until retried.
            await self.generations.mark_incremental_started(generation.id)
            await self.db.commit()
        rows = list(
            (
                await self.db.execute(
                    select(DocumentChunk, Document, EmbeddingRecord)
                    .join(Document, Document.id == DocumentChunk.document_id)
                    .outerjoin(EmbeddingRecord, EmbeddingRecord.chunk_id == DocumentChunk.id)
                    .where(
                        DocumentChunk.document_id.in_(ids),
                        DocumentChunk.version == Document.version,
                        Document.status == "ready",
                    )
                    .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
                )
            ).all()
        )
        if not rows:
            return {"documents": 0, "chunks": 0, "points": 0}

        need_embedding = [
            chunk.content
            for chunk, _document, record in rows
            if not self._record_matches(record, generation)
        ]
        fresh_vectors = (
            await provider.embed(need_embedding) if need_embedding else []
        )
        vector_iter = iter(fresh_vectors)
        points: list[VectorPoint] = []
        per_document: dict[str, int] = {}
        versions: dict[str, int] = {}
        for chunk, document, record in rows:
            if self._record_matches(record, generation):
                vector = list(record.vector or [])
            else:
                vector = next(vector_iter)
            if not vector:
                continue
            payload = self._payload(chunk, document, generation)
            points.append(
                VectorPoint(
                    id=knowledge_point_id(
                        generation.generation, chunk.id, int(chunk.version)
                    ),
                    vector=vector,
                    payload=payload,
                )
            )
            per_document[document.id] = per_document.get(document.id, 0) + 1
            versions[document.id] = int(chunk.version)

        try:
            for batch in _chunks(points, self.settings.qdrant_batch_size):
                await index.upsert(generation.physical_collection, batch)
            for document_id, version in versions.items():
                await index.delete_points(
                    generation.physical_collection,
                    {
                        "must": [
                            {"key": "document_id", "match": {"value": document_id}}
                        ],
                        "must_not": [
                            {"key": "content_version", "match": {"value": version}}
                        ],
                    },
                )
        except Exception:
            if incremental:
                await self.generations.mark_incremental_finished(
                    generation.id, points=0, failed=True
                )
                await self.db.commit()
            raise
        stats = {
            "documents": len(per_document),
            "chunks": len(points),
            "points": len(points),
        }
        if incremental:
            actual = await index.count(generation.physical_collection)
            await self.generations.mark_incremental_finished(
                generation.id, points=actual
            )
            await self.db.commit()
        logger.info(
            "knowledge points indexed",
            extra={
                "event": "index_write",
                "collection": generation.collection,
                "generation": generation.generation,
                **stats,
            },
        )
        return stats

    @staticmethod
    def _record_matches(
        record: EmbeddingRecord | None, generation: IndexGeneration
    ) -> bool:
        return bool(
            record is not None
            and record.vector
            and record.model == generation.model
            and record.dim == generation.dimension
            and record.index_version == generation.index_version
        )

    @staticmethod
    def _payload(
        chunk: DocumentChunk, document: Document, generation: IndexGeneration
    ) -> dict[str, Any]:
        metadata = chunk.chunk_metadata or {}
        payload: dict[str, Any] = {
            "kind": "knowledge",
            "scope": "knowledge",
            "user_id": document.owner_id,
            "knowledge_base_id": chunk.knowledge_base_id,
            "document_id": chunk.document_id,
            "chunk_id": chunk.id,
            "document_title": document.filename,
            "content_version": int(chunk.version),
            "index_version": generation.index_version,
            "generation": generation.generation,
            "chunk_index": int(chunk.chunk_index),
            "status": "ready",
        }
        section = metadata.get("section_title") or metadata.get("section")
        if isinstance(section, str) and section:
            payload["section"] = section
        page = metadata.get("page")
        if isinstance(page, int):
            payload["page"] = page
        return payload

    async def _expected_counts(
        self, *, document_ids: Sequence[str] | None
    ) -> tuple[int, int]:
        document_stmt = select(func.count(Document.id)).where(
            Document.status == "ready"
        )
        chunk_stmt = (
            select(func.count(DocumentChunk.id))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.version == Document.version,
                Document.status == "ready",
            )
        )
        if document_ids:
            document_stmt = document_stmt.where(Document.id.in_(list(document_ids)))
            chunk_stmt = chunk_stmt.where(Document.id.in_(list(document_ids)))
        documents = int(await self.db.scalar(document_stmt) or 0)
        chunks = int(await self.db.scalar(chunk_stmt) or 0)
        return documents, chunks

    async def rebuild(
        self,
        *,
        generation_id: str,
        document_ids: Sequence[str] | None = None,
        cancel_check: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        generation = await self.generations.get(generation_id)
        try:
            if document_ids:
                ids = [str(item) for item in document_ids if item]
            else:
                ids = list(
                    (
                        await self.db.scalars(
                            select(Document.id).where(Document.status == "ready")
                        )
                    ).all()
                )
            expected_documents, expected_points = await self._expected_counts(
                document_ids=ids
            )
            total: dict[str, Any] = {"documents": 0, "chunks": 0, "points": 0}
            for batch in _chunks(ids, 32):
                if cancel_check is not None:
                    cancel_check()
                stats = await self.index_documents(batch, generation_id=generation_id)
                for key in total:
                    total[key] += int(stats.get(key, 0))
                await self.generations.set_stats(
                    generation_id=generation.id,
                    stats={**total, "status": "indexing"},
                )
                await self.db.commit()
            complete = (
                total["documents"] == expected_documents
                and total["points"] == expected_points
            )
            result = {
                **total,
                "expected_documents": expected_documents,
                "expected_points": expected_points,
                "status": "complete" if complete else "incomplete",
                "build_complete": complete,
                "points": total["points"],
                "indexed_points": total["points"],
                "indexed_documents": total["documents"],
                "indexed_chunks": total["points"],
                "completed_at": datetime.now(UTC).isoformat(),
            }
            await self.generations.set_stats(generation_id=generation.id, stats=result)
            await self.db.commit()
            if not complete:
                raise ValidationError(
                    "Full index build is incomplete; activation is blocked "
                    f"(documents {total['documents']}/{expected_documents}, "
                    f"points {total['points']}/{expected_points})"
                )
            return result
        except Exception as exc:
            await self.db.rollback()
            if type(exc).__name__ == "JobCancelled":
                # Cooperative cancellation must not mark a valid building
                # generation as failed; the job row is already terminal.
                raise
            await self.generations.fail(generation_id, f"{type(exc).__name__}: {exc}")
            await self.db.commit()
            raise

    async def delete_document_points(
        self,
        document_id: str,
        *,
        version: int | None = None,
        generation_id: str | None = None,
    ) -> dict[str, Any]:
        """Delete one document's points, optionally scoped to a content version.

        The filter always pins ``document_id``; ``content_version`` is added only
        for a single-version delete. A missing document id, an unconfigured
        Qdrant client or no active knowledge generation is reported as
        ``skipped`` instead of raised, so the job can still remove SQL rows.
        """

        if not document_id:
            return {
                "status": "skipped",
                "reason": "missing_document_id",
                "deleted": False,
            }
        if self.index is None:
            return {
                "status": "skipped",
                "reason": "qdrant_not_configured",
                "deleted": False,
            }
        generation = (
            await self.generations.get(generation_id)
            if generation_id
            else await self.generations.active_for_kind("knowledge")
        )
        if generation is None:
            return {
                "status": "skipped",
                "reason": "no_active_generation",
                "deleted": False,
            }
        must: list[dict[str, Any]] = [
            {"key": "document_id", "match": {"value": document_id}}
        ]
        if version is not None:
            must.append({"key": "content_version", "match": {"value": int(version)}})
        await self.index.delete_points(
            generation.physical_collection, {"must": must}
        )
        logger.info(
            "knowledge points deleted",
            extra={
                "event": "index_delete",
                "collection": generation.collection,
                "generation": generation.generation,
                "document_id": document_id,
                "content_version": version,
            },
        )
        return {
            "status": "deleted",
            "deleted": True,
            "document_id": document_id,
            "version": version,
            "collection": generation.physical_collection,
            "generation": generation.generation,
        }

    async def delete_document(
        self, document_id: str, *, generation_id: str | None = None
    ) -> bool:
        result = await self.delete_document_points(
            document_id, generation_id=generation_id
        )
        return bool(result.get("deleted"))


class MemoryIndexer:
    """Synchronise active long-term memories into the memory generation."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        index: QdrantHttpClient | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.index = index if index is not None else build_qdrant_client(self.settings)
        self._embedding_provider = embedding_provider
        self.generations = IndexGenerationService(
            db, settings=self.settings, index=self.index
        )

    async def _embeddings(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            binding = await resolve_embedding_binding(self.db, self.settings)
            self._embedding_provider = binding.build(self.settings)
        return self._embedding_provider

    def _require_index(self) -> QdrantHttpClient:
        if self.index is None:
            raise ValidationError("Qdrant is not configured (APP_QDRANT_URL is empty)")
        return self.index

    async def index_memories(
        self,
        memory_ids: Sequence[str],
        *,
        generation_id: str,
    ) -> dict[str, Any]:
        index = self._require_index()
        generation = await self.generations.get(generation_id)
        provider = await self._embeddings()
        if generation.dimension and provider.dimension != generation.dimension:
            raise ValidationError(
                "Embedding dimension differs from the target memory index generation"
            )
        if generation.model and provider.name != generation.model:
            raise ValidationError(
                "Embedding model differs from the target memory index generation"
            )
        if generation.index_version and provider.index_version != generation.index_version:
            raise ValidationError(
                "Embedding index version differs from the target memory index generation"
            )
        ids = [str(item) for item in memory_ids if item]
        if not ids:
            return {"memories": 0, "points": 0}
        incremental = bool((generation.stats or {}).get("build_complete"))
        if incremental:
            await self.generations.mark_incremental_started(generation.id)
            await self.db.commit()
        rows = list(
            (
                await self.db.scalars(
                    select(UserMemory).where(
                        UserMemory.id.in_(ids), UserMemory.status == "active"
                    )
                )
            ).all()
        )
        if not rows:
            return {"memories": 0, "points": 0}
        vectors = await provider.embed([row.content for row in rows])
        points: list[VectorPoint] = []
        written: list[UserMemory] = []
        for row, vector in zip(rows, vectors, strict=True):
            if not vector:
                continue
            points.append(
                VectorPoint(
                    id=memory_point_id(
                        generation.generation, row.id, int(row.content_version)
                    ),
                    vector=vector,
                    payload=self._payload(row, generation),
                )
            )
            written.append(row)
        try:
            for batch in _chunks(points, self.settings.qdrant_batch_size):
                await index.upsert(generation.physical_collection, batch)
            for row in rows:
                await index.delete_points(
                    generation.physical_collection,
                    {
                        "must": [{"key": "memory_id", "match": {"value": row.id}}],
                        "must_not": [
                            {
                                "key": "content_version",
                                "match": {"value": int(row.content_version)},
                            }
                        ],
                    },
                )
        except Exception:
            if incremental:
                await self.generations.mark_incremental_finished(
                    generation.id, points=0, failed=True
                )
                await self.db.commit()
            raise
        if written:
            # Single authoritative pending -> indexed transition: it runs only
            # after every point upsert/delete succeeded, and the fence keeps a
            # concurrent edit (new content_version/revision) or a delete
            # (status != active) pending. Conflicted rows are never selected or
            # matched here. Callers commit with the generation stats.
            await self.db.execute(
                update(UserMemory)
                .where(
                    UserMemory.status == "active",
                    tuple_(
                        UserMemory.id,
                        UserMemory.content_version,
                        UserMemory.revision,
                    ).in_(
                        [
                            (
                                row.id,
                                int(row.content_version or 1),
                                int(row.revision or 1),
                            )
                            for row in written
                        ]
                    ),
                )
                .values(index_status="indexed")
                .execution_options(synchronize_session=False)
            )
            await self.db.flush()
        if incremental:
            actual = await index.count(generation.physical_collection)
            await self.generations.mark_incremental_finished(
                generation.id, points=actual
            )
            await self.db.commit()
        return {"memories": len(rows), "points": len(points)}

    @staticmethod
    def _payload(memory: UserMemory, generation: IndexGeneration) -> dict[str, Any]:
        return {
            "kind": "memory",
            "scope": memory.scope,
            "scope_key": memory.scope_key,
            "user_id": memory.user_id,
            "agent_id": memory.agent_id,
            "workspace_id": memory.workspace_id,
            "memory_id": memory.id,
            "memory_kind": memory.kind,
            "content_version": int(memory.content_version),
            "index_version": generation.index_version,
            "generation": generation.generation,
            "status": "active",
        }

    async def rebuild(
        self,
        *,
        generation_id: str,
        user_id: str | None = None,
        cancel_check: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        generation = await self.generations.get(generation_id)
        # A failed backfill of the live generation must not mark it failed:
        # retrieval pins that row, and the rows themselves stay pending for retry.
        was_active = generation.status == "active"
        try:
            statement = select(UserMemory.id).where(UserMemory.status == "active")
            if user_id:
                statement = statement.where(UserMemory.user_id == user_id)
            expected_points = int(await self.db.scalar(statement.with_only_columns(func.count(UserMemory.id))) or 0)
            ids = list((await self.db.scalars(statement)).all())
            total: dict[str, Any] = {"memories": 0, "points": 0}
            for batch in _chunks(ids, 64):
                if cancel_check is not None:
                    cancel_check()
                stats = await self.index_memories(batch, generation_id=generation_id)
                for key in total:
                    total[key] += int(stats.get(key, 0))
                await self.generations.set_stats(
                    generation_id=generation.id,
                    stats={**total, "status": "indexing"},
                )
                await self.db.commit()
            complete = total["memories"] == expected_points and total["points"] == expected_points
            result = {
                **total,
                "expected_points": expected_points,
                "expected_memories": expected_points,
                "status": "complete" if complete else "incomplete",
                "build_complete": complete,
                "points": total["points"],
                "indexed_points": total["points"],
                "indexed_memories": total["memories"],
                "completed_at": datetime.now(UTC).isoformat(),
            }
            await self.generations.set_stats(generation_id=generation.id, stats=result)
            await self.db.commit()
            if not complete:
                raise ValidationError(
                    "Full memory index build is incomplete; activation is blocked "
                    f"({total['points']}/{expected_points})"
                )
            return result
        except Exception as exc:
            await self.db.rollback()
            if type(exc).__name__ == "JobCancelled":
                raise
            if was_active:
                logger.warning(
                    "memory index rebuild failed on the active generation; "
                    "index_status stays pending for retry",
                    extra={
                        "event": "index_rebuild",
                        "generation": generation_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                raise
            await self.generations.fail(generation_id, f"{type(exc).__name__}: {exc}")
            await self.db.commit()
            raise

    async def delete_memory(
        self, memory_id: str, *, generation_id: str | None = None
    ) -> bool:
        if self.index is None:
            return False
        generation = (
            await self.generations.get(generation_id)
            if generation_id
            else await self.generations.active_for_kind("memory")
        )
        if generation is None:
            return False
        await self.index.delete_points(
            generation.physical_collection,
            {"must": [{"key": "memory_id", "match": {"value": memory_id}}]},
        )
        return True


__all__ = [
    "KnowledgeIndexer",
    "MemoryIndexer",
    "knowledge_point_id",
    "memory_point_id",
]
