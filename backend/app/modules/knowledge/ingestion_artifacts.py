"""Ingest a saved chat attachment into the user's personal knowledge base.

The attachment bytes are already stored once by ``ArtifactService`` through the
per-user object store. Ingestion reuses that blob (same sha256 → ref-count bump)
and creates a knowledge document that points at it; bytes are never copied a
second time.

Automatic ingestion is a **per-user setting** owned by w41a
(``user_knowledge_settings``). If the table/column is absent, the safe default
is off. An explicit per-request ``ingest=False`` still keeps the attachment
available for the current conversation; it only skips this knowledge copy.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import UserContext
from app.core.exceptions import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.infrastructure.storage.base import StorageBackend
from app.infrastructure.storage.local import get_storage
from app.modules.execution.artifact_ingestion_models import ArtifactIngestion
from app.modules.execution.models import Artifact
from app.modules.knowledge.document_jobs import enqueue_parse
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.knowledge.ingestion_vision import VisionMarkdownExtractor
from app.modules.knowledge.models import (
    Document,
    DocumentVersion,
    KnowledgeBase,
    UserKnowledgeSettings,
)
from app.modules.knowledge.storage_service import save_original

_ACTIVE_STATUSES = {"pending", "parsing", "indexing", "ready"}


async def auto_ingest_for_user(db: AsyncSession, user_id: str) -> bool:
    """Read the per-user setting owned by w41a; no row/table means disabled."""

    if not user_id:
        return False
    try:
        value = await db.scalar(
            select(UserKnowledgeSettings.auto_ingest_attachments).where(
                UserKnowledgeSettings.user_id == user_id
            )
        )
    except SQLAlchemyError:
        # Settings table not migrated yet: never enable ingestion implicitly.
        return False
    return bool(value)


async def resolve_personal_base(
    db: AsyncSession, actor: UserContext, knowledge_base_id: str | None = None
) -> KnowledgeBase:
    if knowledge_base_id:
        base = await db.get(KnowledgeBase, knowledge_base_id)
        if base is None or base.status == "deleted":
            raise NotFoundError("Knowledge base not found")
        if base.owner_id != actor.user_id:
            # Personal-library writes never inherit admin cross-user power.
            raise PermissionDeniedError("You cannot write to another user's knowledge base")
        if base.status != "active":
            raise ValidationError("Knowledge base is disabled")
        return base
    base = await db.scalar(
        select(KnowledgeBase)
        .where(
            KnowledgeBase.owner_id == actor.user_id,
            KnowledgeBase.status == "active",
            or_(
                KnowledgeBase.is_personal.is_(True),
                KnowledgeBase.access_scope == "private",
            ),
        )
        .order_by(KnowledgeBase.is_personal.desc(), KnowledgeBase.created_at.asc())
        .limit(1)
    )
    if base is None:
        raise ValidationError("Personal knowledge base is not provisioned")
    return base


class ArtifactKnowledgeIngestor:
    def __init__(
        self,
        db: AsyncSession,
        *,
        storage: StorageBackend | None = None,
        embeddings: EmbeddingProvider | None = None,
        vision: VisionMarkdownExtractor | None = None,
    ) -> None:
        self.db = db
        self.storage = storage or get_storage()
        self.embeddings = embeddings
        self.vision = vision

    async def link_for(self, artifact_id: str) -> ArtifactIngestion | None:
        return await self.db.scalar(
            select(ArtifactIngestion).where(ArtifactIngestion.artifact_id == artifact_id)
        )

    async def ingest_artifact(
        self,
        actor: UserContext,
        artifact: Artifact,
        *,
        knowledge_base_id: str | None = None,
    ) -> ArtifactIngestion:
        if artifact.owner_id != actor.user_id:
            raise PermissionDeniedError("Only the attachment owner can add it to a personal library")
        existing = await self.link_for(artifact.id)
        if existing is not None and existing.status in _ACTIVE_STATUSES:
            return existing
        base = await resolve_personal_base(self.db, actor, knowledge_base_id)
        try:
            data = await self.storage.get(artifact.storage_key)
        except FileNotFoundError as exc:
            raise NotFoundError("Attachment content is missing") from exc
        digest = hashlib.sha256(data).hexdigest()
        if artifact.checksum and artifact.checksum != digest:
            raise ValidationError("Attachment content does not match its checksum")

        document = None
        if existing is not None and existing.document_id:
            document = await self.db.get(Document, existing.document_id)
            if document is not None and document.status == "deleted":
                document = None
        if document is None:
            document = Document(
                id=new_id(),
                knowledge_base_id=base.id,
                owner_id=actor.user_id,
                department_id=actor.department_id,
                tenant_id=actor.tenant_id or base.tenant_id,
                filename=artifact.filename,
                content_type=artifact.content_type,
                size=len(data),
                storage_key=artifact.storage_key,
                status="pending",
                version=0,
                error="",
                doc_metadata={
                    "source": "artifact",
                    "artifact_id": artifact.id,
                    "conversation_id": artifact.conversation_id,
                    "attachment_checksum": digest,
                },
                access_scope="private",
            )
            self.db.add(document)
            await self.db.flush()
        version_number = 1
        version_row = await self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.version == version_number,
            )
        )
        if version_row is None:
            self.db.add(
                DocumentVersion(
                    id=new_id(),
                    document_id=document.id,
                    version=version_number,
                    storage_key=artifact.storage_key,
                    size=len(data),
                    checksum=digest,
                    created_by=actor.user_id,
                )
            )
            await self.db.flush()

        # Reuse the artifact blob through dedupe: typically ref_count += 1 and
        # no byte copy. ``save_upload`` also enforces quota only when new.
        await save_original(
            self.db,
            self.storage,
            owner_id=actor.user_id,
            document_id=document.id,
            version=version_number,
            filename=artifact.filename,
            data=data,
            content_type=artifact.content_type,
            source="artifact",
        )
        document.doc_metadata = {
            **(document.doc_metadata or {}),
            "pending_version": version_number,
            "pending_status": "pending",
            "artifact_id": artifact.id,
        }
        await enqueue_parse(
            self.db,
            user_id=actor.user_id,
            document_id=document.id,
            version=version_number,
        )
        if existing is None:
            existing = ArtifactIngestion(
                artifact_id=artifact.id,
                owner_id=actor.user_id,
                document_id=document.id,
                knowledge_base_id=base.id,
                status="pending",
                error="",
            )
            try:
                async with self.db.begin_nested():
                    self.db.add(existing)
                    await self.db.flush()
            except IntegrityError:
                existing = await self.link_for(artifact.id)
                if existing is None:
                    raise
        else:
            existing.document_id = document.id
            existing.knowledge_base_id = base.id
            existing.status = "pending"
            existing.error = ""
        await self.db.flush()
        return existing

    async def refresh_status(self, link: ArtifactIngestion) -> ArtifactIngestion:
        if link.document_id:
            document = await self.db.get(Document, link.document_id)
            if document is not None:
                metadata = document.doc_metadata or {}
                pending = str(metadata.get("pending_status") or "")
                if document.status == "ready" and document.version >= 1:
                    link.status = "ready"
                    link.error = ""
                elif pending == "failed" or document.status == "failed":
                    link.status = "failed"
                    link.error = str(metadata.get("pending_error") or document.error or "")[:2000]
                elif document.status in {"parsing", "indexing"}:
                    link.status = document.status
        return link


async def artifact_ingestion_summary(
    db: AsyncSession, artifact_id: str
) -> ArtifactIngestion | None:
    return await db.scalar(
        select(ArtifactIngestion).where(ArtifactIngestion.artifact_id == artifact_id)
    )


async def artifact_size_total(db: AsyncSession, owner_id: str) -> int:
    return int(
        await db.scalar(
            select(func.coalesce(func.sum(Artifact.size), 0)).where(
                Artifact.owner_id == owner_id
            )
        )
        or 0
    )


def ingestion_payload(link: ArtifactIngestion | None) -> dict[str, Any]:
    if link is None:
        return {
            "ingestion_status": "",
            "knowledge_document_id": None,
            "knowledge_base_id": None,
            "ingestion_error": "",
        }
    return {
        "ingestion_status": link.status,
        "knowledge_document_id": link.document_id,
        "knowledge_base_id": link.knowledge_base_id,
        "ingestion_error": link.error,
    }


__all__ = [
    "ArtifactKnowledgeIngestor",
    "artifact_ingestion_summary",
    "auto_ingest_for_user",
    "ingestion_payload",
    "resolve_personal_base",
]
