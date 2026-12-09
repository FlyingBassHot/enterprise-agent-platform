from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_permission
from app.core.contracts import UserContext
from app.core.exceptions import ValidationError
from app.infrastructure.database.session import get_db
from app.modules.knowledge.schemas import (
    AdminKnowledgeStatsOut,
    AdminKnowledgeUserPage,
    ChunkOut,
    ChunkPage,
    DocumentOut,
    DocumentPage,
    DocumentPreviewOut,
    DocumentRevisionIn,
    DocumentVersionOut,
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    PersonalSearchRequest,
    SearchRequest,
    SearchResponse,
    UserKnowledgeSettingsOut,
    UserKnowledgeSettingsUpdate,
)
from app.modules.knowledge.service import KnowledgeService

router = APIRouter(tags=["knowledge"])

_ADMIN_READ = "knowledge:read_all"
_ADMIN_WRITE = "knowledge:write_all"


def _require_purpose(purpose: str) -> str:
    reason = (purpose or "").strip()
    if not reason:
        raise ValidationError("purpose is required for admin knowledge reads")
    return reason


def _attachment_headers(filename: str, content_type: str) -> dict[str, str]:
    return {
        "Content-Disposition": (
            "attachment; filename*=UTF-8''" + quote(filename or "document")
        ),
        "Content-Type": content_type or "application/octet-stream",
    }


# --------------------------------------------------------------------- personal


@router.get("/user/knowledge", response_model=KnowledgeBaseOut)
async def personal_knowledge_base(
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService(db)
    return await service._base_out(await service.personal_base(actor))


@router.get("/user/knowledge/documents", response_model=list[DocumentOut])
async def list_personal_documents(
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).list_personal_documents(actor)


@router.post(
    "/user/knowledge/documents", response_model=DocumentOut, status_code=201
)
async def upload_personal_document(
    file: UploadFile = File(...),
    metadata: str | None = Form(default=None),
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).upload_personal_document(
        actor, file, metadata=metadata
    )


@router.post("/user/knowledge/search", response_model=SearchResponse)
async def search_personal_knowledge(
    payload: PersonalSearchRequest,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService(db)
    base = await service.personal_base(actor)
    results = await service.search_personal(
        actor, payload.query, top_k=payload.top_k
    )
    return SearchResponse(
        query=payload.query,
        knowledge_base_ids=[base.id],
        results=[hit.model_dump() for hit in results],
    )


@router.get("/user/knowledge/settings", response_model=UserKnowledgeSettingsOut)
async def get_user_knowledge_settings(
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).get_settings(actor)


@router.put("/user/knowledge/settings", response_model=UserKnowledgeSettingsOut)
async def update_user_knowledge_settings(
    payload: UserKnowledgeSettingsUpdate,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).update_settings(actor, payload)


# ------------------------------------------------------------- knowledge bases


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseOut])
async def list_knowledge_bases(
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).list_bases(actor)


@router.post("/knowledge-bases", response_model=KnowledgeBaseOut, status_code=201)
async def create_knowledge_base(
    payload: KnowledgeBaseCreate,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).create_base(actor, payload)


@router.get("/knowledge-bases/{base_id}", response_model=KnowledgeBaseOut)
async def get_knowledge_base(
    base_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).get_base(actor, base_id)


@router.patch("/knowledge-bases/{base_id}", response_model=KnowledgeBaseOut)
async def update_knowledge_base(
    base_id: str,
    payload: KnowledgeBaseUpdate,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).update_base(actor, base_id, payload)


@router.delete("/knowledge-bases/{base_id}", status_code=204)
async def delete_knowledge_base(
    base_id: str,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    await KnowledgeService(db).delete_base(actor, base_id)


# ------------------------------------------------------------------- documents


@router.post(
    "/knowledge-bases/{base_id}/documents",
    response_model=DocumentOut,
    status_code=201,
)
async def upload_document(
    base_id: str,
    file: UploadFile = File(...),
    metadata: str | None = Form(default=None),
    access_scope: str | None = Form(default=None),
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).upload_document(
        actor, base_id, file, metadata=metadata, access_scope=access_scope
    )


@router.get("/knowledge-bases/{base_id}/documents", response_model=list[DocumentOut])
async def list_documents(
    base_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).list_documents(actor, base_id)


@router.post("/knowledge-bases/{base_id}/search", response_model=SearchResponse)
async def search_knowledge_base(
    base_id: str,
    payload: SearchRequest,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService(db)
    base = await service.get_base(actor, base_id)
    results = await service.search(
        knowledge_base_ids=[base.id],
        query=payload.query,
        user=actor,
        top_k=payload.top_k,
        metadata_filter=payload.metadata_filter,
    )
    return SearchResponse(
        query=payload.query,
        knowledge_base_ids=[base.id],
        results=[hit.model_dump() for hit in results],
    )


@router.get("/documents/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).get_document(actor, document_id)


@router.patch("/documents/{document_id}", response_model=DocumentOut)
async def revise_document(
    document_id: str,
    payload: DocumentRevisionIn,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).revise_document(
        actor,
        document_id,
        payload.content_markdown,
        expected_version=payload.expected_version,
    )


@router.get("/documents/{document_id}/preview", response_model=DocumentPreviewOut)
async def preview_document(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).document_preview(actor, document_id)


@router.get("/documents/{document_id}/original")
async def download_document_original(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    data, filename, content_type = await KnowledgeService(db).document_original(
        actor, document_id
    )
    return Response(content=data, headers=_attachment_headers(filename, content_type))


@router.get(
    "/documents/{document_id}/versions", response_model=list[DocumentVersionOut]
)
async def list_document_versions(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).list_document_versions(actor, document_id)


@router.get("/documents/{document_id}/chunks", response_model=list[ChunkOut])
async def list_document_chunks(
    document_id: str,
    version: int | None = Query(default=None, ge=1),
    actor: UserContext = Depends(require_permission("knowledge:read")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).list_chunks(actor, document_id, version=version)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    await KnowledgeService(db).delete_document(actor, document_id)


@router.post("/documents/{document_id}/reprocess", response_model=DocumentOut)
async def reprocess_document(
    document_id: str,
    actor: UserContext = Depends(require_permission("knowledge:write")),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).reprocess_document(actor, document_id)


# ----------------------------------------------------------------- admin reads


@router.get("/admin/knowledge/stats", response_model=AdminKnowledgeStatsOut)
async def admin_knowledge_stats(
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_stats(actor)


@router.get("/admin/knowledge/users", response_model=AdminKnowledgeUserPage)
async def admin_knowledge_users(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_list_users(
        actor, limit=limit, offset=offset
    )


@router.get(
    "/admin/knowledge/users/{user_id}/knowledge-bases",
    response_model=list[KnowledgeBaseOut],
)
async def admin_user_knowledge_bases(
    user_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_listing"
    return await KnowledgeService(db).admin_list_user_bases(
        actor, user_id, purpose=reason
    )


@router.get(
    "/admin/knowledge/users/{user_id}/documents", response_model=DocumentPage
)
async def admin_user_documents(
    user_id: str,
    purpose: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_listing"
    return await KnowledgeService(db).admin_list_user_documents(
        actor, user_id, purpose=reason, limit=limit, offset=offset
    )


@router.get(
    "/admin/knowledge-bases/{base_id}/documents", response_model=DocumentPage
)
async def admin_base_documents(
    base_id: str,
    purpose: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_listing"
    return await KnowledgeService(db).admin_list_base_documents(
        actor, base_id, purpose=reason, limit=limit, offset=offset
    )


@router.get("/admin/documents/{document_id}", response_model=DocumentOut)
async def admin_document_detail(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_get_document(
        actor, document_id, purpose=_require_purpose(purpose)
    )


@router.get(
    "/admin/documents/{document_id}/preview", response_model=DocumentPreviewOut
)
async def admin_document_preview(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_preview_document(
        actor, document_id, purpose=_require_purpose(purpose)
    )


@router.get("/admin/documents/{document_id}/original")
async def admin_document_original(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    data, filename, content_type = await KnowledgeService(
        db
    ).admin_document_original(
        actor, document_id, purpose=_require_purpose(purpose)
    )
    return Response(content=data, headers=_attachment_headers(filename, content_type))


@router.get(
    "/admin/documents/{document_id}/versions",
    response_model=list[DocumentVersionOut],
)
async def admin_document_versions(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_list_versions(
        actor, document_id, purpose=_require_purpose(purpose)
    )


@router.get("/admin/documents/{document_id}/chunks", response_model=ChunkPage)
async def admin_document_chunks(
    document_id: str,
    purpose: str = Query(default=""),
    version: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: UserContext = Depends(require_permission(_ADMIN_READ)),
    db: AsyncSession = Depends(get_db),
):
    return await KnowledgeService(db).admin_list_chunks(
        actor,
        document_id,
        purpose=_require_purpose(purpose),
        version=version,
        limit=limit,
        offset=offset,
    )


# ----------------------------------------------------------------- admin writes


@router.post("/admin/documents/{document_id}/reprocess", response_model=DocumentOut)
async def admin_reprocess_document(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_maintenance"
    return await KnowledgeService(db).admin_reprocess_document(
        actor, document_id, purpose=reason
    )


@router.patch("/admin/documents/{document_id}", response_model=DocumentOut)
async def admin_revise_document(
    document_id: str,
    payload: DocumentRevisionIn,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_maintenance"
    return await KnowledgeService(db).admin_revise_document(
        actor,
        document_id,
        payload.content_markdown,
        expected_version=payload.expected_version,
        purpose=reason,
    )


@router.delete("/admin/documents/{document_id}", status_code=204)
async def admin_delete_document(
    document_id: str,
    purpose: str = Query(default=""),
    actor: UserContext = Depends(require_permission(_ADMIN_WRITE)),
    db: AsyncSession = Depends(get_db),
):
    reason = (purpose or "").strip() or "admin_maintenance"
    await KnowledgeService(db).admin_delete_document(
        actor, document_id, purpose=reason
    )
