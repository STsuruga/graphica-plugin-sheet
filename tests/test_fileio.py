import datetime as dt
import re
import zipfile

import pytest

from data_sheet import fileio
from data_sheet.values import CellError


def read_text(tmp_path, raw, **kwargs):
    path = tmp_path / "data.txt"
    path.write_bytes(raw)
    return fileio.read_file(str(path), **kwargs)[0]


@pytest.mark.parametrize("raw,delimiter,rows", [
    (b"0.0,1.5\n0.5,2.5\n", ",", [[0.0, 1.5], [0.5, 2.5]]),                       # 見出しが無くても1行目を失わない
    ("時間\t値\r\n1\t2\r\n".encode("cp932"), "\t", [["時間", "値"], [1, 2]]),
    ("時間;値\n1;2\n".encode("utf-8-sig"), ";", [["時間", "値"], [1, 2]]),
    ("a\tb\n1\t2\n".encode("utf-16"), "\t", [["a", "b"], [1, 2]]),
    (b"  1.0   2.0\n  3.0   4.0\n", fileio.WHITESPACE, [[1.0, 2.0], [3.0, 4.0]]),
    (b"name,memo\nx,\"a, b\"\n", ",", [["name", "memo"], ["x", "a, b"]]),
    (b"5\n6\n", ",", [[5], [6]]),
])
def test_text_files(tmp_path, raw, delimiter, rows):
    table = read_text(tmp_path, raw)
    assert (table.details["delimiter"], table.rows) == (delimiter, rows)


def test_instrument_file_keeps_every_line(tmp_path):
    head = "TITLE, sample 1\nDATE\t2026/12/01\n\nXUNITS\tnm\n"
    raw = (head + "".join(f"{w}\t{w / 1000}\n" for w in range(300, 400)) + "\nEND, ok\n").encode("cp932")
    table = read_text(tmp_path, raw)
    assert table.details["delimiter"] == "\t"
    assert len(table.rows) == 4 + 100 + 2
    assert table.rows[4] == [300, 0.3]


def test_chosen_encoding_and_delimiter(tmp_path):
    assert read_text(tmp_path, b"1;2", delimiter=",").rows == [["1;2"]]
    with pytest.raises(fileio.FileError):
        read_text(tmp_path, b"\x82\xa0", encoding="utf-8-sig")


def test_binary_and_missing_files(tmp_path):
    with pytest.raises(fileio.FileError):
        read_text(tmp_path, b"PK\x00\x01\x00")
    with pytest.raises(fileio.FileError):
        fileio.read_file(str(tmp_path / "none.csv"))


ROWS = [[1, 2.5, "x"], [None, dt.datetime(2026, 1, 2), True], ["=A1", "007", "#N/A"], [0.1, None, dt.datetime(2026, 1, 2, 3, 4, 5)]]


def test_xlsx_round_trip(tmp_path):
    path = str(tmp_path / "out.xlsx")
    fileio.write_xlsx(path, [("one", ROWS, None), ("two", [[1]], ["名前", ""])])
    one, two = fileio.read_file(path)
    assert (one.name, two.name) == ("one", "two")
    assert one.rows == ROWS and one.formulas == {}
    assert two.rows == [["名前"], [1]]
    import openpyxl
    cells = openpyxl.load_workbook(path)["one"]
    assert cells["A3"].data_type == "s" and cells["C3"].data_type == "s"


def test_xlsx_formulas_are_read_with_their_results(tmp_path):
    import openpyxl
    from openpyxl.worksheet.formula import ArrayFormula
    path = str(tmp_path / "f.xlsx")
    book = openpyxl.Workbook()
    book.active.append([1, "=A1+1"])
    book.active["C1"] = ArrayFormula("C1", "=SUM(A1:B1*2)")
    book.active["D1"] = ArrayFormula("D1:D2", "=A1:A2*2")
    book.save(path)
    table = fileio.read_file(path)[0]
    assert (table.rows, table.unread) == ([[1, "", ""]], 1)  # 計算結果の無い数式は "" で場所を空けておく
    assert table.formulas == {(0, 1): "=A1+1", (0, 2): "=SUM(A1:B1*2)"}


def test_written_formulas_carry_their_results(tmp_path):
    import openpyxl
    path, day = str(tmp_path / "f.xlsx"), dt.datetime(2026, 1, 2)
    cells = [fileio.FormulaCell('=STDEV.S(A1:A2)&"IFS(<"', "a<b"), fileio.FormulaCell("=1/0", CellError("#DIV/0!")),
             fileio.FormulaCell("=A1>1", True), fileio.FormulaCell("=A1*1.5", 1.5), fileio.FormulaCell("=A1+1", day), 7]
    fileio.write_xlsx(path, [("s", [cells, [CellError("#N/A"), "=text"]], ["n"] + [""] * 5), ("t", [[1]], None)])
    raw = openpyxl.load_workbook(path)["s"]
    assert raw["A2"].value == '=_xlfn.STDEV.S(A1:A2)&"IFS(<"' and raw["B3"].data_type == "s"
    table = fileio.read_file(path)[0]
    assert table.rows[1] == ["a<b", "#DIV/0!", True, 1.5, day, 7] and type(table.rows[1][1]) is CellError
    assert type(table.rows[2][0]) is CellError and type(table.rows[2][1]) is str
    assert len(table.formulas) == 5


@pytest.mark.parametrize("empty", ["<v/>", "<v />", "<v></v>"])  # 標準ライブラリ・openpyxl・lxml の書き方
def test_results_are_filled_whichever_way_openpyxl_writes(tmp_path, monkeypatch, empty):
    path, fill = str(tmp_path / "f.xlsx"), fileio._fill_results

    def rewritten(written, results):
        with zipfile.ZipFile(written) as book:
            parts = {name: book.read(name) for name in book.namelist()}
        sheet = "xl/worksheets/sheet1.xml"
        parts[sheet], count = re.subn(rb"<v ?/>|<v></v>", empty.encode(), parts[sheet])
        assert count == 2
        with zipfile.ZipFile(written, "w") as book:
            for name, data in parts.items():
                book.writestr(name, data)
        fill(written, results)

    monkeypatch.setattr(fileio, "_fill_results", rewritten)
    fileio.write_xlsx(path, [("s", [[2, fileio.FormulaCell("=A1*1.5", 3.0), fileio.FormulaCell("=SUM(A1:A1*2)", 4.0, True)]], None)])
    assert fileio.read_file(path)[0].rows == [[2, 3, 4]]


def test_times_over_a_day_are_read_as_shown(tmp_path):
    import openpyxl
    path, book = str(tmp_path / "t.xlsx"), openpyxl.Workbook()
    for row, value in enumerate((1.5, 0.25, 100.123456), 1):
        book.active.cell(row, 1, value).number_format = "[h]:mm:ss"
    book.save(path)
    assert fileio.read_file(path)[0].rows == [["36:00:00"], ["6:00:00"], ["2402:57:47"]]


def test_csv_for_excel(tmp_path):
    path = tmp_path / "out.csv"
    fileio.write_text(str(path), ROWS, ["甲", "乙", "丙"])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8-sig").split("\r\n")
    assert lines[0] == "甲,乙,丙" and lines[2] == ",2026/01/02,TRUE" and lines[4].startswith("0.1,")


@pytest.mark.parametrize("rows,names", [([[1] * 16385], None), ([[1]] * 1048576, ["x"])])
def test_xlsx_over_the_excel_limit_is_refused(tmp_path, rows, names):
    path = tmp_path / "big.xlsx"
    with pytest.raises(fileio.FileError, match="上限"):
        fileio.write_xlsx(str(path), [("one", rows, names)])
    assert not path.exists()
