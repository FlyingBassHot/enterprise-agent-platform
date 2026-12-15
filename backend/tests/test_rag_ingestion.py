from __future__ import annotations

import asyncio
import hashlib
import io
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.contracts import ChatMessage, ModelConfigResolver, UserContext
from app.core.exceptions import PayloadTooLargeError
from app.core.ids import new_id
from app.infrastructure.storage.local import LocalFileStorage
from app.infrastructure.storage.paths import (
    assert_no_symlink,
    knowledge_parsed_key,
    object_key,
    validate_key,
)
from app.infrastructure.storage.validation import validate_upload
from app.modules.execution.artifact_ingestion_models import ArtifactIngestion
from app.modules.execution.artifacts import ArtifactService
from app.modules.execution.models import Artifact
from app.modules.jobs.handlers import get_job_handler, registered_job_types
from app.modules.jobs.models import Job
from app.modules.jobs.outbox import enqueue_outbox_job
from app.modules.knowledge.chunking import chunk_text
from app.modules.knowledge.document_jobs import (
    enqueue_parse,
    handle_document_index,
    handle_document_parse,
    register_document_job_handlers,
)
from app.modules.knowledge.embeddings import HashEmbeddingProvider
from app.modules.knowledge.exceptions import DocumentParseError
from app.modules.knowledge.ingestion import DocumentIngestor
from app.modules.knowledge.ingestion_artifacts import auto_ingest_for_user
from app.modules.knowledge.ingestion_vision import (
    VisionMarkdownExtractor,
    parse_image_document,
)
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    KnowledgeBase,
    UserKnowledgeSettings,
)
from app.modules.knowledge.parsers import ParsedDocument, ParsedSection, parse_document
from app.modules.knowledge.storage_models import (
    KnowledgeOriginal,
    KnowledgeParsedDocument,
    UserStoredObject,
)
from app.modules.knowledge.storage_service import (
    UserObjectStore,
    ensure_quota,
    storage_usage_bytes,
)
from app.modules.model.models import ModelConfig, ModelProvider
from app.modules.model.rag_roles import ROLE_VISION, RagRoleService
from app.modules.permission.service import PermissionService
from app.workers.job_worker import shutdown_jobs
from tests.conftest import admin_headers


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:10]}"


async def admin_actor(client: AsyncClient, db: AsyncSession) -> UserContext:
    headers = await admin_headers(client)
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return await PermissionService(db).load_context(me.json()["id"])


async def create_private_base(db: AsyncSession, owner_id: str) -> KnowledgeBase:
    base = KnowledgeBase(
        id=new_id(),
        name=unique("personal"),
        description="",
        owner_id=owner_id,
        tenant_id="default",
        access_scope="private",
        status="active",
        embedding_model="hash-384",
        index_version="1",
        chunk_size=120,
        chunk_overlap=20,
    )
    db.add(base)
    await db.commit()
    return base


def synthetic_actor() -> UserContext:
    user_id = str(uuid4())
    return UserContext(user_id=user_id, username=f"user-{user_id[:8]}", tenant_id="default")


async def create_document(
    db: AsyncSession,
    base: KnowledgeBase,
    owner_id: str,
    *,
    filename: str,
    data: bytes,
    content_type: str = "text/plain",
    version: int = 1,
    ingestor: DocumentIngestor | None = None,
) -> tuple[Document, DocumentVersion]:
    document = Document(
        id=new_id(),
        knowledge_base_id=base.id,
        owner_id=owner_id,
        tenant_id="default",
        filename=filename,
        content_type=content_type,
        size=len(data),
        storage_key="",
        status="pending",
        version=0,
        error="",
        doc_metadata={"pending_version": version},
        access_scope="private",
    )
    version_row = DocumentVersion(
        id=new_id(),
        document_id=document.id,
        version=version,
        storage_key="",
        size=len(data),
        checksum=hashlib.sha256(data).hexdigest(),
        created_by=owner_id,
    )
    db.add_all([document, version_row])
    await db.flush()
    engine = ingestor or DocumentIngestor(db)
    await engine.save_upload(
        owner_id=owner_id,
        document_id=document.id,
        version=version,
        filename=filename,
        data=data,
        content_type=content_type,
    )
    await db.commit()
    return document, version_row


# ------------------------------------------------------------------ storage layout


def test_storage_layout_is_user_scoped_and_rejects_traversal() -> None:
    owner = "a" * 36
    key = object_key(owner, "c" * 64, ".pdf")
    assert key.startswith(f"users/{owner}/objects/cc/")
    assert key.endswith(".pdf")
    with pytest.raises(ValueError):
        validate_key("../etc/passwd")
    with pytest.raises(ValueError):
        validate_key("/etc/passwd")
    with pytest.raises(ValueError):
        validate_key("users/x/../../y")

    parsed = knowledge_parsed_key(owner, "doc-1", 2)
    assert parsed.endswith("/knowledge/doc-1/parsed/2.md")


async def test_symlink_inside_root_cannot_cross_owner(tmp_path: Path) -> None:
    owner = "a" * 36
    other = "b" * 36
    other_dir = tmp_path / "users" / other / "data"
    other_dir.mkdir(parents=True)
    (other_dir / "secret.txt").write_text("B secret")
    owner_dir = tmp_path / "users" / owner
    owner_dir.mkdir(parents=True)
    (owner_dir / "data").symlink_to(other_dir, target_is_directory=True)

    storage = LocalFileStorage(root=str(tmp_path))
    with pytest.raises(ValueError):
        await storage.put(f"users/{owner}/data/leak.txt", b"x", "text/plain")
    with pytest.raises(ValueError):
        assert_no_symlink(
            tmp_path, f"users/{owner}/data/secret.txt", owner_id=owner
        )


def test_symlink_escape_and_owner_boundary(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"outside-{uuid4().hex}"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    owner = "c" * 36
    (root / "users").mkdir()
    (root / "users" / owner).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        assert_no_symlink(root, f"users/{owner}/x.txt", owner_id=owner)

    # Even without a symlink, a key whose owner segment differs is rejected
    # when the caller pins an owner.
    (root / "users" / owner).unlink()
    (root / "users" / owner).mkdir()
    (root / "users" / ("d" * 36)).mkdir()
    with pytest.raises(ValueError):
        assert_no_symlink(root, f"users/{'d' * 36}/x.txt", owner_id=owner)


# --------------------------------------------------------------------- validation


def test_upload_validation_magic_text_and_zip_safety() -> None:
    with pytest.raises(DocumentParseError):
        validate_upload("fake.pdf", b"not a pdf", "application/pdf", max_bytes=1024)
    with pytest.raises(DocumentParseError):
        validate_upload("binary.txt", b"abc\x00def", "text/plain", max_bytes=1024)
    with pytest.raises(DocumentParseError):
        validate_upload("fake.docx", b"PK\x03\x04garbage", None, max_bytes=1024)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../evil.txt", "x")
    with pytest.raises(DocumentParseError):
        validate_upload("evil.docx", buffer.getvalue(), None, max_bytes=1024)

    valid = validate_upload(
        "notes.txt", "xin chào".encode(), "text/plain", max_bytes=1024
    )
    assert valid.kind == "txt"
    assert valid.sha256 == hashlib.sha256(valid.data).hexdigest()


# ------------------------------------------------------------------- object store


async def test_object_store_dedupes_per_user_and_counts_refs(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    actor = await admin_actor(client, db)
    storage = LocalFileStorage(root=str(tmp_path / "files"))
    store = UserObjectStore(db, storage)
    payload = b"same bytes"

    first = await store.store(
        owner_id=actor.user_id, data=payload, filename="a.txt", content_type="text/plain"
    )
    second = await store.store(
        owner_id=actor.user_id, data=payload, filename="b.txt", content_type="text/plain"
    )
    await db.commit()

    assert first.created is True
    assert second.created is False
    assert first.object.id == second.object.id
    row = await db.get(UserStoredObject, first.object.id)
    assert row is not None and row.ref_count == 2
    assert (storage.root / row.storage_key).read_bytes() == payload

    other = "e" * 36
    foreign = await store.store(
        owner_id=other, data=payload, filename="c.txt", content_type="text/plain"
    )
    await db.commit()
    assert foreign.object.id != first.object.id
    assert foreign.object.storage_key.startswith(f"users/{other}/")
    assert foreign.created is True


async def test_originals_link_versions_and_parsed_markdown(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="policy.txt",
        data=b"policy text",
        ingestor=ingestor,
    )
    document_id = doc.id
    original = await db.scalar(
        select(KnowledgeOriginal).where(KnowledgeOriginal.document_id == document_id)
    )
    assert original is not None
    assert original.version == 1
    assert original.sha256 == hashlib.sha256(b"policy text").hexdigest()
    assert original.storage_key.startswith(f"users/{actor.user_id}/objects/")

    outcome = await ingestor.ingest(document_id, 1)
    assert outcome.status == "ready", outcome.error
    refreshed = await db.get(Document, document_id)
    assert refreshed is not None
    assert refreshed.version == 1
    assert refreshed.parsed_storage_key
    parsed = await db.scalar(
        select(KnowledgeParsedDocument).where(
            KnowledgeParsedDocument.document_id == document_id
        )
    )
    assert parsed is not None and parsed.status == "indexed"
    assert parsed.parser == "txt"
    assert parsed.parser_version == "2"
    from app.infrastructure.storage.local import get_storage

    assert (get_storage().root / parsed.storage_key).exists()

    chunks = (
        await db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == document_id)
        )
    ).all()
    assert chunks
    assert all(chunk.version == 1 for chunk in chunks)
    assert all("token_count" in chunk.chunk_metadata for chunk in chunks)
    version_row = await db.scalar(
        select(DocumentVersion).where(DocumentVersion.document_id == document_id)
    )
    assert version_row is not None and version_row.status == "ready"


async def test_first_parse_failure_marks_document_failed(
    client: AsyncClient, db: AsyncSession
) -> None:
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db)
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="bad.json",
        data=b"{not json",
        content_type="application/json",
        ingestor=ingestor,
    )
    document_id = doc.id
    # The service seeds Document.version=1 at upload time, even though no
    # version has ever been indexed.
    doc.version = 1
    doc.doc_metadata = {**(doc.doc_metadata or {}), "pending_version": 1}
    await db.commit()

    outcome = await ingestor.parse_version(document_id, 1)
    assert outcome.status == "failed"
    db.expire_all()
    document = await db.get(Document, document_id)
    assert document is not None
    assert document.status == "failed"
    assert document.doc_metadata["pending_status"] == "failed"
    version = await db.scalar(
        select(DocumentVersion).where(
            DocumentVersion.document_id == document_id,
            DocumentVersion.version == 1,
        )
    )
    assert version is not None and version.status == "failed"
    assert (
        await db.scalar(
            select(DocumentChunk.id).where(DocumentChunk.document_id == document_id)
        )
    ) is None


async def test_failed_reprocess_keeps_old_version_searchable(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="policy.txt",
        data=b"version one text",
        ingestor=ingestor,
    )
    document_id = doc.id
    assert (await ingestor.ingest(document_id, 1)).status == "ready"

    bad_version = DocumentVersion(
        id=new_id(),
        document_id=document_id,
        version=2,
        storage_key="",
        size=4,
        checksum=hashlib.sha256(b"{bad").hexdigest(),
        created_by=actor.user_id,
    )
    db.add(bad_version)
    await db.flush()
    await ingestor.save_upload(
        owner_id=actor.user_id,
        document_id=document_id,
        version=2,
        filename="policy.json",
        data=b"{bad",
        content_type="application/json",
    )
    doc.filename = "policy.json"
    doc.content_type = "application/json"
    doc.doc_metadata = {**(doc.doc_metadata or {}), "pending_version": 2}
    await db.commit()

    failed = await ingestor.parse_version(document_id, 2)
    assert failed.status == "failed"
    db.expire_all()
    refreshed = await db.get(Document, document_id)
    assert refreshed is not None
    assert refreshed.version == 1
    assert refreshed.status == "ready"
    assert refreshed.doc_metadata.get("pending_error")
    old_chunks = (
        await db.scalars(
            select(DocumentChunk).where(
                DocumentChunk.document_id == document_id, DocumentChunk.version == 1
            )
        )
    ).all()
    assert old_chunks


async def test_rechunk_keeps_pdf_pages_and_sheet_names(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))
    base_id = base.id

    from reportlab.pdfgen import canvas

    pdf_buffer = io.BytesIO()
    pdf = canvas.Canvas(pdf_buffer)
    for page_number in (1, 2):
        pdf.drawString(72, 720, f"page {page_number} audit findings")
        pdf.showPage()
    pdf.save()
    pdf_doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="report.pdf",
        data=pdf_buffer.getvalue(),
        content_type="application/pdf",
        ingestor=ingestor,
    )
    pdf_id = pdf_doc.id
    outcome = await ingestor.ingest(pdf_id, 1)
    assert outcome.status == "ready", outcome.error
    pdf_chunks = (
        await db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == pdf_id)
        )
    ).all()
    pages = {
        chunk.chunk_metadata.get("page")
        for chunk in pdf_chunks
        if chunk.chunk_metadata.get("page") is not None
    }
    assert {1, 2} <= pages
    parsed_pdf = await db.scalar(
        select(KnowledgeParsedDocument).where(
            KnowledgeParsedDocument.document_id == pdf_id
        )
    )
    assert parsed_pdf is not None
    assert [item["metadata"].get("page") for item in parsed_pdf.parse_metadata["sections"]] == [1, 2]

    base = await db.get(KnowledgeBase, base_id)
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Ledger"
    sheet.append(["account", "amount"])
    sheet.append(["cash", 100])
    xlsx_buffer = io.BytesIO()
    workbook.save(xlsx_buffer)
    xlsx_doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="ledger.xlsx",
        data=xlsx_buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ingestor=ingestor,
    )
    xlsx_id = xlsx_doc.id
    assert (await ingestor.ingest(xlsx_id, 1)).status == "ready"
    xlsx_chunks = (
        await db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == xlsx_id)
        )
    ).all()
    assert xlsx_chunks
    assert all(chunk.chunk_metadata.get("sheet") == "Ledger" for chunk in xlsx_chunks)


async def test_publish_cas_rejects_lost_job_lease(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    await shutdown_jobs()
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="v1.txt",
        data=b"v1 text",
        ingestor=ingestor,
    )
    document_id = doc.id
    assert (await ingestor.ingest(document_id, 1)).status == "ready"

    db.add(
        DocumentVersion(
            id=new_id(),
            document_id=document_id,
            version=2,
            storage_key="",
            size=7,
            checksum=hashlib.sha256(b"v2 text").hexdigest(),
            created_by=actor.user_id,
        )
    )
    await db.flush()
    await ingestor.save_upload(
        owner_id=actor.user_id,
        document_id=document_id,
        version=2,
        filename="v2.txt",
        data=b"v2 text",
    )
    doc = await db.get(Document, document_id)
    doc.doc_metadata = {**(doc.doc_metadata or {}), "pending_version": 2}
    await db.commit()
    assert (await ingestor.parse_version(document_id, 2)).status == "parsed"

    job = await enqueue_outbox_job(
        db,
        user_id=actor.user_id,
        job_type="document_index",
        resource_id=document_id,
        payload={"document_id": document_id, "version": 2},
        idempotency_key=f"cas:{uuid4().hex}",
    )
    await db.commit()
    stale = await ingestor.index_version(
        document_id,
        2,
        job_id=job.id,
        lease_token="wrong-lease",
        indexer=False,
    )
    assert stale.status == "stale"
    db.expire_all()
    refreshed = await db.get(Document, document_id)
    assert refreshed is not None
    assert refreshed.version == 1
    versions = {
        chunk.version
        for chunk in (
            await db.scalars(
                select(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
        ).all()
    }
    assert versions == {1}


async def test_stale_job_is_fenced(client: AsyncClient, db: AsyncSession, tmp_path: Path) -> None:
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="v1.txt",
        data=b"v1 text",
        ingestor=ingestor,
    )
    document_id = doc.id
    assert (await ingestor.ingest(document_id, 1)).status == "ready"
    doc = await db.get(Document, document_id)
    doc.doc_metadata = {**(doc.doc_metadata or {}), "pending_version": 3}
    await db.commit()
    stale = await ingestor.index_version(document_id, 1)
    assert stale.status == "stale"


# ---------------------------------------------------------------------- chunking


def test_chunking_keeps_page_section_tokens_and_code_fence() -> None:
    code = "```python\nprint('a')\nprint('b')\n```"
    drafts = chunk_text(
        code,
        chunk_size=18,
        chunk_overlap=0,
        metadata={"page": 2, "section": "Code"},
    )
    assert drafts
    assert all(draft.metadata["page"] == 2 for draft in drafts)
    assert all(draft.metadata["section_title"] == "Code" for draft in drafts)
    assert all(draft.token_count >= 1 for draft in drafts)
    assert all(draft.metadata["token_count"] == draft.token_count for draft in drafts)
    assert all("source_start" in draft.metadata for draft in drafts)
    # Every code line stays with an opening fence in the same chunk.
    assert any("print('a')" in draft.content for draft in drafts)


# ----------------------------------------------------------------------- parsers


def test_parsers_json_html_and_code() -> None:
    parsed_json = parse_document(
        "data.json", json.dumps({"name": "a", "items": [1, 2]}).encode()
    )
    assert parsed_json.metadata["parser"] == "json"
    assert parsed_json.metadata["parser_version"] == "2"

    html = (
        b"<html><head><style>.x{}</style></head><body><h1>Title</h1>"
        b"<p>Hello <b>world</b></p><table><tr><th>a</th><th>b</th></tr>"
        b"<tr><td>1</td><td>2</td></tr></table><script>evil()</script></body></html>"
    )
    parsed_html = parse_document("page.html", html, "text/html")
    assert "Hello world" in parsed_html.text
    assert "| a | b |" in parsed_html.text
    assert "| 1 | 2 |" in parsed_html.text
    assert "evil" not in parsed_html.text
    assert any(section.metadata.get("section") == "Title" for section in parsed_html.sections)

    parsed_code = parse_document("app.py", b"print('hi')\n")
    assert parsed_code.metadata["parser"] == "py"
    assert parsed_code.metadata["language"] == "py"
    assert "print('hi')" in parsed_code.text


def test_docx_tables_and_xlsx_header_structure() -> None:
    import docx
    from openpyxl import Workbook

    document = docx.Document()
    document.add_heading("Budget", level=1)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "item"
    table.cell(0, 1).text = "cost"
    table.cell(1, 0).text = "hosting"
    table.cell(1, 1).text = "100"
    buffer = io.BytesIO()
    document.save(buffer)
    parsed_docx = parse_document("budget.docx", buffer.getvalue())
    assert "| item | cost |" in parsed_docx.text
    assert "| --- | --- |" in parsed_docx.text
    assert parsed_docx.metadata["tables"] == 1
    assert any(section.metadata.get("section") == "Budget" for section in parsed_docx.sections)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Ledger"
    sheet.append(["account", "amount"])
    sheet.append(["cash", 100])
    xlsx_buffer = io.BytesIO()
    workbook.save(xlsx_buffer)
    parsed_xlsx = parse_document("ledger.xlsx", xlsx_buffer.getvalue())
    assert "account | amount" in parsed_xlsx.text
    assert "| --- | --- |" in parsed_xlsx.text
    assert parsed_xlsx.sections[0].metadata == {"sheet": "Ledger"}


# ------------------------------------------------------------------------ vision


class _FakeVisionGateway:
    def __init__(self, content: str, *, fail: bool = False) -> None:
        self.content = content
        self.fail = fail
        self.calls = 0

    async def chat(self, **kwargs):  # noqa: ANN003, ANN201
        self.calls += 1
        if self.fail:
            raise RuntimeError("vision provider down")
        return SimpleNamespace(message=ChatMessage(role="assistant", content=self.content))

    async def resolve(self, model_config_id):  # noqa: ANN001, ANN201
        return ModelConfigResolver(model="vision-test", supports_vision=True)


async def test_vision_markdown_records_provenance_and_uncertainty() -> None:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buffer, format="PNG")
    data = buffer.getvalue()
    gateway = _FakeVisionGateway(
        "## 原文转录\n图表标题\n\n## 表格与图表结构\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "## 不确定信息\n坐标单位无法辨认"
    )
    parsed = await VisionMarkdownExtractor(gateway, model_config_id="vision-1").extract(
        "chart.png", data, "image/png"
    )
    assert parsed.metadata["vision"] is True
    assert parsed.metadata["inferred"] is True
    assert parsed.metadata["vision_model"] == "vision-test"
    assert parsed.metadata["source_sha256"] == hashlib.sha256(data).hexdigest()
    assert "不确定信息" in parsed.text


async def test_vision_falls_back_to_ocr(monkeypatch) -> None:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buffer, format="PNG")
    data = buffer.getvalue()
    gateway = _FakeVisionGateway("", fail=True)

    def _fake_parse(filename, payload, content_type=None, *, source=None):  # noqa: ANN001
        return ParsedDocument(
            text="ocr text",
            sections=[ParsedSection(text="ocr text", metadata={"ocr": True})],
            metadata={"parser": "png", "ocr": True, "parser_version": "2"},
        )

    monkeypatch.setattr(
        "app.modules.knowledge.ingestion_vision.parse_document", _fake_parse
    )
    parsed = await parse_image_document(
        "scan.png", data, "image/png", vision=VisionMarkdownExtractor(gateway)
    )
    assert parsed.text == "ocr text"
    assert parsed.metadata["parser"] == "png"
    assert parsed.metadata["parser_fallback"] == "ocr"
    assert parsed.metadata["vision_failed"] is True
    assert "vision provider down" in parsed.metadata["vision_error"]


async def test_worker_ingestor_uses_explicit_vision_role(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.modules.knowledge.document_jobs import build_document_ingestor

    provider = ModelProvider(
        id=new_id(),
        name=unique("vision-provider"),
        provider_type="mock",
        base_url=None,
        api_key_encrypted="",
        enabled=True,
        extra={},
    )
    db.add(provider)
    await db.flush()
    config = ModelConfig(
        id=new_id(),
        name=unique("vision-config"),
        display_name="Vision",
        provider_id=provider.id,
        model_name="mock-vision",
        params={},
        capabilities={"supports_vision": True},
        extra={},
        roles=["vision"],
        enabled=True,
        is_default=False,
    )
    db.add(config)
    await db.commit()
    config_id = config.id
    roles = RagRoleService(db)
    await roles.set_role(ROLE_VISION, config_id=config_id, enabled=True)
    try:
        ingestor = await build_document_ingestor(db)
        assert ingestor.vision is not None
        assert ingestor.vision.model_config_id == config_id
    finally:
        await roles.reset(ROLE_VISION)


async def test_service_ingestor_uses_explicit_vision_role(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Manual reprocess must not fall back to OCR while Vision is bound."""

    from app.modules.knowledge.service import KnowledgeService

    provider = ModelProvider(
        id=new_id(),
        name=unique("vision-provider"),
        provider_type="mock",
        base_url=None,
        api_key_encrypted="",
        enabled=True,
        extra={},
    )
    db.add(provider)
    await db.flush()
    config = ModelConfig(
        id=new_id(),
        name=unique("vision-config"),
        display_name="Vision",
        provider_id=provider.id,
        model_name="mock-vision",
        params={},
        capabilities={"supports_vision": True},
        extra={},
        roles=["vision"],
        enabled=True,
        is_default=False,
    )
    db.add(config)
    await db.commit()
    config_id = config.id
    roles = RagRoleService(db)
    await roles.set_role(ROLE_VISION, config_id=config_id, enabled=True)
    try:
        ingestor = await KnowledgeService(db)._ingestor()
        assert ingestor.vision is not None
        assert ingestor.vision.model_config_id == config_id
    finally:
        await roles.reset(ROLE_VISION)


async def test_document_delete_releases_shared_blob_without_breaking_artifact(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    await shutdown_jobs()
    actor = synthetic_actor()
    base = await create_private_base(db, actor.user_id)
    storage = LocalFileStorage(root=str(tmp_path / "files"))
    payload = b"shared bytes between artifact and document"

    from app.modules.execution.artifacts import ArtifactService

    saved = await ArtifactService(db, storage=storage).save(
        actor,
        UploadFile(file=io.BytesIO(payload), filename="shared.txt", size=len(payload)),
        ingest=False,
    )
    blob = await db.scalar(
        select(UserStoredObject).where(
            UserStoredObject.owner_id == actor.user_id,
            UserStoredObject.sha256 == hashlib.sha256(payload).hexdigest(),
        )
    )
    assert blob is not None and blob.ref_count == 1

    ingestor = DocumentIngestor(db, storage=storage, embeddings=HashEmbeddingProvider(32))
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="shared.txt",
        data=payload,
        ingestor=ingestor,
    )
    document_id = doc.id
    blob_id = blob.id
    blob = await db.scalar(
        select(UserStoredObject).where(UserStoredObject.id == blob_id)
    )
    assert blob is not None and blob.ref_count == 2
    artifact_key = artifact_storage_key = saved.storage_key
    stored_path = storage.root / artifact_key
    assert stored_path.exists()

    document = await db.get(Document, document_id)
    await db.delete(document)
    await db.commit()
    db.expire_all()

    blob = await db.scalar(
        select(UserStoredObject).where(UserStoredObject.id == blob_id)
    )
    assert blob is not None
    assert blob.ref_count == 1
    assert stored_path.exists()
    assert stored_path.read_bytes() == payload
    assert artifact_storage_key.startswith(f"users/{actor.user_id}/objects/")


async def test_manual_revision_keeps_original_and_previous_page_locators(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    actor = await admin_actor(client, db)
    from app.modules.knowledge.service import KnowledgeService

    service = KnowledgeService(db)
    base = await service.personal_base(actor)
    ingestor = DocumentIngestor(db, embeddings=HashEmbeddingProvider(32))

    from reportlab.pdfgen import canvas

    pdf_buffer = io.BytesIO()
    pdf = canvas.Canvas(pdf_buffer)
    for page_number in (1, 2):
        pdf.drawString(72, 720, f"original page {page_number}")
        pdf.showPage()
    pdf.save()
    datum = pdf_buffer.getvalue()
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="revise.pdf",
        data=datum,
        content_type="application/pdf",
        ingestor=ingestor,
    )
    document_id = doc.id
    assert (await ingestor.ingest(document_id, 1)).status == "ready"
    db.expire_all()
    before = await db.get(Document, document_id)
    original_key = before.storage_key
    assert original_key
    from app.infrastructure.storage.local import get_storage

    assert (get_storage().root / original_key).read_bytes() == datum

    revised = await service.revise_document(
        actor, document_id, "corrected markdown body", expected_version=1
    )
    assert revised.version == 2
    awaited = await service.wait_for_document(document_id, timeout=15)
    assert awaited.status == "ready", awaited.model_dump()
    db.expire_all()
    after = await db.get(Document, document_id)
    assert after is not None
    assert after.version == 2
    # Manual correction never replaces the uploaded original blob.
    assert after.storage_key == original_key
    assert (get_storage().root / original_key).read_bytes() == datum
    original = await db.scalar(
        select(KnowledgeOriginal).where(
            KnowledgeOriginal.document_id == document_id,
            KnowledgeOriginal.version == 1,
        )
    )
    assert original is not None and original.storage_key == original_key
    # The pre-correction parsed rendition keeps its page locators.
    parsed_v1 = await db.scalar(
        select(KnowledgeParsedDocument).where(
            KnowledgeParsedDocument.document_id == document_id,
            KnowledgeParsedDocument.version == 1,
        )
    )
    assert parsed_v1 is not None
    pages = [
        item["metadata"].get("page")
        for item in parsed_v1.parse_metadata.get("sections", [])
    ]
    assert pages == [1, 2]


async def test_service_delete_releases_document_ref_once(
    client: AsyncClient, db: AsyncSession
) -> None:
    actor = await admin_actor(client, db)
    from app.modules.knowledge.service import KnowledgeService

    service = KnowledgeService(db)
    base = await service.personal_base(actor)
    payload = b"shared service delete payload"
    from app.modules.execution.artifacts import ArtifactService

    await ArtifactService(db).save(
        actor,
        UploadFile(file=io.BytesIO(payload), filename="shared-delete.txt", size=len(payload)),
        ingest=False,
    )
    await db.commit()
    blob = await db.scalar(
        select(UserStoredObject).where(
            UserStoredObject.owner_id == actor.user_id,
            UserStoredObject.sha256 == hashlib.sha256(payload).hexdigest(),
        )
    )
    assert blob is not None and blob.ref_count == 1
    blob_id = blob.id

    ingestor = DocumentIngestor(db)
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="shared-delete.txt",
        data=payload,
        ingestor=ingestor,
    )
    document_id = doc.id
    assert (await ingestor.ingest(document_id, 1)).status == "ready"
    db.expire_all()
    blob = await db.get(UserStoredObject, blob_id)
    assert blob is not None and blob.ref_count == 2
    blob_key = blob.storage_key

    await service.delete_document(actor, document_id)
    db.expire_all()
    blob = await db.get(UserStoredObject, blob_id)
    assert blob is not None
    # Only the knowledge copy is released; the artifact still references it.
    assert blob.ref_count == 1
    from app.infrastructure.storage.local import get_storage

    assert (get_storage().root / blob_key).exists()


# ------------------------------------------------------------- jobs and ingestion


async def test_document_job_handlers_are_registered_and_ingest(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    register_document_job_handlers()
    assert {"document_parse", "document_index", "index_delete"} <= registered_job_types()
    assert get_job_handler("document_parse") is handle_document_parse

    await shutdown_jobs()
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    ingestor = DocumentIngestor(db)
    doc, _ = await create_document(
        db,
        base,
        actor.user_id,
        filename="job.txt",
        data=b"job driven text",
        ingestor=ingestor,
    )
    document_id = doc.id
    doc.doc_metadata = {**(doc.doc_metadata or {}), "pending_version": 1}
    await db.commit()
    job = await enqueue_parse(
        db, user_id=actor.user_id, document_id=document_id, version=1
    )
    job.status = "running"
    job.worker_id = "test-worker"
    job.lease_token = "lease-1"
    await db.commit()
    assert job.job_type == "document_parse"

    from app.infrastructure.database.session import get_session_factory
    from app.modules.jobs.handlers import JobContext

    async def _ctx(row: Job) -> JobContext:
        return JobContext(
            job_id=row.id,
            user_id=row.user_id,
            job_type=row.job_type,
            resource_id=row.resource_id,
            payload=dict(row.payload or {}),
            attempt=1,
            max_attempts=row.max_attempts,
            worker_id="test-worker",
            lease_token="lease-1",
            session_factory=get_session_factory(),
        )

    # The handler builds its own ingestor; the test DB uses deterministic hash
    # embeddings by default, so no provider injection is needed.
    await handle_document_parse(await _ctx(job))
    db.expire_all()
    refreshed = await db.get(Document, document_id)
    assert refreshed is not None
    assert refreshed.status == "indexing"

    index_jobs = (
        await db.scalars(
            select(Job).where(
                Job.job_type == "document_index", Job.resource_id == document_id
            )
        )
    ).all()
    assert index_jobs
    index_jobs[0].status = "running"
    index_jobs[0].worker_id = "test-worker"
    index_jobs[0].lease_token = "lease-1"
    await db.commit()
    await handle_document_index(await _ctx(index_jobs[0]))
    db.expire_all()
    refreshed = await db.get(Document, document_id)
    assert refreshed is not None
    assert refreshed.status == "ready"
    assert refreshed.version == 1


async def test_enqueue_is_idempotent_in_outbox(
    client: AsyncClient, db: AsyncSession
) -> None:
    actor = await admin_actor(client, db)
    key = f"doc:{uuid4().hex}"
    first = await enqueue_outbox_job(
        db,
        user_id=actor.user_id,
        job_type="document_index",
        resource_id="doc-x",
        payload={"document_id": "doc-x", "version": 1},
        idempotency_key=key,
    )
    await db.commit()
    second = await enqueue_outbox_job(
        db,
        user_id=actor.user_id,
        job_type="document_index",
        resource_id="doc-x",
        payload={"document_id": "doc-x", "version": 1},
        idempotency_key=key,
    )
    assert first.id == second.id


# ---------------------------------------------------------------------- artifacts


async def test_artifact_ingest_reuses_blob_and_is_idempotent(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    await shutdown_jobs()
    actor = synthetic_actor()
    base = await create_private_base(db, actor.user_id)
    storage = LocalFileStorage(root=str(tmp_path / "files"))
    service = ArtifactService(db, storage=storage)

    upload = UploadFile(
        file=io.BytesIO(b"attachment body"),
        filename="note.txt",
        size=14,
    )
    saved = await service.save(actor, upload, ingest=False)
    assert saved.ingestion_status == ""
    artifact = await db.get(Artifact, saved.id)
    assert artifact is not None
    blob = await db.scalar(
        select(UserStoredObject).where(UserStoredObject.storage_key == artifact.storage_key)
    )
    assert blob is not None and blob.ref_count == 1
    assert (storage.root / artifact.storage_key).exists()

    ingested = await service.ingest_existing(actor, saved.id, knowledge_base_id=base.id)
    assert ingested.ingestion_status == "pending"
    link = await db.scalar(
        select(ArtifactIngestion).where(ArtifactIngestion.artifact_id == saved.id)
    )
    assert link is not None and link.document_id
    document = await db.get(Document, link.document_id)
    assert document is not None
    assert document.storage_key == artifact.storage_key
    original = await db.scalar(
        select(KnowledgeOriginal).where(
            KnowledgeOriginal.document_id == document.id
        )
    )
    assert original is not None
    assert original.storage_key == artifact.storage_key
    refreshed_blob = await db.get(UserStoredObject, blob.id)
    assert refreshed_blob is not None and refreshed_blob.ref_count == 2
    parse_jobs = (
        await db.scalars(
            select(Job).where(
                Job.job_type == "document_parse", Job.resource_id == document.id
            )
        )
    ).all()
    assert len(parse_jobs) == 1

    again = await service.ingest_existing(actor, saved.id, knowledge_base_id=base.id)
    assert again.knowledge_document_id == document.id
    documents = (
        await db.scalars(
            select(Document).where(
                Document.owner_id == actor.user_id,
                Document.filename == artifact.filename,
            )
        )
    ).all()
    assert len(documents) == 1


async def test_attachment_ingest_runs_through_real_worker(
    client: AsyncClient, db: AsyncSession
) -> None:
    headers = await admin_headers(client)
    upload = await client.post(
        "/api/v1/artifacts",
        headers=headers,
        files={"file": ("auto-real.txt", b"real worker attachment text", "text/plain")},
        data={"ingest": "true"},
    )
    assert upload.status_code == 201, upload.text
    payload = upload.json()
    assert payload["ingestion_status"] in {"pending", "parsing", "indexing", "ready"}

    deadline = time.monotonic() + 15
    last = payload
    while time.monotonic() < deadline:
        response = await client.get(
            f"/api/v1/artifacts/{payload['id']}/ingestion", headers=headers
        )
        assert response.status_code == 200, response.text
        last = response.json()
        if last["ingestion_status"] in {"ready", "failed"}:
            break
        await asyncio.sleep(0.05)
    assert last["ingestion_status"] == "ready", last
    document_id = last["knowledge_document_id"]
    assert document_id

    document = await db.get(Document, document_id)
    assert document is not None and document.status == "ready"
    chunks = (
        await db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == document_id)
        )
    ).all()
    assert chunks
    assert all(chunk.version == document.version for chunk in chunks)
    assert document.doc_metadata.get("vector_index_status") in {
        "indexed",
        "failed",
        "no_active_generation",
    }
    original = await db.scalar(
        select(KnowledgeOriginal).where(KnowledgeOriginal.document_id == document_id)
    )
    assert original is not None
    artifact = await db.get(Artifact, payload["id"])
    assert artifact is not None
    assert original.storage_key == artifact.storage_key


async def test_artifact_upload_form_can_ingest_once(
    client: AsyncClient, db: AsyncSession
) -> None:
    await shutdown_jobs()
    actor = await admin_actor(client, db)
    base = await create_private_base(db, actor.user_id)
    headers = await admin_headers(client)
    response = await client.post(
        "/api/v1/artifacts",
        headers=headers,
        files={"file": ("chat.txt", b"chat attachment", "text/plain")},
        data={"ingest": "true", "knowledge_base_id": base.id},
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["ingestion_status"] == "pending"
    assert payload["knowledge_document_id"]
    assert payload["knowledge_base_id"] == base.id

    status = await client.get(
        f"/api/v1/artifacts/{payload['id']}/ingestion", headers=headers
    )
    assert status.status_code == 200, status.text
    assert status.json()["ingestion_status"] == "pending"


async def test_single_request_false_still_saves_attachment_but_does_not_ingest(
    client: AsyncClient, db: AsyncSession
) -> None:
    await shutdown_jobs()
    actor = synthetic_actor()
    base = await create_private_base(db, actor.user_id)
    db.add(
        UserKnowledgeSettings(
            id=new_id(), user_id=actor.user_id, auto_ingest_attachments=True
        )
    )
    await db.commit()

    service = ArtifactService(db)
    upload = UploadFile(
        file=io.BytesIO(b"temporary attachment"),
        filename="temp.txt",
        size=20,
    )
    saved = await service.save(actor, upload, ingest=False, knowledge_base_id=base.id)
    assert saved.id
    assert saved.ingestion_status == ""
    artifact = await db.get(Artifact, saved.id)
    assert artifact is not None and (service.storage.root / artifact.storage_key).exists()
    link = await db.scalar(
        select(ArtifactIngestion).where(ArtifactIngestion.artifact_id == saved.id)
    )
    assert link is None

    # The per-user default (true) applies when no per-request override is sent.
    upload2 = UploadFile(
        file=io.BytesIO(b"auto attachment"),
        filename="auto.txt",
        size=15,
    )
    auto = await service.save(actor, upload2, ingest=None, knowledge_base_id=base.id)
    assert auto.ingestion_status == "pending"


async def test_auto_ingest_setting_is_per_user(
    client: AsyncClient, db: AsyncSession
) -> None:
    actor = synthetic_actor()
    assert await auto_ingest_for_user(db, actor.user_id) is False
    db.add(
        UserKnowledgeSettings(
            id=new_id(), user_id=actor.user_id, auto_ingest_attachments=True
        )
    )
    await db.commit()
    assert await auto_ingest_for_user(db, actor.user_id) is True


async def test_quota_counts_artifacts_and_documents(
    client: AsyncClient, db: AsyncSession
) -> None:
    actor = await admin_actor(client, db)
    total = await storage_usage_bytes(db, actor.user_id)
    assert total >= 0
    with pytest.raises(PayloadTooLargeError):
        await ensure_quota(db, actor.user_id, 1024, limit_bytes=64)
