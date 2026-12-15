"""Document ingestion pipeline: original → parsed Markdown → chunks/embeddings.

The pipeline is deliberately usable without ``KnowledgeService`` so the service
layer can keep its permission checks while this module owns file/version/
indexing mechanics.

Version fencing: :class:`Document` points at the last **ready** version. A new
upload writes ``DocumentVersion(target)`` and ``doc_metadata.pending_version``;
parse/index jobs work on ``target`` and only promote it after indexing succeeds.
A failed reparse therefore leaves the previous chunks searchable.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.ids import new_id
from app.core.logging import get_logger
from app.infrastructure.storage.base import StorageBackend
from app.infrastructure.storage.local import get_storage
from app.modules.knowledge.chunking import chunk_sections
from app.modules.knowledge.embeddings import EmbeddingProvider
from app.modules.knowledge.exceptions import DocumentParseError, KnowledgeError
from app.modules.knowledge.ingestion_vision import (
    VisionMarkdownExtractor,
    parse_image_document,
)
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    EmbeddingRecord,
)
from app.modules.knowledge.parsers import ParsedDocument, parse_document
from app.modules.knowledge.storage_models import (
    KnowledgeOriginal,
    KnowledgeParsedDocument,
    UserStoredObject,
)
from app.modules.knowledge.storage_service import (
    get_original,
    get_parsed,
    save_original,
    write_parsed_markdown,
)

logger = get_logger(__name__)

_IMAGE_KINDS = {"png", "jpg", "webp", "bmp", "tiff"}
_PENDING_KEYS = (
    "pending_version",
    "pending_status",
    "pending_error",
    "pending_error_code",
    "pending_parser",
    "pending_parsed_key",
)

# Parser-owned metadata keys are replaced on every (re)parse. Keeping old
# values would leave a vision-parsed document claiming ``vision: true`` after
# it fell back to OCR, or vice versa.
_PARSER_METADATA_KEYS = frozenset(
    {
        "parser",
        "parser_version",
        "parser_fallback",
        "vision",
        "vision_model",
        "vision_failed",
        "vision_error",
        "inferred",
        "ocr_assist",
        "ocr",
        "languages",
        "width",
        "height",
        "source_sha256",
        "source",
    }
)


@dataclass(frozen=True)
class IngestionOutcome:
    document_id: str
    version: int
    status: str
    chunk_count: int = 0
    parser: str = ""
    parser_version: str = ""
    parsed_key: str = ""
    original_id: str = ""
    error: str = ""
    error_code: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in {"ready", "stale", "skipped"}


def _now() -> datetime:
    return datetime.now(UTC)


def _pending(document: Document) -> int | None:
    value = (document.doc_metadata or {}).get("pending_version")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class DocumentIngestor:
    def __init__(
        self,
        db: AsyncSession,
        *,
        storage: StorageBackend | None = None,
        embeddings: EmbeddingProvider | None = None,
        vision: VisionMarkdownExtractor | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.storage = storage or get_storage()
        self.settings = settings or get_settings()
        self._embeddings = embeddings
        self.vision = vision

    async def _embedding_provider(self) -> EmbeddingProvider:
        if self._embeddings is None:
            from app.modules.retrieval.roles import resolve_embedding_binding

            binding = await resolve_embedding_binding(self.db, self.settings)
            self._embeddings = binding.build(self.settings)
        return self._embeddings

    # ------------------------------------------------------------------ originals

    async def save_upload(
        self,
        *,
        owner_id: str,
        document_id: str,
        version: int,
        filename: str,
        data: bytes,
        content_type: str = "",
        source: str = "upload",
    ) -> KnowledgeOriginal:
        from app.modules.knowledge.storage_service import ensure_quota

        existing = await self._find_blob(owner_id, data)
        if existing is None:
            await ensure_quota(self.db, owner_id, len(data))
        return await save_original(
            self.db,
            self.storage,
            owner_id=owner_id,
            document_id=document_id,
            version=version,
            filename=filename,
            data=data,
            content_type=content_type,
            source=source,
        )

    async def _find_blob(self, owner_id: str, data: bytes) -> UserStoredObject | None:
        import hashlib

        digest = hashlib.sha256(data).hexdigest()
        return await self.db.scalar(
            select(UserStoredObject).where(
                UserStoredObject.owner_id == owner_id,
                UserStoredObject.sha256 == digest,
            )
        )

    async def _load_original(
        self, document: Document, target_version: int
    ) -> tuple[KnowledgeOriginal, bytes]:
        original = await get_original(self.db, document.id, target_version)
        if original is not None:
            try:
                data = await self.storage.get(original.storage_key)
            except FileNotFoundError as exc:
                raise KnowledgeError("存储的原始文件不存在") from exc
            return original, data

        # Backward compatibility: documents uploaded before per-user originals
        # existed still have their bytes in DocumentVersion/document.storage_key.
        version_row = await self.db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.version == target_version,
            )
        )
        key = version_row.storage_key if version_row is not None else (
            document.storage_key if target_version == document.version else ""
        )
        if not key:
            raise KnowledgeError("该版本缺少原始文件记录")
        try:
            data = await self.storage.get(key)
        except FileNotFoundError as exc:
            raise KnowledgeError("存储的文档文件不存在") from exc
        if version_row is not None and version_row.checksum:
            import hashlib

            if hashlib.sha256(data).hexdigest() != version_row.checksum:
                raise KnowledgeError("存储的文档校验和与对应版本不一致")
        original = await save_original(
            self.db,
            self.storage,
            owner_id=document.owner_id,
            document_id=document.id,
            version=target_version,
            filename=document.filename,
            data=data,
            content_type=document.content_type,
            source="legacy",
        )
        return original, data

    # --------------------------------------------------------------------- parse

    async def parse_version(
        self,
        document_id: str,
        target_version: int,
        *,
        promote: bool = True,
        enqueue_index: bool = True,
    ) -> IngestionOutcome:
        document = await self.db.get(Document, document_id)
        if document is None or document.status == "deleted":
            return IngestionOutcome(document_id, target_version, "missing")
        target_version = max(1, int(target_version))
        fence = self._fence(document, target_version, promote=promote)
        if fence:
            return fence
        parsed_row: KnowledgeParsedDocument | None = None
        parsed_row_id: str | None = None
        try:
            original, data = await self._load_original(document, target_version)
            if promote:
                document.status = "parsing"
                metadata = dict(document.doc_metadata or {})
                metadata.update(
                    {
                        "pending_version": target_version,
                        "pending_status": "parsing",
                        "pending_error": "",
                        "pending_error_code": "",
                    }
                )
                document.doc_metadata = metadata
                await self.db.commit()
                await self._set_version_status(document_id, target_version, "parsing")

            parsed = await self._parse(document, data, original)
            if not (parsed.text or "").strip():
                raise DocumentParseError("文档没有可提取的文本")
            markdown, section_payload = _markdown_with_sections(
                document, target_version, parsed
            )
            parsed_key = await write_parsed_markdown(
                self.storage,
                owner_id=document.owner_id,
                document_id=document.id,
                version=target_version,
                markdown=markdown,
            )
            parsed_row = await self._upsert_parsed(
                document,
                target_version,
                original,
                parsed,
                parsed_key,
                status="parsed",
                section_payload=section_payload,
            )
            parsed_row_id = parsed_row.id
            document.parsed_storage_key = parsed_key
            document.parser_version = str(parsed.metadata.get("parser_version", "1"))
            document.source = original.source
            previous_metadata = {
                key: value
                for key, value in (document.doc_metadata or {}).items()
                if key not in _PARSER_METADATA_KEYS
            }
            metadata = {
                **previous_metadata,
                **parsed.metadata,
                "original_id": original.id,
                "original_sha256": original.sha256,
                "parsed_key": parsed_key,
                "parsed_at": _now().isoformat(),
                "parser": parsed.metadata.get("parser", ""),
                "parser_version": parsed.metadata.get("parser_version", "1"),
            }
            if promote:
                metadata.update(
                    {
                        "pending_version": target_version,
                        "pending_status": "indexing",
                        "pending_parser": parsed.metadata.get("parser", ""),
                        "pending_parsed_key": parsed_key,
                    }
                )
                document.status = "indexing"
            document.doc_metadata = metadata
            if enqueue_index:
                await self._enqueue_index(document, target_version)
            await self.db.commit()
            return IngestionOutcome(
                document_id=document.id,
                version=target_version,
                status="parsed",
                parser=str(parsed.metadata.get("parser", "")),
                parser_version=str(parsed.metadata.get("parser_version", "1")),
                parsed_key=parsed_key,
                original_id=original.id,
                metadata={"sections": len(parsed.sections)},
            )
        except Exception as exc:  # noqa: BLE001 - failures are persisted for retry/UI
            await self.db.rollback()
            await self._record_failure(
                document_id,
                target_version,
                exc,
                parsed_row_id=parsed_row_id,
                phase="parsing",
                promote=promote,
            )
            logger.warning(
                "document parse failed",
                extra={"document_id": document_id, "version": target_version, "error": str(exc)},
            )
            return IngestionOutcome(
                document_id=document_id,
                version=target_version,
                status="failed",
                error=str(exc)[:2000],
                error_code=getattr(exc, "code", "document_parse_error"),
            )

    async def _parse(
        self, document: Document, data: bytes, original: KnowledgeOriginal
    ) -> ParsedDocument:
        kind = _kind(document)
        if kind in _IMAGE_KINDS and self.vision is not None:
            return await parse_image_document(
                document.filename, data, document.content_type, vision=self.vision
            )
        return await asyncio.to_thread(
            parse_document,
            document.filename,
            data,
            document.content_type,
            source=original.source,
        )

    def _fence(
        self, document: Document, target_version: int, *, promote: bool
    ) -> IngestionOutcome | None:
        if not promote:
            return None
        pending = _pending(document)
        if target_version < int(document.version or 0):
            return IngestionOutcome(
                document.id, target_version, "stale", error="older than the ready version"
            )
        if pending is not None and pending != target_version:
            return IngestionOutcome(
                document.id,
                target_version,
                "stale",
                error=f"superseded by pending version {pending}",
            )
        return None

    async def _upsert_parsed(
        self,
        document: Document,
        target_version: int,
        original: KnowledgeOriginal,
        parsed: ParsedDocument,
        storage_key: str,
        *,
        status: str,
        section_payload: dict[str, Any] | None = None,
    ) -> KnowledgeParsedDocument:
        row = await get_parsed(self.db, document.id, target_version)
        if row is None:
            row = KnowledgeParsedDocument(
                document_id=document.id,
                owner_id=document.owner_id,
                version=target_version,
            )
            self.db.add(row)
        row.original_id = original.id
        row.storage_key = storage_key
        row.parser = str(parsed.metadata.get("parser", ""))
        row.parser_version = str(parsed.metadata.get("parser_version", "1"))
        row.status = status
        row.error = ""
        row.error_code = ""
        row.char_count = len(parsed.text or "")
        row.section_count = len(parsed.sections)
        row.parse_metadata = {**dict(parsed.metadata), **(section_payload or {})}
        await self.db.flush()
        return row

    # --------------------------------------------------------------------- index

    async def index_version(
        self,
        document_id: str,
        target_version: int,
        *,
        promote: bool = True,
        job_id: str | None = None,
        lease_token: str | None = None,
        indexer: Any = None,
    ) -> IngestionOutcome:


        document = await self.db.get(Document, document_id)
        if document is None or document.status == "deleted":
            return IngestionOutcome(document_id, target_version, "missing")
        target_version = max(1, int(target_version))
        fence = self._fence(document, target_version, promote=promote)
        if fence:
            return fence
        parsed_row = await get_parsed(self.db, document.id, target_version)
        if parsed_row is None or not parsed_row.storage_key:
            return IngestionOutcome(
                document_id,
                target_version,
                "failed",
                error="Parsed document is missing; run parse first",
                error_code="parsed_missing",
            )
        parsed_key = parsed_row.storage_key
        parser = parsed_row.parser
        parser_version = parsed_row.parser_version
        original_id = parsed_row.original_id or ""
        parse_metadata = dict(parsed_row.parse_metadata or {})
        chunk_size = await self._chunk_size(document)
        chunk_overlap = await self._chunk_overlap(document)
        owner_id = document.owner_id
        knowledge_base_id = document.knowledge_base_id
        old_version = int(document.version or 0)

        try:
            markdown = (await self.storage.get(parsed_key)).decode("utf-8")
        except (FileNotFoundError, UnicodeDecodeError) as exc:
            await self._record_failure(
                document_id, target_version, exc, phase="indexing", promote=promote
            )
            return IngestionOutcome(
                document_id,
                target_version,
                "failed",
                error="Parsed Markdown is missing or unreadable",
                error_code="parsed_missing",
            )

        sections = _sections_from_parsed(markdown, parse_metadata)
        drafts = chunk_sections(
            sections,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            max_chunks=self.settings.knowledge_max_chunks,
        )
        if not drafts:
            return IngestionOutcome(
                document_id,
                target_version,
                "failed",
                error="文档没有可提取的文本",
                error_code="document_parse_error",
            )
        provenance = {
            "parser": parser,
            "parser_version": parser_version,
            "original_id": original_id,
        }
        for draft in drafts:
            draft.metadata.update(provenance)

        # Embedding is an external call: never hold a database transaction
        # across it. Everything needed was captured/value-copied above.
        provider = await self._embedding_provider()
        await self.db.rollback()
        try:
            vectors = await provider.embed([draft.content for draft in drafts])
            if len(vectors) != len(drafts):
                raise DocumentParseError(
                    "嵌入服务商返回的向量数量不符合预期"
                )
        except Exception as exc:  # noqa: BLE001 - keep the old version searchable
            await self._record_failure(
                document_id, target_version, exc, phase="indexing", promote=promote
            )
            return IngestionOutcome(
                document_id=document_id,
                version=target_version,
                status="failed",
                error=str(exc)[:2000],
                error_code=getattr(exc, "code", "document_index_error"),
            )

        try:
            document = await self.db.get(Document, document_id)
            if document is None or document.status == "deleted":
                return IngestionOutcome(document_id, target_version, "missing")
            fence = self._fence(document, target_version, promote=promote)
            if fence:
                return fence
            if promote:
                await self._set_version_status(document_id, target_version, "indexing")
            metadata = {
                **(document.doc_metadata or {}),
                "chunk_count": len(drafts),
                "token_count": sum(draft.token_count for draft in drafts),
                "indexed_at": _now().isoformat(),
                "embedding_model": provider.name,
                "index_version": provider.index_version,
                "parsed_key": parsed_key,
            }
            if len(drafts) >= self.settings.knowledge_max_chunks:
                metadata["truncated"] = True
            if promote:
                for key in _PENDING_KEYS:
                    metadata.pop(key, None)
            await self.db.execute(
                delete(EmbeddingRecord).where(
                    EmbeddingRecord.chunk_id.in_(
                        select(DocumentChunk.id).where(
                            DocumentChunk.document_id == document_id,
                            DocumentChunk.version == target_version,
                        )
                    )
                )
            )
            await self.db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.document_id == document_id,
                    DocumentChunk.version == target_version,
                )
            )
            for draft, vector in zip(drafts, vectors, strict=True):
                chunk = DocumentChunk(
                    id=new_id(),
                    document_id=document_id,
                    knowledge_base_id=knowledge_base_id,
                    version=target_version,
                    chunk_index=draft.chunk_index,
                    content=draft.content,
                    char_count=draft.char_count,
                    chunk_metadata=draft.metadata,
                )
                self.db.add(chunk)
                self.db.add(
                    EmbeddingRecord(
                        id=new_id(),
                        chunk_id=chunk.id,
                        model=provider.name,
                        dim=len(vector),
                        index_version=provider.index_version,
                        vector=[float(value) for value in vector],
                    )
                )
            await self.db.flush()
            if promote:
                original = await get_original(self.db, document_id, target_version)
                values: dict[str, Any] = {
                    "version": target_version,
                    "status": "ready",
                    "error": "",
                    "parsed_storage_key": parsed_key,
                    "parser_version": parser_version,
                    "doc_metadata": metadata,
                }
                if original is not None:
                    values.update(
                        {
                            "storage_key": original.storage_key,
                            "size": original.size,
                            "content_type": original.content_type,
                            "source": original.source,
                        }
                    )
                published = await self._publish_cas(
                    document_id=document_id,
                    owner_id=owner_id,
                    target_version=target_version,
                    values=values,
                    job_id=job_id,
                    lease_token=lease_token,
                )
                if not published:
                    await self.db.rollback()
                    return IngestionOutcome(
                        document_id,
                        target_version,
                        "stale",
                        error="publish CAS failed: owner/version/lease changed",
                    )
                refreshed = await get_parsed(self.db, document_id, target_version)
                if refreshed is not None:
                    refreshed.status = "indexed"
                    refreshed.error = ""
                    refreshed.error_code = ""
                await self._mark_version_published(document_id, target_version)
                await self._enqueue_delete_by_ids(
                    document_id, owner_id, old_version, target_version
                )
            else:
                document.doc_metadata = metadata
                refreshed = await get_parsed(self.db, document_id, target_version)
                if refreshed is not None:
                    refreshed.status = "indexed"
                    refreshed.error = ""
            await self.db.commit()
        except Exception as exc:  # noqa: BLE001 - failures keep old version searchable
            await self.db.rollback()
            await self._record_failure(
                document_id, target_version, exc, phase="indexing", promote=promote
            )
            logger.warning(
                "document indexing failed",
                extra={"document_id": document_id, "version": target_version, "error": str(exc)},
            )
            return IngestionOutcome(
                document_id=document_id,
                version=target_version,
                status="failed",
                error=str(exc)[:2000],
                error_code=getattr(exc, "code", "document_index_error"),
            )

        vector_stats: dict[str, Any] = {}
        if promote and indexer is not False:
            vector_stats = await self._sync_vector_index(document_id, indexer)
            await self._record_vector_status(document_id, target_version, vector_stats)
        outcome_metadata = {"tokens": metadata["token_count"]}
        if vector_stats:
            outcome_metadata["vector"] = vector_stats
        return IngestionOutcome(
            document_id=document_id,
            version=target_version,
            status="ready" if promote else "indexed",
            chunk_count=len(drafts),
            parser=parser,
            parser_version=parser_version,
            parsed_key=parsed_key,
            original_id=original_id,
            metadata=outcome_metadata,
        )

    async def _publish_cas(
        self,
        *,
        document_id: str,
        owner_id: str,
        target_version: int,
        values: dict[str, Any],
        job_id: str | None,
        lease_token: str | None,
    ) -> bool:
        """SQL CAS publish: owner + pending version + live job lease.

        The chunk rows are staged in the same transaction. If the CAS finds a
        newer pending version, a different owner, or a lost/expired lease, the
        transaction rolls back and the old version stays authoritative.
        """

        from sqlalchemy import exists, update

        from app.modules.jobs.models import Job

        conditions = [
            Document.id == document_id,
            Document.owner_id == owner_id,
            Document.doc_metadata["pending_version"].as_integer() == target_version,
        ]
        if job_id:
            conditions.append(
                exists(
                    select(Job.id).where(
                        Job.id == job_id,
                        Job.status == "running",
                        Job.lease_token == lease_token,
                    )
                )
            )
        statement = update(Document).where(*conditions).values(**values)
        result = await self.db.execute(statement)
        return int(result.rowcount or 0) == 1

    async def _record_vector_status(
        self, document_id: str, target_version: int, stats: dict[str, Any]
    ) -> None:
        document = await self.db.get(Document, document_id)
        if document is None or int(document.version or 0) != int(target_version):
            return
        metadata = dict(document.doc_metadata or {})
        metadata["vector_index_status"] = stats.get("status", "unknown")
        metadata["vector_index_error"] = str(stats.get("error", ""))[:500]
        document.doc_metadata = metadata
        await self.db.commit()

    async def _sync_vector_index(
        self, document_id: str, indexer: Any = None
    ) -> dict[str, Any]:
        """Incrementally sync the published document through w42a's Indexer."""

        try:
            if indexer is None:
                from app.modules.retrieval.generations import IndexGenerationService
                from app.modules.retrieval.indexer import KnowledgeIndexer

                generation = await IndexGenerationService(
                    self.db, settings=self.settings
                ).active_for_kind("knowledge")
                if generation is None:
                    return {"status": "no_active_generation"}
                indexer = KnowledgeIndexer(
                    self.db,
                    settings=self.settings,
                    embedding_provider=await self._embedding_provider(),
                )
                stats = await indexer.index_documents(
                    [document_id], generation_id=generation.id
                )
            else:
                stats = await indexer.index_documents([document_id])
            return {"status": "indexed", **(stats or {})}
        except Exception as exc:  # noqa: BLE001 - SQL index remains authoritative
            logger.warning(
                "vector index sync failed; SQL chunks remain available",
                extra={"document_id": document_id, "error": str(exc)},
            )
            return {"status": "failed", "error": str(exc)[:500]}

    async def ingest(
        self, document_id: str, target_version: int, *, promote: bool = True
    ) -> IngestionOutcome:
        parsed = await self.parse_version(
            document_id, target_version, promote=promote, enqueue_index=False
        )
        if parsed.status not in {"parsed"}:
            return parsed
        return await self.index_version(document_id, target_version, promote=promote)

    async def delete_version_index(self, document_id: str, version: int) -> int:
        from sqlalchemy import func

        count = int(
            await self.db.scalar(
                select(func.count(DocumentChunk.id)).where(
                    DocumentChunk.document_id == document_id,
                    DocumentChunk.version == int(version),
                )
            )
            or 0
        )
        await self.db.execute(
            delete(EmbeddingRecord).where(
                EmbeddingRecord.chunk_id.in_(
                    select(DocumentChunk.id).where(
                        DocumentChunk.document_id == document_id,
                        DocumentChunk.version == int(version),
                    )
                )
            )
        )
        await self.db.execute(
            delete(DocumentChunk).where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.version == int(version),
            )
        )
        parsed_row = await get_parsed(self.db, document_id, version)
        if parsed_row is not None:
            from app.modules.knowledge.storage_service import delete_parsed

            await delete_parsed(self.db, self.storage, parsed_row)
        await self.db.commit()
        return count

    # -------------------------------------------------------------------- helpers

    async def _record_failure(
        self,
        document_id: str,
        target_version: int,
        exc: Exception,
        *,
        parsed_row_id: str | None = None,
        phase: str,
        promote: bool,
    ) -> None:
        try:
            document = await self.db.get(Document, document_id)
            if document is None:
                return
            metadata = dict(document.doc_metadata or {})
            message = str(exc)[:2000]
            code = getattr(exc, "code", "document_parse_error")
            metadata.update(
                {
                    "pending_version": target_version,
                    "pending_status": "failed",
                    "pending_error": message,
                    "pending_error_code": code,
                    "pending_phase": phase,
                }
            )
            document.doc_metadata = metadata
            # ``Document.version`` is seeded to the first uploaded version by
            # the service, so "version > 0" does not mean a ready version
            # exists. Only surviving chunks prove the old version is usable.
            has_ready_chunks = bool(
                await self.db.scalar(
                    select(DocumentChunk.id)
                    .where(DocumentChunk.document_id == document_id)
                    .limit(1)
                )
            )
            if promote:
                document.status = "ready" if has_ready_chunks else "failed"
                document.error = "" if has_ready_chunks else message
            await self._set_version_status(
                document_id, target_version, "failed", commit=False
            )
            if parsed_row_id:
                row = await self.db.get(KnowledgeParsedDocument, parsed_row_id)
                if row is not None:
                    row.status = "failed"
                    row.error = message
                    row.error_code = code
            await self.db.commit()
        except Exception:  # noqa: BLE001 - failure reporting must not mask original error
            await self.db.rollback()
            logger.exception("failed to record ingestion failure", extra={"document_id": document_id})

    async def _set_version_status(
        self, document_id: str, version: int, status: str, *, commit: bool = True
    ) -> None:
        from sqlalchemy import update

        await self.db.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.version == int(version),
            )
            .values(status=status)
        )
        if commit:
            await self.db.commit()
        else:
            await self.db.flush()

    async def _mark_version_published(self, document_id: str, target_version: int) -> None:
        from sqlalchemy import update

        await self.db.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.version == int(target_version),
            )
            .values(status="ready")
        )
        await self.db.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.version != int(target_version),
                DocumentVersion.status == "ready",
            )
            .values(status="superseded")
        )
        await self.db.flush()

    async def _chunk_size(self, document: Document) -> int:
        from app.modules.knowledge.models import KnowledgeBase

        base = await self.db.get(KnowledgeBase, document.knowledge_base_id)
        return base.chunk_size if base else self.settings.rag_chunk_size

    async def _chunk_overlap(self, document: Document) -> int:
        from app.modules.knowledge.models import KnowledgeBase

        base = await self.db.get(KnowledgeBase, document.knowledge_base_id)
        return base.chunk_overlap if base else self.settings.rag_chunk_overlap

    async def _enqueue_index(self, document: Document, version: int) -> None:
        from app.modules.knowledge.document_jobs import enqueue_index

        await enqueue_index(
            self.db,
            user_id=document.owner_id,
            document_id=document.id,
            version=version,
            generation=(await self._embedding_provider()).index_version,
        )

    async def _enqueue_delete(
        self, document: Document, old_version: int, new_version: int
    ) -> None:
        if old_version <= 0 or old_version == new_version:
            return
        from app.modules.knowledge.document_jobs import enqueue_document_job

        await enqueue_document_job(
            self.db,
            user_id=document.owner_id,
            job_type="index_delete",
            resource_id=document.id,
            payload={"document_id": document.id, "version": old_version},
            idempotency_key=f"index_delete:{document.id}:v{old_version}",
        )

    async def _enqueue_delete_by_ids(
        self, document_id: str, owner_id: str, old_version: int, new_version: int
    ) -> None:
        if old_version <= 0 or old_version == new_version:
            return
        from app.modules.knowledge.document_jobs import enqueue_document_job

        await enqueue_document_job(
            self.db,
            user_id=owner_id,
            job_type="index_delete",
            resource_id=document_id,
            payload={"document_id": document_id, "version": old_version},
            idempotency_key=f"index_delete:{document_id}:v{old_version}",
        )


def _kind(document: Document) -> str:
    from pathlib import PurePosixPath

    suffix = PurePosixPath(document.filename or "").suffix.lower().lstrip(".")
    if suffix:
        return "jpg" if suffix == "jpeg" else ("tiff" if suffix == "tif" else suffix)
    from app.modules.knowledge.parsers import detect_kind

    try:
        return detect_kind(document.filename, document.content_type)
    except Exception:  # noqa: BLE001 - unknown kind falls back to plain text parser
        return "txt"


def _sections_from_parsed(
    markdown: str, parse_metadata: dict[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    """Rebuild chunks from stored section locators, not a markdown re-guess.

    ``parse_version`` records each section's source offset and original parser
    metadata (page/sheet/slide/chapter). Re-chunking therefore keeps PDF page
    numbers, worksheet names and DOCX headings instead of collapsing to one
    Markdown section.
    """

    body_start = int(parse_metadata.get("body_start") or 0)
    payload = parse_metadata.get("sections")
    if isinstance(payload, list) and payload:
        sections: list[tuple[str, dict[str, Any]]] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            try:
                start = body_start + int(item.get("start", 0))
                end = body_start + int(item.get("end", 0))
            except (TypeError, ValueError):
                continue
            if start < 0 or end <= start or end > len(markdown):
                continue
            text = markdown[start:end].strip()
            if text:
                metadata = dict(item.get("metadata") or {})
                sections.append((text, metadata))
        if sections:
            return sections
    return _sections_from_markdown(markdown)


def _sections_from_markdown(markdown: str) -> list[tuple[str, dict[str, Any]]]:
    from app.modules.knowledge.parsers import _parse_markdown

    parsed = _parse_markdown(markdown)
    sections = [(section.text, dict(section.metadata)) for section in parsed.sections]
    return sections or [(markdown, {})]


def _markdown_with_sections(
    document: Document, version: int, parsed: ParsedDocument
) -> tuple[str, dict[str, Any]]:
    """Render Markdown plus exact section offsets for later re-chunking."""

    header = (
        f"<!-- source: {document.filename} | version: {version} | "
        f"parser: {parsed.metadata.get('parser', '')}/{parsed.metadata.get('parser_version', '1')} "
        f"| original_sha256: {parsed.metadata.get('source_sha256', '')} -->"
    )
    prefix = header + "\n\n"
    parts: list[str] = []
    locators: list[dict[str, Any]] = []
    offset = 0
    for section in parsed.sections:
        text = (section.text or "").strip()
        if not text:
            continue
        locators.append(
            {
                "metadata": dict(section.metadata),
                "start": offset,
                "end": offset + len(text),
            }
        )
        parts.append(text)
        offset += len(text) + 2
    body = "\n\n".join(parts)
    markdown = prefix + body + "\n"
    return markdown, {
        "body_start": len(prefix),
        "sections": locators,
    }


def _markdown_with_header(
    document: Document, version: int, parsed: ParsedDocument
) -> str:
    markdown, _payload = _markdown_with_sections(document, version, parsed)
    return markdown


__all__ = ["DocumentIngestor", "IngestionOutcome"]
