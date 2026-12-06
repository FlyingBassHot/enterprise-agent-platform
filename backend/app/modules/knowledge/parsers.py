from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from glob import glob
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.config import get_settings
from app.modules.knowledge.exceptions import DocumentParseError, UnsupportedDocumentTypeError

_MIME_TO_KIND = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/rtf": "rtf",
    "application/x-rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/x-markdown": "md",
    "text/csv": "csv",
    "application/csv": "csv",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
}

_EXT_TO_KIND = {
    ".pdf": "pdf",
    ".doc": "doc",
    ".docx": "docx",
    ".xls": "xls",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".ppt": "ppt",
    ".pptx": "pptx",
    ".odt": "odt",
    ".ods": "ods",
    ".odp": "odp",
    ".rtf": "rtf",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".csv": "csv",
    ".png": "png",
    ".jpg": "jpg",
    ".jpeg": "jpg",
    ".webp": "webp",
    ".bmp": "bmp",
    ".tif": "tiff",
    ".tiff": "tiff",
}

_MAX_SHEET_ROWS = 5000
_MAX_CELL_CHARS = 2000

# LibreOffice filter targets. Presentations go through PDF so slide boundaries
# come from the PDF page count; everything else lands on a parser we already own.
_CONVERSION_TARGETS = {
    "doc": "docx",
    "odt": "docx",
    "rtf": "docx",
    "xls": "xlsx",
    "ods": "xlsx",
    "ppt": "pdf",
    "pptx": "pdf",
    "odp": "pdf",
}
_PRESENTATION_KINDS = frozenset({"ppt", "pptx", "odp"})
_SOFFICE_TIMEOUT_SECONDS = 120

# Reject corrupt uploads before handing them to LibreOffice: it happily imports
# arbitrary bytes as plain text, which would otherwise pass as a document.
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_VALID_SIGNATURES: dict[str, tuple[str, ...]] = {
    "doc": ("ole2", "zip", "rtf"),
    "odt": ("zip",),
    "rtf": ("rtf",),
    "xls": ("ole2", "zip"),
    "ods": ("zip",),
    "ppt": ("ole2", "zip"),
    "pptx": ("zip",),
    "odp": ("zip",),
}


@dataclass(frozen=True)
class ParsedSection:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedDocument:
    text: str
    sections: list[ParsedSection]
    metadata: dict[str, Any] = field(default_factory=dict)


def detect_kind(filename: str, content_type: str | None = None) -> str:
    suffix = PurePosixPath(filename or "").suffix.lower()
    kind = _EXT_TO_KIND.get(suffix)
    if kind:
        return kind
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    kind = _MIME_TO_KIND.get(mime)
    if kind:
        return kind
    raise UnsupportedDocumentTypeError(
        f"Unsupported document type: {suffix or content_type or 'unknown'}"
    )


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise DocumentParseError("Document text is not valid UTF-8 or Latin-1")


def _section_text(sections: list[ParsedSection]) -> str:
    return "\n\n".join(section.text for section in sections if section.text.strip())


def _soffice_binary() -> str:
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if not binary:
        raise DocumentParseError(
            "LibreOffice (soffice) is required to read this format; install it "
            "or convert the file to PDF, DOCX or XLSX first"
        )
    return binary


def _looks_like_signature(data: bytes, signature: str) -> bool:
    if signature == "ole2":
        return data.startswith(_OLE2_MAGIC)
    if signature == "zip":
        return data.startswith(_ZIP_MAGIC)
    if signature == "rtf":
        head = data[:8]
        if head.startswith(b"\xef\xbb\xbf"):
            head = head[3:]
        return head.lstrip(b" \t\r\n").startswith(b"{\\rtf")
    return False


def _validate_source_signature(kind: str, data: bytes) -> None:
    accepted = _VALID_SIGNATURES.get(kind)
    if accepted and not any(_looks_like_signature(data, item) for item in accepted):
        raise DocumentParseError(
            f"File does not look like a valid {kind.upper()} document; "
            "export it to PDF, DOCX, XLSX or PPTX and retry"
        )


def _convert_with_soffice(data: bytes, source_suffix: str, target: str) -> bytes:
    binary = _soffice_binary()
    with tempfile.TemporaryDirectory(prefix="agent-doc-") as tmp:
        root = Path(tmp)
        source = root / f"source{source_suffix}"
        source.write_bytes(data)
        output_dir = root / "out"
        output_dir.mkdir()
        profile = root / "profile"
        profile.mkdir()
        command = [
            binary,
            "--headless",
            "--norestore",
            "--invisible",
            "--nodefault",
            "--nolockcheck",
            f"-env:UserInstallation={profile.resolve().as_uri()}",
            "--convert-to",
            target,
            "--outdir",
            str(output_dir),
            str(source),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=_SOFFICE_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentParseError(
                f"LibreOffice timed out after {_SOFFICE_TIMEOUT_SECONDS}s converting "
                f"{source_suffix} to {target}; reduce the file size or convert it manually"
            ) from exc
        except OSError as exc:
            raise DocumentParseError(f"Failed to run LibreOffice: {exc}") from exc
        converted = output_dir / f"source.{target}"
        if completed.returncode != 0 or not converted.is_file():
            raw_detail = completed.stderr or completed.stdout or b""
            detail = raw_detail.decode("utf-8", "replace").strip()[-300:]
            raise DocumentParseError(
                f"LibreOffice could not convert {source_suffix} to {target}; "
                "the file may be corrupt or password-protected"
                + (f" ({detail})" if detail else "")
            )
        return converted.read_bytes()


def _parse_converted(kind: str, data: bytes) -> ParsedDocument:
    target = _CONVERSION_TARGETS[kind]
    converted = _convert_with_soffice(data, f".{kind}", target)
    if target == "docx":
        parsed = _parse_docx(converted)
    elif target == "xlsx":
        parsed = _parse_xlsx(converted)
    else:
        parsed = _parse_pdf(converted)
    if not parsed.text.strip():
        raise DocumentParseError(
            f"No extractable text from {kind.upper()}; the file may be corrupt, "
            "encrypted or contain only images"
        )
    if kind in _PRESENTATION_KINDS:
        sections = [
            ParsedSection(
                text=section.text,
                metadata={"slide": number},
            )
            for number, section in enumerate(parsed.sections, start=1)
        ]
        return ParsedDocument(
            text=_section_text(sections),
            sections=sections,
            metadata={"parser": kind, "slides": len(sections), "converted_to": target},
        )
    return ParsedDocument(
        text=parsed.text,
        sections=parsed.sections,
        metadata={**parsed.metadata, "parser": kind, "converted_to": target},
    )


def _ocr_pdf(data: bytes, page_count: int) -> list[ParsedSection]:
    """Best-effort OCR for scanned PDFs; returns one section per rendered page."""

    settings = get_settings()
    if not settings.ocr_enabled:
        return []
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not pdftoppm or not tesseract:
        return []
    pages = min(page_count, max(1, int(settings.ocr_max_pages)))
    with tempfile.TemporaryDirectory(prefix="agent-ocr-") as tmp:
        root = Path(tmp)
        source = root / "source.pdf"
        source.write_bytes(data)
        prefix = root / "page"
        try:
            rendered = subprocess.run(
                [
                    pdftoppm,
                    "-png",
                    "-r",
                    str(max(72, int(settings.ocr_dpi))),
                    "-f",
                    "1",
                    "-l",
                    str(pages),
                    str(source),
                    str(prefix),
                ],
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if rendered.returncode != 0:
            return []
        sections: list[ParsedSection] = []
        for image in sorted(glob(str(prefix) + "*.png")):
            try:
                ocr = subprocess.run(
                    [tesseract, image, "stdout", "-l", settings.ocr_languages, "--psm", "6"],
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if ocr.returncode != 0:
                continue
            text = ocr.stdout.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            match = re.search(r"-(\d+)\.png$", image)
            page = int(match.group(1)) if match else len(sections) + 1
            sections.append(ParsedSection(text=text, metadata={"page": page, "ocr": True}))
        return sections


def _parse_image(data: bytes, kind: str) -> ParsedDocument:
    """OCR an uploaded image; this is the non-vision fallback.

    OCR is deliberately a separate capability from model vision: the model only
    receives extracted text and metadata, never arbitrary image bytes. The
    extracted text remains untrusted data at the prompt layer.
    """

    from PIL import Image, ImageOps

    settings = get_settings()
    if not settings.ocr_enabled:
        raise DocumentParseError("Image OCR is disabled (APP_OCR_ENABLED=false)")
    tesseract = shutil.which("tesseract")
    if not tesseract:
        raise DocumentParseError(
            "Image OCR requires the tesseract binary; install it or convert the "
            "image to text first"
        )
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except Exception as exc:  # noqa: BLE001 - Pillow raises multiple decoder errors
        raise DocumentParseError(f"Failed to read {kind.upper()} image: {exc}") from exc
    width, height = image.size
    if width < 8 or height < 8:
        raise DocumentParseError("Image is too small for OCR")
    # Bound OCR work; very large uploads are accepted by storage but not OCR.
    if width * height > 40_000_000:
        raise DocumentParseError(
            f"Image is too large for OCR ({width}x{height}); resize it below 40MP"
        )
    with tempfile.TemporaryDirectory(prefix="agent-image-ocr-") as tmp:
        source = Path(tmp) / "source.png"
        image.save(source, format="PNG")
        try:
            completed = subprocess.run(
                [
                    tesseract,
                    str(source),
                    "stdout",
                    "-l",
                    settings.ocr_languages,
                    "--psm",
                    "6",
                ],
                capture_output=True,
                timeout=60,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentParseError("Image OCR timed out") from exc
        except OSError as exc:
            raise DocumentParseError(f"Failed to run image OCR: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()[-300:]
        raise DocumentParseError(
            "Image OCR failed" + (f": {detail}" if detail else "")
        )
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        raise DocumentParseError("No text was recognized in the image")
    section = ParsedSection(
        text=text,
        metadata={"image": True, "ocr": True, "width": width, "height": height},
    )
    return ParsedDocument(
        text=text,
        sections=[section],
        metadata={
            "parser": kind,
            "ocr": True,
            "width": width,
            "height": height,
            "languages": settings.ocr_languages,
        },
    )


def _parse_pdf(data: bytes) -> ParsedDocument:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentParseError("Encrypted PDF documents are not supported")
        page_count = len(reader.pages)
        max_pages = get_settings().knowledge_max_pages
        if page_count > max_pages:
            raise DocumentParseError(
                f"PDF has {page_count} pages which exceeds the {max_pages} page limit"
            )
        sections = []
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            sections.append(ParsedSection(text=text, metadata={"page": number}))
    except DocumentParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - third-party parsers raise many types
        raise DocumentParseError(f"Failed to parse PDF: {exc}") from exc
    metadata: dict[str, Any] = {"parser": "pdf", "pages": page_count}
    if not any(section.text.strip() for section in sections):
        ocr_sections = _ocr_pdf(data, page_count)
        if ocr_sections:
            sections = ocr_sections
            metadata["ocr"] = True
    return ParsedDocument(
        text=_section_text(sections),
        sections=sections,
        metadata=metadata,
    )


def _flush_docx_section(
    text_parts: list[str], section: str | None, sections: list[ParsedSection]
) -> None:
    text = "\n".join(part for part in text_parts if part.strip()).strip()
    if text:
        sections.append(
            ParsedSection(text=text, metadata={"section": section} if section else {})
        )
    text_parts.clear()


def _parse_docx(data: bytes) -> ParsedDocument:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(f"Failed to parse DOCX: {exc}") from exc
    sections: list[ParsedSection] = []
    parts: list[str] = []
    current: str | None = None
    for paragraph in document.paragraphs:
        text = (paragraph.text or "").strip()
        if not text:
            continue
        style_name = (getattr(paragraph.style, "name", "") or "").lower()
        is_heading = style_name.startswith(("heading", "title")) or text.startswith("#")
        if is_heading:
            _flush_docx_section(parts, current, sections)
            current = text.lstrip("#").strip() or None
        parts.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [(cell.text or "").strip() for cell in row.cells]
            text = " | ".join(cell for cell in cells if cell)
            if text:
                parts.append(text)
    _flush_docx_section(parts, current, sections)
    return ParsedDocument(
        text=_section_text(sections),
        sections=sections,
        metadata={"parser": "docx", "sections": len(sections)},
    )


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime | date):
        return value.isoformat()
    text = str(value).strip()
    return text[:_MAX_CELL_CHARS]


def _parse_xlsx(data: bytes) -> ParsedDocument:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_vba=False
        )
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(f"Failed to parse spreadsheet: {exc}") from exc
    sections: list[ParsedSection] = []
    sheet_names: list[str] = []
    try:
        for worksheet in workbook.worksheets:
            sheet_names.append(worksheet.title)
            lines: list[str] = []
            for row_number, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                if row_number > _MAX_SHEET_ROWS:
                    break
                cells = [_cell_text(value) for value in row]
                line = " | ".join(cell for cell in cells if cell)
                if line:
                    lines.append(line)
            text = "\n".join(lines).strip()
            if text:
                sections.append(
                    ParsedSection(text=text, metadata={"sheet": worksheet.title})
                )
    finally:
        workbook.close()
    return ParsedDocument(
        text=_section_text(sections),
        sections=sections,
        metadata={"parser": "xlsx", "sheets": sheet_names},
    )


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$", re.MULTILINE)


def _parse_markdown(text: str) -> ParsedDocument:
    sections: list[ParsedSection] = []
    matches = list(_HEADING.finditer(text))
    if not matches:
        stripped = text.strip()
        sections = [ParsedSection(text=stripped, metadata={})] if stripped else []
    else:
        preamble = text[: matches[0].start()].strip()
        if preamble:
            sections.append(ParsedSection(text=preamble, metadata={}))
        for index, match in enumerate(matches):
            start = match.start()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            if body:
                sections.append(
                    ParsedSection(text=body, metadata={"section": match.group(2).strip()})
                )
    return ParsedDocument(
        text=_section_text(sections),
        sections=sections,
        metadata={"parser": "md", "sections": len(sections)},
    )


def _parse_csv(text: str) -> ParsedDocument:
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise DocumentParseError(f"Failed to parse CSV: {exc}") from exc
    lines = []
    for row in rows[: _MAX_SHEET_ROWS + 1]:
        line = " | ".join(cell.strip() for cell in row if cell and cell.strip())
        if line:
            lines.append(line[:_MAX_CELL_CHARS * 4])
    body = "\n".join(lines).strip()
    sections = [ParsedSection(text=body, metadata={})] if body else []
    return ParsedDocument(
        text=body,
        sections=sections,
        metadata={"parser": "csv", "rows": len(rows)},
    )


def _parse_plain(text: str, kind: str) -> ParsedDocument:
    body = text.strip()
    sections = [ParsedSection(text=body, metadata={})] if body else []
    return ParsedDocument(
        text=body,
        sections=sections,
        metadata={"parser": kind},
    )


def parse_document(
    filename: str, data: bytes, content_type: str | None = None
) -> ParsedDocument:
    """Parse a supported document into text sections with page/sheet/section metadata."""
    if not data:
        raise DocumentParseError("Document is empty")
    kind = detect_kind(filename, content_type)
    if kind in {"png", "jpg", "webp", "bmp", "tiff"}:
        return _parse_image(data, kind)
    if kind == "pdf":
        return _parse_pdf(data)
    if kind == "docx":
        return _parse_docx(data)
    if kind == "xlsx":
        return _parse_xlsx(data)
    if kind in _CONVERSION_TARGETS:
        _validate_source_signature(kind, data)
        return _parse_converted(kind, data)
    text = _decode_text(data)
    if kind == "md":
        return _parse_markdown(text)
    if kind == "csv":
        return _parse_csv(text)
    return _parse_plain(text, kind)


def document_extension(filename: str) -> str:
    return Path(filename).suffix.lower()
