from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

# Register index_generations / retrieval_metrics with Base.metadata. The
# canonical model registry is maintained by the foundation team; importing the
# retrieval package here guarantees auto-create and Alembic see the tables
# whenever the knowledge service loads at startup.
import app.modules.retrieval  # noqa: E402,F401
from app.core.contracts import RetrievalChunk

_TOKEN = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.IGNORECASE)


class Reranker(Protocol):
    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievalChunk],
        *,
        top_k: int,
    ) -> list[RetrievalChunk]: ...


@dataclass(frozen=True)
class RetrievalCandidate:
    chunk_id: str
    document_id: str
    document_title: str
    knowledge_base_id: str
    content: str
    vector: Sequence[float]
    metadata: dict[str, Any] = field(default_factory=dict)
    document_metadata: dict[str, Any] = field(default_factory=dict)
    document_version: int = 1


def tokens(text: str) -> set[str]:
    return {match.lower() for match in _TOKEN.findall(text or "")}


def keyword_overlap(query: str, content: str) -> float:
    query_tokens = tokens(query)
    if not query_tokens:
        return 0.0
    content_tokens = tokens(content)
    if not content_tokens:
        return 0.0
    return len(query_tokens & content_tokens) / len(query_tokens)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = math.fsum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(math.fsum(value * value for value in left))
    right_norm = math.sqrt(math.fsum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def _metadata_matches(
    candidate: RetrievalCandidate, metadata_filter: Mapping[str, Any]
) -> bool:
    for key, expected in metadata_filter.items():
        if key == "document_id":
            actual: Any = candidate.document_id
        elif key == "knowledge_base_id":
            actual = candidate.knowledge_base_id
        elif key == "document_version":
            actual = candidate.document_version
        else:
            actual = candidate.document_metadata.get(key)
        if actual != expected:
            return False
    return True


@dataclass(frozen=True)
class HeuristicReranker:
    """Deterministic reranker combining the retrieval score and keyword overlap."""

    vector_weight: float = 0.7
    keyword_weight: float = 0.3

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievalChunk],
        *,
        top_k: int,
    ) -> list[RetrievalChunk]:
        rescored: list[tuple[float, RetrievalChunk]] = []
        for chunk in chunks:
            keyword = keyword_overlap(query, chunk.content)
            score = self.vector_weight * max(0.0, chunk.score) + self.keyword_weight * keyword
            rescored.append((score, chunk))
        rescored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        limit = max(1, int(top_k))
        return [
            chunk.model_copy(update={"score": round(score, 6)})
            for score, chunk in rescored[:limit]
        ]


def rrf_fuse(
    vector_hits: Sequence[RetrievalChunk],
    keyword_hits: Sequence[RetrievalChunk],
    *,
    k: int = 60,
    vector_weight: float = 1.0,
    keyword_weight: float = 1.0,
    limit: int | None = None,
) -> list[RetrievalChunk]:
    """Reciprocal-rank fusion of two independently ordered hit lists.

    ``k`` is the RRF constant (60 is the common default). Scores are fused per
    ``chunk_id``; content and metadata come from the vector hit when present,
    otherwise from the keyword hit. Both source ranks are retained in metadata
    for diagnostics. Ties are resolved by chunk id so output is deterministic.
    """

    constant = max(1, int(k))
    fused: dict[str, RetrievalChunk] = {}
    scores: dict[str, float] = {}
    vector_rank: dict[str, int] = {}
    keyword_rank: dict[str, int] = {}

    for rank, hit in enumerate(vector_hits, start=1):
        previous = fused.get(hit.chunk_id)
        if previous is None or hit.score > previous.score:
            fused[hit.chunk_id] = hit
        vector_rank[hit.chunk_id] = rank
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + vector_weight / (
            constant + rank
        )

    for rank, hit in enumerate(keyword_hits, start=1):
        fused.setdefault(hit.chunk_id, hit)
        keyword_rank[hit.chunk_id] = rank
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + keyword_weight / (
            constant + rank
        )

    ordered = sorted(fused.values(), key=lambda hit: (-scores[hit.chunk_id], hit.chunk_id))
    if limit is not None:
        ordered = ordered[: max(1, int(limit))]
    results: list[RetrievalChunk] = []
    for hit in ordered:
        metadata = {
            **hit.metadata,
            "fusion": "rrf",
            "vector_rank": vector_rank.get(hit.chunk_id),
            "keyword_rank": keyword_rank.get(hit.chunk_id),
        }
        results.append(
            hit.model_copy(
                update={"score": round(scores[hit.chunk_id], 8), "metadata": metadata}
            )
        )
    return results


class LocalVectorStore:
    """Brute-force local vector search over preloaded embedding candidates."""

    def __init__(
        self,
        *,
        mode: str = "hybrid",
        vector_weight: float = 0.7,
        keyword_weight: float = 0.3,
        threshold: float = 0.0,
        reranker: Reranker | None = None,
        max_evidence_chars: int | None = None,
    ) -> None:
        self.mode = (mode or "hybrid").lower()
        self.vector_weight = vector_weight
        self.keyword_weight = keyword_weight
        self.threshold = threshold
        self.reranker = reranker
        self.max_evidence_chars = (
            max(1, int(max_evidence_chars)) if max_evidence_chars is not None else None
        )

    def _score(self, query: str, query_vector: Sequence[float], candidate: RetrievalCandidate) -> float:
        cosine = max(0.0, cosine_similarity(query_vector, candidate.vector))
        if self.mode in {"vector", "embedding"}:
            return cosine
        keyword = keyword_overlap(query, candidate.content)
        if self.mode in {"keyword", "fulltext", "text"}:
            return keyword
        return self.vector_weight * cosine + self.keyword_weight * keyword

    async def search(
        self,
        *,
        query: str,
        query_vector: Sequence[float],
        candidates: Sequence[RetrievalCandidate],
        top_k: int = 5,
        metadata_filter: Mapping[str, Any] | None = None,
    ) -> list[RetrievalChunk]:
        scored: list[tuple[float, RetrievalCandidate]] = []
        for candidate in candidates:
            if metadata_filter and not _metadata_matches(candidate, metadata_filter):
                continue
            score = self._score(query, query_vector, candidate)
            if score <= 0.0 or score < self.threshold:
                continue
            scored.append((score, candidate))
        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        limit = max(1, int(top_k))
        chunks = [
            RetrievalChunk(
                chunk_id=candidate.chunk_id,
                document_id=candidate.document_id,
                document_title=candidate.document_title,
                knowledge_base_id=candidate.knowledge_base_id,
                content=candidate.content,
                score=round(score, 6),
                metadata={
                    **candidate.metadata,
                    "document_version": candidate.document_version,
                },
            )
            for score, candidate in scored[:limit]
        ]
        if self.reranker is not None and chunks:
            return await self.reranker.rerank(query, chunks, top_k=limit)
        return chunks

    def merge_adjacent(
        self,
        chunks: Sequence[RetrievalChunk],
        *,
        max_chars: int | None = None,
    ) -> list[RetrievalChunk]:
        """Merge consecutive chunks of the same document after retrieval.

        ``chunk_index`` metadata establishes adjacency; when it is absent the
        candidate order is used. Merged content never exceeds ``max_chars``
        (a character proxy for the evidence token budget). The first chunk's id
        and score are retained, while all merged ids are recorded in metadata.
        """
        budget = self.max_evidence_chars if max_chars is None else max_chars
        if budget is not None:
            budget = max(1, int(budget))
        ordered = list(chunks)
        if not ordered:
            return []

        groups: dict[str, list[tuple[int, RetrievalChunk]]] = {}
        document_order: list[str] = []
        for position, chunk in enumerate(ordered):
            if chunk.document_id not in groups:
                groups[chunk.document_id] = []
                document_order.append(chunk.document_id)
            raw_index = chunk.metadata.get("chunk_index")
            index = raw_index if isinstance(raw_index, int) else position
            groups[chunk.document_id].append((index, chunk))

        merged: list[RetrievalChunk] = []
        for document_id in document_order:
            entries = sorted(groups[document_id], key=lambda item: item[0])
            head: RetrievalChunk | None = None
            head_index = 0
            head_content = ""
            merged_ids: list[str] = []

            def flush() -> None:
                nonlocal head, head_content, merged_ids
                if head is None:
                    return
                metadata = {
                    **head.metadata,
                    "merged_chunk_ids": merged_ids,
                    "merged_count": len(merged_ids),
                }
                merged.append(
                    head.model_copy(
                        update={"content": head_content, "metadata": metadata}
                    )
                )
                head = None
                head_content = ""
                merged_ids = []

            for index, chunk in entries:
                if head is not None:
                    separator = "\n\n" if head_content and chunk.content else ""
                    candidate_content = f"{head_content}{separator}{chunk.content}"
                    adjacent = index == head_index + 1
                    within_budget = budget is None or len(candidate_content) <= budget
                    if adjacent and within_budget:
                        head_content = candidate_content
                        merged_ids.append(chunk.chunk_id)
                        head_index = index
                        continue
                    flush()
                head = chunk
                head_index = index
                head_content = chunk.content
                merged_ids = [chunk.chunk_id]
            flush()

        merged.sort(key=lambda chunk: (-chunk.score, chunk.chunk_id))
        return merged
