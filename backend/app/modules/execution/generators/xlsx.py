from __future__ import annotations

import re
from io import BytesIO
from typing import Any

from app.modules.execution.generators.base import (
    FORMAT_MIME_TYPES,
    GeneratedArtifact,
    validate_content,
)

_FORMULA_CHARS = re.compile(r"^=[A-Za-z0-9_+\-*/^&<>(),:!%.$\s\"']+$")
_DANGEROUS_FORMULA = re.compile(
    r"\b(WEBSERVICE|HYPERLINK|RTD|DDE|EXEC|CMD|SHELL|CALL|REGISTER|"
    r"IMPORTXML|IMPORTHTML|IMPORTDATA|IMPORTFEED|IMAGE|STOCKHISTORY|"
    r"CUBEVALUE|CUBEMEMBER|CUBESET|CUBERANKEDMEMBER|INDIRECT)\b",
    re.IGNORECASE,
)


def _validate_formula(value: str) -> str:
    if not value.startswith("=") or not _FORMULA_CHARS.match(value):
        raise ValueError("formula contains unsupported characters")
    if "[" in value or "]" in value or "\\" in value:
        raise ValueError("external workbook references are not allowed")
    if _DANGEROUS_FORMULA.search(value):
        raise ValueError("formula uses a function that is disabled for generated workbooks")
    return value


def _sheet_name(raw: str, used: set[str]) -> str:
    name = re.sub(r"[\[\]:*?/\\]", "_", raw).strip()[:31] or "Sheet"
    candidate = name
    index = 2
    while candidate.lower() in used:
        suffix = f" ({index})"
        candidate = f"{name[: 31 - len(suffix)]}{suffix}"
        index += 1
    used.add(candidate.lower())
    return candidate


def _set_text(cell, value: str) -> None:
    cell.value = value
    # A text cell must never be reinterpreted as a formula by Excel.
    if value.startswith("="):
        cell.data_type = "s"


def _apply_cell(cell, raw: Any) -> None:
    from openpyxl.styles import Font, PatternFill

    if isinstance(raw, dict):
        value = raw.get("value")
        kind = str(raw.get("type") or "")
        bold = bool(raw.get("bold"))
        italic = bool(raw.get("italic"))
        fill = raw.get("fill")
        number_format = raw.get("number_format")
    else:
        value = raw
        kind = ""
        bold = italic = False
        fill = number_format = None

    if kind == "formula":
        if not isinstance(value, str):
            raise ValueError("formula cells must be strings")
        cell.value = _validate_formula(value)
    elif isinstance(value, str):
        _set_text(cell, value)
    else:
        cell.value = value

    if kind == "number" and (
        isinstance(value, bool) or not isinstance(value, (int, float))
    ):
        raise ValueError("number cells require a numeric value")
    if kind == "boolean" and not isinstance(value, bool):
        raise ValueError("boolean cells require true/false")
    if bold or italic:
        cell.font = Font(bold=bold, italic=italic)
    if isinstance(fill, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", fill):
        cell.fill = PatternFill(start_color=fill, end_color=fill, fill_type="solid")
    if isinstance(number_format, str) and number_format:
        cell.number_format = number_format


def generate_xlsx(content: dict[str, Any]) -> GeneratedArtifact:
    validate_content("xlsx", content)
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    first = workbook.active
    if first is not None:
        workbook.remove(first)
    used: set[str] = set()
    for sheet_data in content["sheets"]:
        sheet = workbook.create_sheet(_sheet_name(str(sheet_data["name"]), used))
        columns = list(sheet_data.get("columns") or [])
        if columns:
            headers = [str(column.get("header") or "") for column in columns]
            for index, header in enumerate(headers, start=1):
                _set_text(sheet.cell(row=1, column=index), header)
            for index, column in enumerate(columns, start=1):
                width = column.get("width")
                if isinstance(width, (int, float)):
                    sheet.column_dimensions[get_column_letter(index)].width = float(width)
                else:
                    header_length = len(headers[index - 1])
                    sheet.column_dimensions[get_column_letter(index)].width = min(
                        40, max(10, header_length * 1.6)
                    )
        row_index = 2 if columns else 1
        for row in sheet_data["rows"]:
            for column_index, raw in enumerate(row, start=1):
                _apply_cell(sheet.cell(row=row_index, column=column_index), raw)
            for column_index in range(1, len(row) + 1):
                if not columns:
                    cell = sheet.cell(row=row_index, column=column_index)
                    width = len(str(cell.value or "")) * 1.4 + 2
                    letter = get_column_letter(column_index)
                    current = sheet.column_dimensions[letter].width or 0
                    if width > current:
                        sheet.column_dimensions[letter].width = min(60, max(10, width))
            row_index += 1
        if sheet_data.get("freeze_header") and columns:
            sheet.freeze_panes = "A2"
    if not workbook.worksheets:
        workbook.create_sheet("Sheet")
    workbook.properties.title = str(content.get("title") or "")

    buffer = BytesIO()
    workbook.save(buffer)
    return GeneratedArtifact(
        data=buffer.getvalue(),
        mime_type=FORMAT_MIME_TYPES["xlsx"],
        extension=".xlsx",
    )
