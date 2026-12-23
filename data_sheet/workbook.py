"""シートのデータと、元に戻せる操作。Qt にも本体にも依存しない。

変更はすべて Workbook.run(command) を通す。行と列は番号で指すが、それぞれ変わらない id も持つ:
- 行の id はデータセットの df の index になる。途中に行を挿入しても、本体の「除外した行」が指す行がずれない。
- 列の id はデータセットとのつながり(Link)が使う。列を動かしても、つながりが切れない。
"""
from collections import namedtuple
from dataclasses import dataclass, field

HISTORY_LIMIT = 200

# kind: "cells"(rows / cols の範囲の値)、"names"(列の名前)、"rows" / "columns"(行・列の増減や移動)、"sheets"
Change = namedtuple("Change", "kind sheet_id rows cols", defaults=(None, None))


@dataclass
class Column:
    id: int
    name: str = ""
    cells: list = field(default_factory=list)


class Sheet:
    def __init__(self, sheet_id, name):
        self.id = sheet_id
        self.name = name
        self.columns = []
        self.row_ids = []
        self.next_row_id = 0
        self.next_column_id = 0

    @classmethod
    def from_rows(cls, sheet_id, name, rows, names=(), row_ids=None):
        """長さの違う行も受け付ける。"""
        sheet = cls(sheet_id, name)
        width = max([len(names), *(len(row) for row in rows)]) if rows else len(names)
        padded = [list(row) + [None] * (width - len(row)) if len(row) < width else row for row in rows]
        cells = [list(column) for column in zip(*padded)] if rows else [[] for _ in range(width)]
        sheet.columns = [Column(i, names[i] if i < len(names) else "", cells[i]) for i in range(width)]
        sheet.next_column_id = width
        sheet.row_ids = list(range(len(rows))) if row_ids is None else list(row_ids)
        sheet.next_row_id = max(sheet.row_ids, default=-1) + 1
        return sheet

    @property
    def row_count(self):
        return len(self.row_ids)

    @property
    def column_count(self):
        return len(self.columns)

    def cell(self, row, col):
        if col < len(self.columns) and row < len(self.row_ids):
            return self.columns[col].cells[row]
        return None

    def column_name(self, col):
        return self.columns[col].name if col < len(self.columns) else ""

    def column_index(self, column_id):
        for index, column in enumerate(self.columns):
            if column.id == column_id:
                return index
        return None

    def block(self, r0, c0, r1, c1):
        """両端を含む範囲の値(行のリスト)。"""
        return [[self.cell(r, c) for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]

    def used_rows(self, cols=None):
        """最後の空でない行の次の番号。"""
        columns = self.columns if cols is None else [self.columns[c] for c in cols if c < len(self.columns)]
        for row in range(self.row_count - 1, -1, -1):
            if any(column.cells[row] is not None for column in columns):
                return row + 1
        return 0

    def used_columns(self):
        for index in range(len(self.columns) - 1, -1, -1):
            column = self.columns[index]
            if column.name or any(value is not None for value in column.cells):
                return index + 1
        return 0

    def is_empty(self):
        return self.used_columns() == 0

    # 以下はコマンドだけが呼ぶ

    def ensure_size(self, rows, cols):
        while len(self.columns) < cols:
            self.columns.append(self.new_column())
        missing = rows - len(self.row_ids)
        if missing > 0:
            self.row_ids.extend(self.new_row_ids(missing))
            for column in self.columns:
                column.cells.extend([None] * missing)

    def new_column(self):
        column = Column(self.next_column_id, "", [None] * len(self.row_ids))
        self.next_column_id += 1
        return column

    def new_row_ids(self, count):
        ids = list(range(self.next_row_id, self.next_row_id + count))
        self.next_row_id += count
        return ids

    def put_block(self, r0, c0, block):
        for offset, column in enumerate(self.columns[c0:c0 + len(block[0])]):
            column.cells[r0:r0 + len(block)] = [row[offset] for row in block]


@dataclass
class LinkColumn:
    """つながりの1列。column_id が None なら行番号(1, 2, 3 …)。"""
    column_id: int | None
    name: str           # データセットの df での今の列名
    title: str = ""     # 見出しのセルが消えたときに使う、最後に分かっていた名前
    raw: bool = False   # 描画に使わない列。数値と文字が混ざっていても、そのまま渡す


@dataclass
class Link:
    """シートの範囲と、本体のデータセットのつながり。last_row が None なら列の最後まで。"""
    dataset_id: str
    sheet_id: int
    columns: list
    first_row: int = 0
    last_row: int | None = None
    header_row: int | None = None
    dataset_name: str = ""  # こちらで付けた名前。本体で変えられていなければ、見出しの変更に合わせて直す

    @property
    def is_empty(self):
        return self.last_row is not None and self.last_row < self.first_row

    def rows_inserted(self, at, count):
        if self.header_row is not None and at <= self.header_row:
            self.header_row += count
        # 列の最後までのつながりは、先頭に挿入した行もデータに含める
        if at < self.first_row or (at == self.first_row and self.last_row is not None):
            self.first_row += count
        if self.last_row is not None and at <= self.last_row:
            self.last_row += count

    def rows_deleted(self, at, count):
        end = at + count
        if self.header_row is not None:
            if at <= self.header_row < end:
                self.header_row = None
            elif self.header_row >= end:
                self.header_row -= count
        if self.first_row >= end:
            self.first_row -= count
        elif self.first_row > at:
            self.first_row = at
        if self.last_row is not None:
            if self.last_row >= end:
                self.last_row -= count
            elif self.last_row >= at:
                self.last_row = at - 1

    def row_state(self):
        return self.first_row, self.last_row, self.header_row

    def restore_rows(self, state):
        self.first_row, self.last_row, self.header_row = state


class Workbook:
    def __init__(self, sheets=None, links=None):
        self.sheets = list(sheets or [])
        self.links = list(links or [])
        self.next_sheet_id = max((s.id for s in self.sheets), default=0) + 1
        self.active_id = self.sheets[0].id if self.sheets else None
        self.revision = 0      # 保存するものが変わるたびに増える
        self.listeners = []    # callback(changes)
        self._undo = []
        self._redo = []
        if not self.sheets:
            sheet = self.create_sheet()
            self.sheets.append(sheet)
            self.active_id = sheet.id

    def create_sheet(self, name=None, rows=(), names=(), row_ids=None):
        """ブックにはまだ入れない(AddSheet で入れる)。"""
        sheet = Sheet.from_rows(self.next_sheet_id, self.unique_sheet_name(name), list(rows), names, row_ids)
        self.next_sheet_id += 1
        return sheet

    def unique_sheet_name(self, name=None, ignore=None):
        used = {s.name.lower() for s in self.sheets if s is not ignore}
        if name is None:
            number = 1
            while f"sheet{number}" in used:
                number += 1
            return f"Sheet{number}"
        name = clean_sheet_name(name)
        candidate, number = name, 2
        while candidate.lower() in used:
            suffix = f" ({number})"
            candidate, number = name[:31 - len(suffix)] + suffix, number + 1
        return candidate

    def sheet(self, sheet_id):
        return next((s for s in self.sheets if s.id == sheet_id), None)

    @property
    def active(self):
        return self.sheet(self.active_id) or self.sheets[0]

    def is_blank(self):
        return not self.links and all(s.is_empty() for s in self.sheets) and len(self.sheets) == 1

    def link_for(self, dataset_id):
        return next((link for link in self.links if link.dataset_id == dataset_id), None)

    def add_link(self, link):
        self.links.append(link)
        self.revision += 1

    def remove_link(self, link):
        self.links.remove(link)
        self.revision += 1

    # 履歴

    def run(self, command):
        changes = command.do(self)
        self._undo.append(command)
        del self._undo[:-HISTORY_LIMIT]
        self._redo.clear()
        self._emit(changes)

    def undo(self):
        if not self._undo:
            return None
        command = self._undo.pop()
        changes = command.undo(self)
        self._redo.append(command)
        self._emit(changes)
        return command

    def redo(self):
        if not self._redo:
            return None
        command = self._redo.pop()
        changes = command.do(self)
        self._undo.append(command)
        self._emit(changes)
        return command

    @property
    def undo_text(self):
        return self._undo[-1].text if self._undo else None

    @property
    def redo_text(self):
        return self._redo[-1].text if self._redo else None

    def _emit(self, changes):
        self.revision += 1
        for listener in list(self.listeners):
            listener(changes)


def clean_sheet_name(name):
    """Excel で使えない文字と長さを直す。"""
    cleaned = "".join("_" if ch in "[]:*?/\\" else ch for ch in name).strip().strip("'")
    return cleaned[:31] or "Sheet"


class SetCells:
    """範囲を block(行のリスト)の値にする。足りない行・列は増やす。"""

    def __init__(self, sheet_id, r0, c0, block, text="セルの編集"):
        self.sheet_id, self.r0, self.c0, self.block, self.text = sheet_id, r0, c0, block, text
        self._old = None

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        rows, cols = len(self.block), len(self.block[0])
        sheet.ensure_size(self.r0 + rows, self.c0 + cols)
        if self._old is None:
            self._old = sheet.block(self.r0, self.c0, self.r0 + rows - 1, self.c0 + cols - 1)
        return self._put(sheet, self.block)

    def undo(self, book):
        return self._put(book.sheet(self.sheet_id), self._old)

    def _put(self, sheet, block):
        sheet.put_block(self.r0, self.c0, block)
        return [Change("cells", sheet.id, (self.r0, self.r0 + len(block) - 1), (self.c0, self.c0 + len(block[0]) - 1))]


class SetNames:
    """列の名前を変える。names は {列の番号: 名前}。"""

    def __init__(self, sheet_id, names, text="見出しの変更"):
        self.sheet_id, self.names, self.text = sheet_id, dict(names), text
        self._old = None

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.ensure_size(0, max(self.names) + 1)
        if self._old is None:
            self._old = {col: sheet.columns[col].name for col in self.names}
        return self._put(sheet, self.names)

    def undo(self, book):
        return self._put(book.sheet(self.sheet_id), self._old)

    @staticmethod
    def _put(sheet, names):
        for col, name in names.items():
            sheet.columns[col].name = name
        return [Change("names", sheet.id, None, (min(names), max(names)))]


class InsertRows:
    def __init__(self, sheet_id, at, count, text="行の挿入"):
        self.sheet_id, self.at, self.count, self.text = sheet_id, at, count, text
        self._ids = None  # やり直しで同じ id に戻す

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.ensure_size(self.at, 0)
        if self._ids is None:
            self._ids = sheet.new_row_ids(self.count)
        _insert_rows(book, sheet, self.at, self._ids, [[None] * self.count for _ in sheet.columns])
        return [Change("rows", sheet.id, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        _delete_rows(book, sheet, self.at, self.count)
        return [Change("rows", sheet.id, (self.at, None))]


class DeleteRows:
    def __init__(self, sheet_id, at, count, text="行の削除"):
        self.sheet_id, self.at, self.count, self.text = sheet_id, at, count, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._links = {link.dataset_id: link.row_state() for link in book.links if link.sheet_id == sheet.id}
        self._removed = _delete_rows(book, sheet, self.at, self.count)
        return [Change("rows", sheet.id, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        _insert_rows(book, sheet, self.at, *self._removed)
        # 削った範囲は挿入の逆算では戻らないので、削除の前の範囲に戻す(後から作ったつながりは逆算のまま)
        for link in book.links:
            if link.sheet_id == sheet.id and link.dataset_id in self._links:
                link.restore_rows(self._links[link.dataset_id])
        return [Change("rows", sheet.id, (self.at, None))]


def _insert_rows(book, sheet, at, ids, cells):
    sheet.row_ids[at:at] = ids
    for index, column in enumerate(sheet.columns):
        # 削除のあとに増えた列には、戻す値が無い
        column.cells[at:at] = cells[index] if index < len(cells) else [None] * len(ids)
    for link in book.links:
        if link.sheet_id == sheet.id:
            link.rows_inserted(at, len(ids))


def _delete_rows(book, sheet, at, count):
    end = at + count
    ids = sheet.row_ids[at:end]
    del sheet.row_ids[at:end]
    cells = []
    for column in sheet.columns:
        cells.append(column.cells[at:end])
        del column.cells[at:end]
    for link in book.links:
        if link.sheet_id == sheet.id:
            link.rows_deleted(at, count)
    return ids, cells


class InsertColumns:
    def __init__(self, sheet_id, at, count, text="列の挿入"):
        self.sheet_id, self.at, self.count, self.text = sheet_id, at, count, text
        self._columns = None

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.ensure_size(0, self.at)
        if self._columns is None:
            self._columns = [sheet.new_column() for _ in range(self.count)]
        sheet.columns[self.at:self.at] = self._columns
        return [Change("columns", sheet.id, None, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        del sheet.columns[self.at:self.at + self.count]
        return [Change("columns", sheet.id, None, (self.at, None))]


class DeleteColumns:
    def __init__(self, sheet_id, at, count, text="列の削除"):
        self.sheet_id, self.at, self.count, self.text = sheet_id, at, count, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._removed = sheet.columns[self.at:self.at + self.count]
        del sheet.columns[self.at:self.at + self.count]
        return [Change("columns", sheet.id, None, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        for column in self._removed:  # 削除のあとに行が増えていれば、その分を足す
            column.cells.extend([None] * (len(sheet.row_ids) - len(column.cells)))
        sheet.columns[self.at:self.at] = self._removed
        return [Change("columns", sheet.id, None, (self.at, None))]


class MoveColumns:
    """at から count 列を、今の並びで target 列の前に移す。"""

    def __init__(self, sheet_id, at, count, target, text="列の移動"):
        self.sheet_id, self.at, self.count, self.target, self.text = sheet_id, at, count, target, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.ensure_size(0, max(self.at + self.count, self.target))
        self._to = self.target - self.count if self.target > self.at else self.target
        return self._move(sheet, self.at, self._to)

    def undo(self, book):
        return self._move(book.sheet(self.sheet_id), self._to, self.at)

    def _move(self, sheet, start, to):
        moved = sheet.columns[start:start + self.count]
        del sheet.columns[start:start + self.count]
        sheet.columns[to:to] = moved
        return [Change("columns", sheet.id, None, (min(start, to), None))]


class AddSheet:
    def __init__(self, sheet, index=None, text="シートの追加"):
        self.sheet, self.index, self.text = sheet, index, text

    def do(self, book):
        self._active = book.active_id
        if self.index is None:
            self.index = len(book.sheets)
        book.sheets.insert(self.index, self.sheet)
        book.active_id = self.sheet.id
        return [Change("sheets", self.sheet.id)]

    def undo(self, book):
        book.sheets.remove(self.sheet)
        book.active_id = self._active
        return [Change("sheets", self.sheet.id)]


class RemoveSheet:
    """つながりは残す(元に戻すと、また動き出す)。"""

    def __init__(self, sheet_id, text="シートの削除"):
        self.sheet_id, self.text = sheet_id, text

    def do(self, book):
        self._sheet = book.sheet(self.sheet_id)
        self._index = book.sheets.index(self._sheet)
        self._active = book.active_id
        book.sheets.remove(self._sheet)
        if book.active_id == self.sheet_id and book.sheets:
            book.active_id = book.sheets[min(self._index, len(book.sheets) - 1)].id
        return [Change("sheets", self.sheet_id)]

    def undo(self, book):
        book.sheets.insert(self._index, self._sheet)
        book.active_id = self._active
        return [Change("sheets", self.sheet_id)]


class RenameSheet:
    def __init__(self, sheet_id, name, text="シート名の変更"):
        self.sheet_id, self.name, self.text = sheet_id, name, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._old, sheet.name = sheet.name, book.unique_sheet_name(self.name, ignore=sheet)
        return [Change("sheets", self.sheet_id)]

    def undo(self, book):
        book.sheet(self.sheet_id).name = self._old
        return [Change("sheets", self.sheet_id)]


class MoveSheet:
    def __init__(self, sheet_id, index, text="シートの並べ替え"):
        self.sheet_id, self.index, self.text = sheet_id, index, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._old = book.sheets.index(sheet)
        return self._move(book, sheet, self.index)

    def undo(self, book):
        return self._move(book, book.sheet(self.sheet_id), self._old)

    @staticmethod
    def _move(book, sheet, index):
        book.sheets.remove(sheet)
        book.sheets.insert(index, sheet)
        return [Change("sheets", sheet.id)]


class Group:
    """複数のコマンドを1回分にまとめる。"""

    def __init__(self, commands, text):
        self.commands, self.text = list(commands), text

    def do(self, book):
        return [change for command in self.commands for change in command.do(book)]

    def undo(self, book):
        return [change for command in reversed(self.commands) for change in command.undo(book)]
