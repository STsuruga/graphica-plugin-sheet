import datetime as dt
import math
import random

import pytest

pytest.importorskip("numpy")

from data_sheet.formula import FormulaSyntaxError, parse_formula
from data_sheet.values import CellError
from data_sheet.workbook import (
    AddSheet, DeleteColumns, DeleteRows, Group, InsertColumns, InsertRows, MoveColumns, RemoveSheet, RenameSheet,
    SetCells, Workbook,
)

D = dt.datetime


def make(rows):
    """「=」で始まる文字は数式にする。"""
    book = Workbook()
    put(book, 0, 0, rows)
    return book, book.active


def put(book, r0, c0, rows, sheet=None):
    sheet = sheet or book.active
    width = max(len(row) for row in rows)
    block = [[book.read_formula(v, r0 + i, c0 + j) or v for j, v in enumerate(list(row) + [None] * (width - len(row)))]
             for i, row in enumerate(rows)]
    book.run(SetCells(sheet.id, r0, c0, block))


def texts(book, sheet=None):
    sheet = sheet or book.active
    return {(r, c): book.text_of(sheet.formula(r, c), r, c)
            for c in range(sheet.column_count) for r in range(sheet.row_count) if sheet.formula(r, c)}


DATA = [[1, 10, "a", D(2026, 1, 1)], [2, 20, "b", D(2026, 1, 2)], [3, None, "A", D(2026, 2, 1)], [4, 40, True, None], [5, "x", None, None]]


@pytest.mark.parametrize("text,expected", [
    ("=1+2*3", 7), ("=-2^2", 4), ("=2^3^2", 64), ("=10%", .1), ("=(1+2)*3", 9), ("=2^-1", .5), ("=1-2-3", -4),
    ("=0.1+0.2=0.3", True), ('="a"="A"', True), ('="a"&1&TRUE', "a1TRUE"), ("=1/0", "#DIV/0!"), ('="x"+1', "#VALUE!"),
    ('="3"+1', 4), ("=1<\"a\"", True), ("=A9=0", True), ('=A9=""', True), ("=A9", 0), ("=foo", "#NAME?"), ("=FOO(1)", "#NAME?"),
    ("=C1", "a"), ("=B5+1", "#VALUE!"), ("=9^999", "#NUM!"), ("=SQRT(-1)", "#NUM!"), ("=#N/A", "#N/A"),
    ("=D2-D1", 1), ("=D1+31", D(2026, 2, 1)), ("=D1<D2", True), ("=YEAR(D3)", 2026),
    ("=SUM(A1:A5)", 15), ("=SUM(B1:B5)", 70), ("=SUM(A1:A5,10)", 25), ("=SUM(A:A)", 15), ("=SUM(1:1)", 46034), ("=AVERAGE(B1:B5)", 70 / 3),
    ("=COUNT(B1:B5)", 3), ("=COUNTA(B1:B5)", 4), ("=COUNTBLANK(B1:B5)", 1), ("=COUNT(D1:D5)", 3), ("=MAX(A1:B5)", 40), ("=MIN(B1:B5)", 10),
    ("=MAX(D1:D3)", D(2026, 2, 1)), ("=MAX(Z1:Z9)", 0), ("=AVERAGE(Z1:Z9)", "#DIV/0!"), ("=STDEV.S(A1:A5)", math.sqrt(2.5)),
    ("=STDEVP(A1:A5)", math.sqrt(2)), ("=VAR(A1:A5)", 2.5), ("=MEDIAN(A1:A4)", 2.5), ("=PRODUCT(A1:A5)", 120), ("=SUMSQ(A1:A3)", 14),
    ("=LARGE(A1:A5,2)", 4), ("=SMALL(A1:A5,9)", "#NUM!"), ("=QUARTILE(A1:A5,1)", 2), ("=PERCENTILE(A1:A5,0.9)", 4.6), ("=RANK(4,A1:A5)", 2),
    ("=SLOPE(A1:A5,A1:A5)", 1), ("=SLOPE(B1:B5,A1:A5)", 10), ("=INTERCEPT(B1:B5,A1:A5)", 0), ("=CORREL(A1:A2,B1:B2)", 1),
    ("=SUMPRODUCT(A1:A2,B1:B2)", 50), ("=SUM(A1:A2*B1:B2)", 50), ("=SUMPRODUCT((A1:A5>2)*A1:A5)", 12), ("=SUM(ABS(A1:A5-3))", 6),
    ("=SUM(IF(A1:A5>2,A1:A5,0))", 12),
    ('=COUNTIF(A1:A5,">2")', 3), ('=COUNTIF(C1:C5,"a")', 2), ("=COUNTIF(A1:A5,3)", 1), ('=COUNTIF(C1:C3,"?")', 3), ('=COUNTIF(B1:B5,"<>x")', 4),
    ('=SUMIF(C1:C5,"a",A1:A5)', 4), ('=SUMIF(A1:A5,">=4")', 9), ('=AVERAGEIFS(A1:A5,A1:A5,">1",A1:A5,"<4")', 2.5), ('=MAXIFS(A1:A5,A1:A5,"<4")', 3),
    ("=IF(A1>0,\"yes\",1/0)", "yes"), ("=IF(A1>5,1)", False), ("=IFERROR(1/0,9)", 9), ("=IFERROR(5,9)", 5), ("=IFNA(NA(),1)", 1), ("=IFNA(1/0,1)", "#DIV/0!"),
    ("=IFS(A1>5,1,A1>0,2)", 2), ('=SWITCH(A2,1,"a",2,"b","c")', "b"), ("=CHOOSE(2,1/0,7)", 7), ("=AND(A1>0,A2>0)", True), ("=OR(A1>1,A2>5)", False), ("=NOT(A1)", False),
    ("=ISNUMBER(A1)", True), ("=ISBLANK(B3)", True), ("=ISTEXT(C1)", True), ("=ISERROR(1/0)", True), ("=ISNA(1/0)", False),
    ('=VLOOKUP(2,A1:C5,3,FALSE)', "b"), ("=VLOOKUP(2.5,A1:C5,2)", 20), ("=VLOOKUP(9,A1:C5,2,0)", "#N/A"), ("=VLOOKUP(1,A1:C5,7,0)", "#REF!"),
    ('=MATCH("b",C1:C5,0)', 2), ("=MATCH(3.5,A1:A5)", 3), ("=INDEX(A1:C5,2,3)", "b"), ("=INDEX(A1:A5,9)", "#REF!"), ("=SUM(INDEX(A1:B5,0,1))", 15),
    ('=XLOOKUP(9,A1:A5,B1:B5,"none")', "none"), ("=XLOOKUP(2,A1:A5,B1:B5)", 20), ("=LOOKUP(3.2,A1:A5,A1:A5)", 3),
    ("=ROW()", 8), ("=COLUMN()", 6), ("=ROW(A5)", 5), ("=ROWS(A2:A5)", 4), ("=COLUMNS(A:C)", 3),
    ("=ROUND(2.675,2)", 2.68), ("=ROUND(-2.5,0)", -3), ("=ROUND(1234,-2)", 1200), ("=INT(-1.5)", -2), ("=TRUNC(-1.5)", -1), ("=MOD(-3,2)", 1), ("=LOG(8,2)", 3),
    ("=CEILING(2.1,0.5)", 2.5), ("=ATAN2(1,1)", math.pi / 4), ("=T.INV.2T(0.05,10)", 2.2281388519862753), ("=NORM.S.INV(0.975)", 1.959963984540054),
    ("=LEN(\"abc\")", 3), ('=LEFT("abc",2)', "ab"), ('=RIGHT("abc",0)', ""), ('=MID("abcd",2,2)', "bc"), ('=FIND("c","abc")', 3), ('=SEARCH("B?","abc")', 2),
    ('=FIND("z","abc")', "#VALUE!"), ('=SUBSTITUTE("aXbXc","X","-",2)', "aXb-c"), ('=TEXTJOIN(",",TRUE,C1:C5)', "a,b,A,TRUE"), ('=CONCAT(C1:C2,1)', "ab1"),
    ('=TEXT(1234.5,"#,##0.00")', "1,234.50"), ('=TEXT(0.256,"0.0%")', "25.6%"), ('=TEXT(12345.678,"0.00E+00")', "1.23E+04"), ('=TEXT(D1,"yyyy-mm-dd")', "2026-01-01"),
    ('=TEXT(5,"000")', "005"), ("=VALUE(\"1.5\")", 1.5), ("=DATE(2024,2,30)", D(2024, 3, 1)), ("=EOMONTH(DATE(2024,1,31),1)", D(2024, 2, 29)), ("=EDATE(DATE(2024,1,31),1)", D(2024, 2, 29)),
    ("=WEEKDAY(DATE(2026,12,24))", 5), ("=SUM(A1:A3", 6), ("=IF(A1,,5)", 0), ("=A1:A5", "#VALUE!"), ("=SUM(A1:A5)*TRUE", 15),
    # ここから下の期待値は、本物の Excel 16 に計算させて確かめたもの
    ("=(-8)^(1/3)", -2), ("=(-8)^0.5", "#NUM!"), ("=CEILING(-2.5,-2)", -4), ("=CEILING(2.5,-2)", "#NUM!"), ("=FLOOR(2.5,0)", "#DIV/0!"), ("=FLOOR(-2.5,-2)", -2),
    ("=MROUND(5,-2)", "#NUM!"), ("=ATAN2(0,0)", "#DIV/0!"), ("=COUNT(1/0,1)", 1), ("=COUNTA(1/0,2)", 2), ("=PRODUCT(C1:C5)", 0), ("=INDEX(A1:C5,2)", "#REF!"),
    ('=1E20&""', "1E+20"), ('=1E19&""', "10000000000000000000"), ('=1E-5&""', "0.00001"), ('=1E-18&""', "0.000000000000000001"), ('=1E-19&""', "1E-19"), ('=1/3E5&""', "3.33333333333333E-06"),
    ('=TEXT(12,"0.##")', "12."), ('=TEXT(TRUE,"0")', "TRUE"), ("=SECOND(0.5001)", 9), ('=TEXT(0.5001,"hh:mm:ss")', "12:00:09"), ('=TEXT(0.5001,"h:mm")', "12:00"),
    ("=AVERAGE(IF(A1:A5>2,B1:B5))", 20), ("=SUM(ROUND(A1:A5/3,2))", 5), ("=COUNT(1/(A1:A5>2))", 3), ("=INDEX(A1:A5,MATCH(1,(A1:A5>2)*(B1:B5=40),0))", 4),
    ("=TIME(12,0,0)", .5), ("=PI()", math.pi), ("=2=2=TRUE", True), ("＝ＳＵＭ（Ａ１：Ａ２）", 3),
])
def test_results(text, expected):
    book, sheet = make(DATA)
    put(book, 7, 5, [[text]])
    value = sheet.cell(7, 5)
    if isinstance(expected, str) and expected.startswith("#"):
        assert type(value) is CellError and value == expected
    elif isinstance(expected, (bool, str, D)):
        assert value == expected and type(value) is type(expected)
    else:
        assert value == pytest.approx(expected, rel=1e-12, abs=1e-12) and type(value) in (int, float)


@pytest.mark.parametrize("text", ["=", "=1+", "=A1 B1", "=nowhere!A1", "=1)", "=SUM(1 2)", "=[a.xlsx]S!A1", "={1,2}", "=XFE1", "=SUM()", "=PI(1)", "=LEFT()", "=A1048577+1:"])
def test_unreadable_formulas(text):
    if text == "=XFE1":  # 表の外の番地は、名前と同じ扱いにしないで断る
        with pytest.raises(FormulaSyntaxError):
            parse_formula(text, 0, 0, {}.get)
        return
    with pytest.raises(FormulaSyntaxError):
        parse_formula(text, 0, 0, {}.get)


def test_edits_reach_dependents_and_undo():
    book, sheet = make([[1, "=A1*2", "=B1+1"], [5, "=A2*2", "=SUM(B1:B2)"]])
    assert [sheet.cell(0, 2), sheet.cell(1, 2)] == [3, 12]
    seen = []
    book.listeners.append(lambda changes: seen.append([(c.rows, c.cols) for c in changes]))
    put(book, 0, 0, [[10]])
    assert [sheet.cell(0, 1), sheet.cell(0, 2), sheet.cell(1, 2)] == [20, 21, 30]
    assert ((0, 0), (1, 1)) in seen[-1] and not any(rows[1] > 0 and cols == (1, 1) for rows, cols in seen[-1])
    book.undo()
    assert [sheet.cell(0, 1), sheet.cell(0, 2), sheet.cell(1, 2)] == [2, 3, 12]
    put(book, 0, 1, [[7]])                       # 式を値で上書き → 元に戻すと式に戻る
    assert sheet.formula(0, 1) is None and sheet.cell(0, 2) == 8
    book.undo()
    assert book.text_of(sheet.formula(0, 1), 0, 1) == "=A1*2" and sheet.cell(0, 1) == 2


def test_running_totals_in_both_directions():
    n = 3000
    book, sheet = make([[1.0] for _ in range(n)])
    total = book.read_formula("=B1+A2", 1, 1)
    upward = book.read_formula("=SUM(C2:C$3001)+A1", 0, 2)
    book.run(SetCells(sheet.id, 0, 1, [[1.0]] + [[total]] * (n - 1)))
    book.run(SetCells(sheet.id, 0, 2, [[upward if i > n - 12 else 0] for i in range(n)]))
    assert sheet.cell(n - 1, 1) == n and sheet.cell(n - 11, 2) == 2 ** 10
    put(book, 10, 0, [[5.0]])
    assert sheet.cell(9, 1) == 10 and sheet.cell(10, 1) == 15 and sheet.cell(n - 1, 1) == n + 4


def test_circular_references():
    book, sheet = make([["=B1+1", "=C1", "=A1", "=A1+1", 5, "=E1"], ["=A2"]])
    assert [sheet.cell(0, c) for c in range(6)] == ["#CIRC!"] * 4 + [5, 5] and sheet.cell(1, 0) == "#CIRC!"
    put(book, 0, 2, [[1]])
    assert [sheet.cell(0, c) for c in range(4)] == [2, 1, 1, 3]
    book.undo()
    assert sheet.cell(0, 3) == "#CIRC!"


def test_rows_and_columns_move_the_references():
    book, sheet = make([[1, 2, "=SUM(A1:A3)", "=A2+$B$3"], [3, 4], [5, 6]])
    before = texts(book)
    values = [sheet.cell(0, 2), sheet.cell(0, 3)]
    for command, expected in (
        (InsertRows(sheet.id, 1, 2), {(0, 2): "=SUM(A1:A5)", (0, 3): "=A4+$B$5"}),
        (InsertRows(sheet.id, 0, 1), {(1, 2): "=SUM(A2:A4)", (1, 3): "=A3+$B$4"}),
        (DeleteRows(sheet.id, 1, 1), {(0, 2): "=SUM(A1:A2)", (0, 3): "=#REF!+$B$2"}),
        (DeleteRows(sheet.id, 2, 1), {(0, 2): "=SUM(A1:A2)", (0, 3): "=A2+#REF!"}),
        (InsertColumns(sheet.id, 1, 1), {(0, 3): "=SUM(A1:A3)", (0, 4): "=A2+$C$3"}),
        (DeleteColumns(sheet.id, 0, 1), {(0, 1): "=SUM(#REF!)", (0, 2): "=#REF!+$A$3"}),
        (MoveColumns(sheet.id, 0, 1, 4), {(0, 1): "=SUM(D1:D3)", (0, 2): "=D2+$A$3"}),
    ):
        book.run(command)
        assert texts(book) == expected
        book.undo()
        assert texts(book) == before and [sheet.cell(0, 2), sheet.cell(0, 3)] == values
        book.redo()
        assert texts(book) == expected
        book.undo()


def test_moving_a_column_inside_and_out_of_a_range():
    book, sheet = make([[1, 2, 4, 8, "=SUM(A1:C1)"]])
    book.run(MoveColumns(sheet.id, 0, 1, 2))     # 範囲の中での入れ替えは、範囲を変えない
    assert texts(book) == {(0, 4): "=SUM(A1:C1)"} and sheet.cell(0, 4) == 7
    book.undo()
    book.run(MoveColumns(sheet.id, 1, 1, 4))     # 外へ出した列は、範囲から抜ける
    assert texts(book) == {(0, 4): "=SUM(A1:B1)"} and sheet.cell(0, 4) == 5


def test_references_between_sheets():
    book, sheet = make([[1], [2]])
    other = book.create_sheet("膜厚 1", [[10], [20]])
    book.run(AddSheet(other))
    book.active_id = sheet.id
    put(book, 0, 1, [["=SUM('膜厚 1'!A1:A2)+A1"]])
    assert sheet.cell(0, 1) == 31
    put(book, 0, 0, [[100]], other)
    assert sheet.cell(0, 1) == 121
    book.run(RenameSheet(other.id, "厚さ"))
    assert texts(book)[(0, 1)] == "=SUM(厚さ!A1:A2)+A1"
    book.run(InsertRows(other.id, 1, 1))
    assert texts(book)[(0, 1)] == "=SUM(厚さ!A1:A3)+A1"
    book.run(RemoveSheet(other.id))
    assert sheet.cell(0, 1) == "#REF!"
    book.undo()
    assert sheet.cell(0, 1) == 121


def test_volatile_functions_change_on_every_edit():
    book, sheet = make([["=RAND()", "=A1+1", 0]])
    first = sheet.cell(0, 0)
    put(book, 5, 5, [[1]])
    assert sheet.cell(0, 0) != first and sheet.cell(0, 1) == sheet.cell(0, 0) + 1


def snapshot(book):
    return {s.id: [list(c.cells) for c in s.columns] for s in book.sheets}, {s.id: texts(book, s) for s in book.sheets}


def recomputed(book):
    """全部の式を空にしてから計算し直した値。"""
    for sheet in book.sheets:
        for column in sheet.columns:
            for row, row_id in enumerate(sheet.row_ids):
                if row_id in column.formulas:
                    column.cells[row] = None
    from data_sheet.recalc import Engine
    from data_sheet.workbook import Change
    Engine(book).recalculate([Change("sheets", 0)])
    return {s.id: [list(c.cells) for c in s.columns] for s in book.sheets}


@pytest.mark.parametrize("seed", range(25))
def test_partial_recalculation_agrees_with_a_full_one(seed):
    """でたらめな編集のあと、差分で計算した値が全部を計算し直した値と同じで、元に戻すと完全に戻る。"""
    rng = random.Random(seed)
    book, sheet = make([[rng.randrange(9) for _ in range(6)] for _ in range(12)])
    other = book.create_sheet("Other", [[rng.randrange(9) for _ in range(3)] for _ in range(6)])
    book.run(AddSheet(other))
    history = [snapshot(book)]

    def cell():
        marks = rng.choice(["", "", "$"]), rng.choice(["", "", "$"])
        return f"{marks[0]}{rng.choice('ABCDEFG')}{marks[1]}{rng.randrange(1, 14)}"

    def text():
        prefix = rng.choice(["", "", "", "Other!"])
        return rng.choice([f"={cell()}+{prefix}{cell()}*2", f"=SUM({prefix}{cell()}:{cell()})", f"=MAX({rng.choice('ABC')}:{rng.choice('CDE')})",
                           f"=IF({cell()}>3,{cell()},COUNT({cell()}:{cell()}))", f"=SUM({cell()}:{cell()})-{cell()}"])

    for _ in range(25):
        target = rng.choice([sheet, sheet, sheet, other])
        r, c, h, w = rng.randrange(12), rng.randrange(6), rng.randrange(1, 5), rng.randrange(1, 3)
        kind = rng.randrange(10)
        if kind < 4:
            formula = book.read_formula(text(), r, c)
            command = SetCells(target.id, r, c, [[formula] * w for _ in range(h)])
        elif kind < 6:
            command = SetCells(target.id, r, c, [[rng.randrange(9)] * w for _ in range(h)])
        else:
            r, c = rng.randrange(target.row_count), rng.randrange(target.column_count)
            command = rng.choice([
                InsertRows(target.id, r, h), InsertColumns(target.id, c, w), MoveColumns(target.id, c, 1, rng.randrange(7)),
                DeleteRows(target.id, r, 1), DeleteColumns(target.id, c, 1), Group([DeleteRows(target.id, r, 1), InsertRows(target.id, 0, 1)], ""),
            ])
        book.run(command)
        now = snapshot(book)
        assert recomputed(book) == now[0]
        history.append(now)
    for expected in reversed(history[:-1]):
        book.undo()
        now = snapshot(book)
        for sheet_id, columns in expected[0].items():
            rows = len(columns[0])
            assert [c[:rows] for c in now[0][sheet_id][:len(columns)]] == columns
        assert now[1] == expected[1]
