"""Semantic recall hooks for long-term memory.

The SQLite tables stay authoritative. The §7 ``RetrievalService`` (Qdrant +
keyword fallback) is only a candidate generator: it returns memory ids, scores
and the index version it validated. ``MemoryService``/``MemoryLifecycleService``
re-read each id from SQLite and drop stale / unauthorized / deleted hits before
using the body.

Production entry points used here (no guessed module names):

* ``app.modules.retrieval.service.RetrievalService.search_memories``
* ``app.modules.retrieval.indexer.MemoryIndexer.index_memories`` /
  ``delete_memory``
* ``app.modules.retrieval.generations.IndexGenerationService.active_for_kind``
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.core.contracts import UserContext
from app.infrastructure.database.session import get_session_factory

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SemanticMemoryHit:
    """One index candidate; never trusted without a SQLite re-read.

    ``content_version == 0`` means "the retrieval service already verified the
    version in its own SQL pass" (its production contract); any positive value
    must still match the row before the body is used.
    """

    memory_id: str
    score: float
    content_version: int


@runtime_checkable
class MemorySemanticIndex(Protocol):
    """Minimal surface the memory module needs from §7 retrieval/vector index."""

    async def search(
        self,
        *,
        user_id: str,
        query: str,
        agent_id: str | None,
        workspace_id: str | None,
        limit: int,
        exclude_ids: set[str] | None = None,
    ) -> list[SemanticMemoryHit]: ...

    async def upsert(
        self,
        *,
        memory_id: str,
        user_id: str,
        content: str,
        content_version: int,
        scope: str,
        agent_id: str | None,
        workspace_id: str | None,
    ) -> None: ...

    async def delete(self, *, memory_id: str, user_id: str) -> None: ...


class RetrievalMemoryIndex:
    """Adapter over the §7 RetrievalService and MemoryIndexer.

    ``index``/``settings``/``session_factory`` are injectable for tests and for
    workers that already hold a §7 client; production defaults resolve them.
    """

    def __init__(
        self,
        *,
        session_factory: Any = None,
        index: Any = None,
        settings: Any = None,
        embedding_provider: Any = None,
    ) -> None:
        self._session_factory = session_factory
        self._index = index
        self._settings = settings
        self._embedding_provider = embedding_provider

    def _factory(self) -> Any:
        return self._session_factory or get_session_factory()

    async def search(
        self,
        *,
        user_id: str,
        query: str,
        agent_id: str | None,
        workspace_id: str | None,
        limit: int,
        exclude_ids: set[str] | None = None,
    ) -> list[SemanticMemoryHit]:
        from app.modules.retrieval.service import RetrievalService

        async with self._factory()() as db:
            service = RetrievalService(
                db,
                settings=self._settings,
                index=self._index,
                embedding_provider=self._embedding_provider,
            )
            try:
                from app.modules.permission.service import PermissionService

                user = await PermissionService(db).load_context(user_id)
            except Exception:  # noqa: BLE001 - owner-only fallback
                user = UserContext(user_id=user_id, username="")
            outcome = await service.search_memories_with_diagnostics(
                user=user,
                agent_id=agent_id,
                query=query,
                workspace_id=workspace_id,
                limit=limit,
            )
        return [
            SemanticMemoryHit(
                memory_id=item.id,
                score=float(item.relevance),
                # §7 validated owner/status/version in SQL before returning.
                content_version=0,
            )
            for item in outcome.memories
            if not exclude_ids or item.id not in exclude_ids
        ]

    async def upsert(
        self,
        *,
        memory_id: str,
        user_id: str,
        content: str,
        content_version: int,
        scope: str,
        agent_id: str | None,
        workspace_id: str | None,
    ) -> None:
        from app.modules.retrieval.generations import IndexGenerationService
        from app.modules.retrieval.indexer import MemoryIndexer

        async with self._factory()() as db:
            generation = await IndexGenerationService(
                db, settings=self._settings, index=self._index
            ).active_for_kind("memory")
            if generation is None:
                raise RuntimeError("no active memory index generation")
            await MemoryIndexer(
                db,
                settings=self._settings,
                index=self._index,
                embedding_provider=self._embedding_provider,
            ).index_memories([memory_id], generation_id=generation.id)
            await db.commit()

    async def delete(self, *, memory_id: str, user_id: str) -> None:
        from app.modules.retrieval.indexer import MemoryIndexer

        async with self._factory()() as db:
            await MemoryIndexer(
                db,
                settings=self._settings,
                index=self._index,
                embedding_provider=self._embedding_provider,
            ).delete_memory(memory_id)
            await db.commit()


_DEFAULT_INDEX: MemorySemanticIndex | None = None


def get_default_memory_index() -> MemorySemanticIndex | None:
    """Return the production §7 adapter (import failure = index not landed)."""

    global _DEFAULT_INDEX
    if _DEFAULT_INDEX is not None:
        return _DEFAULT_INDEX
    try:
        from app.modules.retrieval import indexer  # noqa: F401
        from app.modules.retrieval.service import RetrievalService  # noqa: F401
    except Exception:  # noqa: BLE001 - §7 may be absent at import time
        return None
    _DEFAULT_INDEX = RetrievalMemoryIndex()
    return _DEFAULT_INDEX


async def safe_search(
    index: MemorySemanticIndex | None,
    **kwargs: Any,
) -> list[SemanticMemoryHit] | None:
    """Return ``None`` when recall is unavailable (defer the semantic write)."""

    if index is None:
        return None
    try:
        hits = await index.search(**kwargs)
    except Exception:  # noqa: BLE001 - degradation must not break a run
        logger.warning("memory semantic recall failed", exc_info=True)
        return None
    cleaned: list[SemanticMemoryHit] = []
    for hit in hits or []:
        try:
            cleaned.append(
                SemanticMemoryHit(
                    memory_id=str(hit.memory_id),
                    score=float(hit.score),
                    content_version=int(hit.content_version),
                )
            )
        except (AttributeError, TypeError, ValueError):
            continue
    return cleaned


__all__ = [
    "MemorySemanticIndex",
    "RetrievalMemoryIndex",
    "SemanticMemoryHit",
    "get_default_memory_index",
    "safe_search",
]
