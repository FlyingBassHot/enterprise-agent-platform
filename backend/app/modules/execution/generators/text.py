from __future__ import annotations

from typing import Any

from app.modules.execution.generators.base import (
    FORMAT_MIME_TYPES,
    GeneratedArtifact,
    validate_content,
)


def generate_markdown(content: dict[str, Any]) -> GeneratedArtifact:
    validate_content("md", content)
    text = str(content["text"]).replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return GeneratedArtifact(
        data=text.encode("utf-8"),
        mime_type=FORMAT_MIME_TYPES["md"],
        extension=".md",
    )


def generate_html(content: dict[str, Any]) -> GeneratedArtifact:
    validate_content("html", content)
    html = str(content["html"]).replace("\r\n", "\n").replace("\r", "\n")
    return GeneratedArtifact(
        data=html.encode("utf-8"),
        mime_type=FORMAT_MIME_TYPES["html"],
        extension=".html",
    )


def generate_csv(content: dict[str, Any]) -> GeneratedArtifact:
    import csv
    import io

    validate_content("csv", content)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    if content["headers"]:
        writer.writerow([_csv_value(item) for item in content["headers"]])
    for row in content["rows"]:
        writer.writerow([_csv_value(item) for item in row])
    return GeneratedArtifact(
        data=buffer.getvalue().encode("utf-8"),
        mime_type=FORMAT_MIME_TYPES["csv"],
        extension=".csv",
    )


def generate_json(content: dict[str, Any]) -> GeneratedArtifact:
    import json

    validate_content("json", content)
    text = json.dumps(content["value"], ensure_ascii=False, indent=2, default=str)
    return GeneratedArtifact(
        data=(text + "\n").encode("utf-8"),
        mime_type=FORMAT_MIME_TYPES["json"],
        extension=".json",
    )


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
