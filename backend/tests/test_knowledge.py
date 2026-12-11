from __future__ import annotations

import asyncio
import io
import json
import math
import shutil
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.contracts import UserContext
from app.core.exceptions import NotFoundError
from app.core.exceptions import ValidationError as AppValidationError
from app.modules.knowledge.chunking import chunk_sections, chunk_text
from app.modules.knowledge.embeddings import HashEmbeddingProvider
from app.modules.knowledge.exceptions import (
    DocumentParseError,
    UnsupportedDocumentTypeError,
)
from app.modules.knowledge.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    EmbeddingRecord,
    KnowledgeBase,
)
from app.modules.knowledge.parsers import parse_document
from app.modules.knowledge.service import KnowledgeService
from app.modules.knowledge.vector_store import LocalVectorStore, RetrievalCandidate
from app.modules.permission.service import PermissionService

KNOWLEDGE = "/api/v1/knowledge-bases"
DOCUMENTS = "/api/v1/documents"
USERS = "/api/v1/users"
GRANTS = "/api/v1/permissions/grant"
PASSWORD = "test-pass-123"
SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
requires_soffice = pytest.mark.skipif(
    SOFFICE is None, reason="LibreOffice (soffice) is not installed"
)


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:10]}"


def convert_office(source: Path, target: str, outdir: Path) -> Path:
    """Convert a fixture with LibreOffice, mirroring the parser's isolation."""

    assert SOFFICE is not None
    outdir.mkdir(parents=True, exist_ok=True)
    profile = outdir / f"profile-{target}"
    profile.mkdir(exist_ok=True)
    result = subprocess.run(
        [
            SOFFICE,
            "--headless",
            "--norestore",
            "--invisible",
            "--nodefault",
            "--nolockcheck",
            f"-env:UserInstallation={profile.as_uri()}",
            "--convert-to",
            target,
            "--outdir",
            str(outdir),
            str(source),
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    converted = outdir / f"{source.stem}.{target}"
    assert result.returncode == 0 and converted.is_file(), result.stderr.decode(
        "utf-8", "replace"
    )
    return converted


async def create_base(
    client: AsyncClient, headers: dict[str, str], **overrides: object
) -> dict:
    """Return the caller's personal base, applying allowed overrides via PATCH."""

    response = await client.get("/api/v1/user/knowledge", headers=headers)
    assert response.status_code == 200, response.text
    base = response.json()
    patch = {
        key: overrides[key]
        for key in ("name", "description", "chunk_size", "chunk_overlap")
        if overrides.get(key) is not None
    }
    if patch:
        updated = await client.patch(
            f"{KNOWLEDGE}/{base['id']}", headers=headers, json=patch
        )
        assert updated.status_code == 200, updated.text
        base = updated.json()
    return base


async def create_user(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    role_names: Iterable[str] = ("user",),
    department_id: str | None = None,
) -> tuple[dict, dict[str, str]]:
    username = unique("user")
    response = await client.post(
        USERS,
        headers=admin,
        json={
            "username": username,
            "password": PASSWORD,
            "display_name": username,
            "role_names": list(role_names),
            "department_id": department_id,
        },
    )
    assert response.status_code == 201, response.text
    login = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    return response.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


async def grant(
    client: AsyncClient,
    admin: dict[str, str],
    *,
    resource_type: str,
    resource_id: str,
    subject_id: str,
    actions: list[str] | None = None,
) -> None:
    response = await client.post(
        GRANTS,
        headers=admin,
        json={
            "resource_type": resource_type,
            "resource_id": resource_id,
            "subject_type": "user",
            "subject_id": subject_id,
            "actions": actions or ["read"],
        },
    )
    assert response.status_code == 201, response.text


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    base_id: str,
    filename: str,
    content: bytes,
    *,
    content_type: str = "text/plain",
    metadata: dict | None = None,
    access_scope: str | None = None,
) -> dict:
    data = {}
    if metadata is not None:
        data["metadata"] = json.dumps(metadata)
    if access_scope is not None:
        data["access_scope"] = access_scope
    response = await client.post(
        f"{KNOWLEDGE}/{base_id}/documents",
        headers=headers,
        files={"file": (filename, content, content_type)},
        data=data,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def wait_for_status(
    client: AsyncClient,
    headers: dict[str, str],
    document_id: str,
    *,
    expected: tuple[str, ...] = ("ready",),
    timeout: float = 15.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = await client.get(f"{DOCUMENTS}/{document_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in expected:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"document {document_id} ended in status {last.get('status')}: {last}")


async def search(
    client: AsyncClient,
    headers: dict[str, str],
    base_id: str,
    query: str,
    **payload: object,
) -> list[dict]:
    body = {"query": query, **payload}
    response = await client.post(f"{KNOWLEDGE}/{base_id}/search", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()["results"]


# ------------------------------------------------------------------ unit: embedding


async def test_hash_embedding_is_deterministic_and_normalized() -> None:
    provider = HashEmbeddingProvider(dimension=384)
    first, second, different = await provider.embed(
        ["quarterly revenue audit", "quarterly revenue audit", "human resources leave policy"]
    )
    assert len(first) == 384
    assert first == second
    assert first != different
    assert math.isclose(math.sqrt(sum(value * value for value in first)), 1.0, rel_tol=1e-6)
    assert all(value <= 1.0 for value in first)
    assert provider.name == "hash-384"


async def test_create_embedding_provider_defaults_to_hash() -> None:
    from app.modules.knowledge.embeddings import create_embedding_provider

    provider = create_embedding_provider(get_settings())
    assert isinstance(provider, HashEmbeddingProvider)
    assert provider.dimension == get_settings().default_embedding_dim


# ------------------------------------------------------------------ unit: chunking


def test_chunking_prefers_paragraphs_and_tracks_metadata() -> None:
    text = "\n\n".join(
        [
            "First paragraph about audit planning and controls.",
            "Second paragraph about quarterly revenue reconciliation.",
            "Third paragraph about vendor payments and approvals.",
        ]
    )
    drafts = chunk_text(
        text,
        chunk_size=80,
        chunk_overlap=10,
        metadata={"page": 3},
        start_index=0,
        max_chunks=10,
    )
    assert drafts
    assert [draft.chunk_index for draft in drafts] == list(range(len(drafts)))
    assert all(draft.char_count == len(draft.content) for draft in drafts)
    assert all(draft.metadata["page"] == 3 for draft in drafts)
    assert all(draft.char_count <= 80 for draft in drafts)
    assert any("Second paragraph" in draft.content for draft in drafts)


def test_chunking_caps_and_keeps_global_index() -> None:
    sections = [
        ("alpha " * 100, {"page": 1}),
        ("beta " * 100, {"page": 2}),
    ]
    drafts = chunk_sections(sections, chunk_size=60, chunk_overlap=5, max_chunks=3)
    assert len(drafts) == 3
    assert [draft.chunk_index for draft in drafts] == [0, 1, 2]


# -------------------------------------------------------------------- unit: parsers


def test_parse_text_markdown_and_csv() -> None:
    markdown = b"# Finance Policy\n\nExpense policy applies.\n\n## Travel\n\nFlights are capped."
    parsed = parse_document("policy.md", markdown, "text/markdown")
    assert parsed.metadata["parser"] == "md"
    assert [section.metadata.get("section") for section in parsed.sections] == [
        "Finance Policy",
        "Travel",
    ]

    csv_data = b"name,amount\nalpha,10\nbeta,20\n"
    parsed_csv = parse_document("ledger.csv", csv_data, "text/csv")
    assert parsed_csv.metadata["parser"] == "csv"
    assert "alpha | 10" in parsed_csv.text

    parsed_txt = parse_document("notes.txt", b"plain text findings")
    assert parsed_txt.text == "plain text findings"
    assert parsed_txt.sections[0].metadata == {}


def test_parse_docx_and_xlsx() -> None:
    import docx
    from openpyxl import Workbook

    document = docx.Document()
    document.add_heading("Finance Policy", level=1)
    document.add_paragraph("Expense reimbursement requires receipts.")
    buffer = io.BytesIO()
    document.save(buffer)
    parsed_docx = parse_document("policy.docx", buffer.getvalue())
    assert parsed_docx.metadata["parser"] == "docx"
    assert any(section.metadata.get("section") == "Finance Policy" for section in parsed_docx.sections)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Ledger"
    sheet.append(["account", "amount"])
    sheet.append(["cash", 100])
    xlsx_buffer = io.BytesIO()
    workbook.save(xlsx_buffer)
    parsed_xlsx = parse_document("ledger.xlsx", xlsx_buffer.getvalue())
    assert parsed_xlsx.metadata["parser"] == "xlsx"
    assert parsed_xlsx.metadata["sheets"] == ["Ledger"]
    assert "cash | 100" in parsed_xlsx.text
    assert parsed_xlsx.sections[0].metadata == {"sheet": "Ledger"}


def test_parse_pdf_blank_page_and_invalid_documents() -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    parsed = parse_document("blank.pdf", buffer.getvalue(), "application/pdf")
    assert parsed.metadata["parser"] == "pdf"
    assert parsed.metadata["pages"] == 1
    assert parsed.sections[0].metadata == {"page": 1}

    with pytest.raises(UnsupportedDocumentTypeError):
        parse_document("payload.xyz", b"binary")

    # Legacy formats are supported now, but arbitrary bytes are not.
    with pytest.raises(DocumentParseError):
        parse_document("legacy.doc", b"binary")
    with pytest.raises(DocumentParseError):
        parse_document("legacy.xls", b"binary")
    with pytest.raises(DocumentParseError):
        parse_document("legacy.rtf", b"binary")


_FODP_DECK = """<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
 xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"
 xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"
 xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
 office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.presentation">
 <office:automatic-styles>
  <style:page-layout style:name="pm1"><style:page-layout-properties fo:page-width="28cm" fo:page-height="15.75cm"/></style:page-layout>
  <style:style style:name="dp1" style:family="drawing-page"><style:drawing-page-properties presentation:background-visible="true"/></style:style>
 </office:automatic-styles>
 <office:master-styles><style:master-page style:name="Default" style:page-layout-name="pm1" draw:style-name="dp1"/></office:master-styles>
 <office:body><office:presentation>
  <draw:page draw:name="page1" draw:master-page-name="Default">
   <draw:frame draw:name="box1" svg:width="20cm" svg:height="3cm" svg:x="2cm" svg:y="2cm"><draw:text-box><text:p>Quarterly revenue review</text:p></draw:text-box></draw:frame>
  </draw:page>
  <draw:page draw:name="page2" draw:master-page-name="Default">
   <draw:frame draw:name="box2" svg:width="20cm" svg:height="3cm" svg:x="2cm" svg:y="2cm"><draw:text-box><text:p>Risks and mitigations</text:p></draw:text-box></draw:frame>
  </draw:page>
 </office:presentation></office:body>
</office:document>
"""


@requires_soffice
def test_parse_legacy_doc_and_xls_roundtrip(tmp_path: Path) -> None:
    import docx
    from openpyxl import Workbook

    document = docx.Document()
    document.add_heading("Finance Policy", level=1)
    document.add_paragraph("Expense reimbursement requires receipts.")
    docx_path = tmp_path / "policy.docx"
    document.save(docx_path)
    doc_path = convert_office(docx_path, "doc", tmp_path / "doc-out")

    parsed_doc = parse_document("policy.doc", doc_path.read_bytes())
    assert parsed_doc.metadata["parser"] == "doc"
    assert parsed_doc.metadata["converted_to"] == "docx"
    assert "Expense reimbursement requires receipts." in parsed_doc.text
    assert any(
        section.metadata.get("section") == "Finance Policy"
        for section in parsed_doc.sections
    )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Ledger"
    sheet.append(["account", "amount"])
    sheet.append(["cash", 100])
    xlsx_path = tmp_path / "ledger.xlsx"
    workbook.save(xlsx_path)
    xls_path = convert_office(xlsx_path, "xls", tmp_path / "xls-out")

    parsed_xls = parse_document("ledger.xls", xls_path.read_bytes())
    assert parsed_xls.metadata["parser"] == "xls"
    assert parsed_xls.metadata["sheets"] == ["Ledger"]
    assert parsed_xls.metadata["converted_to"] == "xlsx"
    assert "cash | 100" in parsed_xls.text
    assert parsed_xls.sections[0].metadata == {"sheet": "Ledger"}


@requires_soffice
def test_parse_pptx_converts_to_slide_sections(tmp_path: Path) -> None:
    source = tmp_path / "deck.fodp"
    source.write_text(_FODP_DECK, encoding="utf-8")
    pptx_path = convert_office(source, "pptx", tmp_path / "pptx-out")

    parsed = parse_document("deck.pptx", pptx_path.read_bytes())

    assert parsed.metadata["parser"] == "pptx"
    assert parsed.metadata["slides"] == 2
    assert parsed.metadata["converted_to"] == "pdf"
    assert "revenue review" in parsed.text.lower()
    assert "Risks and mitigations" in parsed.text
    assert [section.metadata.get("slide") for section in parsed.sections] == [1, 2]


# --------------------------------------------------------------- unit: vector store


async def test_local_vector_store_hybrid_keyword_and_metadata() -> None:
    candidates = [
        RetrievalCandidate(
            chunk_id="chunk-a",
            document_id="doc-a",
            document_title="revenue.txt",
            knowledge_base_id="kb-1",
            content="quarterly revenue audit report",
            vector=[1.0, 0.0, 0.0],
            metadata={"page": 2, "chunk_index": 0},
            document_metadata={"category": "finance"},
            document_version=3,
        ),
        RetrievalCandidate(
            chunk_id="chunk-b",
            document_id="doc-b",
            document_title="unrelated.txt",
            knowledge_base_id="kb-1",
            content="completely different words",
            vector=[1.0, 0.0, 0.0],
            metadata={},
            document_metadata={"category": "ops"},
            document_version=1,
        ),
    ]
    store = LocalVectorStore()
    results = await store.search(
        query="quarterly revenue", query_vector=[1.0, 0.0, 0.0], candidates=candidates, top_k=5
    )
    assert [hit.chunk_id for hit in results] == ["chunk-a", "chunk-b"]
    assert results[0].score == pytest.approx(1.0)
    assert results[1].score == pytest.approx(0.7)
    assert results[0].metadata["page"] == 2
    assert results[0].metadata["document_version"] == 3
    assert results[0].document_title == "revenue.txt"

    keyword_store = LocalVectorStore(mode="keyword")
    keyword_results = await keyword_store.search(
        query="quarterly revenue",
        query_vector=[1.0, 0.0, 0.0],
        candidates=candidates,
        top_k=5,
    )
    assert [hit.chunk_id for hit in keyword_results] == ["chunk-a"]

    filtered = await store.search(
        query="quarterly revenue",
        query_vector=[1.0, 0.0, 0.0],
        candidates=candidates,
        top_k=5,
        metadata_filter={"category": "ops"},
    )
    assert [hit.chunk_id for hit in filtered] == ["chunk-b"]

    by_document = await store.search(
        query="quarterly revenue",
        query_vector=[1.0, 0.0, 0.0],
        candidates=candidates,
        top_k=5,
        metadata_filter={"document_id": "doc-a"},
    )
    assert [hit.chunk_id for hit in by_document] == ["chunk-a"]


# ------------------------------------------------------------------- API: base CRUD


async def test_personal_base_provisioning_and_isolation(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    owner, owner_headers = await create_user(
        client, admin, role_names=("user",)
    )
    _other, other_headers = await create_user(client, admin, role_names=("user",))
    _stranger, stranger_headers = await create_user(client, admin, role_names=("user",))

    base = await create_base(client, owner_headers)
    assert base["owner_id"] == owner["id"]
    assert base["is_personal"] is True
    assert base["access_scope"] == "private"
    assert base["status"] == "active"
    assert base["document_count"] == 0

    listed = await client.get(KNOWLEDGE, headers=owner_headers)
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()} == {base["id"]}

    stranger_listed = await client.get(KNOWLEDGE, headers=stranger_headers)
    assert stranger_listed.status_code == 200
    assert base["id"] not in {item["id"] for item in stranger_listed.json()}

    assert (await client.get(f"{KNOWLEDGE}/{base['id']}", headers=stranger_headers)).status_code == 403
    other_update = await client.patch(
        f"{KNOWLEDGE}/{base['id']}", headers=other_headers, json={"description": "hijack"}
    )
    assert other_update.status_code == 403

    updated = await client.patch(
        f"{KNOWLEDGE}/{base['id']}",
        headers=owner_headers,
        json={"description": "updated", "access_scope": "public"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["description"] == "updated"
    # Public/department scopes are not available; the personal base stays private.
    assert updated.json()["access_scope"] == "private"

    assert (await client.get(f"{KNOWLEDGE}/{base['id']}", headers=stranger_headers)).status_code == 403

    # The personal base cannot be deleted, only its documents.
    deleted = await client.delete(f"{KNOWLEDGE}/{base['id']}", headers=owner_headers)
    assert deleted.status_code == 409
    assert (await client.get(f"{KNOWLEDGE}/{base['id']}", headers=owner_headers)).status_code == 200
    assert (await client.get(f"{KNOWLEDGE}/missing-base", headers=owner_headers)).status_code == 404


async def test_post_knowledge_base_is_idempotent_per_user(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _owner, owner_headers = await create_user(client, admin, role_names=("user",))
    _other, other_headers = await create_user(client, admin, role_names=("user",))

    first = await create_base(client, owner_headers)
    second = await client.post(
        KNOWLEDGE,
        headers=owner_headers,
        json={"name": "ignored-name", "description": "", "access_scope": "public"},
    )
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first["id"]
    assert second.json()["is_personal"] is True

    other = await create_base(client, other_headers)
    assert other["id"] != first["id"]
    # Names are unique per owner only; both personal names may coexist.
    assert other["owner_id"] != first["owner_id"]


# ------------------------------------------------------- API: ingestion and search


async def test_upload_chunks_embeddings_and_search(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin, chunk_size=120, chunk_overlap=20)
    content = (
        b"Quarterly revenue audit\n\n"
        b"The quarterly revenue audit covers enterprise accounts and revenue recognition policy.\n\n"
        b"Internal controls\n\n"
        b"Controls are reviewed quarterly by the audit team before publication."
    )
    document = await upload(
        client, admin, base["id"], "revenue.txt", content, metadata={"category": "finance"}
    )
    assert document["status"] in {"pending", "processing", "ready"}
    ready = await wait_for_status(client, admin, document["id"])
    assert ready["status"] == "ready"
    assert ready["version"] == 1
    assert ready["metadata"]["parser"] == "txt"
    assert ready["metadata"]["category"] == "finance"
    assert ready["chunk_count"] >= 1

    chunks = await client.get(f"{DOCUMENTS}/{document['id']}/chunks", headers=admin)
    assert chunks.status_code == 200, chunks.text
    chunk_rows = chunks.json()
    assert len(chunk_rows) == ready["chunk_count"]
    assert [row["chunk_index"] for row in chunk_rows] == list(range(len(chunk_rows)))
    assert all(row["char_count"] == len(row["content"]) for row in chunk_rows)

    preview = await client.get(f"{DOCUMENTS}/{document['id']}/preview", headers=admin)
    assert preview.status_code == 200, preview.text
    preview_markdown = preview.json()["markdown"]
    assert not preview_markdown.lstrip().startswith("<!-- source:")
    assert "Quarterly revenue audit" in preview_markdown

    stored_chunks = await db.scalar(
        select(func.count(DocumentChunk.id)).where(
            DocumentChunk.document_id == document["id"]
        )
    )
    stored_embeddings = await db.scalar(
        select(func.count(EmbeddingRecord.id)).join(
            DocumentChunk, DocumentChunk.id == EmbeddingRecord.chunk_id
        ).where(DocumentChunk.document_id == document["id"])
    )
    assert stored_chunks == len(chunk_rows)
    assert stored_embeddings == len(chunk_rows)

    results = await search(client, admin, base["id"], "quarterly revenue audit", top_k=5)
    assert results
    assert results[0]["document_id"] == document["id"]
    assert results[0]["document_title"] == "revenue.txt"
    assert "quarterly revenue audit" in results[0]["content"].lower()
    assert results[0]["metadata"]["document_version"] == 1
    assert results[0]["score"] > 0

    base_after = await client.get(f"{KNOWLEDGE}/{base['id']}", headers=admin)
    assert base_after.json()["document_count"] == 1


async def test_markdown_section_metadata_and_filters(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin)
    finance = await upload(
        client,
        admin,
        base["id"],
        "finance.md",
        b"# Finance Policy\n\nExpense reimbursement policy covers travel costs.",
        content_type="text/markdown",
        metadata={"category": "finance", "team": "audit"},
    )
    hr = await upload(
        client,
        admin,
        base["id"],
        "hr.md",
        b"# HR Policy\n\nLeave policy covers vacation days for employees.",
        content_type="text/markdown",
        metadata={"category": "hr"},
    )
    await wait_for_status(client, admin, finance["id"])
    await wait_for_status(client, admin, hr["id"])

    all_hits = await search(client, admin, base["id"], "policy", top_k=10)
    assert {hit["document_id"] for hit in all_hits} == {finance["id"], hr["id"]}

    finance_hits = await search(
        client, admin, base["id"], "expense policy", metadata_filter={"category": "finance"}
    )
    assert finance_hits
    assert {hit["document_id"] for hit in finance_hits} == {finance["id"]}
    assert finance_hits[0]["metadata"]["section"] == "Finance Policy"

    document_hits = await search(
        client, admin, base["id"], "leave policy", metadata_filter={"document_id": hr["id"]}
    )
    assert {hit["document_id"] for hit in document_hits} == {hr["id"]}

    empty = await search(
        client, admin, base["id"], "policy", metadata_filter={"category": "missing"}
    )
    assert empty == []


async def test_upload_rejects_unsupported_and_empty(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin)
    unsupported = await client.post(
        f"{KNOWLEDGE}/{base['id']}/documents",
        headers=admin,
        files={"file": ("payload.xyz", b"binary", "application/octet-stream")},
    )
    assert unsupported.status_code == 415

    empty = await client.post(
        f"{KNOWLEDGE}/{base['id']}/documents",
        headers=admin,
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty.status_code == 422


async def test_upload_legacy_doc_with_invalid_bytes_fails_processing(
    client: AsyncClient, admin: dict[str, str]
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin)
    document = await upload(
        client,
        admin,
        base["id"],
        "legacy.doc",
        b"binary",
        content_type="application/msword",
    )
    failed = await wait_for_status(
        client, admin, document["id"], expected=("failed",)
    )
    assert "DOC" in failed["error"]


# ------------------------------------------------------------- API: access control


async def test_cross_user_access_and_legacy_grants_are_denied(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    owner, owner_headers = await create_user(client, admin, role_names=("user",))
    stranger, stranger_headers = await create_user(
        client, admin, role_names=("user",)
    )
    base = await create_base(client, owner_headers)
    document = await upload(
        client,
        owner_headers,
        base["id"],
        "private.txt",
        b"Secret merger memo and acquisition details.",
    )
    await wait_for_status(client, owner_headers, document["id"])

    for suffix in ("", "/preview", "/original", "/chunks", "/versions"):
        denied = await client.get(f"{DOCUMENTS}/{document['id']}{suffix}", headers=stranger_headers)
        assert denied.status_code == 403, (suffix, denied.text)
    assert (
        await client.get(f"{KNOWLEDGE}/{base['id']}", headers=stranger_headers)
    ).status_code == 403
    assert (
        await client.get(
            f"{KNOWLEDGE}/{base['id']}/documents", headers=stranger_headers
        )
    ).status_code == 403
    assert (
        await client.post(
            f"{KNOWLEDGE}/{base['id']}/documents",
            headers=stranger_headers,
            files={"file": ("x.txt", b"x", "text/plain")},
        )
    ).status_code == 403
    assert (
        await client.post(
            f"{KNOWLEDGE}/{base['id']}/search",
            headers=stranger_headers,
            json={"query": "merger"},
        )
    ).status_code == 403
    assert (
        await client.delete(f"{DOCUMENTS}/{document['id']}", headers=stranger_headers)
    ).status_code == 403

    # Legacy explicit grants never widen the personal knowledge base.
    await grant(
        client,
        admin,
        resource_type="knowledge_base",
        resource_id=base["id"],
        subject_id=stranger["id"],
    )
    await grant(
        client,
        admin,
        resource_type="document",
        resource_id=document["id"],
        subject_id=stranger["id"],
    )
    assert (
        await client.get(f"{KNOWLEDGE}/{base['id']}", headers=stranger_headers)
    ).status_code == 403
    assert (
        await client.get(f"{DOCUMENTS}/{document['id']}", headers=stranger_headers)
    ).status_code == 403

    stranger_context = await PermissionService(db).load_context(stranger["id"])
    service = KnowledgeService(db)
    assert (
        await service.search(
            knowledge_base_ids=[base["id"]],
            query="merger",
            user=stranger_context,
        )
        == []
    )


# --------------------------------------------------------- service: binding checks


async def test_validate_bindings(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    owner, owner_headers = await create_user(client, admin, role_names=("user",))
    other, other_headers = await create_user(client, admin, role_names=("user",))

    personal = await create_base(client, owner_headers)
    other_personal = await create_base(client, other_headers)
    legacy = KnowledgeBase(
        id="legacy-disabled-base",
        name="legacy-disabled-base",
        description="",
        owner_id=owner["id"],
        tenant_id="default",
        access_scope="private",
        status="disabled",
        is_personal=False,
        embedding_model=get_settings().embedding_model,
        index_version=get_settings().embedding_index_version,
        chunk_size=900,
        chunk_overlap=120,
    )
    db.add(legacy)
    await db.commit()

    owner_context = await PermissionService(db).load_context(owner["id"])
    assert isinstance(owner_context, UserContext)
    service = KnowledgeService(db)
    validated = await service.validate_bindings([personal["id"]], owner_context)
    assert [item.id for item in validated] == [personal["id"]]

    with pytest.raises(AppValidationError):
        await service.validate_bindings(["does-not-exist"], owner_context)
    with pytest.raises(AppValidationError):
        await service.validate_bindings([legacy.id], owner_context)

    other_context = await PermissionService(db).load_context(other["id"])
    with pytest.raises(AppValidationError) as denied:
        await service.validate_bindings([personal["id"]], other_context)
    assert personal["id"] in denied.value.details["invalid"]
    assert other_personal["id"] != personal["id"]


# -------------------------------------------------------------- reprocess and delete


async def test_reprocess_increments_version_and_replaces_chunks(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin)
    document = await upload(
        client, admin, base["id"], "policy.txt", b"First version of the travel policy."
    )
    first = await wait_for_status(client, admin, document["id"])
    assert first["version"] == 1

    reprocessed = await client.post(
        f"{DOCUMENTS}/{document['id']}/reprocess", headers=admin
    )
    assert reprocessed.status_code == 200, reprocessed.text
    assert reprocessed.json()["version"] == 2
    assert reprocessed.json()["status"] in {"pending", "processing", "indexing", "ready"}

    second = await wait_for_status(client, admin, document["id"])
    assert second["version"] == 2
    assert second["chunk_count"] >= 1

    version_rows = await db.scalar(
        select(func.count(DocumentVersion.id)).where(
            DocumentVersion.document_id == document["id"]
        )
    )
    assert version_rows == 2

    deadline = time.monotonic() + 5.0
    while True:
        chunk_versions = (
            await db.scalars(
                select(DocumentChunk.version).where(
                    DocumentChunk.document_id == document["id"]
                )
            )
        ).all()
        if chunk_versions and set(chunk_versions) == {2}:
            break
        if time.monotonic() >= deadline:
            break
        await db.rollback()
        await asyncio.sleep(0.05)
    assert chunk_versions and set(chunk_versions) == {2}

    hits = await search(client, admin, base["id"], "travel policy")
    assert hits
    assert hits[0]["metadata"]["document_version"] == 2


async def test_delete_document_removes_search_results(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, admin)
    document = await upload(
        client, admin, base["id"], "delete.txt", b"Unique deletion sentinel content about penguins."
    )
    await wait_for_status(client, admin, document["id"])
    assert await search(client, admin, base["id"], "penguins")

    deleted = await client.delete(f"{DOCUMENTS}/{document['id']}", headers=admin)
    assert deleted.status_code == 204

    assert (await client.get(f"{DOCUMENTS}/{document['id']}", headers=admin)).status_code == 404
    assert await search(client, admin, base["id"], "penguins") == []

    remaining_chunks = await db.scalar(
        select(func.count(DocumentChunk.id)).where(
            DocumentChunk.document_id == document["id"]
        )
    )
    remaining_embeddings = await db.scalar(
        select(func.count(EmbeddingRecord.id)).join(
            DocumentChunk, DocumentChunk.id == EmbeddingRecord.chunk_id
        ).where(DocumentChunk.document_id == document["id"])
    )
    assert remaining_chunks == 0
    assert remaining_embeddings == 0

    base_row = await db.get(KnowledgeBase, base["id"])
    assert base_row is not None
    documents = await db.scalar(
        select(func.count(Document.id)).where(Document.knowledge_base_id == base["id"])
    )
    assert documents == 0


async def test_personal_base_cannot_be_deleted(
    client: AsyncClient, admin: dict[str, str], db
) -> None:
    _user, headers = await create_user(client, admin, role_names=("user",))
    base = await create_base(client, headers)
    document = await upload(
        client, headers, base["id"], "cascade.txt", b"Cascade removal content."
    )
    await wait_for_status(client, headers, document["id"])

    assert (await client.delete(f"{KNOWLEDGE}/{base['id']}", headers=headers)).status_code == 409
    assert await db.scalar(
        select(func.count(Document.id)).where(Document.knowledge_base_id == base["id"])
    ) == 1

    assert (await client.delete(f"{DOCUMENTS}/{document['id']}", headers=headers)).status_code == 204
    assert await db.scalar(
        select(func.count(Document.id)).where(Document.knowledge_base_id == base["id"])
    ) == 0
    assert await db.scalar(
        select(func.count(DocumentChunk.id)).where(
            DocumentChunk.knowledge_base_id == base["id"]
        )
    ) == 0


async def test_wait_for_document_service(db) -> None:
    with pytest.raises(NotFoundError):
        await KnowledgeService(db).wait_for_document("missing", timeout=0.1)


async def test_stale_processing_version_is_ignored(client, admin, db) -> None:
    _user, admin = await create_user(client, admin, role_names=("user",))
    from app.modules.knowledge.service import KnowledgeService

    base = await client.post(
        "/api/v1/knowledge-bases",
        headers=admin,
        json={"name": "stale-version-kb", "access_scope": "public"},
    )
    assert base.status_code == 201, base.text
    upload = await client.post(
        f"/api/v1/knowledge-bases/{base.json()['id']}/documents",
        headers=admin,
        files={"file": ("stale.txt", b"stale version test", "text/plain")},
    )
    assert upload.status_code == 201, upload.text
    document_id = upload.json()["id"]
    service = KnowledgeService(db)
    await service.wait_for_document(document_id)
    status = await service.process_document(document_id, expected_version=0)
    assert status == "stale"


def test_blank_pdf_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PdfWriter

    from app.modules.knowledge import parsers

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)

    monkeypatch.setattr(
        parsers,
        "_ocr_pdf",
        lambda data, pages: [parsers.ParsedSection(text="OCR fallback text", metadata={"page": 1, "ocr": True})],
    )
    parsed = parse_document("scanned.pdf", buffer.getvalue(), "application/pdf")
    assert parsed.text == "OCR fallback text"
    assert parsed.metadata.get("ocr") is True
    assert parsed.sections[0].metadata["page"] == 1


@pytest.mark.skipif(
    shutil.which("tesseract") is None or shutil.which("pdftoppm") is None,
    reason="real OCR requires tesseract and pdftoppm",
)
def test_scanned_pdf_uses_real_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PdfReader

    fixture = Path(__file__).parent / "fixtures" / "scanned_ocr.pdf"
    data = fixture.read_bytes()
    assert not (PdfReader(io.BytesIO(data)).pages[0].extract_text() or "").strip()
    monkeypatch.setattr(get_settings(), "ocr_languages", "eng")

    parsed = parse_document("scanned.pdf", data, "application/pdf")

    assert parsed.metadata.get("ocr") is True
    assert parsed.text.strip()
    assert parsed.sections and parsed.sections[0].metadata.get("ocr") is True


def test_image_upload_uses_ocr_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Images are a first-class upload type; OCR is the non-vision fallback."""

    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("tesseract is not installed")
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    monkeypatch.setattr(get_settings(), "ocr_enabled", True)
    monkeypatch.setattr(get_settings(), "ocr_languages", "eng")
    image = Image.new("RGB", (900, 220), "white")
    draw = ImageDraw.Draw(image)
    font_path = "/usr/share/fonts/liberation/LiberationSans-Regular.ttf"
    try:
        font = ImageFont.truetype(font_path, 56)
    except OSError:
        pytest.skip("Liberation Sans is not available for a deterministic OCR fixture")
    draw.text((40, 70), "HELLO IMAGE 123", fill="black", font=font)
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    parsed = parse_document("receipt.png", buffer.getvalue(), "image/png")
    assert parsed.metadata.get("ocr") is True
    assert "HELLO" in parsed.text.upper()
    assert parsed.sections[0].metadata.get("ocr") is True
