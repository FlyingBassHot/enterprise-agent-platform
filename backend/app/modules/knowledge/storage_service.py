"""Per-user content-addressed storage, originals and parsed renditions.

Files live under ``APP_STORAGE_DIR/users/<owner_id>/...``. Identical bytes from
the same user share one blob and one ``user_stored_objects`` row; identical
bytes from different users never share a row or path. Deletion is reference
counted and leaves a ``ref_count == 0`` tombstone for the storage-cleanup job so
a rolled-back transaction can never delete a blob that is still referenced.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PayloadTooLargeError, ValidationError
from app.infrastructure.storage.base import StorageBackend
from app.infrastructure.storage.local import get_storage
from app.infrastructure.storage.paths import (
    knowledge_parsed_key,
    object_key,
    safe_owner,
    validate_key,
)
from app.modules.knowledge.models import Document
from app.modules.knowledge.storage_models import (
    KnowledgeOriginal,
    KnowledgeParsedDocument,
    UserStoredObject,
)

_MB = 1024 * 1024


@dataclass(frozen=True)
class StoredBlob:
    object: UserStoredObject
    created: bool


async def effective_quota_bytes(db: AsyncSession, owner_id: str) -> int:
    """Delegate to the canonical per-user quota policy.

    ``permission.quota.effective_quota_bytes`` already gives an explicit user
    limit priority over the platform default; re-capping here would silently
    override an administrator's per-user allowance.
    """

    from app.modules.permission.quota import effective_quota_bytes as user_quota

    return await user_quota(db, owner_id)


async def storage_usage_bytes(db: AsyncSession, owner_id: str) -> int:
    """Conservative usage: artifacts plus knowledge documents.

    Deduplicated blobs are counted once per logical row here; over-counting can
    only reject an upload early, never let a user exceed the quota.
    """

    from app.modules.execution.models import Artifact

    owner = safe_owner(owner_id)
    artifact_total = int(
        await db.scalar(
            select(func.coalesce(func.sum(Artifact.size), 0)).where(
                Artifact.owner_id == owner
            )
        )
        or 0
    )
    document_total = int(
        await db.scalar(
            select(func.coalesce(func.sum(Document.size), 0)).where(
                Document.owner_id == owner,
                Document.status != "deleted",
            )
        )
        or 0
    )
    return artifact_total + document_total


async def ensure_quota(
    db: AsyncSession,
    owner_id: str,
    incoming_bytes: int,
    *,
    limit_bytes: int | None = None,
) -> int:
    """Raise when ``incoming_bytes`` would exceed the user's quota."""

    if incoming_bytes <= 0:
        return 0
    limit = limit_bytes if limit_bytes is not None else await effective_quota_bytes(db, owner_id)
    if not limit:
        return 0
    used = await storage_usage_bytes(db, owner_id)
    if used + incoming_bytes > limit:
        raise PayloadTooLargeError(
            f"Storage quota exceeded ({limit / _MB:.1f} MB used {used / _MB:.1f} MB)"
        )
    return limit


class UserObjectStore:
    """Reference-counted content addressing scoped to one user."""

    def __init__(
        self,
        db: AsyncSession,
        storage: StorageBackend | None = None,
    ) -> None:
        self.db = db
        self.storage = storage or get_storage()

    async def _find(self, owner_id: str, sha256: str) -> UserStoredObject | None:
        return await self.db.scalar(
            select(UserStoredObject).where(
                UserStoredObject.owner_id == owner_id,
                UserStoredObject.sha256 == sha256,
            )
        )

    async def store(
        self,
        *,
        owner_id: str,
        data: bytes,
        filename: str,
        content_type: str = "",
    ) -> StoredBlob:
        owner = safe_owner(owner_id)
        if not data:
            raise ValidationError("Cannot store an empty file")
        sha256 = hashlib.sha256(data).hexdigest()
        existing = await self._find(owner, sha256)
        if existing is not None:
            existing.ref_count = max(1, existing.ref_count) + 1
            await self.db.flush()
            return StoredBlob(existing, False)

        extension = Path(filename or "").suffix.lower()
        key = validate_key(object_key(owner, sha256, extension))
        await self.storage.put(key, data, content_type or "application/octet-stream")
        obj = UserStoredObject(
            owner_id=owner,
            sha256=sha256,
            size=len(data),
            content_type=content_type or "application/octet-stream",
            storage_key=key,
            ref_count=1,
            original_filename=Path(filename or "").name[:255],
        )
        try:
            async with self.db.begin_nested():
                self.db.add(obj)
                await self.db.flush()
        except IntegrityError:
            # Another request inserted the same (owner, sha256) first. The blob
            # path is content addressed, so the duplicate write is harmless.
            existing = await self._find(owner, sha256)
            if existing is None:
                raise
            existing.ref_count = max(1, existing.ref_count) + 1
            await self.db.flush()
            return StoredBlob(existing, False)
        return StoredBlob(obj, True)

    async def release(self, obj: UserStoredObject) -> bool:
        """Drop one reference; returns True when the object became orphaned."""

        obj.ref_count = max(0, int(obj.ref_count) - 1)
        await self.db.flush()
        return obj.ref_count == 0

    async def delete_orphan(self, obj: UserStoredObject) -> None:
        """Delete an unreferenced blob and its row (cleanup job)."""

        if obj.ref_count > 0:
            return
        try:
            await self.storage.delete(obj.storage_key, include_objects=True)  # type: ignore[call-arg]
        except TypeError:
            await self.storage.delete(obj.storage_key)
        except FileNotFoundError:
            pass
        await self.db.delete(obj)
        await self.db.flush()


async def save_original(
    db: AsyncSession,
    storage: StorageBackend,
    *,
    owner_id: str,
    document_id: str,
    version: int,
    filename: str,
    data: bytes,
    content_type: str = "",
    source: str = "upload",
) -> KnowledgeOriginal:
    """Store one document version's original bytes, deduplicated per user."""

    owner = safe_owner(owner_id)
    store = UserObjectStore(db, storage)
    blob = await store.store(
        owner_id=owner,
        data=data,
        filename=filename,
        content_type=content_type,
    )
    obj = blob.object
    current = await db.scalar(
        select(KnowledgeOriginal).where(
            KnowledgeOriginal.document_id == document_id,
            KnowledgeOriginal.version == max(1, int(version)),
        )
    )
    if current is not None:
        if current.object_id == obj.id:
            return current
        previous = await db.get(UserStoredObject, current.object_id)
        if previous is not None:
            await store.release(previous)
        current.object_id = obj.id
        current.sha256 = obj.sha256
        current.size = obj.size
        current.content_type = obj.content_type
        current.storage_key = obj.storage_key
        current.source = source
        await db.flush()
        return current
    original = KnowledgeOriginal(
        document_id=document_id,
        owner_id=owner,
        version=max(1, int(version)),
        object_id=obj.id,
        sha256=obj.sha256,
        size=obj.size,
        content_type=obj.content_type,
        storage_key=obj.storage_key,
        source=source,
    )
    db.add(original)
    await db.flush()
    return original


async def get_original(
    db: AsyncSession, document_id: str, version: int
) -> KnowledgeOriginal | None:
    return await db.scalar(
        select(KnowledgeOriginal).where(
            KnowledgeOriginal.document_id == document_id,
            KnowledgeOriginal.version == max(1, int(version)),
        )
    )


async def release_original(
    db: AsyncSession, storage: StorageBackend, original: KnowledgeOriginal
) -> bool:
    obj = await db.get(UserStoredObject, original.object_id)
    if obj is None:
        return False
    return await UserObjectStore(db, storage).release(obj)


async def release_document_originals(
    db: AsyncSession, storage: StorageBackend, document_id: str
) -> int:
    rows = list(
        (
            await db.scalars(
                select(KnowledgeOriginal).where(
                    KnowledgeOriginal.document_id == document_id
                )
            )
        ).all()
    )
    released = 0
    for row in rows:
        await release_original(db, storage, row)
        # Remove the link so the Document ``before_delete`` fallback cannot
        # decrement the same blob a second time.
        await db.delete(row)
        released += 1
    await db.flush()
    return released


async def get_parsed(
    db: AsyncSession, document_id: str, version: int
) -> KnowledgeParsedDocument | None:
    return await db.scalar(
        select(KnowledgeParsedDocument).where(
            KnowledgeParsedDocument.document_id == document_id,
            KnowledgeParsedDocument.version == max(1, int(version)),
        )
    )


async def write_parsed_markdown(
    storage: StorageBackend,
    *,
    owner_id: str,
    document_id: str,
    version: int,
    markdown: str,
) -> str:
    key = validate_key(knowledge_parsed_key(owner_id, document_id, version))
    await storage.put(key, markdown.encode("utf-8"), "text/markdown")
    return key


async def delete_parsed(
    db: AsyncSession, storage: StorageBackend, parsed: KnowledgeParsedDocument
) -> None:
    if parsed.storage_key:
        try:
            await storage.delete(parsed.storage_key)
        except FileNotFoundError:
            pass
    await db.delete(parsed)
    await db.flush()


__all__ = [
    "StoredBlob",
    "UserObjectStore",
    "delete_parsed",
    "effective_quota_bytes",
    "ensure_quota",
    "get_original",
    "get_parsed",
    "release_document_originals",
    "release_original",
    "save_original",
    "storage_usage_bytes",
    "write_parsed_markdown",
]
