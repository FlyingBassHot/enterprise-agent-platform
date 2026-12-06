from __future__ import annotations

import base64
import binascii
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from app.core.config import get_settings
from app.modules.execution.generators.base import (
    FORMAT_MIME_TYPES,
    MAX_IMAGE_BYTES,
    GeneratedArtifact,
    validate_content,
)

_FONT_CANDIDATES = (
    "package:fonts/wqy-microhei.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
)
_REGISTERED_FONT = ""
_TTFONT_NAME = ""


def _register_font() -> str:
    """Register one CJK-capable font; fall back to the CID font offline."""

    global _REGISTERED_FONT, _TTFONT_NAME
    if _REGISTERED_FONT:
        return _REGISTERED_FONT
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    candidates: list[Path] = []
    configured = get_settings().artifact_pdf_font_path.strip()
    if configured:
        candidates.append(Path(configured))
    for item in _FONT_CANDIDATES:
        if item.startswith("package:"):
            candidates.append(Path(__file__).with_name("fonts") / item.split("/", 1)[1])
        else:
            candidates.append(Path(item))
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            try:
                font = TTFont(_TTFONT_NAME or "ArtifactCJK", str(candidate), subfontIndex=0)
            except TypeError:
                font = TTFont(_TTFONT_NAME or "ArtifactCJK", str(candidate))
            pdfmetrics.registerFont(font)
            _REGISTERED_FONT = font.fontName
            _TTFONT_NAME = font.fontName
            return _REGISTERED_FONT
        except Exception:  # noqa: BLE001 - try the next candidate, then CID
            continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    _REGISTERED_FONT = "STSong-Light"
    return _REGISTERED_FONT


def _decode_image(raw: str) -> bytes:
    value = raw.strip()
    if value.startswith("data:"):
        _, _, value = value.partition(",")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("image.data is not valid base64") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image exceeds the 4 MB limit")
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
        raise ValueError("only PNG and JPEG images are supported")
    return data


def generate_pdf(content: dict[str, Any]) -> GeneratedArtifact:
    validate_content("pdf", content)
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Image,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    font = _register_font()
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="ArtifactTitle",
            parent=styles["Title"],
            fontName=font,
            fontSize=20,
            leading=26,
            spaceAfter=14,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ArtifactHeading",
            parent=styles["Heading1"],
            fontName=font,
            fontSize=14,
            leading=20,
            spaceBefore=14,
            spaceAfter=8,
        )
    )
    body_style = ParagraphStyle(
        "ArtifactBody",
        parent=styles["BodyText"],
        fontName=font,
        fontSize=10.5,
        leading=17,
        wordWrap="CJK",
        spaceAfter=6,
    )
    caption_style = ParagraphStyle(
        "ArtifactCaption",
        parent=body_style,
        fontSize=9,
        leading=13,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#666666"),
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title=str(content["title"]),
        author=str(content.get("author") or ""),
    )
    usable_width = A4[0] - 4 * cm - 12
    usable_height = A4[1] - 4 * cm - 12
    story: list[Any] = [Paragraph(escape(str(content["title"])), styles["ArtifactTitle"])]
    subtitle = str(content.get("subtitle") or "").strip()
    if subtitle:
        story.append(Paragraph(escape(subtitle), caption_style))
        story.append(Spacer(1, 10))

    def paragraph(text: str) -> Paragraph:
        escaped = escape(text).replace("\n", "<br/>")
        return Paragraph(escaped, body_style)

    for section in content["sections"]:
        heading = str(section.get("heading") or "").strip()
        if heading:
            story.append(Paragraph(escape(heading), styles["ArtifactHeading"]))
        body = str(section.get("body") or "")
        for chunk in body.replace("\r\n", "\n").split("\n\n"):
            if chunk.strip():
                story.append(paragraph(chunk.strip()))
        for bullet in section.get("bullets") or []:
            story.append(Paragraph(escape(str(bullet)), body_style, bulletText="•"))
        table = section.get("table")
        if table:
            headers = [str(item) for item in table["headers"]]
            rows = table["rows"]
            width = max(len(headers), max((len(row) for row in rows), default=0), 1)
            table_data: list[list[Any]] = [
                [Paragraph(escape(headers[index]), body_style) if index < len(headers) else "" for index in range(width)]
            ]
            for row in rows:
                table_data.append(
                    [
                        paragraph("" if row[index] is None else str(row[index]))
                        if index < len(row)
                        else ""
                        for index in range(width)
                    ]
                )
            grid = Table(
                table_data,
                colWidths=[usable_width / width] * width,
                repeatRows=1,
                splitInRow=1,
            )
            grid.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF2F7")),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B8C2CC")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 5),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.extend([Spacer(1, 6), grid, Spacer(1, 8)])
        chart = section.get("chart")
        if chart:
            from app.modules.execution.generators.charts import render_chart_png

            chart_bytes = render_chart_png(chart)
            from PIL import Image as PILImage

            with PILImage.open(BytesIO(chart_bytes)) as probe:
                pixel_width, pixel_height = probe.size
            target_width = min(
                usable_width, float(chart.get("width_inches") or 7) * 72
            )
            target_height = target_width * (pixel_height / pixel_width)
            if target_height > usable_height:
                scale = usable_height / target_height
                target_width *= scale
                target_height = usable_height
            story.append(
                Image(BytesIO(chart_bytes), width=target_width, height=target_height)
            )
            caption = str(chart.get("caption") or chart.get("title") or "").strip()
            if caption:
                story.append(Paragraph(escape(caption), caption_style))
            story.append(Spacer(1, 6))
        image = section.get("image")
        if image:
            image_bytes = _decode_image(str(image["data"]))
            from PIL import Image as PILImage

            with PILImage.open(BytesIO(image_bytes)) as probe:
                pixel_width, pixel_height = probe.size
            target_width = min(
                usable_width,
                float(image.get("width_inches") or 5.5) * 72,
            )
            target_height = target_width * (pixel_height / pixel_width)
            if target_height > usable_height:
                # A single Image flowable cannot paginate; scale it down to fit.
                scale = usable_height / target_height
                target_width *= scale
                target_height = usable_height
            story.append(Image(BytesIO(image_bytes), width=target_width, height=target_height))
            caption = str(image.get("caption") or "").strip()
            if caption:
                story.append(Paragraph(escape(caption), caption_style))
            story.append(Spacer(1, 6))

    footer = str(content.get("footer") or "").strip()
    if footer:
        story.append(Spacer(1, 12))
        story.append(Paragraph(escape(footer), caption_style))
    doc.build(story)
    return GeneratedArtifact(
        data=buffer.getvalue(),
        mime_type=FORMAT_MIME_TYPES["pdf"],
        extension=".pdf",
    )
