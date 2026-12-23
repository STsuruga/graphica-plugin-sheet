import datetime as dt

import pytest

pytest.importorskip("numpy")

from data_sheet import arrange
from data_sheet.values import CellError
from data_sheet.workbook import ChangeStyles, SetCells, SortRows, Workbook


def make(rows):
    book = Workbook()
    sheet = book.active
    book.run(SetCells(sheet.id, 0, 0, rows))
    return book, sheet


def column(sheet, col, count):
    return [sheet.cell(r, col) for r in range(count)]


def test_region_and_heading():
    _book, sheet = make([["x", "y", None, None], [1, None, None, 9], [2, 5, None, None], [None] * 4, [7, 7, 7, None]])
    assert arrange.region_around(sheet, 1, 1) == (0, 0, 2, 1) and arrange.has_heading(sheet, (0, 0, 2, 1))
    assert arrange.region_around(sheet, 4, 2) == (4, 0, 4, 2) and not arrange.has_heading(sheet, (1, 0, 2, 1))
    assert arrange.region_around(sheet, 20, 20) == (20, 20, 20, 20)


def test_order_of_kinds():
    day = dt.datetime(1900, 3, 1)
    values = ["b", None, True, 100, CellError("#N/A"), "A", day, False, -1]
    _book, sheet = make([[v] for v in values])
    assert [values[r] for r in arrange.sorted_rows(sheet, 0, 8, [(0, False)])] == \
        [-1, day, 100, "A", "b", False, True, "#N/A", None]
    assert [values[r] for r in arrange.sorted_rows(sheet, 0, 8, [(0, True)])] == \
        ["#N/A", True, False, "b", "A", 100, day, -1, None]


def test_sorting_whole_rows_moves_ids_formulas_and_styles():
    book, sheet = make([[3, "c"], [1, "a"], [2, "b"], [1, "z"]])
    formula = book.read_formula("=A1*10", 0, 2)
    book.run(SetCells(sheet.id, 0, 2, [[formula]] * 4))
    book.run(ChangeStyles(sheet.id, [(0, 0, 0, 0)], {"bold": True}))
    command = arrange.sort_command(sheet, (0, 0, 3, 2), [(0, False), (1, True)])
    assert isinstance(command, SortRows)
    book.run(command)
    assert column(sheet, 1, 4) == ["z", "a", "b", "c"] and column(sheet, 2, 4) == [10, 10, 20, 30]
    assert sheet.row_ids[:4] == [3, 1, 2, 0] and sheet.style(3, 0).bold and not sheet.style(0, 0).bold
    assert book.text_of(sheet.formula(3, 2), 3, 2) == "=A4*10"
    assert arrange.sort_command(sheet, (0, 0, 3, 2), [(0, False), (1, True)]) is None
    book.undo()
    assert column(sheet, 1, 4) == ["c", "a", "b", "z"] and sheet.row_ids[:4] == [0, 1, 2, 3] and sheet.style(0, 0).bold


def test_sorting_a_part_leaves_the_other_columns():
    book, sheet = make([[3, "c", None, 1], [1, "a", None, 2], [2, "b", None, 3]])
    book.run(ChangeStyles(sheet.id, [(0, 0, 0, 0)], {"bold": True}))
    book.run(arrange.sort_command(sheet, (0, 0, 2, 1), [(0, True)]))
    assert (column(sheet, 0, 3), column(sheet, 1, 3), column(sheet, 3, 3)) == ([3, 2, 1], ["c", "b", "a"], [1, 2, 3])
    book.run(arrange.sort_command(sheet, (0, 0, 2, 1), [(0, False)]))
    assert column(sheet, 0, 3) == [1, 2, 3] and sheet.style(2, 0).bold and sheet.row_ids[:3] == [0, 1, 2]
    book.undo()
    assert column(sheet, 0, 3) == [3, 2, 1] and sheet.style(0, 0).bold


def test_find():
    book, sheet = make([["Sample 1", 0.25], ["sample", 125], [None, True]])
    book.run(SetCells(sheet.id, 2, 0, [[book.read_formula("=SUM(B1:B2)", 2, 0)]]))

    def text(row, col):
        formula = sheet.formula(row, col)
        return book.text_of(formula, row, col) if formula else str(sheet.cell(row, col))

    assert arrange.find_all(sheet, text, "sample") == [(0, 0), (1, 0)]
    assert arrange.find_all(sheet, text, "sample", case=True) == [(1, 0)]
    assert arrange.find_all(sheet, text, "sample", whole=True) == [(1, 0)]
    assert arrange.find_all(sheet, text, "25") == [(0, 1), (1, 1), (2, 0)]
    assert arrange.find_all(sheet, text, "b1:") == [(2, 0)] and arrange.find_all(sheet, text, "") == []


def test_texts_are_sorted_like_excel():
    values = ["B12", "B-12", "B-2", "é", "f", "e", "い", "ア", "あ", "２", "1", "_x", "a"]
    _book, sheet = make([[v] for v in values])
    assert [values[r] for r in arrange.sorted_rows(sheet, 0, len(values) - 1, [(0, False)])] == \
        ["_x", "1", "２", "a", "B-12", "B12", "B-2", "e", "é", "f", "あ", "ア", "い"]
