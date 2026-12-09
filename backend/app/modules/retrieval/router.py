"""Administrative retrieval/index operations (§12 unified RAG ops surface).

Integration point: include ``retrieval_admin_router`` in
``app/api/v1/router.py`` (``api_router.include_router(retrieval_admin_router)``).
The router is self-contained and intentionally not auto-mounted while the
router file is owned by another wave.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_superuser
from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import ValidationError
from app.infrastructure.database.session import get_db
from app.modules.jobs.outbox import build_job_key
from app.modules.jobs.service import JobService
from app.modules.jobs.wakeup import wake_jobs
from app.modules.retrieval.generations import (
    COLLECTION_ALIASES,
    IndexGenerationService,
    alias_for,
    kind_for_alias,
)
from app.modules.retrieval.models import IndexGeneration
from app.modules.retrieval.qdrant import build_qdrant_client
from app.modules.retrieval.roles import resolve_embedding_binding
from app.modules.retrieval.service import RetrievalService

router = APIRouter(prefix="/admin/retrieval", tags=["admin-retrieval"])

CollectionKind = Literal["knowledge", "memory"]
_RETRIEVAL_TASKS: set[asyncio.Task] = set()


class GenerationOut(BaseModel):
    id: str
    collection: str
    generation: str
    physical_collection: str
    provider: str
    model: str
    dimension: int
    index_version: str
    status: str
    created_by: str | None = None
    activated_at: Any | None = None
    retired_at: Any | None = None
    stats: dict[str, Any] = Field(default_factory=dict)
    created_at: Any | None = None
    updated_at: Any | None = None


class GenerationCreate(BaseModel):
    kind: CollectionKind
    provider: str | None = None
    model: str | None = None
    dimension: int | None = Field(default=None, ge=1)
    index_version: str | None = None


class RollbackRequest(BaseModel):
    kind: CollectionKind


def _out(row: IndexGeneration) -> GenerationOut:
    return GenerationOut(
        id=row.id,
        collection=row.collection,
        generation=row.generation,
        physical_collection=row.physical_collection,
        provider=row.provider,
        model=row.model,
        dimension=row.dimension,
        index_version=row.index_version,
        status=row.status,
        created_by=row.created_by,
        activated_at=row.activated_at,
        retired_at=row.retired_at,
        stats=row.stats or {},
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _service(db: AsyncSession) -> RetrievalService:
    return RetrievalService(db, settings=get_settings())


def _generations(db: AsyncSession) -> IndexGenerationService:
    settings = get_settings()
    return IndexGenerationService(
        db, settings=settings, index=build_qdrant_client(settings)
    )


@router.get("/status")
async def retrieval_status(
    probe: bool = Query(default=True),
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    service = _service(db)
    generations = _generations(db)
    payload: dict[str, Any] = {
        "config": {
            "aliases": {kind: alias_for(settings, kind) for kind in COLLECTION_ALIASES},
            "qdrant_configured": bool(settings.qdrant_url),
            "vector_enabled": settings.retrieval_vector_enabled,
            "embedding_provider": settings.embedding_provider,
            "embedding_model": settings.embedding_model,
            "embedding_dimension": settings.default_embedding_dim,
            "embedding_index_version": settings.embedding_index_version,
            "production_hash_allowed": settings.embedding_allow_hash_in_production,
            "rrf_k": settings.retrieval_rrf_k,
            "keyword_fallback": settings.retrieval_keyword_fallback,
        },
        "generations": [],
        "metrics": await service.metrics_summary(minutes=60),
    }
    for kind in COLLECTION_ALIASES:
        alias = alias_for(settings, kind)
        active = await generations.active(alias)
        payload["generations"].append(
            {
                "kind": kind,
                "alias": alias,
                "active": _out(active).model_dump() if active else None,
                "recent": [
                    _out(row).model_dump()
                    for row in await generations.list(collection=alias)
                ][:10],
            }
        )
    if probe:
        payload["health"] = await service.health()
    return payload


@router.get("/generations", response_model=list[GenerationOut])
async def list_generations(
    kind: CollectionKind | None = Query(default=None),
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> list[GenerationOut]:
    collection = alias_for(get_settings(), kind) if kind else None
    rows = await _generations(db).list(collection=collection)
    return [_out(row) for row in rows]


@router.get("/generations/{generation_id}", response_model=GenerationOut)
async def get_generation(
    generation_id: str,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> GenerationOut:
    return _out(await _generations(db).get(generation_id))


@router.post("/generations", response_model=GenerationOut, status_code=201)
async def create_generation(
    payload: GenerationCreate,
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> GenerationOut:
    settings = get_settings()
    binding = await resolve_embedding_binding(db, settings)
    provider = binding.build(settings)
    row = await _generations(db).create(
        kind=payload.kind,
        provider=payload.provider or binding.provider_name,
        model=payload.model or binding.model or provider.name,
        dimension=payload.dimension or binding.dimension or provider.dimension,
        index_version=payload.index_version or binding.index_version,
        created_by=user.user_id,
        role_identity=binding.identity(),
    )
    await db.commit()
    return _out(row)


@router.post("/generations/{generation_id}/activate", response_model=GenerationOut)
async def activate_generation(
    generation_id: str,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> GenerationOut:
    row = await _generations(db).activate(generation_id)
    await db.commit()
    return _out(row)


@router.post("/rollback", response_model=GenerationOut)
async def rollback_generation(
    payload: RollbackRequest,
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> GenerationOut:
    row = await _generations(db).rollback(kind=payload.kind)
    await db.commit()
    return _out(row)


@router.post("/generations/{generation_id}/rebuild")
async def rebuild_generation(
    generation_id: str,
    wait: bool = Query(default=False),
    user: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Queue the durable ``index_rebuild`` job (owner w42a).

    ``wait=true`` still uses the same persistent job row: it polls that row to a
    terminal status and returns its stored result. No inline ``create_task``
    fallback exists, so a process restart cannot lose the rebuild.
    """

    settings = get_settings()
    generations = _generations(db)
    row = await generations.get(generation_id)
    kind = row.stats.get("kind") if row.stats else None
    kind = kind or kind_for_alias(settings, row.collection)
    if kind not in COLLECTION_ALIASES:
        raise ValidationError("Cannot determine retrieval collection kind")

    job = await JobService(db).enqueue(
        user_id=user.user_id,
        job_type="index_rebuild",
        resource_id=generation_id,
        payload={"kind": kind, "generation_id": generation_id},
        idempotency_key=build_job_key(
            "index_rebuild",
            generation_id,
            f"g{row.generation}",
            f"s{int(row.updated_at.timestamp()) if row.updated_at else 0}",
        ),
        commit=True,
    )
    wake_jobs()
    base = {"job_id": job.id, "generation_id": generation_id, "kind": kind}
    if not wait:
        return {**base, "status": job.status}

    deadline = time.monotonic() + max(1, int(settings.retrieval_rebuild_wait_seconds))
    while time.monotonic() < deadline:
        await db.rollback()  # end the read transaction; let the worker commit
        await db.refresh(job)
        if job.status in {"succeeded", "failed", "cancelled"}:
            return {
                **base,
                "status": job.status,
                "result": job.result,
                "error_code": job.error_code,
                "error_message": job.error_message,
            }
        await asyncio.sleep(0.2)
    raise HTTPException(
        status_code=504,
        detail={
            **base,
            "status": job.status,
            "error": "rebuild job did not finish before the wait deadline",
        },
    )


@router.get("/metrics")
async def retrieval_metrics(
    minutes: int = Query(default=60, ge=1, le=10080),
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _service(db).metrics_summary(minutes=minutes)


@router.post("/health-check")
async def retrieval_health_check(
    _: UserContext = Depends(require_superuser),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    binding = await resolve_embedding_binding(db, settings)
    provider = binding.build(settings)
    return {
        "embedding": {**(await provider.health()), "role": binding.identity()},
    }


__all__ = ["router"]
