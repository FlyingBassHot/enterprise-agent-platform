"""Platform-owned chart rendering for document artifacts.

The model submits labels and numeric values only; this module draws the chart
with Pillow. No model-supplied code, HTML or JavaScript is executed.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from app.modules.execution.generators.base import ArtifactValidationError

_FONT_PATH = Path(__file__).with_name("fonts") / "wqy-microhei.ttc"
_BG = "#FFFFFF"
_AXIS = "#9AA7B8"
_GRID = "#E8EDF3"
_TEXT = "#263244"
_BARS = ("#2F6BFF", "#5B8DEF", "#8FB2FF", "#B7CCFF")


def _font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(str(_FONT_PATH), size)
    except OSError:
        return ImageFont.load_default()


def _short(text: str, limit: int = 18) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def render_chart_png(chart: dict[str, Any]) -> bytes:
    from PIL import Image, ImageDraw

    labels = [str(item) for item in chart.get("labels") or []]
    values = [float(item) for item in chart.get("values") or []]
    if not labels or len(labels) != len(values):
        raise ArtifactValidationError("chart labels and values must have the same non-zero length")
    if len(labels) > 50:
        raise ArtifactValidationError("chart supports at most 50 data points")
    width = max(480, min(1800, int(float(chart.get("width_inches") or 7) * 120)))
    height = max(260, min(1200, int(float(chart.get("height_inches") or 3.6) * 120)))
    image = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(image)
    title_font = _font(max(16, width // 40))
    label_font = _font(max(11, width // 70))
    title = str(chart.get("title") or "").strip()
    top = 56 if title else 28
    left, right, bottom = 62, 24, 52
    plot_w = width - left - right
    plot_h = height - top - bottom
    if title:
        draw.text((left, 18), title, fill=_TEXT, font=title_font)
    min_value = min(0.0, min(values))
    max_value = max(0.0, max(values))
    if max_value == min_value:
        max_value = min_value + 1.0
    span = max_value - min_value
    zero_y = top + plot_h * (max_value / span)
    # Grid + value axis.
    for step in range(5):
        y = top + plot_h * step / 4
        draw.line((left, y, width - right, y), fill=_GRID, width=1)
        value = max_value - span * step / 4
        draw.text((4, y - 8), f"{value:g}", fill=_AXIS, font=label_font)
    draw.line((left, zero_y, width - right, zero_y), fill=_AXIS, width=2)
    kind = str(chart.get("kind") or "bar").lower()
    slot = plot_w / len(values)
    if kind == "line":
        points = []
        for index, value in enumerate(values):
            x = left + slot * (index + 0.5)
            y = top + plot_h * ((max_value - value) / span)
            points.append((x, y))
        if len(points) > 1:
            draw.line(points, fill=_BARS[0], width=max(3, width // 260))
        for x, y in points:
            r = max(4, width // 180)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=_BARS[0])
    else:
        bar_w = max(6, slot * 0.58)
        for index, value in enumerate(values):
            x = left + slot * (index + 0.5)
            y = top + plot_h * ((max_value - value) / span)
            y1, y2 = sorted((y, zero_y))
            draw.rounded_rectangle(
                (x - bar_w / 2, y1, x + bar_w / 2, y2),
                radius=min(5, bar_w / 3),
                fill=_BARS[index % len(_BARS)],
            )
    # Labels: horizontal, truncated to keep the image readable.
    for index, label in enumerate(labels):
        x = left + slot * (index + 0.5)
        text = _short(label)
        bbox = draw.textbbox((0, 0), text, font=label_font)
        text_w = bbox[2] - bbox[0]
        draw.text((x - text_w / 2, height - bottom + 12), text, fill=_TEXT, font=label_font)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


__all__ = ["render_chart_png"]
