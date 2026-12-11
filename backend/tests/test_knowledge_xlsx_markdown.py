"""XLSX to Markdown: one rectangle per worksheet."""

from __future__ import annotations

import io
import re

from openpyxl import Workbook

from app.modules.knowledge.parsers import parse_document

_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


def _workbook(sheets: dict[str, list[list[object]]]) -> bytes:
    workbook = Workbook()
    default = workbook.active
    for title, rows in sheets.items():
        sheet = workbook.create_sheet(title=title)
        for row in rows:
            sheet.append(row)
    workbook.remove(default)  # type: ignore[arg-type]
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _table_rows(text: str) -> list[list[str]]:
    """Split each Markdown row into cells on unescaped pipes."""

    rows: list[list[str]] = []
    for line in text.splitlines():
        assert line.startswith("| ") and line.endswith(" |"), line
        cells = [
            cell.strip() for cell in _UNESCAPED_PIPE.split(line)[1:-1]
        ]
        rows.append(cells)
    return rows


def _assert_rectangular(text: str, width: int) -> list[list[str]]:
    lines = text.splitlines()
    assert lines, "expected a Markdown table"
    # Escaped pipes live inside a cell; structural separators must stay equal.
    assert all(
        len(_UNESCAPED_PIPE.findall(line)) == width + 1 for line in lines
    ), lines
    rows = _table_rows(text)
    assert {len(row) for row in rows} == {width}
    assert rows[1] == ["---"] * width
    return rows


def test_irregular_rows_are_padded_and_pipes_escaped() -> None:
    data = _workbook(
        {
            "Ledger": [
                ["account", "amount", "note"],
                ["cash | bank", 100],
                [None, None, None],
                ["total", 100, "two\nlines", "extra"],
            ]
        }
    )
    parsed = parse_document("ledger.xlsx", data)

    rows = _assert_rectangular(parsed.text, width=4)
    assert rows[0] == ["account", "amount", "note", ""]
    # A literal pipe stays inside one cell; the row keeps the table shape.
    assert rows[2] == ["cash \\| bank", "100", "", ""]
    assert rows[3] == ["total", "100", "two lines", "extra"]
    assert parsed.metadata["sheets"] == ["Ledger"]


def test_multiple_sheets_each_get_their_own_rectangle() -> None:
    data = _workbook(
        {
            "First": [["a"], ["1"], ["2"]],
            "Empty": [],
            "Second": [["x", "y"], ["3"]],
        }
    )
    parsed = parse_document("multi.xlsx", data)

    assert parsed.metadata["sheets"] == ["First", "Empty", "Second"]
    assert [section.metadata["sheet"] for section in parsed.sections] == [
        "First",
        "Second",
    ]
    first, second = (section.text for section in parsed.sections)
    _assert_rectangular(first, width=1)
    _assert_rectangular(second, width=2)
    assert first.splitlines()[0] == "| a |"
    assert second.splitlines()[0] == "| x | y |"


def test_single_row_sheet_keeps_header_and_separator() -> None:
    parsed = parse_document("single.xlsx", _workbook({"Only": [["head", "tail"]]}))

    rows = _assert_rectangular(parsed.text, width=2)
    assert rows == [["head", "tail"], ["---", "---"]]


def test_empty_workbook_produces_no_sections() -> None:
    parsed = parse_document("empty.xlsx", _workbook({"Blank": []}))

    assert parsed.text == ""
    assert parsed.sections == []
    assert parsed.metadata["sheets"] == ["Blank"]


def test_escaped_backslash_is_preserved() -> None:
    data = _workbook({"Paths": [["path"], ["C:\\temp\\a|b"]]})
    rows = _assert_rectangular(parse_document("paths.xlsx", data).text, width=1)
    assert rows[2] == ["C:\\\\temp\\\\a\\|b"]
