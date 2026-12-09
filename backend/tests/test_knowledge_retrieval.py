from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.core.contracts import RetrievalChunk, UserContext
from app.core.ids import new_id
from app.modules.knowledge.chunking import chunk_text
from app.modules.knowledge.embeddings import (
    EmbeddingProvider,
    HashEmbeddingProvider,
    create_embedding_provider,
)
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    EmbeddingRecord,
    KnowledgeBase,
)
from app.modules.knowledge.service import KnowledgeService
from app.modules.knowledge.vector_store import (
    HeuristicReranker,
    LocalVectorStore,
    RetrievalCandidate,
)
from app.modules.retrieval.service import RetrievalService


def _candidate(
    chunk_id: str,
    *,
    document_id: str = "doc-1",
    content: str,
    vector: list[float],
    chunk_index: int = 0,
) -> RetrievalCandidate:
    return RetrievalCandidate(
        chunk_id=chunk_id,
        document_id=document_id,
        document_title=f"{document_id}.txt",
        knowledge_base_id="kb-1",
        content=content,
        vector=vector,
        metadata={"chunk_index": chunk_index},
        document_metadata={},
        document_version=1,
    )


def _retrieval_chunk(
    chunk_id: str,
    *,
    document_id: str,
    chunk_index: int,
    content: str,
    score: float,
) -> RetrievalChunk:
    return RetrievalChunk(
        chunk_id=chunk_id,
        document_id=document_id,
        document_title=f"{document_id}.txt",
        knowledge_base_id="kb-1",
        content=content,
        score=score,
        metadata={"chunk_index": chunk_index},
    )


async def test_vector_store_weights_threshold_and_top_k() -> None:
    candidates = [
        _candidate("chunk-a", content="audit revenue", vector=[1.0, 0.0]),
        _candidate("chunk-b", content="audit revenue", vector=[0.0, 1.0]),
        _candidate("chunk-c", content="unrelated text", vector=[1.0, 0.0]),
    ]
    default_store = LocalVectorStore()
    default_hits = await default_store.search(
        query="audit revenue",
        query_vector=[1.0, 0.0],
        candidates=candidates,
        top_k=5,
    )
    assert [hit.chunk_id for hit in default_hits] == ["chunk-a", "chunk-c", "chunk-b"]
    assert default_hits[0].score == pytest.approx(1.0)
    assert default_hits[1].score == pytest.approx(0.7)

    keyword_heavy = LocalVectorStore(vector_weight=0.1, keyword_weight=0.9)
    keyword_hits = await keyword_heavy.search(
        query="audit revenue",
        query_vector=[1.0, 0.0],
        candidates=candidates,
        top_k=5,
    )
    assert [hit.chunk_id for hit in keyword_hits] == ["chunk-a", "chunk-b", "chunk-c"]

    threshold_store = LocalVectorStore(threshold=0.65)
    threshold_hits = await threshold_store.search(
        query="audit revenue",
        query_vector=[1.0, 0.0],
        candidates=candidates,
        top_k=5,
    )
    assert [hit.chunk_id for hit in threshold_hits] == ["chunk-a", "chunk-c"]

    top_one = await default_store.search(
        query="audit revenue",
        query_vector=[1.0, 0.0],
        candidates=candidates,
        top_k=1,
    )
    assert [hit.chunk_id for hit in top_one] == ["chunk-a"]

    keyword_only = LocalVectorStore(mode="keyword")
    keyword_only_hits = await keyword_only.search(
        query="audit revenue",
        query_vector=[1.0, 0.0],
        candidates=candidates,
        top_k=5,
    )
    assert [hit.chunk_id for hit in keyword_only_hits] == ["chunk-a", "chunk-b"]


def test_merge_adjacent_records_ids_and_respects_budget() -> None:
    chunks = [
        _retrieval_chunk("c0", document_id="doc-1", chunk_index=0, content="alpha", score=0.9),
        _retrieval_chunk("c1", document_id="doc-1", chunk_index=1, content="beta", score=0.8),
        _retrieval_chunk("c2", document_id="doc-1", chunk_index=2, content="gamma", score=0.7),
        _retrieval_chunk("d0", document_id="doc-2", chunk_index=0, content="delta", score=0.95),
        _retrieval_chunk("c4", document_id="doc-1", chunk_index=4, content="omega", score=0.6),
    ]
    store = LocalVectorStore(max_evidence_chars=1000)
    merged = store.merge_adjacent(chunks)
    assert [chunk.chunk_id for chunk in merged] == ["d0", "c0", "c4"]
    by_id = {chunk.chunk_id: chunk for chunk in merged}
    assert by_id["c0"].content == "alpha\n\nbeta\n\ngamma"
    assert by_id["c0"].metadata["merged_chunk_ids"] == ["c0", "c1", "c2"]
    assert by_id["c0"].metadata["merged_count"] == 3
    assert by_id["c4"].metadata["merged_chunk_ids"] == ["c4"]
    assert by_id["c4"].metadata["merged_count"] == 1
    assert by_id["d0"].content == "delta"

    tight = LocalVectorStore(max_evidence_chars=len("alpha\n\nbeta"))
    tight_merged = tight.merge_adjacent(chunks)
    tight_by_id = {chunk.chunk_id: chunk for chunk in tight_merged}
    assert tight_by_id["c0"].metadata["merged_chunk_ids"] == ["c0", "c1"]
    assert tight_by_id["c2"].metadata["merged_count"] == 1
    for chunk in tight_merged:
        assert len(chunk.content) <= len("alpha\n\nbeta")


async def test_low_relevance_search_returns_no_results() -> None:
    candidate = _candidate(
        "chunk-a",
        content="quarterly revenue",
        vector=[1.0, 0.0],
    )
    store = LocalVectorStore(threshold=0.12)
    hits = await store.search(
        query="zebra",
        query_vector=[0.0, 1.0],
        candidates=[candidate],
        top_k=5,
    )
    assert hits == []


async def test_heuristic_reranker_orders_by_keyword_and_vector_score() -> None:
    vector_leader = RetrievalChunk(
        chunk_id="vector",
        document_id="doc-1",
        document_title="doc-1.txt",
        knowledge_base_id="kb-1",
        content="unrelated words",
        score=0.9,
    )
    keyword_leader = RetrievalChunk(
        chunk_id="keyword",
        document_id="doc-1",
        document_title="doc-1.txt",
        knowledge_base_id="kb-1",
        content="audit revenue",
        score=0.4,
    )
    reranker = HeuristicReranker(vector_weight=0.2, keyword_weight=0.8)
    reranked = await reranker.rerank(
        "audit revenue",
        [vector_leader, keyword_leader],
        top_k=2,
    )
    assert [chunk.chunk_id for chunk in reranked] == ["keyword", "vector"]
    assert reranked[0].score == pytest.approx(0.88)
    assert reranked[1].score == pytest.approx(0.18)


def test_chunking_preserves_section_title_and_table_rows() -> None:
    text = (
        "Intro paragraph.\n\n"
        "| account | amount |\n"
        "| cash | 100 |\n"
        "| bank | 200 |\n\n"
        "Outro paragraph."
    )
    drafts = chunk_text(
        text,
        chunk_size=24,
        chunk_overlap=0,
        metadata={"section": "Finance Policy", "page": 2},
        start_index=3,
    )
    assert drafts
    assert all(draft.metadata["section_title"] == "Finance Policy" for draft in drafts)
    assert all(draft.metadata["section"] == "Finance Policy" for draft in drafts)
    assert all(draft.metadata["page"] == 2 for draft in drafts)
    assert [draft.chunk_index for draft in drafts] == list(
        range(3, 3 + len(drafts))
    )
    table_rows = [
        "| account | amount |",
        "| cash | 100 |",
        "| bank | 200 |",
    ]
    for row in table_rows:
        assert any(row in draft.content for draft in drafts)

    tabbed = chunk_text(
        "header\tvalue\ncash\t100\nbank\t200",
        chunk_size=16,
        chunk_overlap=0,
        metadata={"title": "Ledger"},
    )
    assert all(draft.metadata["section_title"] == "Ledger" for draft in tabbed)
    assert any("cash\t100" in draft.content for draft in tabbed)
    assert any("bank\t200" in draft.content for draft in tabbed)


def test_embedding_provider_carries_configured_index_version() -> None:
    settings = get_settings()
    provider = create_embedding_provider(settings)
    assert provider.index_version == settings.embedding_index_version
    assert provider.name == settings.embedding_model
    assert provider.dimension == settings.default_embedding_dim


def _superuser(user_id: str = "owner-1") -> UserContext:
    return UserContext(
        user_id=user_id,
        username="owner",
        is_superuser=True,
        tenant_id="default",
    )


async def _seed_document(
    db,
    provider: EmbeddingProvider,
    *,
    contents: tuple[str, ...] = ("audit revenue report",),
    model: str | None = None,
    base_index_version: str | None = None,
    record_dim: int | None = None,
    record_index_version: str | None = None,
    owner_id: str | None = None,
) -> tuple[KnowledgeBase, Document]:
    owner = owner_id or f"owner-{new_id()}"
    base = KnowledgeBase(
        id=new_id(),
        name=f"retrieval-{new_id()}",
        description="",
        owner_id=owner,
        tenant_id="default",
        access_scope="private",
        status="active",
        is_personal=True,
        embedding_model=model or provider.name,
        index_version=base_index_version or provider.index_version,
        chunk_size=900,
        chunk_overlap=120,
    )
    document = Document(
        id=new_id(),
        knowledge_base_id=base.id,
        owner_id=owner,
        tenant_id="default",
        filename="policy.txt",
        content_type="text/plain",
        size=sum(len(content) for content in contents),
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
    vectors = await provider.embed(list(contents))
    for index, (content, vector) in enumerate(zip(contents, vectors, strict=True)):
        chunk = DocumentChunk(
            id=new_id(),
            document_id=document.id,
            knowledge_base_id=base.id,
            version=1,
            chunk_index=index,
            content=content,
            char_count=len(content),
            chunk_metadata={"chunk_index": index, "section": "Policy"},
        )
        db.add(chunk)
        await db.flush()
        db.add(
            EmbeddingRecord(
                id=new_id(),
                chunk_id=chunk.id,
                model=model or provider.name,
                dim=record_dim if record_dim is not None else len(vector),
                index_version=record_index_version or provider.index_version,
                vector=vector,
            )
        )
    await db.commit()
    return base, document


def _retrieval_settings():
    return get_settings().model_copy(
        update={
            "retrieval_metrics_enabled": False,
            "knowledge_adjacent_merge": False,
            "knowledge_relevance_threshold": 0.0,
        }
    )


async def test_retrieval_degrades_instead_of_422_on_model_mismatch(client, db) -> None:
    """A stale generation/model never raises 422; authorized keyword retrieval wins."""

    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    base, _ = await _seed_document(db, provider, model="other-model")
    service = RetrievalService(
        db,
        settings=_retrieval_settings(),
        index=None,
        embedding_provider=provider,
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_superuser(base.owner_id),
    )
    assert outcome.chunks
    assert outcome.diagnostics.mode == "keyword"
    assert outcome.diagnostics.error_code == "vector_disabled"


async def test_retrieval_degrades_instead_of_422_on_dimension_mismatch(client, db) -> None:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    base, _ = await _seed_document(db, provider, record_dim=128)
    service = RetrievalService(
        db,
        settings=_retrieval_settings(),
        index=None,
        embedding_provider=provider,
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_superuser(base.owner_id),
    )
    assert outcome.chunks
    assert outcome.diagnostics.mode == "keyword"


async def test_retrieval_degrades_instead_of_422_on_index_version_mismatch(client, db) -> None:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384", index_version="1")
    base, _ = await _seed_document(db, provider, base_index_version="2")
    service = RetrievalService(
        db,
        settings=_retrieval_settings(),
        index=None,
        embedding_provider=provider,
    )
    outcome = await service.search_with_diagnostics(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_superuser(base.owner_id),
    )
    assert outcome.chunks
    assert outcome.diagnostics.mode == "keyword"


async def test_search_uses_configured_top_k_and_merges_adjacent_chunks(client, db) -> None:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384")
    base, _ = await _seed_document(
        db,
        provider,
        contents=(
            "audit revenue report",
            "audit revenue follow up",
            "completely different",
        ),
    )
    settings = get_settings().model_copy(
        update={
            "knowledge_top_k": 2,
            "knowledge_relevance_threshold": 0.0,
            "knowledge_adjacent_merge": True,
            "knowledge_max_evidence_tokens": 10000,
        }
    )
    service = KnowledgeService(db, embedding_provider=provider, settings=settings)
    results = await service.search(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_superuser(base.owner_id),
    )
    assert len(results) == 1
    assert results[0].metadata["merged_chunk_ids"]
    assert results[0].metadata["merged_count"] == 2
    assert "audit revenue report" in results[0].content
    assert "audit revenue follow up" in results[0].content


async def test_search_degrades_to_keyword_when_vector_index_is_absent(client, db) -> None:
    provider = HashEmbeddingProvider(dimension=384, name="hash-384", index_version="1")
    base, _ = await _seed_document(db, provider, record_index_version="9")
    service = KnowledgeService(db, embedding_provider=provider)
    results = await service.search(
        knowledge_base_ids=[base.id],
        query="audit revenue",
        user=_superuser(base.owner_id),
    )
    # No Qdrant/generation is configured here: the shared RetrievalService
    # degrades to authorized keyword retrieval over the SQLite chunks.
    assert results
    assert results[0].metadata["retrieval_source"] == "keyword"
    assert results[0].metadata["document_version"] == 1
