"""Artifact upload/read service.

Uploads are validated and stored through the local storage backend; access is
owner/resource-grant based so tools can fetch files on behalf of the
executing user; administrator status never bypasses the owner.
"""

from __future__ import annotations

import mimetypes
from datetime import datetime
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.contracts import ArtifactInfo, UserContext
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.ids import new_id
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.storage.local import LocalFileStorage, get_storage
from app.infrastructure.storage.validation import validate_upload
from app.modules.execution.artifact_ingestion_models import ArtifactIngestion
from app.modules.execution.artifact_manager import (
    download_url,
    preview_url,
    quota_mb_label,
    storage_limit_bytes,
)
from app.modules.execution.models import Artifact
from app.modules.execution.repository import ExecutionRepository
from app.modules.execution.schemas import ArtifactOut
from app.modules.knowledge.ingestion_artifacts import (
    ArtifactKnowledgeIngestor,
    artifact_ingestion_summary,
    auto_ingest_for_user,
    ingestion_payload,
)
from app.modules.knowledge.storage_service import UserObjectStore
from app.modules.permission.service import PermissionService

ALLOWED_EXTENSIONS = {
    ".csv",
    ".doc",
    ".docx",
    ".markdown",
    ".md",
    ".odp",
    ".ods",
    ".odt",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".ppt",
    ".pptx",
    ".rtf",
    ".txt",
    ".xls",
    ".xlsm",
    ".xlsx",
}
_CHUNK_SIZE = 1024 * 1024


class ArtifactService:
    def __init__(
        self,
        db: AsyncSession,
        storage: LocalFileStorage | None = None,
        *,
        embeddings: object | None = None,
        vision: object | None = None,
    ) -> None:
        self.db = db
        self.repo = ExecutionRepository(db)
        self.storage = storage or get_storage()
        self.permissions = PermissionService(db)
        self.embeddings = embeddings
        self.vision = vision

    async def save(
        self,
        actor: UserContext,
        upload: UploadFile,
        *,
        conversation_id: str | None = None,
        ingest: bool | None = None,
        knowledge_base_id: str | None = None,
    ) -> ArtifactOut:
        filename = (upload.filename or "").strip()
        if not filename:
            raise ValidationError("A file name is required")
        extension = Path(filename).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise ValidationError(
                f"Unsupported file type '{extension or 'unknown'}'; "
                f"allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )
        settings = get_settings()
        max_bytes = settings.max_upload_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValidationError(f"File exceeds the {settings.max_upload_mb} MB limit")
            chunks.append(chunk)
        current_usage = await self.repo.sum_artifact_size(actor.user_id)
        quota_bytes = await storage_limit_bytes(
            self.db, actor.user_id, settings=settings
        )
        if quota_bytes and current_usage + total > quota_bytes:
            raise PayloadTooLargeError(
                "Artifact storage quota exceeded "
                f"({quota_mb_label(quota_bytes)} MB)"
            )
        data = b"".join(chunks)
        validated = validate_upload(
            filename,
            data,
            upload.content_type,
            max_bytes=max_bytes,
        )

        if conversation_id:
            conversation = await self.repo.get_conversation(conversation_id)
            if conversation is None:
                raise NotFoundError("Conversation not found")
            if conversation.user_id != actor.user_id:
                await self.permissions.require_resource_access(
                    actor,
                    resource_type="conversation",
                    resource_id=conversation.id,
                    action="write",
                    owner_id=conversation.user_id,
                )

        artifact_id = new_id()
        content_type = validated.content_type or (
            mimetypes.guess_type(filename)[0] or "application/octet-stream"
        )
        blob = await UserObjectStore(self.db, self.storage).store(
            owner_id=actor.user_id,
            data=data,
            filename=filename,
            content_type=content_type,
        )
        artifact = Artifact(
            id=artifact_id,
            owner_id=actor.user_id,
            filename=validated.filename,
            content_type=content_type,
            size=blob.object.size,
            storage_key=blob.object.storage_key,
            conversation_id=conversation_id,
            format=extension.lstrip("."),
            status="ready",
            version=1,
            checksum=blob.object.sha256,
            tenant_id=actor.tenant_id or "default",
        )
        await self.repo.create_artifact(artifact)
        should_ingest = (
            ingest if ingest is not None else await auto_ingest_for_user(self.db, actor.user_id)
        )
        link: ArtifactIngestion | None = None
        if should_ingest:
            link = await ArtifactKnowledgeIngestor(
                self.db,
                storage=self.storage,
                embeddings=self.embeddings,
                vision=self.vision,
            ).ingest_artifact(actor, artifact, knowledge_base_id=knowledge_base_id)
        await self.db.commit()
        return self._out(artifact, link)

    async def create_version(
        self, actor: UserContext, artifact_id: str, content: str
    ) -> ArtifactOut:
        """Create an editable text artifact as a new version row."""

        previous = await self._load(actor, artifact_id)
        await self._require_write(actor, previous)
        self._require_ready(previous)
        artifact_format = resolve_format(previous.format, previous.filename)
        editable = {"html", "md", "markdown", "txt", "svg", "json", "xml", "yaml", "yml", "csv"}
        if artifact_format not in editable:
            raise ValidationError(
                f"{artifact_format or 'this format'} artifacts cannot be edited inline"
            )
        data = content.encode("utf-8")
        settings = get_settings()
        if len(data) > settings.max_upload_mb * 1024 * 1024:
            raise PayloadTooLargeError("Edited content exceeds the upload limit")
        current_usage = await self.repo.sum_artifact_size(previous.owner_id)
        quota_bytes = await storage_limit_bytes(self.db, previous.owner_id, settings=settings)
        if quota_bytes and current_usage + len(data) > quota_bytes:
            raise PayloadTooLargeError("Artifact storage quota exceeded")
        new_artifact_id = new_id()
        blob = await UserObjectStore(self.db, self.storage).store(
            owner_id=previous.owner_id,
            data=data,
            filename=previous.filename,
            content_type=previous.content_type,
        )
        artifact = Artifact(
            id=new_artifact_id,
            owner_id=previous.owner_id,
            filename=previous.filename,
            content_type=previous.content_type,
            size=blob.object.size,
            storage_key=blob.object.storage_key,
            conversation_id=previous.conversation_id,
            format=previous.format,
            status="ready",
            version=previous.version + 1,
            execution_id=previous.execution_id,
            message_id=previous.message_id,
            checksum=blob.object.sha256,
            tenant_id=previous.tenant_id,
            agent_id=previous.agent_id,
        )
        await self.repo.create_artifact(artifact)
        await self.db.commit()
        return to_out(artifact)

    def _out(self, artifact: Artifact, link: ArtifactIngestion | None) -> ArtifactOut:
        return to_out(artifact).model_copy(update=ingestion_payload(link))

    async def ingest_existing(
        self,
        actor: UserContext,
        artifact_id: str,
        *,
        knowledge_base_id: str | None = None,
    ) -> ArtifactOut:
        """Add an already-saved attachment to the personal library (idempotent)."""

        artifact = await self._load(actor, artifact_id)
        if artifact.owner_id != actor.user_id:
            raise PermissionDeniedError("Only the attachment owner can ingest it")
        self._require_ready(artifact)
        link = await ArtifactKnowledgeIngestor(
            self.db,
            storage=self.storage,
            embeddings=self.embeddings,
            vision=self.vision,
        ).ingest_artifact(actor, artifact, knowledge_base_id=knowledge_base_id)
        await self.db.commit()
        return self._out(artifact, link)

    async def ingestion_status(self, actor: UserContext, artifact_id: str) -> ArtifactOut:
        artifact = await self._load(actor, artifact_id)
        link = await artifact_ingestion_summary(self.db, artifact.id)
        if link is not None and link.status in {"pending", "parsing", "indexing"}:
            link = await ArtifactKnowledgeIngestor(
                self.db, storage=self.storage
            ).refresh_status(link)
            await self.db.commit()
        return self._out(artifact, link)

    async def _require_write(self, actor: UserContext, artifact: Artifact) -> None:
        if artifact.owner_id == actor.user_id:
            return
        await self.permissions.require_resource_access(
            actor,
            resource_type="artifact",
            resource_id=artifact.id,
            action="write",
            owner_id=artifact.owner_id,
        )

    async def _load(self, actor: UserContext, artifact_id: str) -> Artifact:
        artifact = await self.repo.get_artifact(artifact_id)
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")
        await self._require_read(actor, artifact)
        return artifact

    async def _require_read(self, actor: UserContext, artifact: Artifact) -> None:
        if artifact.owner_id == actor.user_id:
            return
        try:
            await self.permissions.require_resource_access(
                actor,
                resource_type="artifact",
                resource_id=artifact.id,
                action="read",
                owner_id=artifact.owner_id,
            )
        except PermissionDeniedError:
            raise PermissionDeniedError(
                f"No read access to artifact {artifact.id}"
            ) from None

    @staticmethod
    def _require_ready(artifact: Artifact) -> None:
        if artifact.status != "ready":
            raise ConflictError(
                f"Artifact {artifact.id} is {artifact.status}; content is not available"
            )

    async def get_meta(self, actor: UserContext, artifact_id: str) -> ArtifactOut:
        artifact = await self._load(actor, artifact_id)
        link = await artifact_ingestion_summary(self.db, artifact.id)
        return self._out(artifact, link)

    async def list_for_conversation(
        self, actor: UserContext, conversation_id: str
    ) -> list[ArtifactOut]:
        conversation = await self.repo.get_conversation(conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found")
        if conversation.user_id != actor.user_id:
            await self.permissions.require_resource_access(
                actor,
                resource_type="conversation",
                resource_id=conversation.id,
                action="read",
                owner_id=conversation.user_id,
            )
        rows = await self.repo.list_conversation_artifacts(conversation_id)
        return [to_out(row) for row in rows]

    async def read(self, actor: UserContext, artifact_id: str) -> tuple[ArtifactOut, bytes]:
        artifact = await self._load(actor, artifact_id)
        self._require_ready(artifact)
        data = await self.storage.get(artifact.storage_key)
        return to_out(artifact), data

    async def file_path(self, actor: UserContext, artifact_id: str) -> tuple[ArtifactOut, Path]:
        artifact = await self._load(actor, artifact_id)
        self._require_ready(artifact)
        root = self.storage.root
        path = (root / artifact.storage_key).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            raise NotFoundError(f"Artifact {artifact_id} content is missing") from None
        if not path.is_file():
            raise NotFoundError(f"Artifact {artifact_id} content is missing")
        return to_out(artifact), path

    async def info_for_tool(self, artifact_id: str, actor: UserContext) -> ArtifactInfo:
        artifact = await self._load(actor, artifact_id)
        return _to_info(artifact)


def _to_info(artifact: Artifact) -> ArtifactInfo:
    created_at: str | None = None
    value: datetime | None = artifact.created_at
    if value is not None:
        created_at = value.isoformat()
    return ArtifactInfo(
        id=artifact.id,
        filename=artifact.filename,
        content_type=artifact.content_type,
        size=artifact.size,
        storage_key=artifact.storage_key,
        owner_id=artifact.owner_id,
        created_at=created_at,
    )


async def read_artifact_for_tool(
    artifact_id: str, user: UserContext
) -> tuple[ArtifactInfo, bytes]:
    """Native tools use this helper; it opens its own session."""
    async with get_session_factory()() as db:
        service = ArtifactService(db)
        artifact = await service._load(user, artifact_id)
        service._require_ready(artifact)
        data = await service.storage.get(artifact.storage_key)
        return _to_info(artifact), data


def resolve_format(format_value: str | None, filename: str | None) -> str:
    """Effective artifact format: stored format, else the filename extension."""

    value = (format_value or "").strip().lstrip(".").lower()
    if not value:
        value = Path(filename or "").suffix.lstrip(".").lower()
    return "html" if value == "htm" else value


def to_out(artifact: Artifact) -> ArtifactOut:
    data = ArtifactOut.model_validate(artifact)
    artifact_format = resolve_format(artifact.format, artifact.filename)
    return data.model_copy(
        update={
            "format": artifact_format,
            "mime_type": artifact.content_type,
            "preview_url": preview_url(artifact.id),
            "download_url": download_url(artifact.id),
        }
    )


__all__ = [
    "ALLOWED_EXTENSIONS",
    "ArtifactService",
    "read_artifact_for_tool",
    "resolve_format",
    "to_out",
]
