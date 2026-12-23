"""ブックと、プロジェクトファイル(.gra)に入れる JSON の値の変換。"""
import datetime as dt

from .address import cell_label
from .filters import Compare, Filter, Values
from .formula import FormulaSyntaxError, bounds, inside
from .styles import PLAIN, Style
from .values import ERRORS, CellError
from .workbook import Column, Link, LinkColumn, Sheet, Workbook

FORMAT = 2
PLAIN_FORMAT = 1  # 数式の無いブックはこの形で書く(v0.1 でもそのまま開ける)


class StorageError(Exception):
    pass


def _encode(value):
    return {"d": value.isoformat()} if isinstance(value, dt.datetime) else value


def _decode(value):
    if isinstance(value, dict):
        return dt.datetime.fromisoformat(value["d"])
    return CellError(value) if isinstance(value, str) and value in ERRORS else value


def _encode_formulas(book, sheet, col, column):
    """[式の文字, その式を書いた行, [始まりの行, 数, …]] の並び。下へコピーした式は1つにまとまる。"""
    rows_of = {}
    for row, row_id in enumerate(sheet.row_ids):
        formula = column.formulas.get(row_id)
        if formula is not None:
            rows_of.setdefault(formula, []).append(row)
    entries = []
    for formula, rows in rows_of.items():
        # 端の行では参照が表の外に出て #REF! と書かれてしまうので、全部が表に収まる行で書く
        home = next((row for row in (rows[0], rows[-1], rows[len(rows) // 2]) if _all_inside(formula, row, col)), None)
        if home is None:
            entries.extend([book.text_of(formula, row, col), row, [row, 1]] for row in rows)
            continue
        entries.append([book.text_of(formula, home, col), home, _runs(rows)])
    return entries


def _runs(rows):
    """昇順の番号を [始まり, 数, …] にする。"""
    runs = []
    for row in rows:
        if runs and row == runs[-2] + runs[-1]:
            runs[-1] += 1
        else:
            runs += [row, 1]
    return runs


def _encode_styles(sheet, columns):
    """使っている書式の一覧を返し、列の側にはその番号を書く。書式を知らない版は、この項目を読み飛ばす。"""
    known = {PLAIN: 0}
    for column, data in zip(sheet.columns, columns):
        rows_of = {}
        for row, row_id in enumerate(sheet.row_ids):
            style = column.styles.get(row_id)
            if style is not None:
                rows_of.setdefault(style, []).append(row)
        if column.style != PLAIN or rows_of:
            data["style"] = [known.setdefault(column.style, len(known)),
                             [[known.setdefault(style, len(known)), _runs(rows)] for style, rows in rows_of.items()]]
    return [style._asdict() for style in known]


def _decode_styles(sheet, data):
    known = [Style(**{name: entry[name] for name in Style._fields if name in entry}) for entry in data["styles"]]
    for column, stored in zip(sheet.columns, data["columns"]):
        if "style" in stored:
            whole, entries = stored["style"]
            column.style = known[whole]
            for number, runs in entries:
                for start, count in zip(runs[::2], runs[1::2]):
                    column.styles.update(dict.fromkeys(sheet.row_ids[start:start + count], known[number]))


def _encode_filter(sheet):
    chosen = sheet.filter
    return {"first": chosen.first_row, "last": chosen.last_row, "columns": list(chosen.column_ids),
            "hidden": _runs(sheet.hidden_rows()),
            "conditions": [[i, {"values": sorted(c.shown)} if isinstance(c, Values) else
                            {"tests": [list(test) for test in c.tests], "either": c.either}]
                           for i, c in chosen.conditions.items()]}


def _decode_filter(sheet, data):
    conditions = {i: Values(frozenset(c["values"])) if "values" in c else
                  Compare(tuple((name, text) for name, text in c["tests"]), bool(c["either"]))
                  for i, c in data["conditions"]}
    for condition in conditions.values():
        condition.test()  # 知らない条件なら、ここで読めないと分かる
    sheet.filter = Filter(data["first"], data["last"], tuple(data["columns"]), conditions)
    runs = data["hidden"]
    sheet.hidden = frozenset(i for start, count in zip(runs[::2], runs[1::2]) for i in sheet.row_ids[start:start + count])


def _all_inside(formula, row, col):
    return all(inside(*bounds(ref, row, col)) for ref in formula.refs if hasattr(ref, "sheet"))


def _decode_formulas(book, sheet, col, column, entries):
    for text, home, runs in entries:
        try:
            formula = book.read_formula(text, home, col)
        except FormulaSyntaxError as e:
            raise StorageError(f"シート「{sheet.name}」の {cell_label(home, col)} の数式を読めません: {text}") from e
        for start, count in zip(runs[::2], runs[1::2]):
            column.formulas.update(dict.fromkeys(sheet.row_ids[start:start + count], formula))


def _trimmed(cells):
    end = len(cells)
    while end and cells[end - 1] is None:
        end -= 1
    return [_encode(value) for value in cells[:end]]


def to_data(book):
    """空のブックは None(何か入れると、空のタブを閉じるときにも保存の確認が出る)。"""
    if book.is_blank():
        return None
    sheets = []
    for sheet in book.sheets:
        data = {
            "id": sheet.id, "name": sheet.name, "rows": sheet.row_count,
            "next_row": sheet.next_row_id, "next_column": sheet.next_column_id,
            "columns": [{"id": c.id, "name": c.name, "cells": _trimmed(c.cells)} for c in sheet.columns],
        }
        for col, column in enumerate(sheet.columns):
            if column.formulas:
                data["columns"][col]["formulas"] = _encode_formulas(book, sheet, col, column)
        if any(sheet.frozen):
            data["frozen"] = list(sheet.frozen)
        if sheet.filter is not None:
            data["filter"] = _encode_filter(sheet)
        if sheet.has_styles():
            data["styles"] = _encode_styles(sheet, data["columns"])
        if sheet.row_ids != list(range(sheet.row_count)):
            data["row_ids"] = list(sheet.row_ids)
        sheets.append(data)
    links = [{
        "dataset": link.dataset_id, "sheet": link.sheet_id, "first": link.first_row, "last": link.last_row,
        "header": link.header_row, "dataset_name": link.dataset_name,
        "columns": [{"id": c.column_id, "name": c.name, "title": c.title, "raw": c.raw} for c in link.columns],
        **({"aside": {name: [[i, _encode(v)] for i, v in values.items()] for name, values in link.aside.items()}}
           if link.aside else {}),
    } for link in book.links]
    form = FORMAT if any(sheet.has_formulas() for sheet in book.sheets) else PLAIN_FORMAT
    return {"format": form, "active": book.active_id, "next_sheet": book.next_sheet_id,
            "sheets": sheets, "links": links}


def from_data(data):
    if data is None:
        return Workbook()
    if not isinstance(data, dict) or not isinstance(data.get("format"), int):
        raise StorageError("プロジェクトに入っているシートのデータを読めません。")
    if data["format"] > FORMAT:
        raise StorageError("新しい版のデータシートで保存されたプロジェクトです。プラグインを更新してください。")
    try:
        sheets = [_sheet(entry) for entry in data["sheets"]]
        links = [Link(
            entry["dataset"], entry["sheet"],
            [LinkColumn(c["id"], c["name"], c.get("title", ""), c.get("raw", False)) for c in entry["columns"]],
            entry["first"], entry["last"], entry["header"], entry.get("dataset_name", ""),
            {name: {i: _decode(v) for i, v in values} for name, values in entry.get("aside", {}).items()},
        ) for entry in data["links"]]
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        raise StorageError("プロジェクトに入っているシートのデータが壊れています。") from e
    book = Workbook(sheets, links)
    try:
        for sheet, entry in zip(sheets, data["sheets"]):
            for col, (column, stored) in enumerate(zip(sheet.columns, entry["columns"])):
                _decode_formulas(book, sheet, col, column, stored.get("formulas", ()))
    except (TypeError, ValueError) as e:
        raise StorageError("プロジェクトに入っているシートのデータが壊れています。") from e
    book.next_sheet_id = max(book.next_sheet_id, data.get("next_sheet", 0))
    if book.sheet(data.get("active")) is not None:
        book.active_id = data["active"]
    return book


def _sheet(data):
    sheet = Sheet(data["id"], data["name"])
    rows = data["rows"]
    sheet.row_ids = list(data.get("row_ids") or range(rows))
    if len(sheet.row_ids) != rows:
        raise ValueError("row_ids")
    for entry in data["columns"]:
        cells = [_decode(value) for value in entry["cells"]]
        cells.extend([None] * (rows - len(cells)))
        sheet.columns.append(Column(entry["id"], entry["name"], cells))
    if "frozen" in data:
        rows, cols = data["frozen"]
        sheet.frozen = (max(int(rows), 0), max(int(cols), 0))
    if "styles" in data:
        _decode_styles(sheet, data)
    if "filter" in data:
        _decode_filter(sheet, data["filter"])
    sheet.next_row_id = max(data["next_row"], max(sheet.row_ids, default=-1) + 1)
    sheet.next_column_id = max(data["next_column"], max((c.id for c in sheet.columns), default=-1) + 1)
    return sheet
