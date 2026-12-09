from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    EmbeddingRecord,
    KnowledgeBase,
    UserKnowledgeSettings,
)
from app.modules.permission.models import User


class KnowledgeRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------ knowledge bases

    async def get_base(self, base_id: str) -> KnowledgeBase | None:
        return await self.db.get(KnowledgeBase, base_id)

    async def get_personal_base(self, owner_id: str) -> KnowledgeBase | None:
        return await self.db.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.owner_id == owner_id,
                KnowledgeBase.is_personal.is_(True),
            )
        )

    async def get_base_by_name(self, name: str) -> KnowledgeBase | None:
        return await self.db.scalar(select(KnowledgeBase).where(KnowledgeBase.name == name))

    async def get_base_by_name_for_owner(
        self, owner_id: str, name: str
    ) -> KnowledgeBase | None:
        return await self.db.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.owner_id == owner_id,
                KnowledgeBase.name == name,
            )
        )

    async def list_bases(self) -> list[KnowledgeBase]:
        return list(
            (await self.db.scalars(select(KnowledgeBase).order_by(KnowledgeBase.name))).all()
        )

    async def list_bases_by_owner(self, owner_id: str) -> list[KnowledgeBase]:
        return list(
            (
                await self.db.scalars(
                    select(KnowledgeBase)
                    .where(KnowledgeBase.owner_id == owner_id)
                    .order_by(KnowledgeBase.created_at)
                )
            ).all()
        )

    async def list_bases_by_ids(self, base_ids: Sequence[str]) -> list[KnowledgeBase]:
        if not base_ids:
            return []
        return list(
            (
                await self.db.scalars(
                    select(KnowledgeBase).where(KnowledgeBase.id.in_(list(base_ids)))
                )
            ).all()
        )

    async def count_documents(self, base_id: str) -> int:
        return int(
            await self.db.scalar(
                select(func.count(Document.id)).where(
                    Document.knowledge_base_id == base_id,
                    Document.status != "deleted",
                )
            )
            or 0
        )

    # ------------------------------------------------------------------- documents

    async def get_document(self, document_id: str) -> Document | None:
        return await self.db.get(Document, document_id)

    async def list_documents(self, base_id: str) -> list[Document]:
        return list(
            (
                await self.db.scalars(
                    select(Document)
                    .where(
                        Document.knowledge_base_id == base_id,
                        Document.status != "deleted",
                    )
                    .order_by(Document.created_at.desc(), Document.filename)
                )
            ).all()
        )

    async def list_base_documents(self, base_id: str) -> list[Document]:
        return list(
            (await self.db.scalars(select(Document).where(Document.knowledge_base_id == base_id))).all()
        )

    async def list_documents_page(
        self,
        *,
        base_id: str | None = None,
        owner_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Document], int]:
        conditions = [Document.status != "deleted"]
        if base_id is not None:
            conditions.append(Document.knowledge_base_id == base_id)
        if owner_id is not None:
            conditions.append(Document.owner_id == owner_id)
        total = int(
            await self.db.scalar(select(func.count(Document.id)).where(*conditions)) or 0
        )
        rows = list(
            (
                await self.db.scalars(
                    select(Document)
                    .where(*conditions)
                    .order_by(Document.created_at.desc(), Document.filename)
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
        )
        return rows, total

    async def max_document_version(self, document_id: str) -> int:
        return int(
            await self.db.scalar(
                select(func.max(DocumentVersion.version)).where(
                    DocumentVersion.document_id == document_id
                )
            )
            or 0
        )

    async def count_chunks(self, document_id: str, version: int | None = None) -> int:
        conditions = [DocumentChunk.document_id == document_id]
        if version is not None:
            conditions.append(DocumentChunk.version == version)
        return int(
            await self.db.scalar(select(func.count(DocumentChunk.id)).where(*conditions)) or 0
        )

    async def count_chunks_by_document(
        self, document_ids: Sequence[str]
    ) -> dict[str, int]:
        if not document_ids:
            return {}
        rows = (
            await self.db.execute(
                select(DocumentChunk.document_id, func.count(DocumentChunk.id))
                .where(DocumentChunk.document_id.in_(list(document_ids)))
                .group_by(DocumentChunk.document_id)
            )
        ).all()
        return {row[0]: int(row[1]) for row in rows}

    async def count_embeddings(self, document_id: str) -> int:
        chunk_ids = select(DocumentChunk.id).where(DocumentChunk.document_id == document_id)
        return int(
            await self.db.scalar(
                select(func.count(EmbeddingRecord.id)).where(
                    EmbeddingRecord.chunk_id.in_(chunk_ids)
                )
            )
            or 0
        )

    # ---------------------------------------------------------------------- chunks

    async def list_chunks(
        self,
        document_id: str,
        *,
        version: int | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[DocumentChunk]:
        conditions = [DocumentChunk.document_id == document_id]
        if version is not None:
            conditions.append(DocumentChunk.version == version)
        statement = (
            select(DocumentChunk)
            .where(*conditions)
            .order_by(DocumentChunk.version.desc(), DocumentChunk.chunk_index)
        )
        if limit is not None:
            statement = statement.limit(limit).offset(offset)
        return list((await self.db.scalars(statement)).all())

    async def delete_chunks(self, document_id: str) -> None:
        chunk_ids = select(DocumentChunk.id).where(DocumentChunk.document_id == document_id)
        await self.db.execute(
            delete(EmbeddingRecord).where(EmbeddingRecord.chunk_id.in_(chunk_ids))
        )
        await self.db.execute(
            delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
        )
        await self.db.flush()

    # -------------------------------------------------------------------- versions

    async def list_versions(self, document_id: str) -> list[DocumentVersion]:
        return list(
            (
                await self.db.scalars(
                    select(DocumentVersion)
                    .where(DocumentVersion.document_id == document_id)
                    .order_by(DocumentVersion.version)
                )
            ).all()
        )

    async def get_version(self, document_id: str, version: int) -> DocumentVersion | None:
        return await self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.version == version,
            )
        )

    # ------------------------------------------------------------------ settings

    async def get_settings(self, user_id: str) -> UserKnowledgeSettings | None:
        return await self.db.scalar(
            select(UserKnowledgeSettings).where(UserKnowledgeSettings.user_id == user_id)
        )

    # ------------------------------------------------------------------ retrieval

    # --------------------------------------------------------------- admin views

    async def admin_counts(self) -> dict[str, int]:
        async def _count(statement) -> int:
            return int(await self.db.scalar(statement) or 0)

        return {
            "users": await _count(select(func.count(User.id))),
            "knowledge_bases": await _count(select(func.count(KnowledgeBase.id))),
            "personal_bases": await _count(
                select(func.count(KnowledgeBase.id)).where(
                    KnowledgeBase.is_personal.is_(True)
                )
            ),
            "documents": await _count(
                select(func.count(Document.id)).where(Document.status != "deleted")
            ),
            "ready_documents": await _count(
                select(func.count(Document.id)).where(Document.status == "ready")
            ),
            "failed_documents": await _count(
                select(func.count(Document.id)).where(Document.status == "failed")
            ),
            "chunks": await _count(select(func.count(DocumentChunk.id))),
            "bytes": await _count(
                select(func.coalesce(func.sum(Document.size), 0)).where(
                    Document.status != "deleted"
                )
            ),
        }

    async def admin_user_overview(
        self, *, limit: int, offset: int
    ) -> tuple[list[dict], int]:
        personal = (
            select(KnowledgeBase.owner_id, KnowledgeBase.id.label("base_id"))
            .where(KnowledgeBase.is_personal.is_(True))
            .subquery()
        )
        documents = (
            select(
                Document.owner_id.label("owner_id"),
                func.count(Document.id).label("documents"),
                func.coalesce(func.sum(Document.size), 0).label("bytes"),
            )
            .where(Document.status != "deleted")
            .group_by(Document.owner_id)
            .subquery()
        )
        chunks = (
            select(
                Document.owner_id.label("owner_id"),
                func.count(DocumentChunk.id).label("chunks"),
            )
            .join(DocumentChunk, DocumentChunk.document_id == Document.id)
            .group_by(Document.owner_id)
            .subquery()
        )
        total = int(await self.db.scalar(select(func.count(User.id))) or 0)
        rows = (
            await self.db.execute(
                select(
                    User.id,
                    User.username,
                    User.display_name,
                    personal.c.base_id,
                    func.coalesce(documents.c.documents, 0),
                    func.coalesce(documents.c.bytes, 0),
                    func.coalesce(chunks.c.chunks, 0),
                )
                .outerjoin(personal, personal.c.owner_id == User.id)
                .outerjoin(documents, documents.c.owner_id == User.id)
                .outerjoin(chunks, chunks.c.owner_id == User.id)
                .order_by(User.username)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return (
            [
                {
                    "user_id": row[0],
                    "username": row[1],
                    "display_name": row[2],
                    "personal_base_id": row[3],
                    "documents": int(row[4] or 0),
                    "bytes": int(row[5] or 0),
                    "chunks": int(row[6] or 0),
                }
                for row in rows
            ],
            total,
        )
