import datetime as dt
import json

import pytest

pytest.importorskip("numpy")

from data_sheet import exchange, fileio, storage
from data_sheet.styles import PLAIN, Style, formatted, from_excel, with_decimals
from data_sheet.workbook import (
    AddSheet, ChangeStyles, DeleteRows, InsertRows, MoveColumns, PutStyles, SetCells, Workbook,
)

BOLD = Style(bold=True)


def make():
    book = Workbook()
    sheet = book.active
    book.run(SetCells(sheet.id, 0, 0, [[1.5, "a"], [2.25, "b"], [3, None]]))
    return book, sheet


@pytest.mark.parametrize("value,code,text", [
    (1234.5, "", "1234.5"), (1234.5, "0.00", "1234.50"), (1234.5, "#,##0", "1,235"), (0.256, "0.0%", "25.6%"),
    (0.000123, "0.00E+00", "1.23E-04"), (dt.datetime(2026, 1, 2, 3, 4, 5), "yyyy/mm/dd", "2026/01/02"),
    (dt.datetime(2026, 1, 2), "0.00", "46024.00"), ("文字", "0.00", "文字"), (True, "0.00", "TRUE"), (None, "0.00", ""),
    (1.5, "?!0;;", "1.5"),
])
def test_formatted(value, code, text):
    assert formatted(value, code) == text


@pytest.mark.parametrize("code,value,step,expected", [
    ("", 1.25, 1, "0.000"), ("", 1.25, -1, "0.0"), ("", 3, -1, "0"), ("", 1.5e-20, 1, "0.00E+00"), ("0.0", 1, -1, "0"), ("#,##0", 1, 1, "#,##0.0"),
    ("0.0%", 1, 1, "0.00%"), ("0.00E+00", 1, -1, "0.0E+00"), ("yyyy/mm/dd", 1, 1, "yyyy/mm/dd"),
])
def test_decimals(code, value, step, expected):
    assert with_decimals(code, value, step) == expected


def test_excel_formats():
    assert [from_excel(c) for c in ("General", "0.00_);[Red](0.00)", "#,##0", "mm-dd-yy", "yyyy/m/d", "# ?/?")] == \
        ["", "0.00", "#,##0", "", "yyyy/m/d", ""]


def test_styles_follow_the_rows_and_columns_and_undo():
    book, sheet = make()
    revision = book.revision
    book.run(ChangeStyles(sheet.id, [(1, 0, 1, 0)], {"bold": True}))
    book.run(ChangeStyles(sheet.id, [(0, 0, None, 0)], {"format": "0.00"}))      # 列全体
    assert sheet.style(1, 0) == Style("0.00", True) and sheet.style(99, 0) == Style("0.00") and book.revision > revision
    book.run(InsertRows(sheet.id, 0, 2))
    assert sheet.style(3, 0).bold and not sheet.style(1, 0).bold
    book.run(DeleteRows(sheet.id, 3, 1))
    book.undo()
    assert sheet.style(3, 0).bold
    book.undo()
    book.run(MoveColumns(sheet.id, 0, 1, 2))
    assert sheet.style(1, 1).bold and sheet.style(1, 0) == PLAIN
    for _ in range(3):
        book.undo()
    assert not sheet.has_styles()
    book.run(PutStyles(sheet.id, 0, 0, [[BOLD, PLAIN], [PLAIN, BOLD]]))
    assert sheet.style_block(range(2), range(2)) == [[BOLD, PLAIN], [PLAIN, BOLD]]


def test_styles_are_saved():
    book, sheet = make()
    red = Style("0.0", False, "#ff0000", "#ffff00")
    book.run(ChangeStyles(sheet.id, [(0, 1, None, 1)], {"bold": True}))
    book.run(PutStyles(sheet.id, 0, 0, [[red], [PLAIN], [red]]))
    data = json.loads(json.dumps(storage.to_data(book)))
    assert data["format"] == 1 and data["sheets"][0]["columns"][0]["style"] == [0, [[1, [0, 1, 2, 1]]]]
    loaded = storage.from_data(data).active
    assert [loaded.style(r, 0) for r in range(3)] == [red, PLAIN, red] and loaded.style(50, 1).bold


def test_styles_go_through_xlsx(tmp_path):
    book, sheet = make()
    styles = [[Style("0.000", True), Style("", False, "#c00000", "#ffeb9c")], [Style("0.0%"), PLAIN]]
    book.run(PutStyles(sheet.id, 0, 0, styles))
    book.run(SetCells(sheet.id, 2, 0, [[book.read_formula("=A1*2", 2, 0)]]))
    book.run(ChangeStyles(sheet.id, [(2, 0, 2, 0)], {"format": "0.00"}))
    path = str(tmp_path / "s.xlsx")
    fileio.write_xlsx(path, exchange.tables_to_write(book, [(sheet, (0, 2), [0, 1])], False, True))
    tables = fileio.read_file(path)
    other = Workbook()
    opened = other.create_sheet("s", tables[0].rows)
    exchange.attach_formulas(other, tables, [opened])
    other.run(AddSheet(opened))
    assert opened.style_block(range(2), range(2)) == styles
    assert opened.style(2, 0).format == "0.00" and opened.cell(2, 0) == 3
