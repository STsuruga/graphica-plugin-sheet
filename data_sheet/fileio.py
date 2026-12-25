"""ファイルの読み書き。読み込みは1行目を見出しと決めつけず、全部の行をそのままセルに入れる。"""
import colorsys
import csv
import datetime as dt
import os
import re
import shutil
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from xml.etree import ElementTree

from .address import column_letters, range_label
from .filters import Values
from .functions import serial
from .styles import PLAIN, Style, elapsed_text, from_excel, normalized
from .values import ERRORS, CellError, from_foreign, full_text, is_number, parse_text

WHITESPACE = "whitespace"
# (値, 表示名)
DELIMITERS = (("\t", "タブ"), (",", "カンマ"), (";", "セミコロン"), (WHITESPACE, "空白"))
ENCODINGS = (("utf-8-sig", "UTF-8"), ("cp932", "Shift_JIS (cp932)"), ("utf-16", "UTF-16"), ("latin-1", "Latin-1"))
TEXT_EXTENSIONS = (".csv", ".txt", ".tsv", ".dat")
EXCEL_EXTENSIONS = (".xlsx", ".xlsm", ".xls")
XLSX_MAX_ROWS, XLSX_MAX_COLUMNS = 1_048_576, 16_384
_SAMPLE_LINES = 400
_ILLEGAL_XLSX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class FileError(Exception):
    """利用者に見せるメッセージを持つ。"""


@dataclass
class TableData:
    name: str
    rows: list
    formulas: dict = field(default_factory=dict)  # {(行, 列): 「=…」}。rows には前に計算された値が入る
    unread: int = 0               # 値だけを読んだ数式(複数のセルにまたがる配列数式など)の数
    styles: dict = field(default_factory=dict)    # {(行, 列): Style}。標準の書式のセルは入れない
    source: str = ""              # 同じファイルのシートどうしは、数式で互いを参照できる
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
    # 時刻だけのセルは、表示どおりの文字にする(経過時間は _read_xlsx が表示形式を見て直す)
    if isinstance(value, (dt.time, dt.timedelta)):
        return str(value)
    if isinstance(value, str) and value in ERRORS:
        return CellError(value)
    return from_foreign(value)


def _formula_text(value):
    """式の文字。Excel が配列数式として書いた1セルだけの式も、普通の式として読む。"""
    if hasattr(value, "text") and hasattr(value, "ref"):
        value = value.text if ":" not in value.ref else None
    return value if isinstance(value, str) and value.startswith("=") else None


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
            local_formats = _read_local_dates(values, formulas)
            theme = _theme_colors(formulas.loaded_theme)
            for sheet in values.worksheets:
                rows, found, unread, styles, known = [], {}, 0, {}, {}
                for row, source in zip(rows_of(values, sheet.title), rows_of(formulas, sheet.title, False)):
                    cells = [_excel_value(value) for value in row]
                    for col, original in enumerate(source):
                        if isinstance(row[col], dt.timedelta):
                            cells[col] = elapsed_text(row[col], original.number_format)
                        number = getattr(original, "_style_id", 0)
                        if number and cells[col] is not None:
                            style = known.get(number)
                            if style is None:
                                style = known[number] = _style_of(original, theme, local_formats.get(number))
                            if style != PLAIN:
                                styles[len(rows), col] = style
                        if original.data_type == "f":
                            text = _formula_text(original.value)
                            if text is None:
                                unread += 1
                                continue
                            found[len(rows), col] = text
                            if cells[col] is None:
                                cells[col] = ""  # 計算結果の無い数式。空の行として落とさないようにする
                    rows.append(cells)
                tables.append(TableData(sheet.title, _trim(rows), found, unread, styles, path))
        finally:
            formulas.close()
    finally:
        values.close()
    if not tables:
        raise FileError("表のシートがありません。")
    return tables


# 日本語版の Excel が、式を書かずに番号だけで保存する日付の形。openpyxl は知らず、ただの数値として読む
_LOCAL_DATES = {
    **dict.fromkeys((27, 30, 36, 50, 57), "yyyy/m/d"), **dict.fromkeys((28, 29, 31, 51, 54, 58), 'yyyy"年"m"月"d"日"'),
    32: 'h"時"mm"分"', 33: 'h"時"mm"分"ss"秒"', **dict.fromkeys((34, 52, 55), 'yyyy"年"m"月"'),
    **dict.fromkeys((35, 53, 56), 'm"月"d"日"'),
}


def _read_local_dates(*books):
    """_LOCAL_DATES の番号のセルを日付として読ませる。{書式の番号: 表示形式} を返す。"""
    found = {}
    for book in books:
        for number, style in enumerate(book._cell_styles):
            if style.numFmtId in _LOCAL_DATES:
                found[number] = _LOCAL_DATES[style.numFmtId]
                book._date_formats.add(number)
    return found


def _theme_colors(source):
    """テーマの色 (番号順の "rrggbb")。読めなければ空。"""
    if not source:
        return []
    try:
        scheme = next(e for e in ElementTree.fromstring(source).iter() if e.tag.endswith("}clrScheme"))
        colors = [entry[0].get("lastClr") or entry[0].get("val") for entry in scheme]
    except (ElementTree.ParseError, StopIteration, IndexError):
        return []
    # 文字と背景の組は、ファイルの並び(暗, 明)と番号(明, 暗)が逆
    return [colors[i] for i in (1, 0, 3, 2, *range(4, len(colors)))] if len(colors) >= 4 else []


def _tinted(color, tint):
    """tint が正なら白へ、負なら黒へ、明るさだけを寄せる。"""
    hue, light, saturation = colorsys.rgb_to_hls(*(int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)))
    light = light * (1 + tint) if tint < 0 else light + (1 - light) * tint
    return "".join(f"{round(part * 255):02x}" for part in colorsys.hls_to_rgb(hue, light, saturation))


def _style_of(cell, theme, local_format):
    from openpyxl.styles.colors import COLOR_INDEX

    def color_of(color):
        if color is None:
            return ""
        if color.type == "rgb":
            code = color.rgb[-6:]
        elif color.type == "theme" and color.theme < len(theme):
            code = theme[color.theme]
        elif color.type == "indexed" and color.indexed < len(COLOR_INDEX):
            code = COLOR_INDEX[color.indexed][-6:]
        else:
            return ""
        return "#" + (_tinted(code, color.tint) if color.tint else code).lower()

    font, fill = cell.font, cell.fill
    color = color_of(font.color) if font is not None else ""
    filled = color_of(fill.fgColor) if fill is not None and fill.fill_type == "solid" else ""
    if color == "#000000" or color == "#ffffff" and not filled:
        color = ""  # 黒は画面の文字の色に任せる。塗りの読めない白い文字は、見えなくなるので使わない
    return Style(local_format or from_excel(cell.number_format), bool(font is not None and font.b), color,
                 "" if filled == "#ffffff" else filled)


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


# Excel 2010 以降に加わった関数は、ファイルの中では _xlfn. を付ける決まり
_NEWER = frozenset("""
    ACOT CEILING.MATH CONCAT CONFIDENCE.NORM CONFIDENCE.T COVARIANCE.P COVARIANCE.S DAYS ERF.PRECISE ERFC.PRECISE
    FLOOR.MATH FORECAST.LINEAR GAMMA GAMMALN.PRECISE IFNA IFS MAXIFS MINIFS MODE.SNGL NORM.DIST NORM.INV NORM.S.DIST
    NORM.S.INV PERCENTILE.INC QUARTILE.INC RANK.AVG RANK.EQ STDEV.P STDEV.S SWITCH T.DIST.2T T.INV T.INV.2T TEXTJOIN
    UNICHAR UNICODE VAR.P VAR.S XLOOKUP XOR
""".split())
_FUNCTION_OR_QUOTED = re.compile(r"""\"(?:[^"]|"")*"|'(?:[^']|'')*'|[A-Z][A-Z0-9.]*(?=\()""")
_WRITTEN_FORMULA = re.compile(r'<c r="([A-Z]+[0-9]+)"([^>]*)>(<f[^>]*>.*?</f>)(?:<v ?/>|<v></v>)</c>', re.DOTALL)


class FormulaCell:
    """write_xlsx に渡す数式のセル。value は今の計算結果。"""
    __slots__ = ("text", "value", "array")

    def __init__(self, text, value, array=False):
        self.text, self.value, self.array = text, value, array


def _file_formula(text):
    return _FUNCTION_OR_QUOTED.sub(lambda m: "_xlfn." + m.group() if m.group() in _NEWER else m.group(), text)


def _fill_results(path, results):
    """openpyxl は数式の計算結果を書かないので、書いたあとのファイルに足す。

    無くても Excel は開いたときに計算するが、pandas などで読むと空になってしまう。
    """
    def fill(match, values):
        value = next(values)
        if value is None:
            return match.group()
        kind = "e" if type(value) is CellError and value != "#CIRC!" else "b" if isinstance(value, bool) else \
            "n" if is_number(value) else "str"
        if isinstance(value, dt.datetime):
            from openpyxl.utils.datetime import to_excel
            kind, value = "n", to_excel(value)
        text = str(int(value)) if kind == "b" else repr(value) if kind == "n" else _ILLEGAL_XLSX.sub("", str(value))
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        place, attributes, formula = match.groups()
        attributes = re.sub(r' t="[^"]*"', "", attributes)
        return f'<c r="{place}"{attributes} t="{kind}">{formula}<v>{text}</v></c>'

    handle, temporary = tempfile.mkstemp(suffix=".xlsx", dir=os.path.dirname(os.path.abspath(path)))
    os.close(handle)
    try:
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                data = source.read(item.filename)
                values = results.get(item.filename)
                if values:
                    values = iter(values)
                    data = _WRITTEN_FORMULA.sub(lambda m, v=values: fill(m, v), data.decode("utf-8")).encode("utf-8")
                target.writestr(item, data)
        shutil.copyfile(temporary, path)
    finally:
        os.remove(temporary)


@dataclass
class FilterRange:
    """xlsx に書くフィルター。rect は見出しの行を含む範囲、hidden は隠す行。どちらも書き出した先での番号。"""
    rect: tuple
    conditions: list  # [(範囲の中の列の番号, filters の条件, {文字: 日時})]
    hidden: frozenset


_CUSTOM = {">=": "greaterThanOrEqual", ">": "greaterThan", "<=": "lessThanOrEqual", "<": "lessThan", "=": "equal", "<>": "notEqual",
           "contains": "equal", "lacks": "notEqual", "begins": "equal", "ends": "equal"}
_WILD = {"contains": "*{}*", "lacks": "*{}*", "begins": "{}*", "ends": "*{}"}


def _filter_column(number, condition, moments):
    from openpyxl.worksheet.filters import CustomFilter, CustomFilters, DateGroupItem, FilterColumn, Filters
    if isinstance(condition, Values):
        # 日付は、文字ではなく年月日で書かないと Excel が選べない
        dates = [DateGroupItem(year=m.year, month=m.month, day=m.day, hour=m.hour, minute=m.minute, second=m.second,
                               dateTimeGrouping="second")
                 for text, m in sorted(moments.items()) if text in condition.shown]
        return FilterColumn(colId=number, filters=Filters(
            blank="" in condition.shown or None, dateGroupItem=dates,
            filter=[_ILLEGAL_XLSX.sub("", text) for text in sorted(condition.shown) if text and text not in moments]))
    made = []
    for name, typed in condition.tests:
        value = parse_text(typed)
        if name in _WILD:
            text = _WILD[name].format(re.sub(r"([*?~])", r"~\1", full_text(value)))
        else:
            text = full_text(serial(value) if isinstance(value, dt.datetime) else value)
        made.append(CustomFilter(operator=_CUSTOM[name], val=_ILLEGAL_XLSX.sub("", text)))
    return FilterColumn(colId=number, customFilters=CustomFilters(_and=not condition.either, customFilter=made))


def write_xlsx(path, tables):
    """tables は (シート名, 行のリスト, 見出しの行か None) の並び。セルは値か FormulaCell。

    4つ目に、行のリストと同じ形の Style の並び、5つ目に FilterRange を付けられる(None でもよい)。
    """
    tables = [(*table, None, None)[:5] for table in tables]
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.formula import ArrayFormula

    for name, rows, names, _styles, _filter in tables:  # openpyxl は越えても黙って書き、Excel で開けないファイルになる
        height = len(rows) + (names is not None)
        width = max([len(row) for row in rows] + [len(names or ())])
        if height > XLSX_MAX_ROWS or width > XLSX_MAX_COLUMNS:
            raise FileError(f"シート「{name}」は {height:,} 行 × {width:,} 列で、Excel の上限"
                            f"({XLSX_MAX_ROWS:,} 行 × {XLSX_MAX_COLUMNS:,} 列)を越えています。csv か txt でエクスポートしてください。")
    book = openpyxl.Workbook(write_only=True)
    results, fonts, fills = {}, {}, {}
    for index, (name, rows, names, styles, chosen) in enumerate(tables, 1):
        sheet = book.create_sheet(name)
        if chosen is not None:
            sheet.auto_filter.ref = range_label(*chosen.rect)
            sheet.auto_filter.filterColumn = [_filter_column(*entry) for entry in chosen.conditions]
            for row in chosen.hidden:
                sheet.row_dimensions[row + 1].hidden = True
        written_results = results.setdefault(f"xl/worksheets/sheet{index}.xml", [])

        def cell(value, col=0, row=0):
            if type(value) is FormulaCell:
                written_results.append(value.value)
                text = _file_formula(value.text)
                if value.array:
                    place = f"{column_letters(col)}{row}"
                    text = ArrayFormula(place, text)
                written = WriteOnlyCell(sheet, value=text)
                written.data_type = "f"
                if isinstance(value.value, dt.datetime):
                    written.number_format = _date_format(value.value)
                return written
            if type(value) is CellError and value != "#CIRC!":
                written = WriteOnlyCell(sheet, value=str(value))
                written.data_type = "e"
                return written
            if isinstance(value, str):
                written = WriteOnlyCell(sheet, value=_ILLEGAL_XLSX.sub("", value))
                # = で始まる文字が式になったり、#N/A がエラーになったりしないよう、文字として書く
                written.data_type = "s"
                return written
            if isinstance(value, dt.datetime):
                written = WriteOnlyCell(sheet, value=value)
                written.number_format = _date_format(value)
                return written
            return value

        def styled(content, style):
            written = content if hasattr(content, "number_format") else WriteOnlyCell(sheet, value=content)
            if style.format:
                written.number_format = normalized(style.format) or "General"  # 読めない形があると、Excel が開けない
            if style.bold or style.color:
                written.font = fonts.setdefault((style.bold, style.color), Font(
                    name="Calibri", size=11, scheme="minor", bold=style.bold, color="FF" + style.color[1:].upper() if style.color else None))
            if style.fill:
                written.fill = fills.setdefault(style.fill, PatternFill("solid", fgColor="FF" + style.fill[1:].upper()))
            return written

        if names is not None:
            sheet.append([cell(text) if text else None for text in names])
        for number, row in enumerate(rows, 1 if names is None else 2):
            line = [cell(value, col, number) for col, value in enumerate(row)]
            if styles is not None:
                for col, style in enumerate(styles[number - (1 if names is None else 2)]):
                    if style != PLAIN:
                        line[col] = styled(line[col], style)
            sheet.append(line)
    with_formulas = any(results.values())
    if with_formulas:
        book.calculation.fullCalcOnLoad = True  # Excel で開いたときに、Excel の計算で入れ直してもらう
    try:
        book.save(path)
        if with_formulas:
            _fill_results(path, results)
    except OSError as e:
        raise FileError(_write_error(path, e)) from e


def _date_format(value):
    return "yyyy/mm/dd" if value.time() == dt.time() else "yyyy/mm/dd hh:mm:ss"


def _write_error(path, error):
    if isinstance(error, PermissionError):
        return f"書き込めません。{os.path.basename(path)} を Excel などで開いていないか確かめてください。"
    return f"書き込めません: {error.strerror or error}"
