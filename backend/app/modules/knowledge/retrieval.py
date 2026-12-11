"""Stable retrieval facade for ``KnowledgeService`` / runtime wiring (w41a).

Contract
--------
* ``create_retrieval_service(db, ...)`` returns a ``KnowledgeGateway``-compatible
  service: ``await service.search(knowledge_base_ids=..., query=..., user=...,
  top_k=..., metadata_filter=...)``.
* ``service.search_with_diagnostics(...)`` adds degradation/generation data for
  the runtime context inspector.
* ``create_knowledge_indexer(db, ...)`` / ``create_memory_indexer(db, ...)``
  provide the write-side entry points used by ingestion jobs.
* ``service.search_memories(user=..., agent_id=..., query=...,
  workspace_id=...)`` replaces the lexical-only memory retrieval; switches and
  workspace/agent authorization are loaded inside the service, never passed by
  callers.

Importing this module (or ``app.modules.retrieval``) registers the retrieval
tables with ``Base.metadata``; the canonical registry is owned elsewhere, so
``knowledge/vector_store.py`` also imports the package as a startup side effect.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.retrieval.generations import (
    COLLECTION_ALIASES,
    IndexGenerationService,
    alias_for,
)
from app.modules.retrieval.indexer import KnowledgeIndexer, MemoryIndexer
from app.modules.retrieval.qdrant import (
    QdrantError,
    QdrantHttpClient,
    QdrantRequestError,
    QdrantUnavailable,
    build_qdrant_client,
)
from app.modules.retrieval.roles import (
    EmbeddingBinding,
    RoleReranker,
    resolve_embedding_binding,
    resolve_reranker,
)
from app.modules.retrieval.service import (
    MemoryRetrievalOutcome,
    RetrievalDiagnostics,
    RetrievalOutcome,
    RetrievalService,
    RetrievedMemory,
)


def create_retrieval_service(
    db: AsyncSession,
    *,
    settings: Settings | None = None,
    index: QdrantHttpClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> RetrievalService:
    resolved = settings or get_settings()
    return RetrievalService(
        db,
        settings=resolved,
        index=index if index is not None else build_qdrant_client(resolved),
        embedding_provider=embedding_provider,
        session_factory=session_factory,
    )


def create_knowledge_indexer(
    db: AsyncSession,
    *,
    settings: Settings | None = None,
    index: QdrantHttpClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> KnowledgeIndexer:
    resolved = settings or get_settings()
    return KnowledgeIndexer(
        db,
        settings=resolved,
        index=index if index is not None else build_qdrant_client(resolved),
        embedding_provider=embedding_provider,
    )


def create_memory_indexer(
    db: AsyncSession,
    *,
    settings: Settings | None = None,
    index: QdrantHttpClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> MemoryIndexer:
    resolved = settings or get_settings()
    return MemoryIndexer(
        db,
        settings=resolved,
        index=index if index is not None else build_qdrant_client(resolved),
        embedding_provider=embedding_provider,
    )


__all__ = [
    "COLLECTION_ALIASES",
    "IndexGenerationService",
    "KnowledgeIndexer",
    "MemoryIndexer",
    "MemoryRetrievalOutcome",
    "QdrantError",
    "QdrantHttpClient",
    "QdrantRequestError",
    "QdrantUnavailable",
    "RetrievalDiagnostics",
    "RetrievalOutcome",
    "RetrievalService",
    "RetrievedMemory",
    "EmbeddingBinding",
    "RoleReranker",
    "alias_for",
    "build_qdrant_client",
    "create_knowledge_indexer",
    "create_memory_indexer",
    "create_retrieval_service",
    "resolve_embedding_binding",
    "resolve_reranker",
]
