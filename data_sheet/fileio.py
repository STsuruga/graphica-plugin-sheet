"""ファイルの読み書き。読み込みは1行目を見出しと決めつけず、全部の行をそのままセルに入れる。"""
import csv
import datetime as dt
import os
import re
from collections import Counter
from dataclasses import dataclass, field

from .values import from_foreign, full_text, parse_text

WHITESPACE = "whitespace"
# (値, 表示名)
DELIMITERS = (("\t", "タブ"), (",", "カンマ"), (";", "セミコロン"), (WHITESPACE, "空白"))
ENCODINGS = (("utf-8-sig", "UTF-8"), ("cp932", "Shift_JIS (cp932)"), ("utf-16", "UTF-16"), ("latin-1", "Latin-1"))
TEXT_EXTENSIONS = (".csv", ".txt", ".tsv", ".dat")
EXCEL_EXTENSIONS = (".xlsx", ".xlsm", ".xls")
_SAMPLE_LINES = 400
_ILLEGAL_XLSX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class FileError(Exception):
    """利用者に見せるメッセージを持つ。"""
XLSX_MAX_ROWS, XLSX_MAX_COLUMNS = 1_048_576, 16_384


@dataclass
class TableData:
    name: str
    rows: list
    formulas: int = 0             # 式だったセルの数(値で読む)
    formulas_without_value: int = 0
    details: dict = field(default_factory=dict)


def sheet_name_for(path):
    return os.path.splitext(os.path.basename(path))[0]


def read_file(path, encoding=None, delimiter=None):
    """TableData のリスト(Excel はシートごと)。"""
    extension = os.path.splitext(path)[1].lower()
    try:
        if extension in (".xlsx", ".xlsm"):
            return _read_xlsx(path)
        if extension == ".xls":
            return _read_xls(path)
        return [_read_text(path, encoding, delimiter)]
    except FileError:
        raise
    except OSError as e:
        raise FileError(f"ファイルを開けません: {e.strerror or e}") from e
    except Exception as e:
        raise FileError(f"ファイルを読めません({type(e).__name__}): {e}") from e


# txt / csv

def decode(raw, encoding=None):
    """(文字, 使った文字コード)。"""
    if encoding is not None:
        try:
            return raw.decode(encoding), encoding
        except UnicodeError as e:
            raise FileError(f"この文字コードでは読めません: {encoding}") from e
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    for candidate in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(candidate), candidate
        except UnicodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def split_rows(text, delimiter):
    if delimiter == WHITESPACE:
        return [line.split() for line in text.splitlines()]
    return list(csv.reader(text.splitlines(keepends=True), delimiter=delimiter))


def guess_delimiter(text):
    """数値の多い行がいちばん多く、列の数がいちばんそろう区切り。測定条件が前後に付いたファイルも、表の部分で決まる。"""
    lines = text.splitlines()
    if len(lines) > _SAMPLE_LINES:
        middle = len(lines) // 2
        lines = lines[:_SAMPLE_LINES // 2] + lines[middle:middle + _SAMPLE_LINES // 2]
    sample = "\n".join(lines)
    best, best_score = "\t" if "\t" in sample else ",", 0
    for delimiter, _label in DELIMITERS:
        try:
            rows = split_rows(sample, delimiter)
        except csv.Error:
            continue
        widths = Counter()
        for row in rows:
            cells = [cell for cell in row if cell.strip()]
            if len(row) < 2 or not cells:
                continue
            values = [parse_text(cell) for cell in cells]
            usable = sum(not isinstance(value, str) for value in values)
            # 文字だけの表でも選べるよう、区切れたことだけでも少し数える(空白は文章でも区切れるので数えない)
            weight = 1.0 if usable * 2 >= len(cells) else (0.0 if delimiter == WHITESPACE else 0.1)
            widths[len(row)] += weight
        score = max(widths.values(), default=0)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def _read_text(path, encoding, delimiter):
    with open(path, "rb") as f:
        raw = f.read()
    text, encoding = decode(raw, encoding)
    if "\x00" in text:
        raise FileError("文字のファイルではないようです。")
    if delimiter is None:
        delimiter = guess_delimiter(text)
    rows = [[parse_text(cell) for cell in row] for row in split_rows(text, delimiter)]
    while rows and all(value is None for value in rows[-1]):
        rows.pop()
    return TableData(sheet_name_for(path), rows, details={"encoding": encoding, "delimiter": delimiter})


# Excel

def _trim(rows):
    """書式だけが付いた空の行と列を落とす。"""
    while rows and all(value is None for value in rows[-1]):
        rows.pop()
    width = max((i + 1 for row in rows for i, value in enumerate(row) if value is not None), default=0)
    return [row[:width] for row in rows]


def _excel_value(value):
    # 時刻だけ・経過時間のセルは、表示どおりの文字にする
    if isinstance(value, (dt.time, dt.timedelta)):
        return str(value)
    return from_foreign(value)


def _read_xlsx(path):
    import openpyxl

    def rows_of(book, sheet_name, values_only=True):
        sheet = book[sheet_name]
        # 大きさの記録が実際と違うファイルがある
        sheet.reset_dimensions()
        return sheet.iter_rows(values_only=values_only)

    tables = []
    values = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        formulas = openpyxl.load_workbook(path, read_only=True)
        try:
            for sheet in values.worksheets:
                rows, count, missing = [], 0, 0
                for row, source in zip(rows_of(values, sheet.title), rows_of(formulas, sheet.title, False)):
                    for value, original in zip(row, source):
                        if original.data_type == "f":
                            count += 1
                            missing += value is None
                    rows.append([_excel_value(value) for value in row])
                tables.append(TableData(sheet.title, _trim(rows), count, missing))
        finally:
            formulas.close()
    finally:
        values.close()
    if not tables:
        raise FileError("表のシートがありません。")
    return tables


def _read_xls(path):
    import xlrd

    book = xlrd.open_workbook(path)

    def value_of(cell):
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        if cell.ctype == xlrd.XL_CELL_DATE:
            if cell.value < 1:
                return str((dt.datetime(2000, 1, 1) + dt.timedelta(days=cell.value)).time())
            return xlrd.xldate_as_datetime(cell.value, book.datemode)
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return bool(cell.value)
        if cell.ctype == xlrd.XL_CELL_ERROR:
            return xlrd.error_text_from_code.get(cell.value, "#ERR")
        return from_foreign(cell.value)

    return [TableData(sheet.name, _trim([[value_of(cell) for cell in sheet.row(r)] for r in range(sheet.nrows)]))
            for sheet in book.sheets()]


# 書き出し

def write_text(path, rows, names=None):
    """CSV(.csv 以外はタブ区切り)。Excel で日本語が化けないよう BOM 付き UTF-8。"""
    delimiter = "," if path.lower().endswith(".csv") else "\t"
    try:
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=delimiter, lineterminator="\r\n")
            if names is not None:
                writer.writerow(names)
            writer.writerows([full_text(value) for value in row] for row in rows)
    except OSError as e:
        raise FileError(_write_error(path, e)) from e


def write_xlsx(path, tables):
    """tables は (シート名, 行のリスト, 見出しの行か None) の並び。"""
    import openpyxl
    from openpyxl.cell import WriteOnlyCell

    for name, rows, names in tables:  # openpyxl は越えても黙って書き、Excel で開けないファイルになる
        height = len(rows) + (names is not None)
        width = max([len(row) for row in rows] + [len(names or ())])
        if height > XLSX_MAX_ROWS or width > XLSX_MAX_COLUMNS:
            raise FileError(f"シート「{name}」は {height:,} 行 × {width:,} 列で、Excel の上限"
                            f"({XLSX_MAX_ROWS:,} 行 × {XLSX_MAX_COLUMNS:,} 列)を越えています。csv か txt でエクスポートしてください。")
    book = openpyxl.Workbook(write_only=True)
    for name, rows, names in tables:
        sheet = book.create_sheet(name)

        def cell(value):
            if isinstance(value, str):
                written = WriteOnlyCell(sheet, value=_ILLEGAL_XLSX.sub("", value))
                # = で始まる文字が式になったり、#N/A がエラーになったりしないよう、文字として書く
                written.data_type = "s"
                return written
            if isinstance(value, dt.datetime):
                written = WriteOnlyCell(sheet, value=value)
                written.number_format = "yyyy/mm/dd" if value.time() == dt.time() else "yyyy/mm/dd hh:mm:ss"
                return written
            return value

        if names is not None:
            sheet.append([cell(text) if text else None for text in names])
        for row in rows:
            sheet.append([cell(value) for value in row])
    try:
        book.save(path)
    except OSError as e:
        raise FileError(_write_error(path, e)) from e


def _write_error(path, error):
    if isinstance(error, PermissionError):
        return f"書き込めません。{os.path.basename(path)} を Excel などで開いていないか確かめてください。"
    return f"書き込めません: {error.strerror or error}"
