from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.modules.retrieval.models import IndexGeneration
from app.modules.retrieval.qdrant import QdrantHttpClient, build_qdrant_client

logger = get_logger(__name__)

COLLECTION_ALIASES: dict[str, str] = {
    "knowledge": "knowledge_chunks_v1",
    "memory": "user_memories_v1",
}

PAYLOAD_INDEXES: dict[str, dict[str, str]] = {
    "knowledge": {
        "user_id": "keyword",
        "scope": "keyword",
        "knowledge_base_id": "keyword",
        "document_id": "keyword",
        "chunk_id": "keyword",
        "status": "keyword",
        "index_version": "keyword",
        "content_version": "integer",
        "chunk_index": "integer",
    },
    "memory": {
        "user_id": "keyword",
        "scope": "keyword",
        "scope_key": "keyword",
        "agent_id": "keyword",
        "workspace_id": "keyword",
        "memory_id": "keyword",
        "status": "keyword",
        "index_version": "keyword",
        "content_version": "integer",
        "kind": "keyword",
    },
}

_ACTIVATABLE = {"building", "retired", "rolled_back"}


def alias_for(settings: Settings, kind: str) -> str:
    if kind == "knowledge":
        return settings.qdrant_knowledge_collection or COLLECTION_ALIASES["knowledge"]
    if kind == "memory":
        return settings.qdrant_memory_collection or COLLECTION_ALIASES["memory"]
    raise ValidationError(f"Unsupported retrieval collection kind: {kind}")


def kind_for_alias(settings: Settings, alias: str) -> str | None:
    for kind in COLLECTION_ALIASES:
        if alias_for(settings, kind) == alias:
            return kind
    return None


def _generation_name() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"g{stamp}_{secrets.token_hex(4)}"


def _int_stat(stats: dict[str, Any], key: str) -> int:
    value = stats.get(key, 0)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class IndexGenerationService:
    """Generation state machine with CAS activation and rollback.

    Activation rules (enforced before QA):

    * only a *fully built* generation may switch: ``build_complete`` must be
      true and expected/indexed counts must agree;
    * no incremental write may still be pending (``pending_writes == 0``);
    * the Qdrant point count must match the recorded count;
    * the target row is CAS-moved ``building|retired|rolled_back -> activating``,
      then the previous active row is CAS-retired and the target CAS-activated in
      one transaction. A partial unique index allows at most one ``active`` row
      per logical collection, so concurrent activations cannot both win;
    * alias updates never decide which generation queries use. Retrieval pins
      the SQL-committed generation/physical collection and fails closed when the
      alias does not match (see ``RetrievalService``).
    """

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        index: QdrantHttpClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.index = index if index is not None else build_qdrant_client(self.settings)

    def _require_index(self) -> QdrantHttpClient:
        if self.index is None:
            raise ValidationError(
                "Qdrant is not configured (APP_QDRANT_URL is empty); "
                "vector indexing and generation switching are unavailable"
            )
        return self.index

    async def _ensure_physical_collection(
        self, *, kind: str, physical_collection: str, dimension: int
    ) -> None:
        index = self._require_index()
        await index.create_collection(physical_collection, dimension=dimension)
        for field, schema in PAYLOAD_INDEXES[kind].items():
            await index.create_payload_index(physical_collection, field, schema)

    # ------------------------------------------------------------------ queries

    async def get(self, generation_id: str) -> IndexGeneration:
        row = await self.db.get(IndexGeneration, generation_id)
        if row is None:
            raise NotFoundError("Index generation not found")
        return row

    async def list(self, *, collection: str | None = None) -> list[IndexGeneration]:
        statement = select(IndexGeneration).order_by(
            IndexGeneration.created_at.desc(), IndexGeneration.generation.desc()
        )
        if collection:
            statement = statement.where(IndexGeneration.collection == collection)
        return list((await self.db.scalars(statement)).all())

    async def active(self, collection: str) -> IndexGeneration | None:
        statement = (
            select(IndexGeneration)
            .where(
                IndexGeneration.collection == collection,
                IndexGeneration.status == "active",
            )
            .order_by(IndexGeneration.activated_at.desc().nullslast())
            .limit(1)
        )
        return await self.db.scalar(statement)

    async def active_for_kind(self, kind: str) -> IndexGeneration | None:
        return await self.active(alias_for(self.settings, kind))

    # ----------------------------------------------------------------- commands

    async def create(
        self,
        *,
        kind: str,
        provider: str,
        model: str,
        dimension: int,
        index_version: str,
        created_by: str | None = None,
        role_identity: dict[str, Any] | None = None,
    ) -> IndexGeneration:
        if kind not in COLLECTION_ALIASES:
            raise ValidationError(f"Unsupported retrieval collection kind: {kind}")
        if dimension <= 0:
            raise ValidationError("Index generation dimension must be positive")
        alias = alias_for(self.settings, kind)
        name = _generation_name()
        physical = f"{alias}__{name}"
        await self._ensure_physical_collection(
            kind=kind, physical_collection=physical, dimension=dimension
        )
        row = IndexGeneration(
            collection=alias,
            generation=name,
            physical_collection=physical,
            provider=provider,
            model=model,
            dimension=dimension,
            index_version=index_version,
            status="building",
            created_by=created_by,
            stats={
                "kind": kind,
                "build_complete": False,
                "pending_writes": 0,
                "indexed_points": 0,
                "expected_points": 0,
                "errors": [],
                # Safe identity only: provider/model/dimension/index version.
                # Base URLs and decrypted keys never reach this JSON column.
                "embedding_role": role_identity or {},
            },
        )
        self.db.add(row)
        await self.db.flush()
        logger.info(
            "index generation created",
            extra={
                "event": "index_generation",
                "collection": alias,
                "generation": name,
                "physical_collection": physical,
                "dimension": dimension,
            },
        )
        return row

    async def set_stats(
        self, generation_id: str, stats: dict[str, Any], *, commit: bool = False
    ) -> IndexGeneration:
        row = await self.get(generation_id)
        row.stats = {**(row.stats or {}), **stats}
        await self.db.flush()
        if commit:
            await self.db.commit()
        return row

    async def mark_incremental_started(self, generation_id: str) -> None:
        """Register an in-flight incremental write so activation waits for it."""

        row = await self.get(generation_id)
        stats = dict(row.stats or {})
        stats["pending_writes"] = _int_stat(stats, "pending_writes") + 1
        stats["last_incremental_started_at"] = datetime.now(UTC).isoformat()
        row.stats = stats
        await self.db.flush()

    async def mark_incremental_finished(
        self, generation_id: str, *, points: int, failed: bool = False
    ) -> None:
        row = await self.get(generation_id)
        stats = dict(row.stats or {})
        pending = max(0, _int_stat(stats, "pending_writes") - 1)
        stats["pending_writes"] = pending
        if failed:
            stats["last_incremental_error"] = datetime.now(UTC).isoformat()
            stats["errors"] = (list(stats.get("errors") or []) + ["incremental write failed"])[-10:]
        else:
            stats["indexed_points"] = int(points)
            stats["points"] = int(points)
            stats["last_incremental_finished_at"] = datetime.now(UTC).isoformat()
        row.stats = stats
        await self.db.flush()

    async def fail(self, generation_id: str, error: str) -> IndexGeneration:
        row = await self.get(generation_id)
        row.status = "failed"
        row.stats = {**(row.stats or {}), "error": error[:1000]}
        await self.db.flush()
        return row

    async def _assert_ready_to_activate(self, row: IndexGeneration) -> None:
        stats = row.stats or {}
        problems: list[str] = []
        if not stats.get("build_complete"):
            problems.append("full build has not completed")
        expected = _int_stat(stats, "expected_points")
        indexed = _int_stat(stats, "indexed_points")
        if indexed != expected:
            problems.append(f"indexed points {indexed} != expected {expected}")
        if _int_stat(stats, "pending_writes") > 0:
            problems.append("incremental writes are still pending")
        if problems:
            raise ConflictError(
                "Index generation is not ready to activate: " + "; ".join(problems),
                details={"generation": row.generation, "stats": stats},
            )
        index = self._require_index()
        actual = await index.count(row.physical_collection)
        if actual != indexed:
            raise ConflictError(
                "Qdrant point count does not match the recorded build; rebuild or resync "
                f"before activation ({actual} != {indexed})",
                details={
                    "generation": row.generation,
                    "physical_collection": row.physical_collection,
                },
            )

    async def activate(self, generation_id: str) -> IndexGeneration:
        row = await self.get(generation_id)
        # A rollback expires the ORM instance; reading an expired attribute on
        # an async session would attempt sync IO. Keep plain values for the
        # failure-recovery paths that run after commit/rollback.
        row_id = row.id
        physical_collection = row.physical_collection
        if row.status == "active":
            return row
        if row.status == "activating":
            raise ConflictError("Index generation activation is already in progress")
        if row.status not in _ACTIVATABLE:
            raise ConflictError(f"Cannot activate an index generation in status {row.status}")
        await self._assert_ready_to_activate(row)
        alias = row.collection
        previous = await self.active(alias)
        if previous is not None and previous.id == row_id:
            return row
        index = self._require_index()

        original_status = row.status
        marked = await self.db.execute(
            update(IndexGeneration)
            .where(
                IndexGeneration.id == row_id,
                IndexGeneration.status == original_status,
            )
            .values(status="activating")
            .execution_options(synchronize_session=False)
        )
        if marked.rowcount != 1:
            await self.db.rollback()
            raise ConflictError("Another activation changed this generation; retry")
        await self.db.commit()

        try:
            await self._finalize_activation(
                generation_id=row_id,
                alias=alias,
                previous_id=previous.id if previous else None,
            )
        except Exception as exc:
            await self.db.rollback()
            # Leave the row in activating only if the DB itself is broken; a
            # recoverable failure restores the pre-activation status so ops can
            # retry without a restart.
            await self._restore_status(row_id, original_status)
            await self._best_effort_alias_sync(alias)
            logger.exception("index generation activation failed")
            if isinstance(exc, ConflictError):
                raise
            raise ConflictError(
                "Index generation activation failed; the previous generation remains "
                f"active ({type(exc).__name__}: {exc})"
            ) from exc

        try:
            await index.switch_alias(alias=alias, collection=physical_collection)
        except Exception as exc:  # noqa: BLE001
            logger.exception("index alias switch failed after SQL activation")
            # ``_finalize_activation`` already committed; there is no open
            # transaction to roll back here.
            # Queries pin the SQL-committed generation, so they are already on
            # the new model. Roll back SQL to the previous generation to keep SQL
            # and alias consistent, then retry the alias once.
            if previous is not None:
                await self._revert_to_previous(
                    generation_id=row_id, previous_id=previous.id
                )
            else:
                await self._revert_to_no_active(row_id)
            await self._best_effort_alias_sync(alias)
            raise ConflictError(
                "Index alias switch failed; activation rolled back to the previous "
                f"generation ({type(exc).__name__}: {exc})"
            ) from exc

        await self.db.refresh(row)
        logger.info(
            "index generation activated",
            extra={
                "event": "index_generation",
                "collection": alias,
                "generation": row.generation,
                "physical_collection": row.physical_collection,
                "index_version": row.index_version,
            },
        )
        return row

    async def _finalize_activation(
        self, *, generation_id: str, alias: str, previous_id: str | None
    ) -> None:
        now = datetime.now(UTC)
        if previous_id is not None:
            retired = await self.db.execute(
                update(IndexGeneration)
                .where(
                    IndexGeneration.id == previous_id,
                    IndexGeneration.collection == alias,
                    IndexGeneration.status == "active",
                )
                .values(status="retired", retired_at=now)
                .execution_options(synchronize_session=False)
            )
            if retired.rowcount != 1:
                raise ConflictError(
                    "The active generation changed during activation; retry"
                )
        activated = await self.db.execute(
            update(IndexGeneration)
            .where(
                IndexGeneration.id == generation_id,
                IndexGeneration.status == "activating",
            )
            .values(status="active", activated_at=now, retired_at=None)
            .execution_options(synchronize_session=False)
        )
        if activated.rowcount != 1:
            raise ConflictError("Activation lost a concurrent race; retry")
        await self.db.commit()

    async def _restore_status(self, generation_id: str, status: str) -> None:
        try:
            await self.db.execute(
                update(IndexGeneration)
                .where(
                    IndexGeneration.id == generation_id,
                    IndexGeneration.status == "activating",
                )
                .values(status=status)
                .execution_options(synchronize_session=False)
            )
            await self.db.commit()
        except Exception:  # noqa: BLE001
            await self.db.rollback()
            logger.exception("failed to restore generation status")

    async def _revert_to_previous(self, *, generation_id: str, previous_id: str) -> None:
        now = datetime.now(UTC)
        try:
            await self.db.execute(
                update(IndexGeneration)
                .where(
                    IndexGeneration.id == generation_id,
                    IndexGeneration.status == "active",
                )
                .values(status="building", retired_at=now, activated_at=None)
                .execution_options(synchronize_session=False)
            )
            await self.db.execute(
                update(IndexGeneration)
                .where(
                    IndexGeneration.id == previous_id,
                    IndexGeneration.status == "retired",
                )
                .values(status="active", retired_at=None)
                .execution_options(synchronize_session=False)
            )
            await self.db.commit()
        except Exception:  # noqa: BLE001
            await self.db.rollback()
            logger.exception("failed to revert generation activation")

    async def _revert_to_no_active(self, generation_id: str) -> None:
        try:
            await self.db.execute(
                update(IndexGeneration)
                .where(
                    IndexGeneration.id == generation_id,
                    IndexGeneration.status == "active",
                )
                .values(status="building", activated_at=None)
                .execution_options(synchronize_session=False)
            )
            await self.db.commit()
        except Exception:  # noqa: BLE001
            await self.db.rollback()
            logger.exception("failed to revert generation activation")

    async def _best_effort_alias_sync(self, alias: str) -> None:
        if self.index is None:
            return
        try:
            active = await self.active(alias)
            current = await self.index.list_aliases()
            if active is None:
                if alias in current:
                    await self.index.update_aliases(
                        [{"delete_alias": {"alias_name": alias}}]
                    )
            elif current.get(alias) != active.physical_collection:
                await self.index.switch_alias(
                    alias=alias, collection=active.physical_collection
                )
        except Exception:  # noqa: BLE001
            logger.exception("best-effort alias reconciliation failed")

    async def rollback(
        self, *, kind: str | None = None, collection: str | None = None
    ) -> IndexGeneration:
        alias = collection or alias_for(self.settings, kind or "knowledge")
        current = await self.active(alias)
        if current is None:
            raise ConflictError("No active index generation to roll back from")
        candidates = list(
            (
                await self.db.scalars(
                    select(IndexGeneration)
                    .where(
                        IndexGeneration.collection == alias,
                        IndexGeneration.id != current.id,
                        IndexGeneration.status.in_(["retired", "rolled_back"]),
                        IndexGeneration.activated_at.is_not(None),
                    )
                    .order_by(IndexGeneration.activated_at.desc())
                    .limit(1)
                )
            ).all()
        )
        if not candidates:
            raise ConflictError("No previous index generation is available for rollback")
        target = candidates[0]
        # The previous generation was fully built when it was activated; its
        # collection is retained, so rollback is an alias + state swap only.
        index = self._require_index()
        now = datetime.now(UTC)
        retired = await self.db.execute(
            update(IndexGeneration)
            .where(
                IndexGeneration.id == current.id,
                IndexGeneration.collection == alias,
                IndexGeneration.status == "active",
            )
            .values(status="rolled_back", retired_at=now)
            .execution_options(synchronize_session=False)
        )
        if retired.rowcount != 1:
            await self.db.rollback()
            raise ConflictError("Active generation changed during rollback; retry")
        activated = await self.db.execute(
            update(IndexGeneration)
            .where(
                IndexGeneration.id == target.id,
                IndexGeneration.status.in_(["retired", "rolled_back"]),
            )
            .values(status="active", retired_at=None)
            .execution_options(synchronize_session=False)
        )
        if activated.rowcount != 1:
            await self.db.rollback()
            raise ConflictError("Rollback target changed concurrently; retry")
        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        try:
            await index.switch_alias(alias=alias, collection=target.physical_collection)
        except Exception as exc:  # noqa: BLE001
            logger.exception("index alias rollback failed after SQL rollback")
            await self._best_effort_alias_sync(alias)
            raise ConflictError(
                "Rollback SQL completed but the alias switch failed; ops must "
                f"re-sync the alias ({type(exc).__name__}: {exc})"
            ) from exc
        logger.warning(
            "index generation rolled back",
            extra={
                "event": "index_generation",
                "collection": alias,
                "from_generation": current.generation,
                "to_generation": target.generation,
            },
        )
        await self.db.refresh(target)
        return target

    async def retire(self, generation_id: str) -> IndexGeneration:
        row = await self.get(generation_id)
        if row.status == "active":
            raise ConflictError("Activate another generation before retiring the active one")
        if row.status == "activating":
            raise ConflictError("Cannot retire a generation while it is activating")
        row.status = "retired"
        row.retired_at = datetime.now(UTC)
        await self.db.flush()
        return row

    async def describe(self, kinds: Sequence[str] | None = None) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for kind in kinds or list(COLLECTION_ALIASES):
            alias = alias_for(self.settings, kind)
            active = await self.active(alias)
            result.append(
                {
                    "kind": kind,
                    "alias": alias,
                    "active": active,
                    "generations": await self.list(collection=alias),
                }
            )
        return result


__all__ = [
    "COLLECTION_ALIASES",
    "PAYLOAD_INDEXES",
    "IndexGenerationService",
    "alias_for",
    "kind_for_alias",
]
