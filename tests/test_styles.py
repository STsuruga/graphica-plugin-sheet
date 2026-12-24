import datetime as dt
import json

import pytest

pytest.importorskip("numpy")

from data_sheet import exchange, fileio, storage
from data_sheet.styles import PLAIN, Style, formatted, from_excel, normalized, with_decimals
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
    # Excel 16 の見え方
    (12345.678, "##0.0E+0", "12.3E+3"), (999.95, "##0.0E+0", "1.0E+3"), (2.5, "0E+00", "3E+00"), (0.012345, "0.000E+00", "1.235E-02"),
    (dt.datetime(2023, 3, 15, 23, 59, 59, 740000), "yyyy/mm/dd hh:mm", "2023/03/16 00:00"),
    (dt.datetime(2023, 3, 15, 2, 57, 46, 670000), "h:mm:ss.0", "2:57:46.7"),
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


MOMENT = dt.datetime(2026, 1, 31, 12, 34, 54, 120000)


@pytest.mark.parametrize("value,code,text", [
    (1.25, "0.0 nm", "1.3 nm"), (1.5, "n=0", "n=2"), (1.5, '0.0"m"', "1.5m"), (1234567.0, '0.0,,"M"', "1.2M"),
    (1234567.0, "#,##0,", "1,235"), (0.256, '0.0" %"', "0.3 %"), (0.256, "0.0 %", "25.6 %"), (5.0, '0" (2.0)"', "5 (2.0)"),
    (MOMENT, "h:mm AM/PM", "12:34 PM"), (MOMENT, "yyyy/mm/dd hh:mm:ss.000", "2026/01/31 12:34:54.120"),
    (MOMENT, "mm:ss.0", "34:54.1"), (MOMENT, "yyyy/m/d(aaa)", "2026/1/31(土)"), (MOMENT, "aaaa", "土曜日"),
    (MOMENT, "dddd, mmmm dd, yyyy", "Saturday, January 31, 2026"), (MOMENT, 'm"月"d"日"', "1月31日"),
])
def test_formatted_with_units_and_time(value, code, text):
    assert formatted(value, normalized(code)) == text and normalized(normalized(code)) == normalized(code)


@pytest.mark.parametrize("code,expected", [
    ("0.00", "0.00"), ("#,##0", "#,##0"), ("0.00E+00", "0.00E+00"), ("0.00e+00", "0.00E+00"), ("0.0 nm", '0.0 "nm"'),
    ("0.0 V/m", '0.0 "V/m"'), (r"0.0\ \m", '0.0" m"'), ("0円", '0"円"'), ("yyyy/mm/dd hh:mm:ss", "yyyy/mm/dd hh:mm:ss"),
    ("[赤]0", None), ('0"', None), ("0\\", None), ("0_", None), ("0.0*", None), ("", None), ("0;0", None),
])
def test_only_formats_that_excel_can_read_are_kept(code, expected):
    assert normalized(code) == expected


def test_local_formats_of_excel():
    assert [from_excel(c) for c in ("m/d/yy h:mm", "[$-F800]dddd, mmmm dd, yyyy", "[$-411]ggge\"年\"m\"月\"", "[$¥-411]#,##0",
                                    r"0.0\ \m", "[h]:mm:ss", r"#,##0_);[Red]\(#,##0\)", '_ "¥"* #,##0_ ;_ "¥"* -#,##0_ ')] == \
        ["yyyy/m/d h:mm", 'yyyy"年"m"月"d"日"', 'yyyy"年"m"月"', '"¥"#,##0', '0.0" m"', "", "#,##0", '"¥"#,##0']


def test_the_quick_way_gives_the_same_text():
    import random
    from data_sheet.functions import FUNCTIONS
    rng = random.Random(1)
    values = [0, -0.001, 1.005, 2.675, -0.5, 0.285, 1e15, 123456789, 0.1 + 0.2, 1.0049999999999999]
    values += [round(rng.uniform(-1, 1) * 10 ** rng.randint(-6, 9), rng.randint(0, 8)) for _ in range(3000)]
    for code in ("0", "0.0", "0.00", "#,##0", "#,##0.00", "0%", "0.0%", "0.00E+00"):
        assert [formatted(v, code) for v in values] == [FUNCTIONS["TEXT"].call(v, code) for v in values], code


def test_dates_and_theme_colors_of_japanese_excel(tmp_path):
    """openpyxl が知らない番号の日付と、テーマの色。"""
    import zipfile
    from openpyxl import Workbook as Book
    from openpyxl.styles import Font, PatternFill
    from openpyxl.styles.colors import Color
    book = Book()
    ws = book.active
    ws["A1"], ws["A2"], ws["A3"], ws["A4"] = 46053, 46053.5, "白", "暗"
    ws["A1"].number_format, ws["A2"].number_format = "0.0001", "0.0002"
    ws["A3"].font, ws["A3"].fill = Font(color="FFFFFFFF"), PatternFill("solid", fgColor=Color(theme=4))
    ws["A4"].font, ws["A4"].fill = Font(color=Color(theme=0)), PatternFill("solid", fgColor=Color(theme=1, tint=0.5))
    source, path = str(tmp_path / "a.xlsx"), str(tmp_path / "b.xlsx")
    book.save(source)
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "xl/styles.xml":
                data = data.replace(b'numFmtId="164" fontId', b'numFmtId="31" fontId').replace(
                    b'numFmtId="165" fontId', b'numFmtId="56" fontId')
            new.writestr(name, data)
    table = fileio.read_file(path)[0]
    assert [row[0] for row in table.rows[:2]] == [dt.datetime(2026, 1, 31), dt.datetime(2026, 1, 31, 12)]
    assert [formatted(table.rows[r][0], table.styles[r, 0].format) for r in range(2)] == ["2026年1月31日", "1月31日"]
    assert table.styles[2, 0] == Style("", False, "#ffffff", "#4f81bd")
    assert table.styles[3, 0].color == "#ffffff" and table.styles[3, 0].fill in ("#7f7f7f", "#808080")
