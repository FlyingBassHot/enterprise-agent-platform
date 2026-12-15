"""Document-job handlers wired to the unified job outbox/worker.

Job persistence, claims, leases, retries and the worker loop belong to
``app.modules.jobs`` (w41b). This module only submits jobs through the shared
outbox and registers handlers against :class:`JobContext`.

Handlers are idempotent and version-fenced: payloads carry the document version
(and index generation where relevant), and a stale run is a no-op so a delayed
retry cannot overwrite a newer index.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.infrastructure.storage.base import StorageBackend
from app.modules.jobs.handlers import JobContext, JobError, register_job_handler
from app.modules.jobs.outbox import (
    build_job_key,
    enqueue_document_index,
    enqueue_document_parse,
    enqueue_outbox_job,
)
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.knowledge.ingestion import DocumentIngestor, IngestionOutcome
from app.modules.knowledge.ingestion_vision import VisionMarkdownExtractor
from app.modules.knowledge.models import DocumentChunk
from app.modules.knowledge.storage_models import UserStoredObject
from app.modules.knowledge.storage_service import UserObjectStore
from app.modules.retrieval.indexer import KnowledgeIndexer

logger = get_logger(__name__)

DOCUMENT_JOB_TYPES = (
    "document_parse",
    "image_parse",
    "document_index",
    "index_delete",
    "storage_cleanup",
)


# ------------------------------------------------------------------- submission


async def enqueue_document_job(
    db: AsyncSession,
    *,
    user_id: str,
    job_type: str,
    resource_id: str,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    priority: int = 0,
) -> Any:
    """Submit through the unified outbox in the caller's transaction.

    Never commits; the caller commits its business write and this job together.
    """

    if not user_id:
        raise ValueError("文档作业必须提供所属 user_id")
    return await enqueue_outbox_job(
        db,
        user_id=user_id,
        job_type=job_type,
        resource_id=resource_id,
        payload=dict(payload or {}),
        idempotency_key=idempotency_key
        or build_job_key(job_type, resource_id, payload.get("version", "") if payload else ""),
        priority=priority,
    )


async def enqueue_parse(
    db: AsyncSession, *, user_id: str, document_id: str, version: int
) -> Any:
    return await enqueue_document_parse(
        db, user_id=user_id, document_id=document_id, version=version
    )


async def enqueue_index(
    db: AsyncSession,
    *,
    user_id: str,
    document_id: str,
    version: int,
    generation: str | int,
) -> Any:
    return await enqueue_document_index(
        db,
        user_id=user_id,
        document_id=document_id,
        version=version,
        generation=generation,
    )


# --------------------------------------------------------------------- helpers


def _version(ctx: JobContext) -> int:
    value = ctx.payload.get("version") or ctx.payload.get("target_version") or 1
    return max(1, int(value))


def _optional_version(ctx: JobContext) -> int | None:
    """payload version for a version-scoped delete; ``None`` means all versions."""

    value = ctx.payload.get("version")
    if value is None:
        value = ctx.payload.get("target_version")
    if value is None or value == "":
        return None
    version = int(value)
    return version if version > 0 else None


def _document_id(ctx: JobContext) -> str:
    return str(ctx.payload.get("document_id") or ctx.resource_id or "")


async def build_document_ingestor(
    db: AsyncSession,
    *,
    storage: StorageBackend | None = None,
    embeddings: EmbeddingProvider | None = None,
    settings: Settings | None = None,
) -> DocumentIngestor:
    """Ingestor with the explicitly bound Vision role for image documents.

    Role/provider resolution is a short DB phase; the returned Vision gateway
    holds a prepared provider. Callers that own pending writes (reprocess saves
    a version first) must keep their transaction, so this builder never rolls
    back; job handlers do that explicitly before the long external parse.
    """

    ingestor = DocumentIngestor(
        db, storage=storage, embeddings=embeddings, settings=settings
    )
    try:
        from app.modules.knowledge.ingestion_vision import PreparedModelGateway
        from app.modules.model.rag_roles import ROLE_VISION, RagRoleService
        from app.modules.model.service import ModelService

        role = await RagRoleService(db).resolve(ROLE_VISION)
        if role.available and role.config_id:
            service = ModelService(db)
            resolved = await service.resolve(role.config_id)
            provider = await service._provider_instance(role.config_id)
            ingestor.vision = VisionMarkdownExtractor(
                PreparedModelGateway(provider, resolved),
                model_config_id=role.config_id,
            )
    except Exception as exc:  # noqa: BLE001 - vision is optional; OCR remains fallback
        logger.info(
            "vision role unavailable for document parsing",
            extra={"error": str(exc)},
        )
    return ingestor


def _finish(outcome: IngestionOutcome, job_type: str) -> dict[str, Any]:
    if outcome.status in {"stale", "skipped", "missing"}:
        logger.info(
            "document job skipped by version fence",
            extra={
                "job_type": job_type,
                "status": outcome.status,
                "document_id": outcome.document_id,
            },
        )
        return {"status": outcome.status, "document_id": outcome.document_id}
    if outcome.status == "failed":
        retryable = outcome.error_code not in {
            "unsupported_document_type",
            "document_too_large",
            "document_parse_error",
        }
        raise JobError(
            outcome.error_code or "document_ingestion_failed",
            outcome.error or "文档作业失败",
            retryable=retryable,
        )
    return {
        "status": outcome.status,
        "document_id": outcome.document_id,
        "version": outcome.version,
        "chunk_count": outcome.chunk_count,
    }


# --------------------------------------------------------------------- handlers


async def handle_document_parse(ctx: JobContext) -> dict[str, Any]:
    ctx.raise_if_stopped()
    document_id = _document_id(ctx)
    version = _version(ctx)
    async with ctx.session_factory() as db:
        ingestor = await build_document_ingestor(db)
        # The job session holds no pending writes; close the role-resolution
        # read transaction before the long external vision call.
        await db.rollback()
        outcome = await ingestor.parse_version(document_id, version, promote=True)
    ctx.raise_if_stopped()
    return _finish(outcome, "document_parse")


async def handle_image_parse(ctx: JobContext) -> dict[str, Any]:
    return await handle_document_parse(ctx)


async def handle_document_index(ctx: JobContext) -> dict[str, Any]:
    ctx.raise_if_stopped()
    document_id = _document_id(ctx)
    version = _version(ctx)
    async with ctx.session_factory() as db:
        ingestor = await build_document_ingestor(db)
        outcome = await ingestor.index_version(
            document_id,
            version,
            promote=True,
            job_id=ctx.job_id,
            lease_token=ctx.lease_token,
        )
    ctx.raise_if_stopped()
    return _finish(outcome, "document_index")


async def handle_index_delete(ctx: JobContext) -> dict[str, Any]:
    ctx.raise_if_stopped()
    document_id = _document_id(ctx)
    version = _optional_version(ctx)
    async with ctx.session_factory() as db:
        # Qdrant first: a failure leaves SQL chunks in place and the job retries;
        # a retry repeats the Qdrant filter delete (idempotent) before SQL.
        vector = await KnowledgeIndexer(db).delete_document_points(
            document_id, version=version
        )
        ingestor = DocumentIngestor(db)
        deleted = await _delete_sql_versions(db, ingestor, document_id, version)
    result: dict[str, Any] = {
        "status": "deleted" if vector.get("deleted") else "skipped",
        "document_id": document_id,
        "version": version,
        "deleted_chunks": deleted,
        "qdrant": vector,
    }
    if not vector.get("deleted"):
        result["reason"] = vector.get("reason", "")
    return result


async def _delete_sql_versions(
    db: AsyncSession,
    ingestor: DocumentIngestor,
    document_id: str,
    version: int | None,
) -> int:
    if version is not None:
        return await ingestor.delete_version_index(document_id, version)
    versions = list(
        (
            await db.scalars(
                select(DocumentChunk.version)
                .where(DocumentChunk.document_id == document_id)
                .distinct()
            )
        ).all()
    )
    deleted = 0
    for item in versions:
        deleted += await ingestor.delete_version_index(document_id, int(item))
    return deleted


async def handle_storage_cleanup(ctx: JobContext) -> dict[str, Any]:
    ctx.raise_if_stopped()
    limit = min(500, max(1, int(ctx.payload.get("limit", 100))))
    removal: list[str] = []
    async with ctx.session_factory() as db:
        store = UserObjectStore(db)
        rows = list(
            (
                await db.scalars(
                    select(UserStoredObject)
                    .where(UserStoredObject.ref_count <= 0)
                    .order_by(UserStoredObject.created_at)
                    .limit(limit)
                )
            ).all()
        )
        for row in rows:
            removal.append(row.storage_key)
            await store.delete_orphan(row)
        await db.commit()
    return {"status": "cleaned", "deleted_objects": len(removal)}


def register_document_job_handlers() -> None:
    """Register all document handlers with the unified worker.

    w41b's startup loads this module and calls this function; keeping it
    explicit avoids import side effects during tests/migrations.
    """

    register_job_handler("document_parse", handle_document_parse)
    register_job_handler("image_parse", handle_image_parse)
    register_job_handler("document_index", handle_document_index)
    register_job_handler("index_delete", handle_index_delete)
    register_job_handler("storage_cleanup", handle_storage_cleanup)


__all__ = [
    "DOCUMENT_JOB_TYPES",
    "enqueue_document_job",
    "enqueue_index",
    "enqueue_parse",
    "handle_document_index",
    "handle_document_parse",
    "handle_image_parse",
    "handle_index_delete",
    "handle_storage_cleanup",
    "register_document_job_handlers",
]
