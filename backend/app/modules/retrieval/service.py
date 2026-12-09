from __future__ import annotations

import hashlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.contracts import RetrievalChunk, UserContext
from app.core.exceptions import ValidationError
from app.core.ids import new_id
from app.core.logging import get_logger
from app.infrastructure.database.session import get_session_factory
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.knowledge.models import Document, DocumentChunk, KnowledgeBase
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.vector_store import (
    LocalVectorStore,
    keyword_overlap,
    rrf_fuse,
)
from app.modules.memory.models import UserMemory, UserMemorySettings
from app.modules.permission.service import PermissionService
from app.modules.retrieval.generations import IndexGenerationService
from app.modules.retrieval.models import IndexGeneration, RetrievalMetric
from app.modules.retrieval.qdrant import (
    QdrantError,
    QdrantHttpClient,
    QdrantRequestError,
    QdrantUnavailable,
    VectorHit,
    build_qdrant_client,
)
from app.modules.retrieval.roles import (
    EmbeddingBinding,
    resolve_embedding_binding,
    resolve_reranker,
)
from app.modules.workspace.models import AgentFileRoot, FileRoot

logger = get_logger(__name__)

_SQL_IN_CHUNK = 500
_FILTER_DOC_LIMIT = 1000


@dataclass(slots=True)
class RetrievalDiagnostics:
    kind: str
    mode: str = "hybrid"
    degraded: bool = False
    error_code: str | None = None
    candidate_count: int = 0
    result_count: int = 0
    latency_ms: float = 0.0
    generation: str | None = None
    vector_hits: int = 0
    keyword_hits: int = 0
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "mode": self.mode,
            "degraded": self.degraded,
            "error_code": self.error_code,
            "candidate_count": self.candidate_count,
            "result_count": self.result_count,
            "latency_ms": self.latency_ms,
            "generation": self.generation,
            "vector_hits": self.vector_hits,
            "keyword_hits": self.keyword_hits,
            "detail": self.detail,
        }


@dataclass(slots=True)
class RetrievalOutcome:
    chunks: list[RetrievalChunk]
    diagnostics: RetrievalDiagnostics


@dataclass(slots=True)
class RetrievedMemory:
    """Memory hit shape compatible with ``memory.service.MemoryHit``."""

    id: str
    scope: str
    content: str
    kind: str
    confidence: float
    importance: float
    updated_at: datetime | None
    source_agent_id: str | None
    source_session_id: str | None
    relevance: float = 0.0


@dataclass(slots=True)
class MemoryRetrievalOutcome:
    memories: list[RetrievedMemory]
    diagnostics: RetrievalDiagnostics


def _query_hash(query: str) -> str:
    return hashlib.sha256((query or "").strip().lower().encode("utf-8")).hexdigest()


def _matches_metadata(
    chunk: DocumentChunk, document: Document, metadata_filter: dict[str, Any] | None
) -> bool:
    if not metadata_filter:
        return True
    for key, expected in metadata_filter.items():
        if key == "document_id":
            actual: Any = chunk.document_id
        elif key == "knowledge_base_id":
            actual = chunk.knowledge_base_id
        elif key == "document_version":
            actual = document.version
        else:
            actual = (document.doc_metadata or {}).get(key)
        if actual != expected:
            return False
    return True


@dataclass(slots=True)
class _MemoryAccess:
    """Resolved memory scopes; never constructed from caller-supplied flags."""

    agent_id: str = ""
    share_user: bool = False
    workspace_id: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.agent_id or self.share_user or self.workspace_id)


def _memory_scope_clauses(access: _MemoryAccess) -> list[Any]:
    """Exact, non-empty scope clauses. Legacy NULL-agent rows are not read."""

    clauses: list[Any] = []
    if access.agent_id:
        clauses.append(
            and_(
                UserMemory.scope == "agent",
                UserMemory.agent_id == access.agent_id,
            )
        )
    if access.share_user:
        clauses.append(UserMemory.scope == "user")
    if access.workspace_id:
        clauses.append(
            and_(
                UserMemory.scope == "workspace",
                UserMemory.workspace_id == access.workspace_id,
            )
        )
    return clauses


def _rrf_memories(
    vector_hits: Sequence[RetrievedMemory],
    keyword_hits: Sequence[RetrievedMemory],
    *,
    k: int,
    limit: int,
) -> list[RetrievedMemory]:
    constant = max(1, int(k))
    merged: dict[str, RetrievedMemory] = {}
    scores: dict[str, float] = {}
    for rank, hit in enumerate(vector_hits, start=1):
        merged.setdefault(hit.id, hit)
        scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (constant + rank)
    for rank, hit in enumerate(keyword_hits, start=1):
        merged.setdefault(hit.id, hit)
        scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (constant + rank)
    ordered = sorted(merged.values(), key=lambda hit: (-scores[hit.id], hit.id))
    results: list[RetrievedMemory] = []
    for hit in ordered[: max(1, limit)]:
        results.append(
            RetrievedMemory(
                id=hit.id,
                scope=hit.scope,
                content=hit.content,
                kind=hit.kind,
                confidence=hit.confidence,
                importance=hit.importance,
                updated_at=hit.updated_at,
                source_agent_id=hit.source_agent_id,
                source_session_id=hit.source_session_id,
                relevance=round(scores[hit.id], 8),
            )
        )
    return results


class RetrievalService:
    """Unified, authorization-first retrieval over knowledge and memory.

    Invariants:

    * SQLite is authoritative. Qdrant only supplies candidate IDs/scores; every
      hit is re-read from SQL and checked for ownership, status, and content
      version before its text is used. Qdrant is never a permission authority.
    * Query generation is pinned. The active ``index_generations`` row selects a
      physical collection and ``index_version``; results carrying another
      version never enter the candidate set.
    * Failures degrade to authorized keyword retrieval (configurable) instead of
      failing the caller or fabricating results.
    * Metrics are best-effort and never affect authorization.
    """

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        index: QdrantHttpClient | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.repo = KnowledgeRepository(db)
        self.permissions = PermissionService(db)
        self.index = index if index is not None else build_qdrant_client(self.settings)
        self._embedding_provider = embedding_provider
        self.generations = IndexGenerationService(
            db, settings=self.settings, index=self.index
        )
        self._session_factory = session_factory
        self._metrics_factory = (
            session_factory
            if session_factory is not None
            else (get_session_factory() if self.settings.retrieval_metrics_enabled else None)
        )
        self._alias_cache: dict[str, tuple[str | None, float]] = {}
        self._embedding_binding: EmbeddingBinding | None = None
        self._reranker: Any | None = None
        self._reranker_resolved = False

    # --------------------------------------------------------------- providers

    async def _embeddings(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            if self._embedding_binding is None:
                self._embedding_binding = await resolve_embedding_binding(
                    self.db, self.settings
                )
            self._embedding_provider = self._embedding_binding.build(self.settings)
        return self._embedding_provider

    async def _get_reranker(self) -> Any | None:
        if not self._reranker_resolved:
            self._reranker_resolved = True
            try:
                self._reranker = await resolve_reranker(self.db, self.settings)
            except Exception:  # noqa: BLE001 - optional enhancement only
                logger.exception("failed to resolve reranker role")
                self._reranker = None
        return self._reranker

    async def embedding_identity(self) -> dict[str, Any]:
        if self._embedding_binding is None:
            self._embedding_binding = await resolve_embedding_binding(
                self.db, self.settings
            )
        return self._embedding_binding.identity()

    async def index_generation(self, kind: str = "knowledge") -> str | None:
        """Committed generation name for runtime retrieval-cache scope keys."""

        generation = await self.generations.active_for_kind(kind)
        return generation.generation if generation is not None else None

    def _vector_ready(self) -> bool:
        return bool(self.settings.retrieval_vector_enabled and self.index is not None)

    async def _embed_query(
        self, query: str, generation: IndexGeneration
    ) -> list[float]:
        """Embed with the generation's pinned model/version; never mix spaces."""

        provider = await self._embeddings()
        if generation.model and provider.name != generation.model:
            raise ValidationError(
                "Embedding model differs from the active index generation "
                f"({provider.name} != {generation.model})",
                details={"generation": generation.generation},
            )
        if generation.index_version and provider.index_version != generation.index_version:
            raise ValidationError(
                "Embedding index version differs from the active generation "
                f"({provider.index_version} != {generation.index_version})",
                details={"generation": generation.generation},
            )
        vector = (await provider.embed([query]))[0]
        if generation.dimension and len(vector) != generation.dimension:
            raise ValidationError(
                "Query embedding dimension does not match the active generation "
                f"({len(vector)} != {generation.dimension})",
                details={"generation": generation.generation},
            )
        return vector

    async def _pinned_generation(
        self, kind: str, diagnostics: RetrievalDiagnostics
    ) -> IndexGeneration | None:
        """Resolve the SQL-committed active generation and verify the alias.

        Retrieval always queries ``generation.physical_collection``, never the
        alias. The alias check is a fail-closed consistency guard: a partially
        failed activation/rollback downgrades to keyword retrieval instead of
        serving vectors from a mismatched model.
        """

        generation = await self.generations.active_for_kind(kind)
        if generation is None or self.index is None:
            return None
        now = time.monotonic()
        cached = self._alias_cache.get(generation.collection)
        ttl = max(0, int(self.settings.retrieval_alias_check_seconds))
        matches = False
        if cached is not None and cached[1] > now:
            matches = cached[0] == generation.physical_collection
        else:
            aliases = await self.index.list_aliases()
            current = aliases.get(generation.collection)
            self._alias_cache[generation.collection] = (current, now + ttl)
            matches = current == generation.physical_collection
        if not matches:
            diagnostics.degraded = True
            diagnostics.error_code = "alias_mismatch"
            diagnostics.detail["alias"] = generation.collection
            diagnostics.detail["expected_collection"] = generation.physical_collection
            logger.error(
                "Qdrant alias does not match the active generation; failing closed",
                extra={
                    "event": "retrieval_alias_mismatch",
                    "kind": kind,
                    "alias": generation.collection,
                    "expected_collection": generation.physical_collection,
                },
            )
            return None
        return generation

    # ------------------------------------------------------------ authorization

    @staticmethod
    def _base_readable(user: UserContext, base: KnowledgeBase) -> bool:
        """Only the authenticated user's own private personal base.

        Legacy ``public``/``department`` scopes, admin status, and resource
        grants never widen ordinary retrieval: an agent run on behalf of an
        administrator still cannot search another user's library.
        """

        return bool(
            base.owner_id == user.user_id
            and base.tenant_id == user.tenant_id
            and base.access_scope == "private"
        )

    @staticmethod
    def _document_readable(user: UserContext, document: Document) -> bool:
        """Document ownership is the only read path for ordinary retrieval."""

        return bool(
            document.owner_id == user.user_id
            and document.tenant_id == user.tenant_id
        )

    async def _allowed_scope(
        self, user: UserContext, base_ids: Sequence[str]
    ) -> tuple[list[KnowledgeBase], list[Document]]:
        bases = await self.repo.list_bases_by_ids(list(base_ids))
        allowed_bases: list[KnowledgeBase] = []
        for base in bases:
            if base.status != "active":
                continue
            if self._base_readable(user, base):
                allowed_bases.append(base)
        documents: list[Document] = []
        for base in allowed_bases:
            for document in await self.repo.list_documents(base.id):
                if document.status != "ready":
                    continue
                if self._document_readable(user, document):
                    documents.append(document)
        return allowed_bases, documents

    # --------------------------------------------------------------- knowledge

    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]:
        outcome = await self.search_with_diagnostics(
            knowledge_base_ids=knowledge_base_ids,
            query=query,
            user=user,
            top_k=top_k,
            metadata_filter=metadata_filter,
        )
        return outcome.chunks

    async def search_with_diagnostics(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> RetrievalOutcome:
        started = time.perf_counter()
        text = (query or "").strip()
        base_ids = list(dict.fromkeys(str(item) for item in knowledge_base_ids if item))
        limit = max(1, int(top_k or self.settings.knowledge_top_k))
        diagnostics = RetrievalDiagnostics(kind="knowledge")
        if not text or not base_ids:
            diagnostics.latency_ms = round((time.perf_counter() - started) * 1000, 2)
            return RetrievalOutcome([], diagnostics)

        allowed_bases, allowed_documents = await self._allowed_scope(user, base_ids)
        if not allowed_documents:
            diagnostics.mode = "keyword"
            diagnostics.latency_ms = round((time.perf_counter() - started) * 1000, 2)
            return RetrievalOutcome([], diagnostics)

        generation: IndexGeneration | None = None
        if self.index is None or not self.settings.retrieval_vector_enabled:
            diagnostics.error_code = "vector_disabled"
        else:
            generation = await self._pinned_generation("knowledge", diagnostics)
            if generation is None and diagnostics.error_code is None:
                diagnostics.error_code = "index_not_ready"
                diagnostics.degraded = True

        vector_hits: list[RetrievalChunk] = []
        if generation is not None:
            diagnostics.generation = generation.generation
            try:
                vector_hits = await self._vector_knowledge(
                    text=text,
                    user=user,
                    bases=allowed_bases,
                    documents=allowed_documents,
                    generation=generation,
                    limit=max(limit, self.settings.retrieval_vector_candidates),
                    metadata_filter=metadata_filter,
                )
                diagnostics.vector_hits = len(vector_hits)
            except (QdrantUnavailable, QdrantRequestError, QdrantError) as exc:
                diagnostics.degraded = True
                diagnostics.error_code = (
                    "qdrant_unavailable"
                    if isinstance(exc, QdrantUnavailable)
                    else "qdrant_error"
                )
                diagnostics.detail["vector_error"] = str(exc)[:300]
                logger.warning(
                    "knowledge vector retrieval degraded",
                    extra={
                        "event": "retrieval_degraded",
                        "kind": "knowledge",
                        "error": diagnostics.error_code,
                    },
                )
            except ValidationError as exc:
                diagnostics.degraded = True
                diagnostics.error_code = "embedding_or_dimension_error"
                diagnostics.detail["vector_error"] = exc.message[:300]
            except Exception as exc:  # noqa: BLE001 - never fail the agent run
                diagnostics.degraded = True
                diagnostics.error_code = "vector_error"
                diagnostics.detail["vector_error"] = f"{type(exc).__name__}: {exc}"[:300]
                logger.exception("knowledge vector retrieval failed")

        keyword_hits: list[RetrievalChunk] = []
        if self.settings.retrieval_keyword_candidates > 0:
            try:
                keyword_hits = await self._keyword_knowledge(
                    text=text,
                    documents=allowed_documents,
                    limit=max(limit, self.settings.retrieval_keyword_candidates),
                    metadata_filter=metadata_filter,
                )
                diagnostics.keyword_hits = len(keyword_hits)
            except Exception as exc:  # noqa: BLE001 - SQL is authoritative but must not crash
                diagnostics.detail["keyword_error"] = f"{type(exc).__name__}: {exc}"[:300]
                logger.exception("knowledge keyword retrieval failed")

        if not self.settings.retrieval_keyword_fallback and diagnostics.degraded:
            diagnostics.mode = "vector" if vector_hits else "fallback"
        elif vector_hits and keyword_hits:
            diagnostics.mode = "hybrid"
        elif vector_hits:
            diagnostics.mode = "vector"
        else:
            diagnostics.mode = "keyword"
            if diagnostics.degraded and not keyword_hits:
                diagnostics.mode = "fallback"

        if not diagnostics.degraded and not vector_hits and not keyword_hits:
            diagnostics.mode = "keyword"

        fused = rrf_fuse(
            vector_hits,
            keyword_hits,
            k=self.settings.retrieval_rrf_k,
            limit=limit,
        )
        reranker = await self._get_reranker()
        if reranker is not None and fused:
            try:
                fused = await reranker.rerank(text, fused, top_k=limit)
            except Exception as exc:  # noqa: BLE001 - optional enhancement
                diagnostics.detail["rerank_error"] = (
                    f"{type(exc).__name__}: {exc}"[:300]
                )
                logger.warning("knowledge rerank failed; keeping RRF order")
        if self.settings.knowledge_adjacent_merge and fused:
            fused = LocalVectorStore(
                max_evidence_chars=self.settings.knowledge_max_evidence_tokens
            ).merge_adjacent(fused, max_chars=self.settings.knowledge_max_evidence_tokens)

        diagnostics.candidate_count = len(vector_hits) + len(keyword_hits)
        diagnostics.result_count = len(fused)
        diagnostics.latency_ms = round((time.perf_counter() - started) * 1000, 2)
        await self._record(
            kind="knowledge",
            user_id=user.user_id,
            query=text,
            diagnostics=diagnostics,
            detail={"base_ids": len(base_ids), "documents": len(allowed_documents)},
        )
        logger.info(
            "knowledge retrieval completed",
            extra={
                "event": "retrieval",
                "kind": "knowledge",
                "mode": diagnostics.mode,
                "degraded": diagnostics.degraded,
                "generation": diagnostics.generation,
                "candidate_count": diagnostics.candidate_count,
                "result_count": diagnostics.result_count,
                "retrieval_latency_ms": diagnostics.latency_ms,
            },
        )
        return RetrievalOutcome(fused, diagnostics)

    async def _vector_knowledge(
        self,
        *,
        text: str,
        user: UserContext,
        bases: Sequence[KnowledgeBase],
        documents: Sequence[Document],
        generation: IndexGeneration,
        limit: int,
        metadata_filter: dict[str, Any] | None,
    ) -> list[RetrievalChunk]:
        if self.index is None:
            return []
        query_vector = await self._embed_query(text, generation)
        document_ids = [document.id for document in documents]
        must: list[dict[str, Any]] = [
            {"key": "scope", "match": {"value": "knowledge"}},
            {"key": "status", "match": {"value": "ready"}},
            {"key": "index_version", "match": {"value": generation.index_version}},
            {"key": "knowledge_base_id", "match": {"any": [base.id for base in bases]}},
        ]
        if len(document_ids) <= _FILTER_DOC_LIMIT:
            must.append({"key": "document_id", "match": {"any": document_ids}})
        else:
            # Too many document IDs for one filter; the SQL pass below still
            # enforces exact document ownership.
            must.append({"key": "user_id", "match": {"value": user.user_id}})
        hits = await self.index.search(
            generation.physical_collection,
            query_vector,
            limit=limit,
            query_filter={"must": must},
            score_threshold=self.settings.knowledge_relevance_threshold,
        )
        return await self._validate_knowledge_hits(
            hits=hits,
            documents=documents,
            generation=generation,
            metadata_filter=metadata_filter,
        )

    async def _validate_knowledge_hits(
        self,
        *,
        hits: Sequence[VectorHit],
        documents: Sequence[Document],
        generation: IndexGeneration,
        metadata_filter: dict[str, Any] | None,
    ) -> list[RetrievalChunk]:
        payloads: list[tuple[VectorHit, str, int | None, str | None]] = []
        for hit in hits:
            payload = hit.payload or {}
            chunk_id = str(payload.get("chunk_id") or "")
            if not chunk_id:
                continue
            version = payload.get("content_version")
            document_id = payload.get("document_id")
            payloads.append(
                (
                    hit,
                    chunk_id,
                    int(version) if isinstance(version, int) else None,
                    str(document_id) if document_id else None,
                )
            )
        if not payloads:
            return []
        allowed_document_ids = {document.id for document in documents}
        by_id: dict[str, tuple[DocumentChunk, Document]] = {}
        for ids in _chunks([item[1] for item in payloads], _SQL_IN_CHUNK):
            rows = (
                await self.db.execute(
                    select(DocumentChunk, Document)
                    .join(Document, Document.id == DocumentChunk.document_id)
                    .where(
                        DocumentChunk.id.in_(list(ids)),
                        DocumentChunk.version == Document.version,
                        Document.status == "ready",
                    )
                )
            ).all()
            for chunk, document in rows:
                by_id[chunk.id] = (chunk, document)

        results: list[RetrievalChunk] = []
        seen: set[str] = set()
        for hit, chunk_id, payload_version, payload_document in payloads:
            if chunk_id in seen:
                continue
            row = by_id.get(chunk_id)
            if row is None:
                continue
            chunk, document = row
            if document.id not in allowed_document_ids:
                continue
            if payload_version is not None and payload_version != chunk.version:
                # Stale generation/version: never surface superseded content.
                continue
            if payload_document and payload_document != chunk.document_id:
                continue
            if hit.payload.get("index_version") not in (None, generation.index_version):
                continue
            if not _matches_metadata(chunk, document, metadata_filter):
                continue
            seen.add(chunk_id)
            results.append(
                RetrievalChunk(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    document_title=document.filename,
                    knowledge_base_id=chunk.knowledge_base_id,
                    content=chunk.content,
                    score=float(hit.score),
                    metadata={
                        **(chunk.chunk_metadata or {}),
                        "document_version": document.version,
                        "retrieval_source": "vector",
                        "vector_score": round(float(hit.score), 8),
                        "qdrant_point_id": hit.id,
                    },
                )
            )
        return results

    async def _keyword_knowledge(
        self,
        *,
        text: str,
        documents: Sequence[Document],
        limit: int,
        metadata_filter: dict[str, Any] | None,
    ) -> list[RetrievalChunk]:
        document_ids = [document.id for document in documents]
        if not document_ids:
            return []
        by_document = {document.id: document for document in documents}
        scored: list[tuple[float, DocumentChunk, Document]] = []
        scan_budget = max(limit, self.settings.retrieval_keyword_scan_limit)
        for ids in _chunks(document_ids, _SQL_IN_CHUNK):
            rows = (
                await self.db.execute(
                    select(DocumentChunk, Document)
                    .join(Document, Document.id == DocumentChunk.document_id)
                    .where(
                        DocumentChunk.document_id.in_(list(ids)),
                        DocumentChunk.version == Document.version,
                        Document.status == "ready",
                    )
                    .order_by(Document.updated_at.desc())
                    .limit(scan_budget)
                )
            ).all()
            for chunk, document in rows:
                if not _matches_metadata(chunk, document, metadata_filter):
                    continue
                overlap = keyword_overlap(text, chunk.content)
                if overlap > 0.0:
                    scored.append((overlap, chunk, document))
            if len(scored) >= scan_budget:
                break
        scored.sort(key=lambda item: (-item[0], item[1].id))
        results: list[RetrievalChunk] = []
        for overlap, chunk, document in scored[:limit]:
            row_document = by_document.get(chunk.document_id, document)
            results.append(
                RetrievalChunk(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    document_title=row_document.filename,
                    knowledge_base_id=chunk.knowledge_base_id,
                    content=chunk.content,
                    score=round(overlap, 8),
                    metadata={
                        **(chunk.chunk_metadata or {}),
                        "document_version": row_document.version,
                        "retrieval_source": "keyword",
                        "keyword_score": round(overlap, 8),
                    },
                )
            )
        return results

    # ------------------------------------------------------------------ memory

    async def _memory_access(
        self, user: UserContext, agent_id: str | None, workspace_id: str | None
    ) -> _MemoryAccess | None:
        """Load switches from SQL and validate workspace authorization.

        Callers cannot pass ``read_enabled``/``share_*``: those are authoritative
        per-user settings. A workspace scope additionally requires a non-empty
        agent id, an existing ``FileRoot`` the user owns or is granted, and an
        agent-to-root grant.
        """

        row = await self.db.get(UserMemorySettings, user.user_id)
        read_enabled = True if row is None else bool(row.read_enabled)
        if not read_enabled:
            return None
        agent = (agent_id or "").strip()
        share_user = bool(row.share_user) if row is not None else False
        workspace = None
        if (
            row is not None
            and row.share_workspace
            and workspace_id
            and agent
            and await self._workspace_authorized(user, agent, workspace_id)
        ):
            workspace = workspace_id
        return _MemoryAccess(
            agent_id=agent,
            share_user=share_user,
            workspace_id=workspace,
        )

    async def _workspace_authorized(
        self, user: UserContext, agent_id: str, workspace_id: str
    ) -> bool:
        root = await self.db.get(FileRoot, workspace_id)
        if root is None:
            return False
        if root.owner_id != user.user_id:
            allowed = await self.permissions.can_access_resource(
                user,
                resource_type="file_root",
                resource_id=root.id,
                owner_id=root.owner_id,
            )
            if not allowed:
                return False
        grant = await self.db.scalar(
            select(AgentFileRoot.id).where(
                AgentFileRoot.agent_id == agent_id,
                AgentFileRoot.root_id == root.id,
            )
        )
        return grant is not None

    async def search_memories(
        self,
        *,
        user: UserContext,
        agent_id: str | None,
        query: str,
        workspace_id: str | None = None,
        limit: int | None = None,
    ) -> list[RetrievedMemory]:
        outcome = await self.search_memories_with_diagnostics(
            user=user,
            agent_id=agent_id,
            query=query,
            workspace_id=workspace_id,
            limit=limit,
        )
        return outcome.memories

    async def search_memories_with_diagnostics(
        self,
        *,
        user: UserContext,
        agent_id: str | None,
        query: str,
        workspace_id: str | None = None,
        limit: int | None = None,
    ) -> MemoryRetrievalOutcome:
        started = time.perf_counter()
        text = (query or "").strip()
        top = max(1, int(limit or self.settings.retrieval_memory_top_k))
        diagnostics = RetrievalDiagnostics(kind="memory")
        access = await self._memory_access(user, agent_id, workspace_id)
        if not text or access is None or not access.configured:
            diagnostics.latency_ms = round((time.perf_counter() - started) * 1000, 2)
            return MemoryRetrievalOutcome([], diagnostics)

        generation: IndexGeneration | None = None
        if self.index is None or not self.settings.retrieval_vector_enabled:
            diagnostics.error_code = "vector_disabled"
        else:
            generation = await self._pinned_generation("memory", diagnostics)
            if generation is None and diagnostics.error_code is None:
                diagnostics.error_code = "index_not_ready"
                diagnostics.degraded = True

        vector_hits: list[RetrievedMemory] = []
        if generation is not None:
            diagnostics.generation = generation.generation
            try:
                vector_hits = await self._vector_memories(
                    text=text,
                    user=user,
                    access=access,
                    generation=generation,
                    limit=max(top, self.settings.retrieval_memory_candidates),
                )
                diagnostics.vector_hits = len(vector_hits)
            except (QdrantUnavailable, QdrantRequestError, QdrantError) as exc:
                diagnostics.degraded = True
                diagnostics.error_code = (
                    "qdrant_unavailable"
                    if isinstance(exc, QdrantUnavailable)
                    else "qdrant_error"
                )
                diagnostics.detail["vector_error"] = str(exc)[:300]
            except ValidationError as exc:
                diagnostics.degraded = True
                diagnostics.error_code = "embedding_or_dimension_error"
                diagnostics.detail["vector_error"] = exc.message[:300]
            except Exception as exc:  # noqa: BLE001
                diagnostics.degraded = True
                diagnostics.error_code = "vector_error"
                diagnostics.detail["vector_error"] = f"{type(exc).__name__}: {exc}"[:300]
                logger.exception("memory vector retrieval failed")

        keyword_hits: list[RetrievedMemory] = []
        try:
            keyword_hits = await self._keyword_memories(
                text=text,
                user=user,
                access=access,
                limit=max(top, self.settings.retrieval_memory_candidates),
            )
            diagnostics.keyword_hits = len(keyword_hits)
        except Exception as exc:  # noqa: BLE001
            diagnostics.detail["keyword_error"] = f"{type(exc).__name__}: {exc}"[:300]

        if not self.settings.retrieval_keyword_fallback and diagnostics.degraded:
            memories = vector_hits[:top]
            diagnostics.mode = "vector" if memories else "fallback"
        else:
            memories = _rrf_memories(
                vector_hits,
                keyword_hits,
                k=self.settings.retrieval_rrf_k,
                limit=top,
            )
            if vector_hits and keyword_hits:
                diagnostics.mode = "hybrid"
            elif vector_hits:
                diagnostics.mode = "vector"
            else:
                diagnostics.mode = "keyword"

        diagnostics.candidate_count = len(vector_hits) + len(keyword_hits)
        diagnostics.result_count = len(memories)
        diagnostics.latency_ms = round((time.perf_counter() - started) * 1000, 2)
        await self._record(
            kind="memory",
            user_id=user.user_id,
            query=text,
            diagnostics=diagnostics,
            detail={"agent_id": access.agent_id, "workspace_id": access.workspace_id},
        )
        return MemoryRetrievalOutcome(memories, diagnostics)

    async def _vector_memories(
        self,
        *,
        text: str,
        user: UserContext,
        access: _MemoryAccess,
        generation: IndexGeneration,
        limit: int,
    ) -> list[RetrievedMemory]:
        if self.index is None:
            return []
        query_vector = await self._embed_query(text, generation)
        should: list[dict[str, Any]] = []
        if access.agent_id:
            should.append(
                {
                    "must": [
                        {"key": "scope", "match": {"value": "agent"}},
                        {"key": "agent_id", "match": {"value": access.agent_id}},
                    ]
                }
            )
        if access.share_user:
            should.append({"key": "scope", "match": {"value": "user"}})
        if access.workspace_id:
            should.append(
                {
                    "must": [
                        {"key": "scope", "match": {"value": "workspace"}},
                        {"key": "workspace_id", "match": {"value": access.workspace_id}},
                    ]
                }
            )
        hits = await self.index.search(
            generation.physical_collection,
            query_vector,
            limit=limit,
            query_filter={
                "must": [
                    {"key": "user_id", "match": {"value": user.user_id}},
                    {"key": "status", "match": {"value": "active"}},
                    {"key": "index_version", "match": {"value": generation.index_version}},
                ],
                "should": should,
            },
        )
        return await self._validate_memory_hits(
            hits=hits,
            user=user,
            access=access,
            generation=generation,
        )

    async def _validate_memory_hits(
        self,
        *,
        hits: Sequence[VectorHit],
        user: UserContext,
        access: _MemoryAccess,
        generation: IndexGeneration,
    ) -> list[RetrievedMemory]:
        ids = [
            str(hit.payload.get("memory_id"))
            for hit in hits
            if hit.payload.get("memory_id")
        ]
        if not ids:
            return []
        clauses = _memory_scope_clauses(access)
        if not clauses:
            return []
        rows = list(
            (
                await self.db.scalars(
                    select(UserMemory).where(
                        UserMemory.id.in_(ids),
                        UserMemory.user_id == user.user_id,
                        UserMemory.status == "active",
                        or_(*clauses),
                    )
                )
            ).all()
        )
        by_id = {row.id: row for row in rows}
        results: list[RetrievedMemory] = []
        seen: set[str] = set()
        for hit in hits:
            payload = hit.payload or {}
            memory_id = str(payload.get("memory_id") or "")
            if not memory_id or memory_id in seen:
                continue
            row = by_id.get(memory_id)
            if row is None:
                continue
            version = payload.get("content_version")
            if isinstance(version, int) and version != row.content_version:
                continue
            if payload.get("index_version") not in (None, generation.index_version):
                continue
            if payload.get("scope") not in (None, row.scope):
                continue
            if row.scope == "agent" and row.agent_id != access.agent_id:
                continue
            if row.scope == "workspace" and row.workspace_id != access.workspace_id:
                continue
            seen.add(memory_id)
            results.append(self._memory_hit(row, float(hit.score)))
        return results

    async def _keyword_memories(
        self,
        *,
        text: str,
        user: UserContext,
        access: _MemoryAccess,
        limit: int,
    ) -> list[RetrievedMemory]:
        clauses = _memory_scope_clauses(access)
        if not clauses:
            return []
        rows = list(
            (
                await self.db.scalars(
                    select(UserMemory)
                    .where(
                        UserMemory.user_id == user.user_id,
                        UserMemory.status == "active",
                        or_(*clauses),
                    )
                    .order_by(UserMemory.updated_at.desc())
                    .limit(max(limit * 6, 60))
                )
            ).all()
        )
        scored = [(keyword_overlap(text, row.content), row) for row in rows]
        matched = [(score, row) for score, row in scored if score > 0.0]
        matched.sort(key=lambda item: (-item[0], item[1].id))
        return [self._memory_hit(row, score) for score, row in matched[:limit]]

    @staticmethod
    def _memory_hit(row: UserMemory, relevance: float) -> RetrievedMemory:
        return RetrievedMemory(
            id=row.id,
            scope=row.scope,
            content=row.content,
            kind=row.kind,
            confidence=row.confidence,
            importance=row.importance,
            updated_at=row.updated_at,
            source_agent_id=row.source_agent_id,
            source_session_id=row.source_session_id,
            relevance=round(float(relevance), 8),
        )

    # ------------------------------------------------------------ observability

    async def _record(
        self,
        *,
        kind: str,
        user_id: str | None,
        query: str,
        diagnostics: RetrievalDiagnostics,
        detail: dict[str, Any],
    ) -> None:
        if self._metrics_factory is None or not self.settings.retrieval_metrics_enabled:
            return
        try:
            async with self._metrics_factory() as db:
                db.add(
                    RetrievalMetric(
                        id=new_id(),
                        kind=kind,
                        user_id=user_id,
                        query_hash=_query_hash(query),
                        query_chars=len(query or ""),
                        mode=diagnostics.mode,
                        degraded=diagnostics.degraded,
                        error_code=diagnostics.error_code,
                        candidate_count=diagnostics.candidate_count,
                        result_count=diagnostics.result_count,
                        latency_ms=diagnostics.latency_ms,
                        generation=diagnostics.generation,
                        detail={**detail, **diagnostics.detail},
                    )
                )
                await db.commit()
        except Exception:  # noqa: BLE001 - metrics never block retrieval
            logger.debug("failed to record retrieval metric", exc_info=True)

    async def metrics_summary(self, *, minutes: int = 60) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(minutes=max(1, minutes))
        rows = (
            await self.db.execute(
                select(
                    RetrievalMetric.kind,
                    RetrievalMetric.mode,
                    func.count(RetrievalMetric.id),
                    func.avg(RetrievalMetric.latency_ms),
                    func.max(RetrievalMetric.latency_ms),
                    func.sum(case((RetrievalMetric.degraded.is_(True), 1), else_=0)),
                )
                .where(RetrievalMetric.created_at >= since)
                .group_by(RetrievalMetric.kind, RetrievalMetric.mode)
            )
        ).all()
        errors = (
            await self.db.execute(
                select(
                    RetrievalMetric.kind,
                    RetrievalMetric.error_code,
                    func.count(RetrievalMetric.id),
                )
                .where(
                    RetrievalMetric.created_at >= since,
                    RetrievalMetric.error_code.is_not(None),
                )
                .group_by(RetrievalMetric.kind, RetrievalMetric.error_code)
            )
        ).all()
        return {
            "since_minutes": minutes,
            "groups": [
                {
                    "kind": row[0],
                    "mode": row[1],
                    "count": int(row[2] or 0),
                    "avg_latency_ms": round(float(row[3] or 0.0), 2),
                    "max_latency_ms": round(float(row[4] or 0.0), 2),
                    "degraded": int(row[5] or 0),
                }
                for row in rows
            ],
            "errors": [
                {"kind": row[0], "error_code": row[1], "count": int(row[2] or 0)}
                for row in errors
            ],
        }

    async def health(self) -> dict[str, Any]:
        qdrant = (
            await self.index.health()
            if self.index is not None
            else {"ok": False, "configured": False}
        )
        try:
            provider = await self._embeddings()
            embedding = {
                **(await provider.health()),
                "role": await self.embedding_identity(),
            }
        except Exception as exc:  # noqa: BLE001
            embedding = {"ok": False, "error": type(exc).__name__}
        generations = []
        for kind in ("knowledge", "memory"):
            active = await self.generations.active_for_kind(kind)
            generations.append(
                {
                    "kind": kind,
                    "active_generation": active.generation if active else None,
                    "index_version": active.index_version if active else None,
                    "dimension": active.dimension if active else None,
                }
            )
        return {
            "qdrant": qdrant,
            "embedding": embedding,
            "generations": generations,
            "config": {
                "vector_enabled": self._vector_ready(),
                "rrf_k": self.settings.retrieval_rrf_k,
                "vector_candidates": self.settings.retrieval_vector_candidates,
                "keyword_candidates": self.settings.retrieval_keyword_candidates,
                "keyword_fallback": self.settings.retrieval_keyword_fallback,
            },
        }


def _chunks(values: Sequence[Any], size: int) -> Sequence[Sequence[Any]]:
    step = max(1, int(size))
    return [values[start : start + step] for start in range(0, len(values), step)]


__all__ = [
    "MemoryRetrievalOutcome",
    "RetrievalDiagnostics",
    "RetrievalOutcome",
    "RetrievalService",
    "RetrievedMemory",
]
