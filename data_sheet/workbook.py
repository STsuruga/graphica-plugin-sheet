"""シートのデータと、元に戻せる操作。Qt にも本体にも依存しない。

変更はすべて Workbook.run(command) を通す。行と列は番号で指すが、それぞれ変わらない id も持つ:
- 行の id はデータセットの df の index になる。途中に行を挿入しても、本体の「除外した行」が指す行がずれない。
- 数式は Column.formulas に置き、cells には計算した値を入れる。値を読む側(グラフ・統計など)は数式を知らなくてよい。
  コピーや編集のように中身ごと扱う側は content / content_block を使う(数式のセルでは Formula が返る)。
- 列の id はデータセットとのつながり(Link)が使う。列を動かしても、つながりが切れない。
"""
from bisect import bisect_right
from collections import namedtuple
from dataclasses import dataclass, field

from .formula import Formula, formula_text, looks_like_formula, move_formula, parse_formula
from .recalc import Engine
from .styles import PLAIN

HISTORY_LIMIT = 200

# kind: "cells"(rows / cols の範囲の値)、"names"(列の名前)、"rows" / "columns"(行・列の増減や移動)、
# "filter"(見せる行)、"sheets"
# moved は、並べ替えで中身だけが動いたときの {元の行の id: 移った先の行の id}
Change = namedtuple("Change", "kind sheet_id rows cols moved", defaults=(None, None, None))


@dataclass
class Column:
    id: int
    name: str = ""
    cells: list = field(default_factory=list)
    formulas: dict = field(default_factory=dict)  # {行の id: Formula}
    style: object = PLAIN                         # 列全体の書式
    styles: dict = field(default_factory=dict)    # {行の id: Style}。列の書式と違うセルだけ。消した行の分も残る(元に戻せる)


class Sheet:
    def __init__(self, sheet_id, name):
        self.id = sheet_id
        self.name = name
        self.columns = []
        self.row_ids = []
        self.next_row_id = 0
        self.next_column_id = 0
        self.frozen = (0, 0)  # スクロールしても残す、先頭の行と列の数
        self.filter = None         # filters.Filter
        self.hidden = frozenset()  # フィルターで隠した行の id。消した行の分も残る(元に戻せる)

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

    def formula(self, row, col):
        if col < len(self.columns) and row < len(self.row_ids):
            return self.columns[col].formulas.get(self.row_ids[row])
        return None

    def style(self, row, col):
        if col >= len(self.columns):
            return PLAIN
        column = self.columns[col]
        if column.styles and row < len(self.row_ids):
            return column.styles.get(self.row_ids[row], column.style)
        return column.style

    def style_block(self, rows, cols):
        """rows × cols の書式。どれも標準なら None。"""
        block = [[self.style(r, c) for c in cols] for r in rows] if self.has_styles(cols) else None
        return block if block and any(style != PLAIN for line in block for style in line) else None

    def has_styles(self, cols=None):
        columns = self.columns if cols is None else [self.columns[c] for c in cols if c < len(self.columns)]
        return any(column.styles or column.style != PLAIN for column in columns)

    def content(self, row, col):
        """数式のセルなら Formula、そうでなければ値。"""
        return self.formula(row, col) or self.cell(row, col)

    def content_block(self, r0, c0, r1, c1):
        if not any(column.formulas for column in self.columns[c0:c1 + 1]):
            return self.block(r0, c0, r1, c1)
        return [[self.content(r, c) for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]

    def has_formulas(self):
        return any(column.formulas for column in self.columns)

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

    def shown_rows(self, r0, r1):
        """r0〜r1 行目のうち、フィルターで隠れていない行。"""
        rows = range(r0, r1 + 1)
        if not self.hidden:
            return rows
        ids, count = self.row_ids, len(self.row_ids)
        return [row for row in rows if row >= count or ids[row] not in self.hidden]

    def shown_from(self, r0, count):
        """r0 行目から下の、隠れていない count 行。"""
        shown = list(self.shown_rows(r0, max(self.row_count, r0) - 1)[:count])
        return shown + list(range(max(self.row_count, r0), max(self.row_count, r0) + count - len(shown)))

    def hidden_rows(self):
        return [row for row, row_id in enumerate(self.row_ids) if row_id in self.hidden] if self.hidden else []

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
        """数式のセルの値は、このあとの再計算で入る。"""
        ids = self.row_ids[r0:r0 + len(block)]
        for offset, column in enumerate(self.columns[c0:c0 + len(block[0])]):
            values = [row[offset] for row in block]
            if column.formulas:
                for row_id in ids:
                    column.formulas.pop(row_id, None)
            if any(type(value) is Formula for value in values):
                column.formulas.update((i, value) for i, value in zip(ids, values) if type(value) is Formula)
                values = [None if type(value) is Formula else value for value in values]
            column.cells[r0:r0 + len(block)] = values


def shifted_by_insert(first, last, at, count):
    """at に count 行を入れたあとの、行の範囲。last が None(列の最後まで)なら、先頭に入れた行も含める。"""
    if at < first or (at == first and last is not None):
        first += count
    return first, last + count if last is not None and at <= last else last


def shifted_by_delete(first, last, at, count):
    end = at + count
    first = first - count if first >= end else min(first, at)
    if last is not None and last >= at:
        last = last - count if last >= end else at - 1
    return first, last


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
    # 本体で足した列(計算した列など)の、フィルターで隠れている行の値 {列名: {行の id: 値}}。また見せたときに戻す
    aside: dict = field(default_factory=dict)

    @property
    def is_empty(self):
        return self.last_row is not None and self.last_row < self.first_row

    def rows_inserted(self, at, count):
        if self.header_row is not None and at <= self.header_row:
            self.header_row += count
        self.first_row, self.last_row = shifted_by_insert(self.first_row, self.last_row, at, count)

    def rows_deleted(self, at, count):
        end = at + count
        if self.header_row is not None:
            if at <= self.header_row < end:
                self.header_row = None
            elif self.header_row >= end:
                self.header_row -= count
        self.first_row, self.last_row = shifted_by_delete(self.first_row, self.last_row, at, count)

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
        self.engine = Engine(self)
        self._undo = []
        self._redo = []
        if not self.sheets:
            sheet = self.create_sheet()
            self.sheets.append(sheet)
            self.active_id = sheet.id

    def create_sheet(self, name=None, rows=(), names=(), row_ids=None, replacing=None):
        """ブックにはまだ入れない(AddSheet で入れる)。"""
        sheet = Sheet.from_rows(self.next_sheet_id, self.unique_sheet_name(name, replacing), list(rows), names, row_ids)
        self.next_sheet_id += 1
        return sheet

    def unique_sheet_name(self, name=None, ignore=None):
        """ignore は、これから消すか名前を変えるシート。"""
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

    # 数式

    def sheet_name(self, sheet_id):
        sheet = self.sheet(sheet_id)
        return None if sheet is None else sheet.name

    def sheet_id_named(self, name):
        return next((s.id for s in self.sheets if s.name.casefold() == name.casefold()), None)

    def read_formula(self, text, row, col):
        """「=…」と書かれた文字の Formula。式でなければ None、読めなければ FormulaSyntaxError。"""
        return self.formula_from(text, row, col, self.sheet_id_named)

    @staticmethod
    def formula_from(text, row, col, sheet_id_of):
        if not isinstance(text, str) or not looks_like_formula(text):
            return None
        return parse_formula(text, row, col, sheet_id_of)

    def text_of(self, formula, row, col):
        return formula_text(formula, row, col, self.sheet_name)

    def move_references(self, sheet_id, move, place):
        """全部の数式の参照を付け替える。行・列の増減の後に呼び、place は今の番地から前の番地を求める関数。

        変えた式の [(列, 行の id, 前の Formula)] を返す(restore_formulas で元に戻せる)。
        """
        before = []
        for sheet in self.sheets:
            for col, column in enumerate(sheet.columns):
                if not column.formulas:
                    continue
                for row, row_id in enumerate(sheet.row_ids):
                    formula = column.formulas.get(row_id)
                    if formula is None or not formula.refs:
                        continue
                    old = place(sheet.id, row, col) if sheet.id == sheet_id else (row, col)
                    moved = move_formula(formula, old, (row, col), sheet.id, sheet.id, move)
                    if moved is not formula:
                        before.append((column, row_id, formula))
                        column.formulas[row_id] = moved
        return before

    @staticmethod
    def restore_formulas(before):
        for column, row_id, formula in before:
            column.formulas[row_id] = formula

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
        changes = changes + self.engine.recalculate(changes)
        changes = [change for change in changes if change.kind != "formulas"]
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
            self._old = sheet.content_block(self.r0, self.c0, self.r0 + rows - 1, self.c0 + cols - 1)
        return self._put(sheet, self.block)

    def undo(self, book):
        return self._put(book.sheet(self.sheet_id), self._old)

    def _put(self, sheet, block):
        sheet.put_block(self.r0, self.c0, block)
        return [Change("cells", sheet.id, (self.r0, self.r0 + len(block) - 1), (self.c0, self.c0 + len(block[0]) - 1))]


class SortCells(SetCells):
    """範囲の中身だけを並べ替える。order は、新しい順に並べた元の行の番号。"""

    def __init__(self, sheet_id, r0, c0, block, order, text="並べ替え"):
        super().__init__(sheet_id, r0, c0, block, text)
        self.order = order

    def do(self, book):
        return self._with_moves(book, super().do(book), False)

    def undo(self, book):
        return self._with_moves(book, super().undo(book), True)

    def _with_moves(self, book, changes, back):
        ids = book.sheet(self.sheet_id).row_ids
        moved = {ids[row]: ids[self.r0 + i] for i, row in enumerate(self.order)}
        if back:
            moved = {new: old for old, new in moved.items()}
        return [change._replace(moved=moved) for change in changes]


class SetFilter:
    """フィルターと、隠す行の id を替える(filters.set_filter で作る)。"""

    def __init__(self, sheet_id, chosen, hidden, text="フィルター"):
        self.sheet_id, self.state, self.text = sheet_id, (chosen, hidden), text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._old = sheet.filter, sheet.hidden
        sheet.filter, sheet.hidden = self.state
        return [Change("filter", self.sheet_id)]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.filter, sheet.hidden = self._old
        return [Change("filter", self.sheet_id)]


class _StyleCommand:
    """列ごとの書式を写しておいて、元に戻す。"""

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        cols = self._prepare(sheet)
        self._old = {c: (sheet.columns[c].style, dict(sheet.columns[c].styles)) for c in cols}
        self._apply(sheet)
        return [Change("styles", self.sheet_id)]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        for c, (style, styles) in self._old.items():
            sheet.columns[c].style, sheet.columns[c].styles = style, styles
        return [Change("styles", self.sheet_id)]


class ChangeStyles(_StyleCommand):
    """範囲の書式の一部を変える。rects は (r0, c0, r1, c1) の並びで、r1 が None なら列全体。changes は {項目: 値}。"""

    def __init__(self, sheet_id, rects, changes, text="書式"):
        self.sheet_id, self.rects, self.changes, self.text = sheet_id, rects, changes, text

    def _prepare(self, sheet):
        for _r0, _c0, r1, c1 in self.rects:
            sheet.ensure_size(0 if r1 is None else r1 + 1, c1 + 1)
        return sorted({c for _r0, c0, _r1, c1 in self.rects for c in range(c0, c1 + 1)})

    def _apply(self, sheet):
        for r0, c0, r1, c1 in self.rects:
            for column in sheet.columns[c0:c1 + 1]:
                if r1 is None:
                    column.style = column.style._replace(**self.changes)
                    column.styles = {i: style._replace(**self.changes) for i, style in column.styles.items()}
                else:
                    for row_id in sheet.row_ids[r0:r1 + 1]:
                        column.styles[row_id] = column.styles.get(row_id, column.style)._replace(**self.changes)
        for c in self._old:
            column = sheet.columns[c]
            column.styles = {i: style for i, style in column.styles.items() if style != column.style}


class PutStyles(_StyleCommand):
    """(r0, c0) から、書式の範囲を置く。"""

    def __init__(self, sheet_id, r0, c0, block, text="書式"):
        self.sheet_id, self.r0, self.c0, self.block, self.text = sheet_id, r0, c0, block, text

    def _prepare(self, sheet):
        sheet.ensure_size(self.r0 + len(self.block), self.c0 + len(self.block[0]))
        return range(self.c0, self.c0 + len(self.block[0]))

    def _apply(self, sheet):
        ids = sheet.row_ids[self.r0:self.r0 + len(self.block)]
        for offset, column in enumerate(sheet.columns[self.c0:self.c0 + len(self.block[0])]):
            for row_id, line in zip(ids, self.block):
                if line[offset] == column.style:
                    column.styles.pop(row_id, None)
                else:
                    column.styles[row_id] = line[offset]


class MoveCells:
    """切り取って貼り付ける。動かした数式は同じ番地を指し続け、動かしたセルを指す数式は新しい場所を指す(Excel と同じ)。"""

    def __init__(self, source, target, text="切り取って貼り付け"):
        """source は (シートの id, 最初の行, 最後の行, 列の並び)、target は (シートの id, 行, 列)。"""
        self.source, self.target, self.text = source, target, text

    def do(self, book):
        (source_id, r0, r1, cols), (target_id, row, col) = self.source, self.target
        source, target = book.sheet(source_id), book.sheet(target_id)
        source.ensure_size(r1 + 1, max(cols) + 1)
        target.ensure_size(row + r1 - r0 + 1, col + len(cols))
        self._old = target.content_block(row, col, row + r1 - r0, col + len(cols) - 1)
        self._cut = [source.content_block(r0, c, r1, c) for c in cols]
        place = {c: col + i for i, c in enumerate(cols)}

        def move(sheet_id, rows, columns):
            """動かした範囲にすっかり入っている参照だけを動かす。"""
            if sheet_id == source_id and rows and columns and r0 <= rows[0] and rows[1] <= r1:
                places = [place.get(c) for c in range(columns[0], columns[1] + 1)] if columns[1] - columns[0] < len(cols) \
                    else [None]
                if None not in places and places[-1] - places[0] == len(places) - 1:
                    return target_id, (rows[0] + row - r0, rows[1] + row - r0), (places[0], places[-1])
            return sheet_id, rows, columns

        self._formulas = book.move_references(source_id, move, lambda _sheet_id, r, c: (r, c))
        block = [[_carried(source.content(r, c), (r, c), (row + r - r0, col + i), source_id, target_id)
                  for i, c in enumerate(cols)] for r in range(r0, r1 + 1)]
        for c in cols:
            source.put_block(r0, c, [[None]] * (r1 - r0 + 1))
        target.put_block(row, col, block)
        return self._changes()

    def undo(self, book):
        (source_id, r0, _r1, cols), (target_id, row, col) = self.source, self.target
        book.sheet(target_id).put_block(row, col, self._old)
        for c, cells in zip(cols, self._cut):
            book.sheet(source_id).put_block(r0, c, cells)
        book.restore_formulas(self._formulas)
        return self._changes()

    def _changes(self):
        (source_id, r0, r1, cols), (target_id, row, col) = self.source, self.target
        changes = [Change("cells", source_id, (r0, r1), (c, c)) for c in cols]
        changes.append(Change("cells", target_id, (row, row + r1 - r0), (col, col + len(cols) - 1)))
        return changes + ([Change("formulas", 0)] if self._formulas else [])


def _carried(content, old, new, old_sheet, new_sheet):
    if type(content) is not Formula:
        return content
    return move_formula(content, old, new, old_sheet, new_sheet, lambda *place: place)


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
        _insert_rows(book, sheet, self.at, self._ids, [([None] * self.count, {}) for _ in sheet.columns])
        self._formulas = _shift_references(book, sheet.id, 0, self.at, self.count)
        return [Change("rows", sheet.id, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        _delete_rows(book, sheet, self.at, self.count)
        book.restore_formulas(self._formulas)
        return [Change("rows", sheet.id, (self.at, None))]


class DeleteRows:
    """at から count 行を消す。離れた行は runs(昇順の (始まり, 数) の並び)で渡すと、1回で済むので速い。"""

    def __init__(self, sheet_id, at=0, count=1, text="行の削除", runs=None):
        self.sheet_id, self.runs, self.text = sheet_id, list(runs or [(at, count)]), text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        linked = [link for link in book.links if link.sheet_id == sheet.id]
        self._links = {link.dataset_id: link.row_state() for link in linked}
        self._filter = sheet.filter
        self._ids = _without_runs(sheet.row_ids, self.runs)
        self._contents = []
        for column in sheet.columns:
            formulas = {i: column.formulas.pop(i) for i in self._ids if i in column.formulas} if column.formulas else {}
            self._contents.append((_without_runs(column.cells, self.runs), formulas))
        for at, count in reversed(self.runs):  # 下から順なら、残りの番号がずれない
            for link in linked:
                link.rows_deleted(at, count)
            if sheet.filter is not None:
                sheet.filter = sheet.filter.rows_deleted(at, count)
        self._formulas = self._close_references(book, sheet.id)
        return [Change("rows", sheet.id, (self.runs[0][0], None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        _with_runs(sheet.row_ids, self.runs, self._ids)
        for index, column in enumerate(sheet.columns):
            # 削除のあとに増えた列には、戻す値が無い
            cells, formulas = self._contents[index] if index < len(self._contents) else ([None] * len(self._ids), {})
            _with_runs(column.cells, self.runs, cells)
            column.formulas.update(formulas)
        book.restore_formulas(self._formulas)
        sheet.filter = self._filter
        for link in book.links:
            if link.sheet_id != sheet.id:
                continue
            # 削った範囲は挿入の逆算では戻らないので、削除の前の範囲に戻す(後から作ったつながりは逆算のまま)
            if link.dataset_id in self._links:
                link.restore_rows(self._links[link.dataset_id])
            else:
                for at, count in self.runs:
                    link.rows_inserted(at, count)
        return [Change("rows", sheet.id, (self.runs[0][0], None))]

    def _close_references(self, book, sheet_id):
        starts, gone_before = [at for at, _count in self.runs], [0]
        for _at, count in self.runs:
            gone_before.append(gone_before[-1] + count)
        firsts = [at - gone for at, gone in zip(starts, gone_before)]  # 消したあとの番号での、消した所

        def left_before(row):
            """row より上に残る行の数(= 残る行なら、消したあとの番号)。"""
            index = bisect_right(starts, row - 1) - 1
            if index < 0:
                return row
            at, count = self.runs[index]
            return row - gone_before[index] - min(count, row - at)

        def move(target, rows, cols):
            if target != sheet_id or rows is None:
                return target, rows, cols
            first, last = left_before(rows[0]), left_before(rows[1] + 1) - 1
            return (target, (first, last), cols) if first <= last else None

        def place(_sheet_id, row, col):
            """今の番地にあるセルの、消す前の番地。"""
            return row + gone_before[bisect_right(firsts, row)], col

        return book.move_references(sheet_id, move, place)


def _without_runs(values, runs):
    """values から runs の所を抜き、抜いたものを返す。"""
    removed, kept, end = [], [], 0
    for at, count in runs:
        kept += values[end:at]
        end = at + count
        removed += values[at:end]
    values[:] = kept + values[end:]
    return removed


def _with_runs(values, runs, removed):
    """_without_runs の逆。"""
    made, used, taken = [], 0, 0
    for at, count in runs:
        gap = at - len(made)
        made += values[used:used + gap]
        used += gap
        made += removed[taken:taken + count]
        taken += count
    values[:] = made + values[used:]


def _insert_rows(book, sheet, at, ids, contents):
    """contents は列ごとの (値, 数式)。"""
    sheet.row_ids[at:at] = ids
    if sheet.filter is not None:
        sheet.filter = sheet.filter.rows_inserted(at, len(ids))
    for index, column in enumerate(sheet.columns):
        # 削除のあとに増えた列には、戻す値が無い
        cells, formulas = contents[index] if index < len(contents) else ([None] * len(ids), {})
        column.cells[at:at] = cells
        column.formulas.update(formulas)
    for link in book.links:
        if link.sheet_id == sheet.id:
            link.rows_inserted(at, len(ids))


def _delete_rows(book, sheet, at, count):
    end = at + count
    ids = sheet.row_ids[at:end]
    del sheet.row_ids[at:end]
    if sheet.filter is not None:
        sheet.filter = sheet.filter.rows_deleted(at, count)
    contents = []
    for column in sheet.columns:
        formulas = {row_id: column.formulas.pop(row_id) for row_id in ids if row_id in column.formulas}
        contents.append((column.cells[at:end], formulas))
        del column.cells[at:end]
    for link in book.links:
        if link.sheet_id == sheet.id:
            link.rows_deleted(at, count)
    return ids, contents


def _spliced(span, at, count):
    """at に count 個を入れた(負なら at から消した)あとの範囲。全部消えたなら None。"""
    first, last = span
    if count > 0:
        return (first + count if first >= at else first), (last + count if last >= at else last)
    end = at - count
    if at <= first and last < end:
        return None
    first = first + count if first >= end else min(first, at)
    last = last + count if last >= end else at - 1 if last >= at else last
    return first, last


def _shift_references(book, sheet_id, axis, at, count):
    """行(axis 0)か列(axis 1)を増減したあとに、数式の参照を合わせる。"""
    def move(target, rows, cols):
        if target != sheet_id:
            return target, rows, cols
        spans = [rows, cols]
        if spans[axis] is not None:
            spans[axis] = _spliced(spans[axis], at, count)
            if spans[axis] is None:
                return None
        return target, *spans

    def place(_sheet_id, row, col):
        """今の番地にあるセルの、増減の前の番地。"""
        here = [row, col]
        if here[axis] >= at:
            here[axis] -= count  # 入れたばかりの行・列に数式は無い
        return tuple(here)

    return book.move_references(sheet_id, move, place)


class SortRows:
    """r0 行目からの行を、order(元の行の番号の並び)の順に入れ替える。行の id・数式・書式も一緒に動く。"""

    def __init__(self, sheet_id, r0, order, text="並べ替え"):
        self.sheet_id, self.r0, self.order, self.text = sheet_id, r0, order, text

    def do(self, book):
        return self._put(book, [row - self.r0 for row in self.order])

    def undo(self, book):
        back = [0] * len(self.order)
        for new, row in enumerate(self.order):
            back[row - self.r0] = new
        return self._put(book, back)

    def _put(self, book, order):
        sheet, r0 = book.sheet(self.sheet_id), self.r0
        end = r0 + len(order)
        for values in [sheet.row_ids] + [column.cells for column in sheet.columns]:
            old = values[r0:end]
            values[r0:end] = [old[i] for i in order]
        return [Change("rows", sheet.id, (r0, None))]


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
        self._formulas = _shift_references(book, sheet.id, 1, self.at, self.count)
        return [Change("columns", sheet.id, None, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        del sheet.columns[self.at:self.at + self.count]
        book.restore_formulas(self._formulas)
        return [Change("columns", sheet.id, None, (self.at, None))]


class DeleteColumns:
    def __init__(self, sheet_id, at, count, text="列の削除"):
        self.sheet_id, self.at, self.count, self.text = sheet_id, at, count, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        self._removed = sheet.columns[self.at:self.at + self.count]
        del sheet.columns[self.at:self.at + self.count]
        self._formulas = _shift_references(book, sheet.id, 1, self.at, -self.count)
        return [Change("columns", sheet.id, None, (self.at, None))]

    def undo(self, book):
        sheet = book.sheet(self.sheet_id)
        for column in self._removed:  # 削除のあとに行が増えていれば、その分を足す
            column.cells.extend([None] * (len(sheet.row_ids) - len(column.cells)))
        sheet.columns[self.at:self.at] = self._removed
        book.restore_formulas(self._formulas)
        return [Change("columns", sheet.id, None, (self.at, None))]


class MoveColumns:
    """at から count 列を、今の並びで target 列の前に移す。"""

    def __init__(self, sheet_id, at, count, target, text="列の移動"):
        self.sheet_id, self.at, self.count, self.target, self.text = sheet_id, at, count, target, text

    def do(self, book):
        sheet = book.sheet(self.sheet_id)
        sheet.ensure_size(0, max(self.at + self.count, self.target))
        self._to = self.target - self.count if self.target > self.at else self.target
        before = list(sheet.columns)
        changes = self._move(sheet, self.at, self._to)
        self._formulas = self._move_references(book, sheet, before)
        return changes

    def undo(self, book):
        changes = self._move(book.sheet(self.sheet_id), self._to, self.at)
        book.restore_formulas(self._formulas)
        return changes

    def _move_references(self, book, sheet, before):
        """参照は、動かした列に付いていく。範囲は、動かした列を抜いて新しい所に入れたのと同じに扱う。"""
        now = {id(column): i for i, column in enumerate(sheet.columns)}
        new_place = [now[id(column)] for column in before]
        old_place = {new: old for old, new in enumerate(new_place)}

        def move(target, rows, cols):
            if target != sheet.id or cols is None:
                return target, rows, cols
            c0, c1 = cols
            if c0 >= len(before):
                return target, rows, cols
            places = sorted(new_place[c] for c in range(c0, min(c1 + 1, len(before))))
            if places[-1] - places[0] == len(places) - 1 and c1 < len(before):
                return target, rows, (places[0], places[-1])
            rest = _spliced(cols, self.at, -self.count)
            return target, rows, cols if rest is None else _spliced(rest, self._to, self.count)

        return book.move_references(sheet.id, move, lambda _sheet, row, col: (row, old_place.get(col, col)))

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
