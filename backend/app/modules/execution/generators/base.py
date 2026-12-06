"""Artifact generation primitives and per-format content validation.

The model never supplies code: content is data, validated against the schema of
the requested format, then rendered by a platform-owned generator.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

MAX_TEXT_CHARS = 1_000_000
MAX_SECTIONS = 200
MAX_ROWS = 20_000
MAX_COLUMNS = 200
MAX_CELL_CHARS = 20_000
MAX_SHEETS = 20
MAX_IMAGE_BYTES = 4 * 1024 * 1024

FORMAT_MIME_TYPES: dict[str, str] = {
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json; charset=utf-8",
}

FORMAT_EXTENSIONS: dict[str, str] = {
    "md": ".md",
    "html": ".html",
    "docx": ".docx",
    "pdf": ".pdf",
    "xlsx": ".xlsx",
    "csv": ".csv",
    "json": ".json",
}

_IMAGE = {
    "type": "object",
    "properties": {
        "data": {"type": "string", "minLength": 1, "maxLength": 6_000_000},
        "mime": {"type": "string", "enum": ["image/png", "image/jpeg"]},
        "width_inches": {"type": "number", "minimum": 0.5, "maximum": 7.0},
        "caption": {"type": "string", "maxLength": 500},
    },
    "required": ["data"],
    "additionalProperties": False,
}

_TABLE = {
    "type": "object",
    "properties": {
        "headers": {
            "type": "array",
            "maxItems": MAX_COLUMNS,
            "items": {"type": "string", "maxLength": 500},
        },
        "rows": {
            "type": "array",
            "maxItems": MAX_ROWS,
            "items": {
                "type": "array",
                "maxItems": MAX_COLUMNS,
                "items": {"type": ["string", "number", "boolean", "null"]},
            },
        },
    },
    "required": ["headers", "rows"],
    "additionalProperties": False,
}

_CHART = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["bar", "line"]},
        "title": {"type": "string", "maxLength": 500},
        "labels": {
            "type": "array",
            "minItems": 1,
            "maxItems": 50,
            "items": {"type": "string", "maxLength": 200},
        },
        "values": {
            "type": "array",
            "minItems": 1,
            "maxItems": 50,
            "items": {"type": "number"},
        },
        "width_inches": {"type": "number", "minimum": 2, "maximum": 9},
        "height_inches": {"type": "number", "minimum": 1.5, "maximum": 6},
        "caption": {"type": "string", "maxLength": 500},
    },
    "required": ["labels", "values"],
    "additionalProperties": False,
}

_DOCUMENT_SECTION = {
    "type": "object",
    "properties": {
        "heading": {"type": "string", "maxLength": 500},
        "body": {"type": "string", "maxLength": MAX_TEXT_CHARS},
        "bullets": {
            "type": "array",
            "maxItems": 500,
            "items": {"type": "string", "maxLength": MAX_CELL_CHARS},
        },
        "table": _TABLE,
        "image": _IMAGE,
        "chart": _CHART,
    },
    "additionalProperties": False,
}

_DOCUMENT = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 500},
        "subtitle": {"type": "string", "maxLength": 1000},
        "author": {"type": "string", "maxLength": 200},
        "sections": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_SECTIONS,
            "items": _DOCUMENT_SECTION,
        },
        "footer": {"type": "string", "maxLength": 1000},
    },
    "required": ["title", "sections"],
    "additionalProperties": False,
}

_CELL = {
    "oneOf": [
        {"type": "string", "maxLength": MAX_CELL_CHARS},
        {"type": "number"},
        {"type": "boolean"},
        {"type": "null"},
        {
            "type": "object",
            "properties": {
                "value": {"type": ["string", "number", "boolean", "null"]},
                "type": {"type": "string", "enum": ["text", "number", "boolean", "formula"]},
                "bold": {"type": "boolean"},
                "italic": {"type": "boolean"},
                "number_format": {"type": "string", "maxLength": 64},
                "fill": {
                    "type": "string",
                    "pattern": "^[0-9A-Fa-f]{6}$",
                },
            },
            "required": ["value"],
            "additionalProperties": False,
        },
    ]
}

_SHEET = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 31},
        "columns": {
            "type": "array",
            "maxItems": MAX_COLUMNS,
            "items": {
                "type": "object",
                "properties": {
                    "header": {"type": "string", "maxLength": 500},
                    "width": {"type": "number", "minimum": 4, "maximum": 120},
                },
                "additionalProperties": False,
            },
        },
        "rows": {
            "type": "array",
            "maxItems": MAX_ROWS,
            "items": {"type": "array", "maxItems": MAX_COLUMNS, "items": _CELL},
        },
        "freeze_header": {"type": "boolean"},
    },
    "required": ["name", "rows"],
    "additionalProperties": False,
}

_XLSX = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "maxLength": 200},
        "sheets": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_SHEETS,
            "items": _SHEET,
        },
    },
    "required": ["sheets"],
    "additionalProperties": False,
}

CONTENT_SCHEMAS: dict[str, dict[str, Any]] = {
    "md": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "maxLength": MAX_TEXT_CHARS},
            "title": {"type": "string", "maxLength": 500},
        },
        "required": ["text"],
        "additionalProperties": False,
    },
    "html": {
        "type": "object",
        "properties": {
            "html": {"type": "string", "maxLength": MAX_TEXT_CHARS},
            "title": {"type": "string", "maxLength": 500},
        },
        "required": ["html"],
        "additionalProperties": False,
    },
    "docx": _DOCUMENT,
    "pdf": _DOCUMENT,
    "xlsx": _XLSX,
    "csv": _TABLE,
    "json": {
        "type": "object",
        "properties": {"value": {}},
        "required": ["value"],
        "additionalProperties": False,
    },
}


class ArtifactValidationError(ValueError):
    """Content does not match the schema for its requested format."""


@dataclass(frozen=True, slots=True)
class GeneratedArtifact:
    data: bytes
    mime_type: str
    extension: str


def validate_content(format: str, content: Any) -> dict[str, Any]:
    schema = CONTENT_SCHEMAS.get(format)
    if schema is None:
        raise ArtifactValidationError(f"Unsupported artifact format: {format}")
    if not isinstance(content, dict):
        raise ArtifactValidationError("content must be a JSON object")
    errors = sorted(
        Draft202012Validator(schema).iter_errors(content),
        key=lambda item: list(item.absolute_path),
    )
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "content"
        raise ArtifactValidationError(f"{location}: {first.message}")
    return content


def sanitize_filename(filename: str, format: str) -> str:
    """Keep a display name, never a path; enforce the format's extension."""

    raw = (filename or "").strip()
    if not raw:
        raw = f"artifact{FORMAT_EXTENSIONS[format]}"
    raw = raw.replace("\\", "/").split("/")[-1]
    raw = "".join(ch for ch in raw if ch >= " " and ch != "\x7f").strip()
    if len(raw) > 180:
        stem = raw.rsplit(".", 1)[0][:150]
        raw = f"{stem}{FORMAT_EXTENSIONS[format]}"
    expected = FORMAT_EXTENSIONS[format]
    if not raw.lower().endswith(expected):
        raw = f"{raw}{expected}"
    return raw
