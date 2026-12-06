from __future__ import annotations

import base64
import binascii
from io import BytesIO
from typing import Any

from app.modules.execution.generators.base import (
    FORMAT_MIME_TYPES,
    MAX_IMAGE_BYTES,
    GeneratedArtifact,
    validate_content,
)

_CJK_FONT = "Noto Sans CJK SC"
FALLBACK_FONTS = ("Microsoft YaHei", "SimSun", "Noto Sans CJK SC")


def _set_east_asian_font(style, name: str) -> None:
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rFonts")
    if fonts is None:
        from docx.oxml import OxmlElement

        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    fonts.set(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia",
        name,
    )


def _decode_image(raw: str) -> tuple[bytes, str]:
    value = raw.strip()
    if value.startswith("data:"):
        header, _, value = value.partition(",")
        if ";base64" not in header:
            raise ValueError("image data URI must be base64 encoded")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("image.data is not valid base64") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image exceeds the 4 MB limit")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "image/jpeg"
    raise ValueError("only PNG and JPEG images are supported")


def generate_docx(content: dict[str, Any]) -> GeneratedArtifact:
    validate_content("docx", content)
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt

    doc = Document()
    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = _CJK_FONT
    normal.font.size = Pt(10.5)
    _set_east_asian_font(normal, _CJK_FONT)
    for name in ("Heading 1", "Heading 2", "Title"):
        try:
            _set_east_asian_font(styles[name], _CJK_FONT)
        except KeyError:
            continue

    title = str(content["title"]).strip()
    doc.add_heading(title, 0)
    subtitle = str(content.get("subtitle") or "").strip()
    if subtitle:
        paragraph = doc.add_paragraph(subtitle)
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in paragraph.runs:
            run.italic = True

    for section in content["sections"]:
        heading = str(section.get("heading") or "").strip()
        if heading:
            doc.add_heading(heading, level=1)
        body = str(section.get("body") or "")
        for chunk in body.replace("\r\n", "\n").split("\n\n"):
            if chunk.strip():
                doc.add_paragraph(chunk.strip())
        for bullet in section.get("bullets") or []:
            doc.add_paragraph(str(bullet), style="List Bullet")
        table = section.get("table")
        if table:
            headers = [str(item) for item in table["headers"]]
            rows = table["rows"]
            width = max(len(headers), max((len(row) for row in rows), default=0), 1)
            grid = doc.add_table(rows=1 + len(rows), cols=width)
            grid.style = "Table Grid"
            for column in range(width):
                cell = grid.rows[0].cells[column]
                cell.text = headers[column] if column < len(headers) else ""
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            for row_index, row in enumerate(rows, start=1):
                for column in range(width):
                    value = row[column] if column < len(row) else ""
                    grid.rows[row_index].cells[column].text = "" if value is None else str(value)
        chart = section.get("chart")
        if chart:
            from app.modules.execution.generators.charts import render_chart_png

            chart_bytes = render_chart_png(chart)
            chart_width = Inches(float(chart.get("width_inches") or 7))
            page = doc.sections[0]
            if page.page_width and page.left_margin is not None and page.right_margin is not None:
                chart_width = min(
                    chart_width, page.page_width - page.left_margin - page.right_margin
                )
            doc.add_picture(BytesIO(chart_bytes), width=chart_width)
            caption = str(chart.get("caption") or chart.get("title") or "").strip()
            if caption:
                paragraph = doc.add_paragraph(caption)
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in paragraph.runs:
                    run.italic = True
        image = section.get("image")
        if image:
            data, _ = _decode_image(str(image["data"]))
            width = Inches(float(image.get("width_inches") or 5.5))
            page = doc.sections[0]
            if page.page_width and page.left_margin is not None and page.right_margin is not None:
                available_width = page.page_width - page.left_margin - page.right_margin
                width = min(width, available_width)
            if page.page_height and page.top_margin is not None and page.bottom_margin is not None:
                from PIL import Image as PILImage

                with PILImage.open(BytesIO(data)) as probe:
                    pixel_width, pixel_height = probe.size
                height = int(width * (pixel_height / pixel_width))
                available_height = (
                    page.page_height - page.top_margin - page.bottom_margin
                )
                if height > available_height:
                    width = int(available_height * (pixel_width / pixel_height))
            doc.add_picture(BytesIO(data), width=width)
            caption = str(image.get("caption") or "").strip()
            if caption:
                paragraph = doc.add_paragraph(caption)
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in paragraph.runs:
                    run.italic = True

    footer = str(content.get("footer") or "").strip()
    if footer:
        doc.add_paragraph(footer)

    doc.core_properties.title = title
    author = str(content.get("author") or "").strip()
    if author:
        doc.core_properties.author = author
    buffer = BytesIO()
    doc.save(buffer)
    return GeneratedArtifact(
        data=buffer.getvalue(),
        mime_type=FORMAT_MIME_TYPES["docx"],
        extension=".docx",
    )
