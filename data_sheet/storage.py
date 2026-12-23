"""ブックと、プロジェクトファイル(.gra)に入れる JSON の値の変換。"""
import datetime as dt

from .workbook import Column, Link, LinkColumn, Sheet, Workbook

FORMAT = 1


class StorageError(Exception):
    pass


def _encode(value):
    return {"d": value.isoformat()} if isinstance(value, dt.datetime) else value


def _decode(value):
    return dt.datetime.fromisoformat(value["d"]) if isinstance(value, dict) else value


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
        if sheet.row_ids != list(range(sheet.row_count)):
            data["row_ids"] = list(sheet.row_ids)
        sheets.append(data)
    links = [{
        "dataset": link.dataset_id, "sheet": link.sheet_id, "first": link.first_row, "last": link.last_row,
        "header": link.header_row, "dataset_name": link.dataset_name,
        "columns": [{"id": c.column_id, "name": c.name, "title": c.title, "raw": c.raw} for c in link.columns],
    } for link in book.links]
    return {"format": FORMAT, "active": book.active_id, "next_sheet": book.next_sheet_id,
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
        ) for entry in data["links"]]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise StorageError("プロジェクトに入っているシートのデータが壊れています。") from e
    book = Workbook(sheets, links)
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
    sheet.next_row_id = max(data["next_row"], max(sheet.row_ids, default=-1) + 1)
    sheet.next_column_id = max(data["next_column"], max((c.id for c in sheet.columns), default=-1) + 1)
    return sheet
