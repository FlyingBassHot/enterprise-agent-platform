"""Platform-owned artifact generators (no model-supplied code execution)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.modules.execution.generators.base import (
    CONTENT_SCHEMAS,
    FORMAT_EXTENSIONS,
    FORMAT_MIME_TYPES,
    ArtifactValidationError,
    GeneratedArtifact,
    sanitize_filename,
    validate_content,
)
from app.modules.execution.generators.docx import generate_docx
from app.modules.execution.generators.pdf import generate_pdf
from app.modules.execution.generators.text import (
    generate_csv,
    generate_html,
    generate_json,
    generate_markdown,
)
from app.modules.execution.generators.xlsx import generate_xlsx

SUPPORTED_FORMATS = ("md", "html", "docx", "pdf", "xlsx", "csv", "json")

_GENERATORS: dict[str, Callable[[dict[str, Any]], GeneratedArtifact]] = {
    "md": generate_markdown,
    "html": generate_html,
    "docx": generate_docx,
    "pdf": generate_pdf,
    "xlsx": generate_xlsx,
    "csv": generate_csv,
    "json": generate_json,
}


def generate_artifact(format: str, content: Any) -> GeneratedArtifact:
    generator = _GENERATORS.get(format)
    if generator is None:
        raise ArtifactValidationError(f"Unsupported artifact format: {format}")
    return generator(validate_content(format, content))


__all__ = [
    "CONTENT_SCHEMAS",
    "FORMAT_EXTENSIONS",
    "FORMAT_MIME_TYPES",
    "SUPPORTED_FORMATS",
    "ArtifactValidationError",
    "GeneratedArtifact",
    "generate_artifact",
    "sanitize_filename",
    "validate_content",
]
