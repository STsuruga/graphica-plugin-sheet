"""シートと xlsx の表(fileio の TableData・FormulaCell)の間で、数式を受け渡す。"""
import datetime as dt

from .fileio import FilterRange, FormulaCell
from .filters import cell_text
from .formula import FormulaSyntaxError, formula_text, move_formula, needs_array
from .functions import FUNCTIONS, serial
from .recalc import NAMES
from .values import CellError, is_number


def attach_formulas(book, tables, sheets):
    """読んだ数式と書式を、まだブックに入れていないシートに付ける。計算できない数式は、入っていた値のままにする。

    (付けた数式 [(シート, 行, 列, 前の計算結果)], 値のままにした数)を返す。
    """
    attached, kept = [], 0
    for table, sheet in zip(tables, sheets):
        kept += table.unread
        for (row, col), style in table.styles.items():
            if col < sheet.column_count and row < sheet.row_count:
                sheet.columns[col].styles[sheet.row_ids[row]] = style
        # 名前が重なって変わっていても、ファイルの中の名前で探せるようにする
        ids = {t.name.casefold(): s.id for t, s in zip(tables, sheets) if t.source == table.source}
        for (row, col), text in table.formulas.items():
            try:
                formula = book.formula_from(text, row, col, lambda name, ids=ids: ids.get(name.casefold()))
            except FormulaSyntaxError:
                formula = None
            before = sheet.cell(row, col)
            if before == "":
                sheet.columns[col].cells[row] = before = None
            if formula is None or not formula.names <= NAMES:
                kept += 1
                continue
            sheet.columns[col].formulas[sheet.row_ids[row]] = formula
            attached.append((sheet, row, col, before))
    return attached, kept


def different_results(attached):
    """前の計算結果(Excel の値)と、ここでの計算結果が違う数式のセル [(シート, 行, 列)]。"""
    found = []
    for sheet, row, col, before in attached:
        formula = sheet.formula(row, col)
        if before is None or any(name in FUNCTIONS and FUNCTIONS[name].volatile for name in formula.names):
            continue
        if not _same(before, sheet.cell(row, col)):
            found.append((sheet, row, col))
    return found


def _same(a, b):
    a, b = (serial(v) if isinstance(v, dt.datetime) else v for v in (a, b))
    if is_number(a) and is_number(b):
        return abs(a - b) <= 1e-9 * max(abs(a), abs(b), 1e-3)
    return a == b


def _filter_to_write(sheet, r0, cols, shift):
    """fileio の FilterRange。Excel のフィルターには見出しの行が要るので、無ければ None(全部の行が見える)。"""
    chosen = sheet.filter
    if chosen is None or r0 or cols[0]:
        return None
    rows, inside_cols = chosen.rows(sheet), [c for c in chosen.columns(sheet) if c < len(cols)]
    top = rows.start - 1 + shift
    if top < 0 or not rows or not inside_cols:
        return None
    conditions = []
    for column_id, condition in chosen.conditions.items():
        col = sheet.column_index(column_id)
        if col in inside_cols:
            moments = {cell_text(sheet, row, col): sheet.cell(row, col) for row in rows
                       if isinstance(sheet.cell(row, col), dt.datetime)}
            conditions.append((col - inside_cols[0], condition, moments))
    return FilterRange((top, inside_cols[0], rows.stop - 1 + shift, inside_cols[-1]), conditions,
                       frozenset(row + shift for row in sheet.hidden_rows()))


def tables_to_write(book, parts, with_names, with_formulas, with_hidden=True):
    """fileio に渡す (シート名, 行のリスト, 列名の行か None)。parts は (シート, (最初の行, 最後の行), 列の並び)。

    数式の番地は、書き出した先での場所に合わせる。書き出さないセルを指す数式は値にする。
    with_hidden が偽なら、フィルターで隠れている行を除く(行がずれるので、そのシートの数式は値にする)。
    """
    names, places = {}, {}
    for sheet, (r0, r1), cols in parts:
        row_of_names = [sheet.column_name(c) for c in cols] if with_names else None
        names[sheet.id] = row_of_names if row_of_names is not None and any(row_of_names) else None
        everything = r0 == 0 and list(cols) == list(range(len(cols))) and r1 >= sheet.used_rows() - 1 \
            and len(cols) >= sheet.used_columns()
        places[sheet.id] = (r0, r1, {c: i for i, c in enumerate(cols)}, 0 if names[sheet.id] is None else 1, everything)

    def write(sheet, row, col):
        formula = sheet.formula(row, col) if with_formulas and (with_hidden or not sheet.hidden) else None
        if formula is None:
            return sheet.cell(row, col)
        lost = []

        def move(sheet_id, rows, columns):
            place = places.get(sheet_id)
            if place is None:
                lost.append(sheet_id)
                return None
            r0, r1, col_of, shift, everything = place
            if everything:
                return sheet_id, rows and (rows[0] + shift, rows[1] + shift), columns
            new = [col_of.get(c) for c in range(columns[0], columns[1] + 1)] if columns \
                and columns[1] - columns[0] < len(col_of) else [None]
            if rows is None or None in new or new[-1] - new[0] != len(new) - 1 or rows[0] < r0 or rows[1] > r1:
                lost.append(sheet_id)
                return None
            return sheet_id, (rows[0] - r0 + shift, rows[1] - r0 + shift), (new[0], new[-1])

        r0, _r1, col_of, shift, _everything = places[sheet.id]
        target = (row - r0 + shift, col_of[col])
        moved = move_formula(formula, (row, col), target, sheet.id, sheet.id, move)
        value = sheet.cell(row, col)
        if lost or type(value) is CellError and value == "#CIRC!":
            return value
        return FormulaCell(formula_text(moved, *target, book.sheet_name), value, needs_array(formula))

    made = []
    for sheet, (r0, r1), cols in parts:
        rows = range(r0, r1 + 1) if with_hidden else sheet.shown_rows(r0, r1)
        shift = 0 if names[sheet.id] is None else 1
        made.append((sheet.name, [[write(sheet, r, c) for c in cols] for r in rows], names[sheet.id], sheet.style_block(rows, cols),
                     _filter_to_write(sheet, r0, cols, shift) if with_hidden and cols else None))
    return made
