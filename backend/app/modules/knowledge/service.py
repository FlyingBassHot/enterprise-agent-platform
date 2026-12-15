from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.contracts import KnowledgeGateway, RetrievalChunk, UserContext
from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.ids import new_id
from app.core.logging import get_logger
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.storage.base import StorageBackend
from app.infrastructure.storage.local import get_storage
from app.modules.audit_log.service import AuditService
from app.modules.knowledge.document_jobs import (
    build_document_ingestor,
    enqueue_document_job,
    enqueue_index,
)
from app.modules.knowledge.embeddings import EmbeddingProvider, create_embedding_provider
from app.modules.knowledge.exceptions import (
    DocumentTooLargeError,
    KnowledgeError,
)
from app.modules.knowledge.ingestion import DocumentIngestor, IngestionOutcome
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    KnowledgeBase,
    UserKnowledgeSettings,
)
from app.modules.knowledge.parsers import detect_kind
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.retrieval import create_retrieval_service
from app.modules.knowledge.schemas import (
    AdminKnowledgeStatsOut,
    AdminKnowledgeUserOut,
    AdminKnowledgeUserPage,
    ChunkOut,
    ChunkPage,
    DocumentOut,
    DocumentPage,
    DocumentPreviewOut,
    DocumentVersionOut,
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    UserKnowledgeSettingsOut,
    UserKnowledgeSettingsUpdate,
)
from app.modules.knowledge.storage_models import KnowledgeParsedDocument
from app.modules.knowledge.storage_service import (
    get_original,
    release_document_originals,
    write_parsed_markdown,
)
from app.modules.permission.service import PermissionService

logger = get_logger(__name__)

_ADMIN_READ_PERMISSION = "knowledge:read_all"
_ADMIN_WRITE_PERMISSION = "knowledge:write_all"
_ACTIVE_PENDING = {"pending", "parsing", "indexing"}
_DOCUMENT_LOCKS: dict[str, asyncio.Lock] = {}


def _document_lock(document_id: str) -> asyncio.Lock:
    return _DOCUMENT_LOCKS.setdefault(document_id, asyncio.Lock())


def _parse_metadata(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        payload = raw
    else:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError("metadata 必须是合法的 JSON") from exc
    if not isinstance(payload, dict):
        raise ValidationError("metadata 必须是 JSON 对象")
    return {str(key): value for key, value in payload.items()}


def _personal_base_name(display_name: str | None, user_id: str) -> str:
    label = (display_name or "").strip() or f"用户 {user_id[:8]}"
    return f"{label} 的个人知识库"[:120]


async def ensure_personal_base(
    db: AsyncSession,
    *,
    user_id: str,
    username: str = "",
    display_name: str = "",
    tenant_id: str = "default",
    commit: bool = True,
) -> KnowledgeBase:
    """Idempotently provision the single private knowledge base for a user.

    Registration calls this for every new user; startup/seed/migration call it
    for existing users. The partial unique index guarantees at most one
    personal base per owner even under concurrent requests.
    """

    repo = KnowledgeRepository(db)
    existing = await repo.get_personal_base(user_id)
    if existing is not None:
        if existing.status != "active":
            existing.status = "active"
            existing.access_scope = "private"
            if commit:
                await db.commit()
            else:
                await db.flush()
        return existing

    settings = get_settings()
    name = _personal_base_name(display_name or username, user_id)
    if await repo.get_base_by_name_for_owner(user_id, name) is not None:
        name = f"{name[:100]}（{user_id[:8]}）"[:120]
    base = KnowledgeBase(
        name=name,
        description="个人知识库",
        owner_id=user_id,
        tenant_id=tenant_id or "default",
        department_id=None,
        access_scope="private",
        status="active",
        is_personal=True,
        embedding_model=settings.embedding_model or "hash-384",
        index_version=settings.embedding_index_version or "1",
        chunk_size=settings.rag_chunk_size,
        chunk_overlap=settings.rag_chunk_overlap,
    )
    db.add(base)
    try:
        if commit:
            await db.commit()
            await db.refresh(base)
        else:
            await db.flush()
    except IntegrityError:
        await db.rollback()
        existing = await repo.get_personal_base(user_id)
        if existing is not None:
            return existing
        raise
    return base


class KnowledgeService(KnowledgeGateway):
    def __init__(
        self,
        db: AsyncSession,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        storage: StorageBackend | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.repo = KnowledgeRepository(db)
        self.permissions = PermissionService(db)
        self.storage = storage or get_storage()
        self._embedding_provider = embedding_provider

    async def _ingestor(self) -> DocumentIngestor:
        # Reuse the job builder so the manual reprocess/revision path also gets
        # the bound Vision role; building a bare DocumentIngestor silently fell
        # back to Tesseract OCR (garbage for Chinese scans) while the document
        # still became "ready", poisoning RAG chunks.
        return await build_document_ingestor(
            self.db,
            storage=self.storage,
            embeddings=self._embedding_provider,
            settings=self.settings,
        )

    @property
    def embeddings(self) -> EmbeddingProvider:
        if self._embedding_provider is None:
            self._embedding_provider = create_embedding_provider(self.settings)
        return self._embedding_provider

    # --------------------------------------------------------------- permissions

    @staticmethod
    def _is_personal_owner(user: UserContext, base: KnowledgeBase) -> bool:
        return bool(base.is_personal) and base.owner_id == user.user_id

    async def personal_base(self, actor: UserContext) -> KnowledgeBase:
        """Return the authenticated user's personal base, provisioning if absent."""

        base = await self.repo.get_personal_base(actor.user_id)
        if base is None:
            base = await ensure_personal_base(
                self.db,
                user_id=actor.user_id,
                username=actor.username,
                display_name=actor.display_name,
                tenant_id=actor.tenant_id,
            )
        return base

    async def _require_personal(
        self, actor: UserContext, base_id: str | None = None
    ) -> KnowledgeBase:
        if base_id:
            base = await self.repo.get_base(base_id)
            if base is None:
                raise NotFoundError("知识库不存在")
        else:
            base = await self.personal_base(actor)
        if not self._is_personal_owner(actor, base):
            raise PermissionDeniedError(
                "只能访问你的个人知识库"
            )
        if base.status != "active":
            base.status = "active"
            await self.db.commit()
            await self.db.refresh(base)
        return base

    async def _load_document(self, document_id: str) -> Document:
        document = await self.repo.get_document(document_id)
        if document is None or document.status == "deleted":
            raise NotFoundError("文档不存在")
        return document

    async def _require_document_read(
        self, actor: UserContext, document_id: str
    ) -> tuple[Document, KnowledgeBase]:
        document = await self._load_document(document_id)
        base = await self.repo.get_base(document.knowledge_base_id)
        if base is None:
            raise NotFoundError("知识库不存在")
        if not self._is_personal_owner(actor, base) or document.owner_id != actor.user_id:
            raise PermissionDeniedError("不能访问该文档")
        return document, base

    async def _require_document_write(
        self, actor: UserContext, document_id: str
    ) -> tuple[Document, KnowledgeBase]:
        document, base = await self._require_document_read(actor, document_id)
        return document, base

    # ------------------------------------------------------------------ converters

    async def _base_out(self, base: KnowledgeBase) -> KnowledgeBaseOut:
        return KnowledgeBaseOut(
            id=base.id,
            name=base.name,
            description=base.description,
            owner_id=base.owner_id,
            tenant_id=base.tenant_id,
            department_id=None,
            access_scope="private",
            status=base.status,  # type: ignore[arg-type]
            is_personal=bool(base.is_personal),
            embedding_model=base.embedding_model,
            chunk_size=base.chunk_size,
            chunk_overlap=base.chunk_overlap,
            document_count=await self.repo.count_documents(base.id),
            created_at=base.created_at,
            updated_at=base.updated_at,
        )

    def _document_out(self, document: Document, *, chunk_count: int = 0) -> DocumentOut:
        metadata = dict(document.doc_metadata or {})
        pending_version = metadata.get("pending_version")
        try:
            pending_int = int(pending_version) if pending_version is not None else None
        except (TypeError, ValueError):
            pending_int = None
        pending_status = metadata.get("pending_status")
        tags = metadata.get("tags")
        version = pending_int or document.version
        effective_status = (
            str(pending_status)
            if pending_status in _ACTIVE_PENDING
            else document.status
        )
        error = document.error
        if pending_status == "failed" and chunk_count == 0:
            # A version that never became ready must not look ready just because
            # another worker kept the previous (nonexistent) ready slot.
            effective_status = "failed"
            error = str(metadata.get("pending_error") or error)
        return DocumentOut(
            id=document.id,
            knowledge_base_id=document.knowledge_base_id,
            owner_id=document.owner_id,
            department_id=document.department_id,
            tenant_id=document.tenant_id,
            filename=document.filename,
            content_type=document.content_type,
            size=document.size,
            status=effective_status,  # type: ignore[arg-type]
            version=version,
            ready_version=document.version,
            pending_version=pending_int,
            pending_status=str(pending_status) if pending_status else None,
            error=error,
            metadata=metadata,
            access_scope="private",
            parser_version=document.parser_version,
            source=document.source,
            index_status=str(pending_status or document.status),
            tags=[str(tag) for tag in tags] if isinstance(tags, list) else [],
            preview_available=bool(document.parsed_storage_key) or chunk_count > 0,
            original_available=bool(document.storage_key),
            chunk_count=chunk_count,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )

    def _chunk_out(self, chunk: DocumentChunk) -> ChunkOut:
        return ChunkOut(
            id=chunk.id,
            document_id=chunk.document_id,
            knowledge_base_id=chunk.knowledge_base_id,
            version=chunk.version,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            char_count=chunk.char_count,
            metadata=chunk.chunk_metadata or {},
            created_at=chunk.created_at,
        )

    def _version_out(self, version: DocumentVersion) -> DocumentVersionOut:
        return DocumentVersionOut(
            id=version.id,
            document_id=version.document_id,
            version=version.version,
            kind=version.kind,  # type: ignore[arg-type]
            status=version.status,  # type: ignore[arg-type]
            size=version.size,
            checksum=version.checksum,
            created_by=version.created_by,
            created_at=version.created_at,
        )

    # ------------------------------------------------------------- knowledge bases

    async def create_base(
        self, actor: UserContext, payload: KnowledgeBaseCreate
    ) -> KnowledgeBaseOut:
        """Provision (idempotently) the caller's single personal base.

        Kept as a POST for URL compatibility; it never creates a second base and
        never creates a shared one.
        """

        base = await self.personal_base(actor)
        return await self._base_out(base)

    async def list_bases(self, actor: UserContext) -> list[KnowledgeBaseOut]:
        base = await self.personal_base(actor)
        return [await self._base_out(base)]

    async def get_base(self, actor: UserContext, base_id: str) -> KnowledgeBaseOut:
        base = await self._require_personal(actor, base_id)
        return await self._base_out(base)

    async def update_base(
        self, actor: UserContext, base_id: str, payload: KnowledgeBaseUpdate
    ) -> KnowledgeBaseOut:
        base = await self._require_personal(actor, base_id)
        data = payload.model_dump(exclude_unset=True)
        if "name" in data and data["name"] and data["name"] != base.name:
            if await self.repo.get_base_by_name_for_owner(actor.user_id, data["name"]):
                raise ConflictError("知识库名称已存在")
            base.name = str(data["name"])[:120]
        if "description" in data and data["description"] is not None:
            base.description = str(data["description"])
        if "chunk_size" in data and data["chunk_size"] is not None:
            base.chunk_size = int(data["chunk_size"])
        if "chunk_overlap" in data and data["chunk_overlap"] is not None:
            base.chunk_overlap = int(data["chunk_overlap"])
        if base.chunk_overlap >= base.chunk_size:
            raise ValidationError("chunk_overlap 必须小于 chunk_size")
        base.access_scope = "private"
        base.department_id = None
        await self.db.commit()
        await self.db.refresh(base)
        return await self._base_out(base)

    async def delete_base(self, actor: UserContext, base_id: str) -> None:
        base = await self._require_personal(actor, base_id)
        if base.is_personal:
            raise ConflictError("个人知识库不能删除")

    # ------------------------------------------------------------------- documents

    async def upload_document(
        self,
        actor: UserContext,
        base_id: str,
        upload: UploadFile,
        *,
        metadata: str | dict[str, Any] | None = None,
        access_scope: str | None = None,
    ) -> DocumentOut:
        base = await self._require_personal(actor, base_id)
        return await self._save_upload(
            owner_id=base.owner_id,
            base=base,
            upload=upload,
            metadata=metadata,
            source="upload",
        )

    async def upload_personal_document(
        self,
        actor: UserContext,
        upload: UploadFile,
        *,
        metadata: str | dict[str, Any] | None = None,
    ) -> DocumentOut:
        base = await self.personal_base(actor)
        return await self._save_upload(
            owner_id=base.owner_id,
            base=base,
            upload=upload,
            metadata=metadata,
            source="chat_attachment",
        )

    async def _save_upload(
        self,
        *,
        owner_id: str,
        base: KnowledgeBase,
        upload: UploadFile,
        metadata: str | dict[str, Any] | None,
        source: str,
    ) -> DocumentOut:
        filename = Path(upload.filename or "").name
        if not filename:
            raise ValidationError("上传的文件必须有文件名")
        content_type = upload.content_type or mimetypes.guess_type(filename)[0] or ""
        detect_kind(filename, content_type)
        max_bytes = self.settings.max_upload_mb * 1024 * 1024
        if upload.size is not None and upload.size > max_bytes:
            raise DocumentTooLargeError(
                f"文件超出上传大小上限 {self.settings.max_upload_mb} MB"
            )
        data = await upload.read()
        if not data:
            raise ValidationError("上传的文件为空")
        if len(data) > max_bytes:
            raise DocumentTooLargeError(
                f"文件超出上传大小上限 {self.settings.max_upload_mb} MB"
            )
        document_metadata = _parse_metadata(metadata)
        document_id = new_id()
        meta = {
            **document_metadata,
            "source": source,
            "pending_version": 1,
            "pending_status": "pending",
            "pending_kind": "original",
        }
        document = Document(
            id=document_id,
            knowledge_base_id=base.id,
            owner_id=owner_id,
            department_id=None,
            tenant_id=base.tenant_id,
            filename=filename,
            content_type=content_type,
            size=len(data),
            storage_key="",
            status="pending",
            version=1,
            error="",
            doc_metadata=meta,
            access_scope="private",
            parsed_storage_key="",
            parser_version="",
            source=source,
        )
        version = DocumentVersion(
            id=new_id(),
            document_id=document_id,
            version=1,
            kind="original",
            status="pending",
            storage_key="",
            size=len(data),
            checksum=hashlib.sha256(data).hexdigest(),
            created_by=owner_id,
        )
        self.db.add_all([document, version])
        storage_key = ""
        try:
            await self.db.flush()
            storage_key = await self._save_original(
                owner_id=owner_id,
                document_id=document_id,
                version=1,
                filename=filename,
                data=data,
                content_type=content_type,
                source=source,
            )
            document.storage_key = storage_key
            version.storage_key = storage_key
            await self._enqueue_parse(document, 1)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            if storage_key:
                await self._delete_storage(storage_key)
            raise
        self._wake_jobs()
        return self._document_out(document)

    async def list_documents(
        self, actor: UserContext, base_id: str
    ) -> list[DocumentOut]:
        base = await self._require_personal(actor, base_id)
        documents = [
            document
            for document in await self.repo.list_documents(base.id)
            if document.owner_id == actor.user_id
        ]
        counts = await self.repo.count_chunks_by_document(
            [document.id for document in documents]
        )
        return [
            self._document_out(document, chunk_count=counts.get(document.id, 0))
            for document in documents
        ]

    async def list_personal_documents(self, actor: UserContext) -> list[DocumentOut]:
        base = await self.personal_base(actor)
        return await self.list_documents(actor, base.id)

    async def get_document(self, actor: UserContext, document_id: str) -> DocumentOut:
        document, _ = await self._require_document_read(actor, document_id)
        chunk_count = await self.repo.count_chunks(document.id, document.version)
        return self._document_out(document, chunk_count=chunk_count)

    async def document_preview(
        self, actor: UserContext, document_id: str
    ) -> DocumentPreviewOut:
        document, _ = await self._require_document_read(actor, document_id)
        return await self._build_preview(document)

    async def document_original(
        self, actor: UserContext, document_id: str
    ) -> tuple[bytes, str, str]:
        document, _ = await self._require_document_read(actor, document_id)
        return await self._read_original(document)

    async def list_document_versions(
        self, actor: UserContext, document_id: str
    ) -> list[DocumentVersionOut]:
        document, _ = await self._require_document_read(actor, document_id)
        return [
            self._version_out(version)
            for version in await self.repo.list_versions(document.id)
        ]

    async def list_chunks(
        self, actor: UserContext, document_id: str, *, version: int | None = None
    ) -> list[ChunkOut]:
        document, _ = await self._require_document_read(actor, document_id)
        target = version if version is not None else document.version
        chunks = await self.repo.list_chunks(document.id, version=target)
        return [self._chunk_out(chunk) for chunk in chunks]

    async def delete_document(self, actor: UserContext, document_id: str) -> None:
        document, _ = await self._require_document_write(actor, document_id)
        await self._delete_document_row(document)

    async def reprocess_document(self, actor: UserContext, document_id: str) -> DocumentOut:
        document, _ = await self._require_document_write(actor, document_id)
        return await self._begin_reprocess(document)

    async def revise_document(
        self,
        actor: UserContext,
        document_id: str,
        content: str,
        *,
        expected_version: int | None = None,
    ) -> DocumentOut:
        document, _ = await self._require_document_write(actor, document_id)
        return await self._begin_revision(document, content, expected_version)

    # ------------------------------------------------------------- revision flow

    async def _begin_reprocess(self, document: Document) -> DocumentOut:
        async with _document_lock(document.id):
            document = await self.repo.get_document(document.id)
            if document is None:
                raise NotFoundError("文档不存在")
            meta = dict(document.doc_metadata or {})
            self._assert_no_active_pending(meta)
            try:
                data = await self.storage.get(document.storage_key)
            except FileNotFoundError as exc:
                raise KnowledgeError("存储的文档文件不存在") from exc
            target = await self._next_version(document)
            storage_key = await self._save_original(
                owner_id=document.owner_id,
                document_id=document.id,
                version=target,
                filename=document.filename,
                data=data,
                content_type=document.content_type,
                source=document.source,
            )
            version = DocumentVersion(
                id=new_id(),
                document_id=document.id,
                version=target,
                kind="original",
                status="pending",
                storage_key=storage_key,
                size=len(data),
                checksum=hashlib.sha256(data).hexdigest(),
                created_by=document.owner_id,
            )
            self.db.add(version)
            await self.db.flush()
            old_parsed = document.parsed_storage_key
            old_parser = document.parser_version
            had_ready = document.status == "ready"
            # Parse without promotion: the ready version stays authoritative and
            # searchable while the new parsed row is prepared.
            ingestor = await self._ingestor()
            parsed = await ingestor.parse_version(
                document.id, target, promote=False, enqueue_index=False
            )
            document = await self.repo.get_document(document.id)
            if document is None:
                raise NotFoundError("文档不存在")
            meta = dict(document.doc_metadata or {})
            document.parsed_storage_key = old_parsed
            document.parser_version = old_parser
            if parsed.status != "parsed":
                meta.update(
                    {
                        "pending_version": target,
                        "pending_status": "failed",
                        "pending_kind": "original",
                        "pending_error": parsed.error or "Document parse failed",
                        "pending_error_code": parsed.error_code,
                    }
                )
                document.doc_metadata = meta
                if not had_ready:
                    document.status = "failed"
                    document.error = (parsed.error or "Document parse failed")[:2000]
                version_row = await self.repo.get_version(document.id, target)
                if version_row is not None:
                    version_row.status = "failed"
                await self.db.commit()
                return self._document_out(document)
            meta.update(
                {
                    "pending_version": target,
                    "pending_status": "indexing",
                    "pending_kind": "original",
                    "pending_error": "",
                    "pending_error_code": "",
                    "pending_parser": parsed.parser,
                    "pending_parsed_key": parsed.parsed_key,
                }
            )
            document.doc_metadata = meta
            if not had_ready:
                document.status = "pending"
            try:
                await self._enqueue_index(document, target)
                await self.db.commit()
            except Exception:
                # Keep the outbox atomic: mark the prepared version failed so a
                # retry is not blocked by a phantom pending version.
                await self.db.rollback()
                document = await self.repo.get_document(document.id)
                if document is not None:
                    failed_meta = dict(document.doc_metadata or {})
                    failed_meta.update(
                        {
                            "pending_version": target,
                            "pending_status": "failed",
                            "pending_kind": "original",
                            "pending_error": "Failed to enqueue index job",
                        }
                    )
                    document.doc_metadata = failed_meta
                    version_row = await self.repo.get_version(document.id, target)
                    if version_row is not None:
                        version_row.status = "failed"
                    await self.db.commit()
                raise
            self._wake_jobs()
            await self.db.refresh(document)
            return self._document_out(document)

    async def _begin_revision(
        self,
        document: Document,
        content: str,
        expected_version: int | None,
    ) -> DocumentOut:
        text = (content or "").strip()
        if not text:
            raise ValidationError("content_markdown 不能为空")
        async with _document_lock(document.id):
            document = await self.repo.get_document(document.id)
            if document is None:
                raise NotFoundError("文档不存在")
            meta = dict(document.doc_metadata or {})
            self._assert_no_active_pending(meta)
            current = int(meta.get("pending_version") or document.version)
            if expected_version is not None and expected_version != current:
                raise ConflictError(
                    "文档在加载后已被修改；请刷新后重试",
                    details={
                        "expected_version": expected_version,
                        "current_version": current,
                    },
                )
            target = await self._next_version(document)
            parsed_key = await write_parsed_markdown(
                self.storage,
                owner_id=document.owner_id,
                document_id=document.id,
                version=target,
                markdown=text,
            )
            original = await get_original(self.db, document.id, document.version)
            parsed_row = KnowledgeParsedDocument(
                document_id=document.id,
                owner_id=document.owner_id,
                version=target,
                original_id=original.id if original is not None else None,
                storage_key=parsed_key,
                parser="manual",
                parser_version="edited",
                status="parsed",
                error_code="",
                error="",
                char_count=len(text),
                section_count=0,
                parse_metadata={"source": "revision"},
            )
            version = DocumentVersion(
                id=new_id(),
                document_id=document.id,
                version=target,
                kind="edited",
                status="pending",
                storage_key=parsed_key,
                size=len(text.encode("utf-8")),
                checksum=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                created_by=document.owner_id,
            )
            meta.update(
                {
                    "pending_version": target,
                    "pending_status": "indexing",
                    "pending_kind": "edited",
                    "pending_error": "",
                    "pending_error_code": "",
                    "pending_parser": "manual",
                    "pending_parsed_key": parsed_key,
                }
            )
            document.doc_metadata = meta
            if document.status != "ready":
                document.status = "pending"
            self.db.add_all([parsed_row, version])
            try:
                await self._enqueue_index(document, target)
                await self.db.commit()
            except Exception:
                await self.db.rollback()
                try:
                    await self.storage.delete(parsed_key)
                except FileNotFoundError:
                    pass
                raise
            self._wake_jobs()
            await self.db.refresh(document)
            return self._document_out(document)

    async def _next_version(self, document: Document) -> int:
        meta = document.doc_metadata or {}
        candidates = [document.version, await self.repo.max_document_version(document.id)]
        pending = meta.get("pending_version")
        if pending is not None:
            try:
                candidates.append(int(pending))
            except (TypeError, ValueError):
                pass
        return max(candidates) + 1

    @staticmethod
    def _assert_no_active_pending(meta: dict[str, Any]) -> None:
        if meta.get("pending_version") and meta.get("pending_status") in _ACTIVE_PENDING:
            raise ConflictError("新文档版本正在处理中")

    async def _delete_document_row(self, document: Document) -> str:
        owner_id = document.owner_id
        document_id = document.id
        versions = await self.repo.list_versions(document.id)
        released, parsed_keys = await self._release_ingestion_storage(document_id)
        storage_keys: set[str] = set(parsed_keys)
        if released == 0:
            # Legacy layout: files belong only to this document.
            storage_keys.add(document.storage_key)
            storage_keys.update(version.storage_key for version in versions)
        try:
            await enqueue_document_job(
                self.db,
                user_id=owner_id,
                job_type="index_delete",
                resource_id=document_id,
                payload={"document_id": document_id},
            )
            await enqueue_document_job(
                self.db,
                user_id=owner_id,
                job_type="storage_cleanup",
                resource_id=owner_id,
                payload={"limit": 100},
            )
            await self.repo.delete_chunks(document.id)
            await self.db.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id == document.id
                )
            )
            await self.db.delete(document)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        for key in storage_keys:
            if key:
                await self._delete_storage(key)
        self._wake_jobs()
        return owner_id

    async def _release_ingestion_storage(self, document_id: str) -> tuple[int, list[str]]:
        """Release original refs inside the delete transaction.

        Stored parsed files are unlinked after commit; their keys are returned
        so a rollback never loses still-referenced Markdown.
        """

        released = await release_document_originals(
            self.db, self.storage, document_id
        )
        parsed_rows = list(
            (
                await self.db.scalars(
                    select(KnowledgeParsedDocument).where(
                        KnowledgeParsedDocument.document_id == document_id
                    )
                )
            ).all()
        )
        parsed_keys = [row.storage_key for row in parsed_rows if row.storage_key]
        for row in parsed_rows:
            await self.db.delete(row)
        await self.db.flush()
        return released, parsed_keys

    async def _delete_storage(self, key: str) -> None:
        if not key:
            return
        try:
            await self.storage.delete(key)
        except FileNotFoundError:
            return

    async def _read_original(self, document: Document) -> tuple[bytes, str, str]:
        try:
            data = await self.storage.get(document.storage_key)
        except FileNotFoundError as exc:
            raise KnowledgeError("存储的文档文件不存在") from exc
        return data, document.filename, document.content_type or "application/octet-stream"

    async def _build_preview(self, document: Document) -> DocumentPreviewOut:
        warnings: list[str] = []
        doc_metadata = document.doc_metadata or {}
        if doc_metadata.get("vision_failed") or doc_metadata.get("parser_fallback") == "ocr":
            warnings.append("vision_model_unavailable_ocr_fallback")
        text = ""
        chunks: list[DocumentChunk] = []
        if document.parsed_storage_key:
            try:
                text = (await self.storage.get(document.parsed_storage_key)).decode(
                    "utf-8", "replace"
                )
            except FileNotFoundError:
                warnings.append("parsed_preview_missing")
            # The stored rendition starts with a provenance HTML comment for
            # citations. Markdown viewers render it as literal text, so the
            # reader-facing preview starts at the body instead.
            if text.startswith("<!-- source:"):
                end = text.find("-->")
                if end != -1:
                    text = text[end + 3 :].lstrip("\n")
        chunks = await self.repo.list_chunks(document.id, version=document.version)
        if not text:
            if chunks:
                text = "\n\n".join(chunk.content for chunk in chunks)
                warnings.append("preview_generated_from_chunks")
            else:
                warnings.append("preview_unavailable")
        sections = [
            {
                "chunk_index": chunk.chunk_index,
                "version": chunk.version,
                "metadata": chunk.chunk_metadata or {},
                "content": chunk.content,
            }
            for chunk in chunks
        ]
        original_available = bool(document.storage_key)
        return DocumentPreviewOut(
            document_id=document.id,
            version=document.version,
            markdown=text,
            text=text,
            sections=sections,
            parser_version=document.parser_version,
            original_available=original_available,
            warnings=warnings,
        )

    # ------------------------------------------------------------------ processing

    @staticmethod
    def _wake_jobs() -> None:
        from app.modules.jobs.wakeup import wake_jobs

        wake_jobs()

    async def _enqueue_parse(self, document: Document, target: int) -> None:
        """Transactional-outbox parse job; failure aborts the caller's commit."""

        await enqueue_document_job(
            self.db,
            user_id=document.owner_id,
            job_type="document_parse",
            resource_id=document.id,
            payload={"document_id": document.id, "version": target},
        )

    async def _enqueue_index(self, document: Document, target: int) -> None:
        """Transactional-outbox index job with the active embedding generation."""

        await enqueue_index(
            self.db,
            user_id=document.owner_id,
            document_id=document.id,
            version=target,
            generation=await self._embedding_generation(),
        )

    async def _embedding_generation(self) -> str:
        """Index generation without eagerly building the legacy env provider."""

        if self._embedding_provider is not None:
            return self._embedding_provider.index_version
        from app.modules.retrieval.roles import resolve_embedding_binding

        binding = await resolve_embedding_binding(self.db, self.settings)
        return binding.index_version

    async def process_document(
        self, document_id: str, expected_version: int | None = None
    ) -> str:
        """Recovery/manual processing entry; jobs remain the normal path.

        The ready version is promoted only through w42b's CAS publish.
        """

        async with _document_lock(document_id):
            document = await self.repo.get_document(document_id)
            if document is None or document.status == "deleted":
                return "missing"
            meta = dict(document.doc_metadata or {})
            target = meta.get("pending_version") or document.version
            try:
                target_int = int(target)
            except (TypeError, ValueError):
                return "failed"
            if expected_version is not None and target_int != expected_version:
                return "stale"
            if meta.get("pending_version") is None and document.status == "ready":
                return "ready"
            kind = str(meta.get("pending_kind") or "original")
            ingestor = await self._ingestor()
            if kind == "edited":
                outcome = await ingestor.index_version(
                    document_id, target_int, promote=True
                )
                return self._map_outcome_status(outcome)
            parsed = await ingestor.parse_version(
                document_id, target_int, promote=True, enqueue_index=False
            )
            if parsed.status != "parsed":
                return self._map_outcome_status(parsed)
            indexed = await ingestor.index_version(
                document_id, target_int, promote=True
            )
            return self._map_outcome_status(indexed)

    @staticmethod
    def _map_outcome_status(outcome: IngestionOutcome) -> str:
        if outcome.status in {"ready", "stale", "missing", "skipped"}:
            return outcome.status
        return "failed"

    async def wait_for_document(self, document_id: str, timeout: float = 30) -> DocumentOut:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            async with get_session_factory()() as session:
                repo = KnowledgeRepository(session)
                document = await repo.get_document(document_id)
                if document is None or document.status == "deleted":
                    raise NotFoundError("文档不存在")
                status = document.status
                meta = document.doc_metadata or {}
                pending_active = meta.get("pending_status") in _ACTIVE_PENDING
                chunk_count = await repo.count_chunks(document.id, document.version)
                result = self._document_out(document, chunk_count=chunk_count)
            if status in {"ready", "failed", "deleted"} and not pending_active:
                return result
            if loop.time() >= deadline:
                raise KnowledgeError(
                    f"文档 {document_id} 未在 {timeout} 秒内处理完成"
                )
            await asyncio.sleep(0.05)

    # ------------------------------------------------------------------- retrieval

    async def search(
        self,
        *,
        knowledge_base_ids: Sequence[str],
        query: str,
        user: UserContext,
        top_k: int | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievalChunk]:
        """Search only the caller's personal base through the shared retrieval facade.

        Base ids are an allow-list hint, never authority: any foreign id yields
        no results. RetrievalService performs its own owner/status/version
        validation and Qdrant-to-keyword degradation.
        """

        started = time.perf_counter()
        text = (query or "").strip()
        requested = {str(item) for item in knowledge_base_ids if item}
        if not text:
            return []
        personal = await self.personal_base(user)
        if requested and personal.id not in requested:
            return []
        if personal.status != "active":
            return []
        ready_documents = [
            document
            for document in await self.repo.list_documents(personal.id)
            if document.status == "ready" and document.owner_id == user.user_id
        ]
        if not ready_documents:
            return []
        try:
            embedding_provider = self.embeddings
        except ValidationError:
            # A missing or broken embedding role must degrade to authorized
            # keyword retrieval instead of failing the user's search request.
            embedding_provider = None
        retrieval = create_retrieval_service(
            self.db,
            settings=self.settings,
            embedding_provider=embedding_provider,
        )
        results = await retrieval.search(
            knowledge_base_ids=[personal.id],
            query=text,
            user=user,
            top_k=top_k,
            metadata_filter=metadata_filter,
        )
        logger.info(
            "knowledge retrieval completed",
            extra={
                "user_id": user.user_id,
                "knowledge_base_ids": [personal.id],
                "result_count": len(results),
                "retrieval_latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return results

    async def search_personal(
        self,
        actor: UserContext,
        query: str,
        *,
        top_k: int | None = None,
    ) -> list[RetrievalChunk]:
        base = await self.personal_base(actor)
        return await self.search(
            knowledge_base_ids=[base.id],
            query=query,
            user=actor,
            top_k=top_k,
        )

    async def validate_bindings(
        self, knowledge_base_ids: Sequence[str], actor: UserContext
    ) -> list[KnowledgeBaseOut]:
        base_ids = list(dict.fromkeys(str(item) for item in knowledge_base_ids if item))
        if not base_ids:
            return []
        personal = await self.personal_base(actor)
        invalid = [base_id for base_id in base_ids if base_id != personal.id]
        if invalid:
            raise ValidationError(
                "只能绑定你的个人知识库"
                f"（无效：{', '.join(invalid)}）",
                details={"invalid": invalid, "personal_base_id": personal.id},
            )
        return [await self._base_out(personal)]

    # -------------------------------------------------------------- user settings

    async def _settings_row(self, actor: UserContext) -> UserKnowledgeSettings:
        row = await self.repo.get_settings(actor.user_id)
        if row is None:
            row = UserKnowledgeSettings(user_id=actor.user_id)
            self.db.add(row)
            try:
                await self.db.commit()
            except IntegrityError:
                await self.db.rollback()
                row = await self.repo.get_settings(actor.user_id)
                if row is None:
                    raise
                return row
            await self.db.refresh(row)
        return row

    def _settings_out(self, row: UserKnowledgeSettings) -> UserKnowledgeSettingsOut:
        return UserKnowledgeSettingsOut(
            user_id=row.user_id,
            auto_ingest_attachments=row.auto_ingest_attachments,
            auto_ingest_scope=row.auto_ingest_scope,
            search_top_k=row.search_top_k,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def get_settings(self, actor: UserContext) -> UserKnowledgeSettingsOut:
        return self._settings_out(await self._settings_row(actor))

    async def update_settings(
        self, actor: UserContext, payload: UserKnowledgeSettingsUpdate
    ) -> UserKnowledgeSettingsOut:
        row = await self._settings_row(actor)
        data = payload.model_dump(exclude_unset=True)
        if "auto_ingest_attachments" in data and data["auto_ingest_attachments"] is not None:
            row.auto_ingest_attachments = bool(data["auto_ingest_attachments"])
        if "auto_ingest_scope" in data and data["auto_ingest_scope"] is not None:
            row.auto_ingest_scope = str(data["auto_ingest_scope"])
        if "search_top_k" in data and data["search_top_k"] is not None:
            row.search_top_k = int(data["search_top_k"])
        await self.db.commit()
        await self.db.refresh(row)
        return self._settings_out(row)

    # --------------------------------------------------------------------- admin

    @staticmethod
    def _require_admin_read(actor: UserContext) -> None:
        if not actor.has(_ADMIN_READ_PERMISSION):
            raise PermissionDeniedError(
                f"缺少权限：{_ADMIN_READ_PERMISSION}"
            )

    @staticmethod
    def _require_admin_write(actor: UserContext) -> None:
        if not actor.has(_ADMIN_WRITE_PERMISSION):
            raise PermissionDeniedError(
                f"缺少权限：{_ADMIN_WRITE_PERMISSION}"
            )

    async def _audit_admin(
        self,
        actor: UserContext,
        *,
        action: str,
        resource_type: str,
        resource_id: str | None,
        purpose: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        await AuditService(self.db).record(
            actor_id=actor.user_id,
            actor_username=actor.username,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            result="success",
            status_code=200,
            tenant_id=actor.tenant_id,
            details={"purpose": purpose, **(details or {})},
        )

    async def admin_stats(self, actor: UserContext) -> AdminKnowledgeStatsOut:
        self._require_admin_read(actor)
        return AdminKnowledgeStatsOut(**await self.repo.admin_counts())

    async def admin_list_users(
        self, actor: UserContext, *, limit: int = 50, offset: int = 0
    ) -> AdminKnowledgeUserPage:
        self._require_admin_read(actor)
        rows, total = await self.repo.admin_user_overview(limit=limit, offset=offset)
        return AdminKnowledgeUserPage(
            items=[AdminKnowledgeUserOut(**row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def admin_list_user_bases(
        self, actor: UserContext, user_id: str, *, purpose: str = "admin_listing"
    ) -> list[KnowledgeBaseOut]:
        self._require_admin_read(actor)
        bases = await self.repo.list_bases_by_owner(user_id)
        result = [await self._base_out(base) for base in bases]
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="user",
            resource_id=user_id,
            purpose=purpose,
            details={"target_user_id": user_id, "field": "knowledge_bases", "count": len(result)},
        )
        return result

    async def admin_list_user_documents(
        self,
        actor: UserContext,
        user_id: str,
        *,
        purpose: str = "admin_listing",
        limit: int = 50,
        offset: int = 0,
    ) -> DocumentPage:
        self._require_admin_read(actor)
        documents, total = await self.repo.list_documents_page(
            owner_id=user_id, limit=limit, offset=offset
        )
        counts = await self.repo.count_chunks_by_document(
            [document.id for document in documents]
        )
        items = [
            self._document_out(document, chunk_count=counts.get(document.id, 0))
            for document in documents
        ]
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="user",
            resource_id=user_id,
            purpose=purpose,
            details={
                "target_user_id": user_id,
                "field": "documents",
                "limit": limit,
                "offset": offset,
            },
        )
        return DocumentPage(items=items, total=total, limit=limit, offset=offset)

    async def admin_list_base_documents(
        self,
        actor: UserContext,
        base_id: str,
        *,
        purpose: str = "admin_listing",
        limit: int = 50,
        offset: int = 0,
    ) -> DocumentPage:
        self._require_admin_read(actor)
        base = await self.repo.get_base(base_id)
        if base is None:
            raise NotFoundError("知识库不存在")
        documents, total = await self.repo.list_documents_page(
            base_id=base_id, limit=limit, offset=offset
        )
        counts = await self.repo.count_chunks_by_document(
            [document.id for document in documents]
        )
        items = [
            self._document_out(document, chunk_count=counts.get(document.id, 0))
            for document in documents
        ]
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="knowledge_base",
            resource_id=base_id,
            purpose=purpose,
            details={
                "target_user_id": base.owner_id,
                "field": "documents",
                "limit": limit,
                "offset": offset,
            },
        )
        return DocumentPage(items=items, total=total, limit=limit, offset=offset)

    async def _admin_document(self, document_id: str) -> Document:
        document = await self.repo.get_document(document_id)
        if document is None or document.status == "deleted":
            raise NotFoundError("文档不存在")
        return document

    async def admin_get_document(
        self, actor: UserContext, document_id: str, *, purpose: str
    ) -> DocumentOut:
        self._require_admin_read(actor)
        document = await self._admin_document(document_id)
        chunk_count = await self.repo.count_chunks(document.id, document.version)
        result = self._document_out(document, chunk_count=chunk_count)
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={"target_user_id": document.owner_id, "field": "document"},
        )
        return result

    async def admin_preview_document(
        self, actor: UserContext, document_id: str, *, purpose: str
    ) -> DocumentPreviewOut:
        self._require_admin_read(actor)
        document = await self._admin_document(document_id)
        result = await self._build_preview(document)
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={"target_user_id": document.owner_id, "field": "preview"},
        )
        return result

    async def admin_document_original(
        self, actor: UserContext, document_id: str, *, purpose: str
    ) -> tuple[bytes, str, str]:
        self._require_admin_read(actor)
        document = await self._admin_document(document_id)
        result = await self._read_original(document)
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={"target_user_id": document.owner_id, "field": "original"},
        )
        return result

    async def admin_list_chunks(
        self,
        actor: UserContext,
        document_id: str,
        *,
        purpose: str,
        version: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ChunkPage:
        self._require_admin_read(actor)
        document = await self._admin_document(document_id)
        target = version if version is not None else document.version
        chunks = await self.repo.list_chunks(
            document.id, version=target, limit=limit, offset=offset
        )
        total = await self.repo.count_chunks(document.id, target)
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={
                "target_user_id": document.owner_id,
                "field": "chunks",
                "version": target,
                "limit": limit,
                "offset": offset,
            },
        )
        return ChunkPage(
            items=[self._chunk_out(chunk) for chunk in chunks],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def admin_list_versions(
        self, actor: UserContext, document_id: str, *, purpose: str
    ) -> list[DocumentVersionOut]:
        self._require_admin_read(actor)
        document = await self._admin_document(document_id)
        versions = await self.repo.list_versions(document.id)
        result = [self._version_out(version) for version in versions]
        await self._audit_admin(
            actor,
            action="knowledge.admin.read",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={
                "target_user_id": document.owner_id,
                "field": "versions",
                "count": len(result),
            },
        )
        return result

    async def admin_reprocess_document(
        self, actor: UserContext, document_id: str, *, purpose: str = "admin_maintenance"
    ) -> DocumentOut:
        self._require_admin_write(actor)
        document = await self._admin_document(document_id)
        result = await self._begin_reprocess(document)
        await self._audit_admin(
            actor,
            action="knowledge.admin.write",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={"target_user_id": document.owner_id, "field": "reprocess"},
        )
        return result

    async def admin_revise_document(
        self,
        actor: UserContext,
        document_id: str,
        content: str,
        *,
        expected_version: int | None = None,
        purpose: str = "admin_maintenance",
    ) -> DocumentOut:
        self._require_admin_write(actor)
        document = await self._admin_document(document_id)
        result = await self._begin_revision(document, content, expected_version)
        await self._audit_admin(
            actor,
            action="knowledge.admin.write",
            resource_type="document",
            resource_id=document.id,
            purpose=purpose,
            details={"target_user_id": document.owner_id, "field": "revision"},
        )
        return result

    async def admin_delete_document(
        self, actor: UserContext, document_id: str, *, purpose: str = "admin_maintenance"
    ) -> None:
        self._require_admin_write(actor)
        document = await self._admin_document(document_id)
        owner_id = await self._delete_document_row(document)
        await self._audit_admin(
            actor,
            action="knowledge.admin.write",
            resource_type="document",
            resource_id=document_id,
            purpose=purpose,
            details={"target_user_id": owner_id, "field": "delete"},
        )

    # --------------------------------------------------------------- storage keys

    async def _save_original(
        self,
        *,
        owner_id: str,
        document_id: str,
        version: int,
        filename: str,
        data: bytes,
        content_type: str,
        source: str = "upload",
    ) -> str:
        """Persist original bytes through w42b's per-user object store."""

        # Saving bytes never parses images, so skip the Vision role lookup.
        ingestor = DocumentIngestor(
            self.db,
            storage=self.storage,
            embeddings=self._embedding_provider,
            settings=self.settings,
        )
        stored = await ingestor.save_upload(
            owner_id=owner_id,
            document_id=document_id,
            version=version,
            filename=filename,
            data=data,
            content_type=content_type,
            source=source,
        )
        if stored is None or not stored.storage_key:
            raise KnowledgeError("DocumentIngestor.save_upload 未返回 storage_key")
        return str(stored.storage_key)
