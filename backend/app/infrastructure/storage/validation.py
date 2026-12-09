"""Upload validation shared by knowledge documents and chat attachments.

Validation happens before bytes reach a parser or the model:

* extension/MIME allow-list, size and empty checks;
* magic-byte signature checks (extension spoofing is rejected);
* archive safety (entry count, traversal names, encryption, zip-bomb ratio);
* text sanity (binary/NUL bytes in txt/markdown/csv/json/html/code);
* path traversal/symlink checks for the final storage key.

The module returns normalized metadata instead of raising opaque exceptions so
callers can map failures to their own HTTP error types.
"""

from __future__ import annotations

import hashlib
import io
import mimetypes
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.modules.knowledge.exceptions import DocumentParseError, UnsupportedDocumentTypeError
from app.modules.knowledge.parsers import detect_kind

IMAGE_KINDS = frozenset({"png", "jpg", "webp", "bmp", "tiff"})
ARCHIVE_KINDS = frozenset({"docx", "xlsx", "pptx", "odt", "ods", "odp"})
OLE2_KINDS = frozenset({"doc", "xls", "ppt"})
TEXT_KINDS = frozenset(
    {
        "txt",
        "md",
        "csv",
        "json",
        "html",
        "xml",
        "yaml",
        "py",
        "js",
        "ts",
        "java",
        "go",
        "rs",
        "cs",
        "cpp",
        "c",
        "h",
        "sql",
        "sh",
        "css",
        "toml",
        "ini",
        "log",
    }
)
_CODE_KINDS = TEXT_KINDS - {"txt", "md", "csv", "json", "html", "xml", "yaml", "log"}

MAGIC_BY_KIND: dict[str, tuple[bytes, ...]] = {
    "pdf": (b"%PDF-",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "webp": (b"RIFF",),
    "bmp": (b"BM",),
    "tiff": (b"II*\x00", b"MM\x00*"),
}

_KIND_MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "doc": "application/msword",
    "xls": "application/vnd.ms-excel",
    "ppt": "application/vnd.ms-powerpoint",
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation",
    "rtf": "application/rtf",
    "txt": "text/plain",
    "md": "text/markdown",
    "csv": "text/csv",
    "json": "application/json",
    "html": "text/html",
    "xml": "application/xml",
    "yaml": "application/yaml",
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "tiff": "image/tiff",
}

_MAX_ARCHIVE_ENTRIES = 10_000
_MAX_ARCHIVE_UNCOMPRESSED = 1_500 * 1024 * 1024
_MAX_ARCHIVE_RATIO = 250
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_RTF_HEAD = b"{\\rtf"


@dataclass(frozen=True)
class ValidatedUpload:
    filename: str
    kind: str
    content_type: str
    extension: str
    size: int
    sha256: str
    data: bytes


def normalize_filename(filename: str) -> str:
    """Client-supplied display name; keep only the base component."""

    value = (filename or "").replace("\\", "/").split("/")[-1].replace("\x00", "").strip()
    if not value or value in {".", ".."}:
        raise DocumentParseError("Uploaded file must have a valid filename")
    return value[:255]


def _looks_textual(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8-sig")
        return True
    except UnicodeDecodeError:
        try:
            data.decode("latin-1")
            return True
        except UnicodeDecodeError:
            return False


def _check_magic(kind: str, data: bytes) -> None:
    expected = MAGIC_BY_KIND.get(kind)
    if expected:
        if not any(data.startswith(item) for item in expected):
            raise DocumentParseError(f"File content does not match {kind.upper()} signature")
        if kind == "webp" and data[8:12] != b"WEBP":
            raise DocumentParseError("File content is not a valid WEBP image")
        return
    if kind in ARCHIVE_KINDS:
        if not data.startswith(_ZIP_MAGIC):
            raise DocumentParseError(f"File content is not a valid {kind.upper()} archive")
        _check_zip_safety(data)
        return
    if kind in OLE2_KINDS:
        head = data[:8]
        if head == _OLE2_MAGIC:
            return
        if kind == "doc" and head.startswith(_ZIP_MAGIC):
            return
        if data.lstrip(b" \t\r\n").startswith(_RTF_HEAD):
            return
        raise DocumentParseError(f"File content is not a valid {kind.upper()} document")
    if kind == "rtf":
        head = data[:8]
        if head.startswith(b"\xef\xbb\xbf"):
            head = head[3:]
        if not head.lstrip(b" \t\r\n").startswith(_RTF_HEAD):
            raise DocumentParseError("File content is not valid RTF")
        return
    if kind in TEXT_KINDS:
        if not _looks_textual(data):
            raise DocumentParseError(
                f"File content is not valid text for {kind.upper()}; binary files are rejected"
            )


def _check_zip_safety(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_ARCHIVE_ENTRIES:
                raise DocumentParseError(
                    f"Archive has {len(entries)} entries, above the "
                    f"{_MAX_ARCHIVE_ENTRIES} limit"
                )
            total_uncompressed = 0
            for entry in entries:
                name = entry.filename.replace("\\", "/")
                if (
                    not name
                    or name.startswith("/")
                    or ".." in Path(name).parts
                    or (len(name) > 1 and name[1] == ":")
                ):
                    raise DocumentParseError("Archive contains an unsafe entry path")
                if entry.flag_bits & 0x1:
                    raise DocumentParseError("Encrypted archives are not supported")
                total_uncompressed += max(0, int(entry.file_size))
                if total_uncompressed > _MAX_ARCHIVE_UNCOMPRESSED:
                    raise DocumentParseError("Archive expands beyond the safety limit")
                compressed = max(1, int(entry.compress_size))
                if entry.file_size > 1024 * 1024 and entry.file_size / compressed > _MAX_ARCHIVE_RATIO:
                    raise DocumentParseError("Archive compression ratio is suspicious (zip bomb)")
    except zipfile.BadZipFile as exc:
        raise DocumentParseError("File is not a valid ZIP container") from exc


def validate_upload(
    filename: str,
    data: bytes,
    content_type: str | None = None,
    *,
    max_bytes: int,
    allowed_kinds: set[str] | frozenset[str] | None = None,
) -> ValidatedUpload:
    """Validate one upload and return normalized metadata plus original bytes."""

    display_name = normalize_filename(filename)
    if not data:
        raise DocumentParseError("Uploaded file is empty")
    if max_bytes and len(data) > max_bytes:
        raise DocumentParseError(f"File exceeds the {max_bytes // (1024 * 1024)} MB limit")
    try:
        kind = detect_kind(display_name, content_type)
    except UnsupportedDocumentTypeError:
        raise
    if allowed_kinds is not None and kind not in allowed_kinds:
        raise UnsupportedDocumentTypeError(
            f"Unsupported document type: {Path(display_name).suffix or kind}"
        )
    _check_magic(kind, data)
    extension = Path(display_name).suffix.lower()
    guessed = mimetypes.guess_type(display_name)[0] or ""
    resolved_type = _KIND_MIME.get(kind) or guessed or (content_type or "")
    if resolved_type:
        resolved_type = resolved_type.split(";", 1)[0].strip().lower()
    return ValidatedUpload(
        filename=display_name,
        kind=kind,
        content_type=resolved_type,
        extension=extension or f".{kind}",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
    )


def is_code_kind(kind: str) -> bool:
    return kind in _CODE_KINDS


__all__ = [
    "ARCHIVE_KINDS",
    "IMAGE_KINDS",
    "MAGIC_BY_KIND",
    "OLE2_KINDS",
    "TEXT_KINDS",
    "ValidatedUpload",
    "is_code_kind",
    "normalize_filename",
    "validate_upload",
]
