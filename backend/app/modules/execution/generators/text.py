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
