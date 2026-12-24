"""再計算。変わったセルに関係する式だけを、依存の順に計算する。

同じ列にある同じ Formula のセルを Group としてまとめて扱う。下へコピーした5万個の式も Group は1つなので、
「どの式がこのセルを読むか」を式の数だけ調べずに済む。
"""
import datetime as dt
import math
from bisect import bisect_left, bisect_right, insort

import numpy as np

from .formula import Area, BadRef, Ref, bounds, inside
from .functions import (
    CIRC, FUNCTIONS, NAME, OPERATORS, REF, VALUE, Problem, Table, _numbers_in, _order, elementwise, guarded, serial,
    to_number,
)
from .values import CellError

NAMES = FUNCTIONS.keys() | {"ROW", "COLUMN"}  # 計算できる関数。この2つはセルの位置が要るので、ここで計算する
_FEW = 64          # これより短い範囲は、numpy の写しを作らずにそのまま読む
_NONE = 1 << 60
_MANY_PASSES = 40  # 同じ Group がこれだけ伸び続けたら、全部を計算し直す(互いに1行ずつ読み合う列など)


class Group:
    """1つの列の中の、同じ式のセルの集まり。rows は昇順。"""
    __slots__ = ("sheet_id", "col", "formula", "rows", "reads")

    def __init__(self, sheet_id, col, formula):
        self.sheet_id, self.col, self.formula, self.rows = sheet_id, col, formula, []
        self.reads = []
        for ref in formula.refs:
            if isinstance(ref, BadRef):
                continue
            _rows, cols = bounds(ref, 0, col)
            self.reads.append((sheet_id if ref.sheet is None else ref.sheet, cols or (0, 1 << 30), ref))


def _rows_read(ref, row0, row1):
    """row0〜row1 行目の式が読む行の、おおよその範囲(実際より広いことはあっても、狭いことはない)。"""
    if isinstance(ref, Area) and ref.r0 is None:
        return 0, 1 << 30
    first, second = bounds(ref, row0, 0)[0], bounds(ref, row1, 0)[0]
    return min(first[0], second[0]), max(first[1], second[1])


def _rows_reading(ref, low, high):
    """low〜high 行目を読む式のある行の範囲。"""
    everything = (0, 1 << 30)
    if isinstance(ref, Ref):
        if ref.row_abs:
            return everything if low <= ref.row <= high else None
        return low - ref.row, high - ref.row
    if ref.r0 is None:
        return everything
    r0, r1 = ref.r0, ref.r1
    if ref.r0_abs and ref.r1_abs:
        return everything if min(r0, r1) <= high and max(r0, r1) >= low else None
    if not ref.r0_abs and not ref.r1_abs:
        return low - max(r0, r1), high - min(r0, r1)
    fixed, step = (r0, r1) if ref.r0_abs else (r1, r0)
    if low <= fixed <= high:
        return everything
    return (low - step, 1 << 30) if fixed < low else (0, high - step)


class _NumberCache:
    """列の数値の写し。zeros は数値でない所が 0、usable は数値か日時かどうか、errors はエラーのある行。"""

    def __init__(self, cells):
        size = len(cells)
        self.zeros, self.usable, self.errors = np.zeros(size), np.zeros(size, dtype=bool), []
        for row, value in enumerate(cells):
            kind = type(value)
            if kind is float or kind is int:
                self.zeros[row], self.usable[row] = value, True
            elif kind is dt.datetime:
                self.zeros[row], self.usable[row] = serial(value), True
            elif kind is CellError:
                self.errors.append(row)


class RangeTable(Table):
    """シートの範囲。大きさは式に書いたとおり、読むのは値のある所まで。"""

    def __init__(self, engine, sheet, rows, cols):
        self.engine, self.sheet = engine, sheet
        self.r0, r1 = rows or (0, max(sheet.row_count, 1) - 1)
        self.c0, c1 = cols or (0, max(sheet.column_count, 1) - 1)
        self.height, self.width = r1 - self.r0 + 1, c1 - self.c0 + 1
        self.r_end = min(r1 + 1, sheet.row_count)
        self.columns = sheet.columns[self.c0:c1 + 1]

    def get(self, i, j):
        return self.sheet.cell(self.r0 + i, self.c0 + j)

    def cells(self):
        r0, r1, columns = self.r0, self.r0 + self.height, self.columns
        if self.width == 1:
            found = columns[0].cells[r0:r1] if columns else []
            yield from found
            yield from [None] * (self.height - len(found))
            return
        for row in range(r0, r1):
            for col in range(self.width):
                yield self.sheet.cell(row, self.c0 + col)

    def numbers(self):
        r0, r1 = self.r0, self.r_end
        if r1 - r0 <= _FEW:
            if len(self.columns) == 1:
                return _numbers_in(self.columns[0].cells[r0:r1])
            return _numbers_in(column.cells[r] for r in range(r0, r1) for column in self.columns)
        pieces = []
        for column in self.columns:
            cache = self.engine.numbers_of(column)
            if cache is None:
                pieces.append(np.asarray(_numbers_in(column.cells[r0:r1]), dtype=float))
                continue
            if cache.errors:
                at = bisect_left(cache.errors, r0)
                if at < len(cache.errors) and cache.errors[at] < r1:
                    raise Problem(column.cells[cache.errors[at]])
            usable = cache.usable[r0:r1]
            pieces.append(cache.zeros[r0:r1] if usable.all() else cache.zeros[r0:r1][usable])
        return pieces[0] if len(pieces) == 1 else np.concatenate(pieces) if pieces else []

    def filled_count(self):
        return sum(value is not None for column in self.columns for value in column.cells[self.r0:self.r_end])

    def part(self, first, last):
        """列だけを取り出した範囲。"""
        return RangeTable(self.engine, self.sheet, (self.r0, self.r0 + self.height - 1), (self.c0 + first, self.c0 + last))

    def find(self, value):
        """1列の範囲で、値の等しい最初の位置。同じ列を何度も探すので、値から行を引ける表を作っておく。"""
        if self.width != 1:
            return next((i for i, v in enumerate(self.cells()) if _key(v) == _key(value)), None)
        rows = self.engine.places_of(self.columns[0]).get(_key(value), ()) if self.columns else ()
        at = bisect_left(rows, self.r0)
        return rows[at] - self.r0 if at < len(rows) and rows[at] < self.r_end else None


def _key(value):
    if value is None or type(value) is CellError:
        return None
    return _order(value)


def _cancelled(result, a, b):
    """足し算・引き算の結果が、桁落ちで残った端数だけか。Excel は、2 進で 50 桁以上小さくなったら 0 とみなす。"""
    size = max(abs(a), abs(b))
    return abs(result) < size * 2e-15 and math.frexp(size)[1] - math.frexp(result)[1] >= 50


# 式を、行の番号を受け取って値を返す関数にする

class _Compiler:
    def __init__(self, engine, group, settled=True):
        """settled: 読む先の計算がもう済んでいる(どの行でも同じになる部分を1回だけ計算してよい)。"""
        self.engine, self.group, self.settled = engine, group, settled
        self.refs, self.sheet_id, self.col = group.formula.refs, group.sheet_id, group.col

    def compile(self):
        tree = self.group.formula.tree
        # 0.1+0.2-0.3 が 5.55E-17 ではなく 0 になるのは、式の最後の計算のときだけ(Excel と同じ)
        body = self._bin(tree, False, last=True) if tree[0] == "bin" and tree[1] in "+-" else self.node(tree)

        def run(row):
            try:
                value = guarded(body, row)
            except RecursionError:
                return VALUE
            if isinstance(value, Table):
                return self._shrink(value, row)
            return 0.0 if value is None else value
        return run

    def _shrink(self, table, row):
        """範囲がそのまま結果になったとき: 1つのセルならその値、同じ行(列)のセルがあればその値(以前の Excel と同じ)。"""
        if table.height == table.width == 1:
            value = table.get(0, 0)
        elif isinstance(table, RangeTable) and table.width == 1 and 0 <= row - table.r0 < table.height:
            value = table.get(row - table.r0, 0)
        elif isinstance(table, RangeTable) and table.height == 1 and 0 <= self.col - table.c0 < table.width:
            value = table.get(0, self.col - table.c0)
        else:
            return VALUE
        return 0.0 if value is None else value

    def node(self, tree, as_table=False):
        return getattr(self, "_" + tree[0])(tree, as_table)

    def _value(self, tree, _as_table):
        value = tree[1]
        return lambda row: value

    def _empty(self, _tree, _as_table):
        return lambda row: None

    def _ref(self, tree, as_table):
        ref = self.refs[tree[1]]
        sheet = None if isinstance(ref, BadRef) else \
            self.engine.book.sheet(self.sheet_id if ref.sheet is None else ref.sheet)
        if sheet is None:
            return lambda row: REF
        if isinstance(ref, Area) or as_table:
            return self._area(ref, sheet)
        (_r, _r2), (col, _c) = bounds(ref, 0, self.col)
        if not inside(None, (col, col)):
            return lambda row: REF
        if col >= sheet.column_count:
            if ref.row_abs:
                return lambda row: None
            return lambda row: REF if row + ref.row < 0 else None
        cells, step = sheet.columns[col].cells, ref.row
        if ref.row_abs:
            return lambda row: cells[step] if step < len(cells) else None

        def read(row):
            at = row + step
            if 0 <= at < len(cells):
                return cells[at]
            return REF if at < 0 else None
        return read

    def _area(self, ref, sheet):
        engine, col = self.engine, self.col

        def read(row):
            rows, cols = bounds(ref, row, col)
            return RangeTable(engine, sheet, rows, cols) if inside(rows, cols) else REF
        return read

    def _neg(self, tree, _as_table):
        return self._one(tree[1], lambda v: -to_number(v))

    def _pos(self, tree, _as_table):
        return self.node(tree[1])

    def _percent(self, tree, _as_table):
        return self._one(tree[1], lambda v: to_number(v) / 100)

    def _one(self, tree, function):
        inner = self.node(tree)

        def run(row):
            value = inner(row)
            if isinstance(value, Table):
                return elementwise(function, (value,))
            return function(value)
        return run

    def _bin(self, tree, _as_table, last=False):
        op, left, right = tree[1], self.node(tree[2]), self.node(tree[3])
        function = OPERATORS[op]

        def run(row):
            a, b = left(row), right(row)
            if isinstance(a, Table) or isinstance(b, Table):
                return elementwise(function, (a, b))
            return function(a, b)

        # よくある四則は、数値どうしなら関数を呼ばずに済ませる
        quick = {"+": float.__add__, "-": float.__sub__, "*": float.__mul__}.get(op)
        if quick is None:
            return run

        def fast(row):
            a, b = left(row), right(row)
            if type(a) is float and type(b) is float:
                result = quick(a, b)
                if -1e300 < result < 1e300:
                    return 0.0 if last and result and _cancelled(result, a, b) else result
            if isinstance(a, Table) or isinstance(b, Table):
                return elementwise(function, (a, b))
            result = function(a, b)
            if last and type(result) is float and result and _cancelled(result, to_number(a), to_number(b)):
                return 0.0
            return result
        return fast

    def _call(self, tree, as_table):
        run = self._function(tree)
        if not (self.settled and self._same_for_every_row(tree)):
            return run
        known = []

        def once(row):
            if not known:
                known.append(run(row))
            return known[0]
        return once

    def _same_for_every_row(self, tree):
        """「MAX(B:B)」「SUM($A$1:$A$9)」のように、行によらない部分か。"""
        kind = tree[0]
        if kind == "ref":
            ref = self.refs[tree[1]]
            return isinstance(ref, BadRef) or (ref.row_abs if isinstance(ref, Ref) else ref.r0_abs and ref.r1_abs)
        if kind == "call":
            volatile = tree[1] in FUNCTIONS and FUNCTIONS[tree[1]].volatile
            if volatile or (tree[1] == "ROW" and not tree[2]):
                return False
            return all(map(self._same_for_every_row, tree[2]))
        if kind in ("value", "empty"):
            return True
        return all(self._same_for_every_row(part) for part in tree[1:] if isinstance(part, tuple))

    def _function(self, tree):
        name, arguments = tree[1], tree[2]
        if name in ("ROW", "COLUMN") and len(arguments) <= 1:
            return self._position(name, arguments)
        definition = FUNCTIONS.get(name)
        if definition is None:
            return lambda row: NAME
        if not definition.least <= len(arguments) <= definition.most:
            return lambda row: VALUE
        call, kind = definition.call, definition.kind
        compiled = [self.node(argument, kind == "table") for argument in arguments]
        if kind == "lazy":
            def lazy(row):
                return call(*[lambda f=f: guarded(f, row) for f in compiled])
            return lazy

        def table(row):
            args = [guarded(f, row) for f in compiled]
            for arg in args:
                if type(arg) is CellError and name not in ("COUNT", "COUNTA"):
                    return arg
            return guarded(call, *args)

        def scalar(row):
            args = [guarded(f, row) for f in compiled]
            for arg in args:
                if isinstance(arg, Table):
                    return elementwise(call, args)
            return guarded(call, *args)
        return table if kind == "table" else scalar

    def _position(self, name, arguments):
        own = self.col
        if not arguments:
            return (lambda row: row + 1.0) if name == "ROW" else (lambda row: own + 1.0)
        if arguments[0][0] != "ref":
            return lambda row: VALUE
        ref, axis = self.refs[arguments[0][1]], 0 if name == "ROW" else 1

        def run(row):
            if isinstance(ref, BadRef):
                return REF
            span = bounds(ref, row, own)[axis]
            return 1.0 if span is None else span[0] + 1.0 if span[0] >= 0 else REF
        return run


class Engine:
    """ブックの式の索引と再計算。"""

    def __init__(self, book):
        self.book = book
        self._groups = None      # {(シートの id, 列): {式: Group}}。None なら作り直す
        self._at = {}            # {(シートの id, 列): {行: Group}}
        self._readers = {}       # {(シートの id, 列): [(Group, 参照)]}。読む側から引く
        self._wide_readers = {}  # 列の多い範囲を読む側。{シートの id: [(最初の列, 最後の列, Group, 参照)]}
        self._numbers, self._places = {}, {}
        self._live = set()       # 計算の途中で値が変わっていく列(写しを使わない)

    def numbers_of(self, column):
        if id(column) in self._live:
            return None
        cache = self._numbers.get(id(column))
        if cache is None:
            cache = self._numbers[id(column)] = _NumberCache(column.cells)
        return cache

    def places_of(self, column):
        places = None if id(column) in self._live else self._places.get(id(column))
        if places is None:
            places = {}
            for row, value in enumerate(column.cells):
                key = _key(value)
                if key is not None:
                    places.setdefault(key, []).append(row)
            if id(column) not in self._live:
                self._places[id(column)] = places
        return places

    def has_formulas(self):
        return any(column.formulas for sheet in self.book.sheets for column in sheet.columns)

    # 索引

    def _build(self):
        self._groups, self._at, self._readers, self._wide_readers = {}, {}, {}, {}
        for sheet in self.book.sheets:
            for col, column in enumerate(sheet.columns):
                if column.formulas:
                    self._index_column(sheet, col, column)

    def _index_column(self, sheet, col, column):
        key, formulas = (sheet.id, col), column.formulas
        groups, at = self._groups.setdefault(key, {}), self._at.setdefault(key, {})
        for row, row_id in enumerate(sheet.row_ids):
            formula = formulas.get(row_id)
            if formula is not None:
                group = groups.get(formula)
                if group is None:
                    group = groups[formula] = Group(sheet.id, col, formula)
                    self._register(group)
                group.rows.append(row)
                at[row] = group

    def _register(self, group):
        for sheet_id, (c0, c1), ref in group.reads:
            if c1 - c0 > 32:
                self._wide_readers.setdefault(sheet_id, []).append((c0, c1, group, ref))
            else:
                for col in range(c0, c1 + 1):
                    self._readers.setdefault((sheet_id, col), []).append((group, ref))

    def _forget(self, group):
        for sheet_id, (c0, c1), _ref in group.reads:
            if c1 - c0 > 32:
                self._wide_readers[sheet_id] = [r for r in self._wide_readers.get(sheet_id, ()) if r[2] is not group]
            else:
                for col in range(c0, c1 + 1):
                    readers = self._readers.get((sheet_id, col))
                    if readers:
                        self._readers[(sheet_id, col)] = [r for r in readers if r[0] is not group]

    def _reindex(self, sheet, rows, cols):
        """書き換えられた範囲の式を索引に入れ直す。範囲の中の Group の行を返す。"""
        for col in range(cols[0], min(cols[1] + 1, sheet.column_count)):
            column, key = sheet.columns[col], (sheet.id, col)
            at = self._at.get(key)
            if not column.formulas and not at:
                continue
            if rows[1] - rows[0] > 200:
                for group in list(self._groups.get(key, {}).values()):
                    self._forget(group)
                self._groups.pop(key, None)
                self._at.pop(key, None)
                self._index_column(sheet, col, column)
                continue
            groups, at = self._groups.setdefault(key, {}), self._at.setdefault(key, {})
            for row in range(rows[0], min(rows[1] + 1, sheet.row_count)):
                formula, old = column.formulas.get(sheet.row_ids[row]), at.get(row)
                if (old.formula if old else None) is formula:
                    continue
                if old is not None:
                    del old.rows[bisect_left(old.rows, row)]
                    del at[row]
                    if not old.rows:
                        del groups[old.formula]
                        self._forget(old)
                if formula is not None:
                    group = groups.get(formula)
                    if group is None:
                        group = groups[formula] = Group(sheet.id, col, formula)
                        self._register(group)
                    insort(group.rows, row)
                    at[row] = group

    # 再計算

    def recalculate(self, changes):
        """changes(workbook.Change の並び)のあとの再計算。値の変わったセルを Change の並びで返す。"""
        from .workbook import Change
        if not any(change.kind not in ("names", "styles", "filter") for change in changes):
            return []
        structural = any(change.kind in ("rows", "columns", "sheets", "formulas") for change in changes)
        if structural or self._groups is None:
            self._build()
        if not structural:
            for change in changes:
                if change.kind == "cells":
                    sheet = self.book.sheet(change.sheet_id)
                    if sheet is not None:
                        self._reindex(sheet, change.rows, change.cols)
        if not self._groups:
            return []
        dirty = {}
        if structural:
            for groups in self._groups.values():
                for group in groups.values():
                    dirty[group] = [group.rows[0], group.rows[-1]]
        else:
            self._mark(changes, dirty)
        if not dirty:
            return []
        self._numbers, self._places, self._live = {}, {}, set()
        try:
            found = self._evaluate(dirty)
        finally:
            self._numbers, self._places, self._live = {}, {}, set()
        return [Change("cells", sheet_id, (low, high), (col, col)) for (sheet_id, col), (low, high) in found.items()]

    def _mark(self, changes, dirty):
        waiting, passes = [], {}

        def add(group, low, high):
            rows = group.rows
            first, last = bisect_left(rows, low), bisect_right(rows, high) - 1
            if first > last:
                return
            low, high = rows[first], rows[last]
            old = dirty.get(group)
            if old is not None:
                if old[0] <= low and high <= old[1]:
                    return
                # 自分の列を読む式(累計など)は1行ずつ伸びるので、伸びる側を端まで広げる
                passes[group] = passes.get(group, 0) + 1
                low = low if low >= old[0] else rows[0]
                high = high if high <= old[1] else rows[-1]
                if passes[group] > _MANY_PASSES:
                    low, high = rows[0], rows[-1]
                low, high = min(low, old[0]), max(high, old[1])
            dirty[group] = [low, high]
            waiting.append((group.sheet_id, group.col, group.col, low, high))

        for groups in self._groups.values():
            for group in groups.values():
                if any(name in FUNCTIONS and FUNCTIONS[name].volatile for name in group.formula.names):
                    add(group, 0, 1 << 30)
        for change in changes:
            if change.kind != "cells":
                continue
            (low, high), (c0, c1) = change.rows, change.cols
            waiting.append((change.sheet_id, c0, c1, low, high))
            for col in range(c0, c1 + 1):
                at = self._at.get((change.sheet_id, col))
                if at:  # 書き換えられた式そのもの
                    rows = range(low, high + 1) if high - low < len(at) else sorted(r for r in at if low <= r <= high)
                    for group in {at[row] for row in rows if row in at}:
                        add(group, low, high)
        while waiting:
            sheet_id, c0, c1, low, high = waiting.pop()
            for col in range(c0, c1 + 1):
                for group, ref in self._readers.get((sheet_id, col), ()):
                    span = _rows_reading(ref, low, high)
                    if span is not None:
                        add(group, *span)
            for first, last, group, ref in self._wide_readers.get(sheet_id, ()):
                if first <= c1 and last >= c0:
                    span = _rows_reading(ref, low, high)
                    if span is not None:
                        add(group, *span)

    def _evaluate(self, dirty):
        by_column = {}
        for group in dirty:
            by_column.setdefault((group.sheet_id, group.col), []).append(group)
        changed = {}
        for groups in _in_order(dirty, lambda group: self._sources(group, dirty, by_column)):
            if len(groups) == 1 and groups[0] not in self._sources(groups[0], dirty, by_column):
                self._run_group(groups[0], dirty[groups[0]], changed)
            else:
                self._run_tangled(groups, dirty, changed)
        return changed

    def _sources(self, group, dirty, by_column):
        """group が読む、計算し直す Group。"""
        found = set()
        low, high = dirty[group]
        for sheet_id, (c0, c1), ref in group.reads:
            first, last = _rows_read(ref, low, high)
            columns = range(c0, c1 + 1) if c1 - c0 <= 32 else [c for s, c in by_column if s == sheet_id and c0 <= c <= c1]
            for col in columns:
                others = by_column.get((sheet_id, col))
                if not others:
                    continue
                if len(others) > 8 and last - first < len(others):
                    at = self._at[(sheet_id, col)]
                    found.update(at[r] for r in range(first, last + 1) if r in at and at[r] in dirty)
                else:
                    found.update(o for o in others if dirty[o][0] <= last and dirty[o][1] >= first)
        return found

    def _run_group(self, group, span, changed):
        column = self.book.sheet(group.sheet_id).columns[group.col]
        cells, run = column.cells, _Compiler(self, group).compile()
        rows = group.rows
        low = high = None
        for row in rows[bisect_left(rows, span[0]):bisect_right(rows, span[1])]:
            value, old = run(row), cells[row]
            if value != old or type(value) is not type(old):
                cells[row] = value
                low, high = row if low is None else low, row
        if low is not None:
            self._numbers.pop(id(column), None)
            self._places.pop(id(column), None)
            _widen(changed, (group.sheet_id, group.col), low, high)

    def _run_tangled(self, groups, dirty, changed):
        """列どうし(または自分の列)を読み合う式。セルごとに依存をたどり、本当に循環しているセルだけを #CIRC! にする。

        Tarjan の方法。範囲を読む式は読む先が多いので、まだ見ていない行は _Pending で、たどっている途中の行は
        番号の配列の最小値でまとめて調べる。
        """
        pending, runs, columns = {}, {}, {}
        for group in groups:
            key = (group.sheet_id, group.col)
            columns[key] = self.book.sheet(group.sheet_id).columns[group.col]
            self._live.add(id(columns[key]))
            low, high = dirty[group]
            rows = group.rows[bisect_left(group.rows, low):bisect_right(group.rows, high)]
            pending.setdefault(key, {}).update(dict.fromkeys(rows, group))
            runs[group] = _Compiler(self, group, settled=False).compile()
        unseen = {key: _Pending(rows) for key, rows in pending.items()}
        # たどっている途中のセルの番号。途中でなければ _NONE
        numbers = {key: np.full(max(rows) + 1, _NONE, dtype=np.int64) for key, rows in pending.items()}
        count = 0
        for key in sorted(pending):
            for start in sorted(pending[key]):
                if not unseen[key].has(start):
                    continue
                path, stack = [], []  # path: たどっている道の [セル, 番号, 届く最小の番号, 読む範囲]。stack: 未確定のセル
                following = (key, start)
                while True:
                    if following is not None:
                        (at, row), group = following, pending[following[0]][following[1]]
                        unseen[at].done(row)
                        numbers[at][row] = count
                        stack.append(following)
                        path.append([following, count, count, self._spans(group, row, unseen)])
                        count += 1
                    cell, number, least, spans = path[-1]
                    following = next(((k, row) for k, low, high in spans
                                      if (row := unseen[k].first(low, high)) is not None), None)
                    if following is not None:
                        continue
                    itself = False
                    for k, low, high in spans:
                        found = numbers[k][low:high + 1]
                        if len(found):
                            least = min(least, int(found.min()))
                        itself = itself or (k == cell[0] and low <= cell[1] <= high)
                    path.pop()
                    if least == number:
                        members = []
                        while not members or members[-1] != cell:
                            members.append(stack.pop())
                        circular = itself or len(members) > 1
                        for k, row in members:
                            numbers[k][row] = _NONE
                            value = CIRC if circular else runs[pending[k][row]](row)
                            self._put(columns[k], (k, row), value, changed)
                    if not path:
                        break
                    path[-1][2] = min(path[-1][2], least)
        for column in columns.values():
            self._live.discard(id(column))
            self._numbers.pop(id(column), None)
            self._places.pop(id(column), None)

    @staticmethod
    def _spans(group, row, queues):
        """row 行目の式が読む、計算中の列と行の範囲。"""
        found = []
        for sheet_id, _cols, ref in group.reads:
            rows, cols = bounds(ref, row, group.col)
            low, high = rows or (0, 1 << 30)
            if high >= 0:
                found.extend((key, max(low, 0), high) for key in queues
                             if key[0] == sheet_id and (cols is None or cols[0] <= key[1] <= cols[1]))
        return found

    @staticmethod
    def _put(column, cell, value, changed):
        (key, row), old = cell, column.cells[cell[1]]
        if value != old or type(value) is not type(old):
            column.cells[row] = value
            _widen(changed, key, row, row)


class _Pending:
    """まだ計算していない行。済んだ行は飛び先をたどって読み飛ばす。"""

    def __init__(self, rows):
        self.rows = sorted(rows)
        self.index = {row: i for i, row in enumerate(self.rows)}
        self.next = list(range(len(self.rows) + 1))

    def _find(self, i):
        root = i
        while self.next[root] != root:
            root = self.next[root]
        while self.next[i] != root:
            self.next[i], i = root, self.next[i]
        return root

    def has(self, row):
        i = self.index.get(row)
        return i is not None and self.next[i] == i

    def done(self, row):
        i = self.index[row]
        self.next[i] = i + 1

    def first(self, low, high):
        if low == high:
            return low if self.has(low) else None
        i = self._find(bisect_left(self.rows, low))
        return self.rows[i] if i < len(self.rows) and self.rows[i] <= high else None


def _widen(changed, key, low, high):
    old = changed.get(key)
    changed[key] = (low, high) if old is None else (min(old[0], low), max(old[1], high))


def _in_order(nodes, sources_of):
    """依存される側から順に、互いに依存し合うものをまとめた集まりを返す(Tarjan の方法。再帰は使わない)。"""
    index, low, on_stack, stack = {}, {}, set(), []
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(sources_of(root)))]
        while work:
            node, sources = work[-1]
            for source in sources:
                if source not in index:
                    index[source] = low[source] = len(index)
                    stack.append(source)
                    on_stack.add(source)
                    work.append((source, iter(sources_of(source))))
                    break
                if source in on_stack:
                    low[node] = min(low[node], index[source])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        group.append(member)
                        if member is node:
                            break
                    yield group
