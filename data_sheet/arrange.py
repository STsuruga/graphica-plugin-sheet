"""並べ替えと、検索・置換。Qt にも本体にも依存しない。"""
import datetime as dt
import re
import unicodedata
from functools import lru_cache

from .functions import serial
from .styles import PLAIN, formatted
from .values import CellError, is_number
from .workbook import Group, PutStyles, SortCells, SortRows


def region_around(sheet, row, col):
    """(row, col) を含む、空の行と列で囲まれた表の範囲 (r0, c0, r1, c1)。Excel の「アクティブセル領域」と同じ。"""
    r0, c0, r1, c1 = row, col, row, col
    height, width = sheet.row_count, sheet.column_count

    def filled(rows, cols):
        return any(sheet.cell(r, c) is not None for r in rows for c in cols)

    while True:
        before = (r0, c0, r1, c1)
        # 斜めに接しているセルも同じ表とみなす
        while r1 + 1 < height and filled((r1 + 1,), range(max(c0 - 1, 0), c1 + 2)):
            r1 += 1
        while r0 > 0 and filled((r0 - 1,), range(max(c0 - 1, 0), c1 + 2)):
            r0 -= 1
        while c1 + 1 < width and filled(range(max(r0 - 1, 0), r1 + 2), (c1 + 1,)):
            c1 += 1
        while c0 > 0 and filled(range(max(r0 - 1, 0), r1 + 2), (c0 - 1,)):
            c0 -= 1
        if (r0, c0, r1, c1) == before:
            break
    # 空のセルから始めたときの、空の端を落とす
    while r1 > r0 and not filled((r1,), range(c0, c1 + 1)):
        r1 -= 1
    while r0 < r1 and not filled((r0,), range(c0, c1 + 1)):
        r0 += 1
    return r0, c0, r1, c1


def has_heading(sheet, rect):
    """先頭の行が見出しらしいか(文字だけで、その下に数値か日付の列がある)。"""
    r0, c0, r1, c1 = rect
    top = [(c, sheet.cell(r0, c)) for c in range(c0, c1 + 1)]
    top = [(c, value) for c, value in top if value is not None]
    if r1 <= r0 or not top or not all(type(value) is str for _c, value in top):
        return False
    return any(is_number(sheet.cell(r0 + 1, c)) or isinstance(sheet.cell(r0 + 1, c), dt.datetime) for c, _value in top)


_SYMBOLS = " _!\"#$%&()*,./:;?@[\\]^`{|}~+<=>"  # Excel が比べる順。どれも数字と文字より前
_KATAKANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}


@lru_cache(maxsize=100_000)
def _text_key(text):
    """Excel に近い文字の順: 全角と半角、ひらがなとカタカナ、アクセントの違いと、- と ' は後回しにして比べる。"""
    whole = unicodedata.normalize("NFKC", text).casefold()
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", whole.translate(_KATAKANA))
                    if not unicodedata.combining(ch) and ch not in "-'")
    return [(0, _SYMBOLS.index(ch)) if ch in _SYMBOLS else (1, ord(ch)) for ch in plain], whole


def sort_key(value):
    """Excel の昇順: 数値と日付、文字、真偽値、エラー。"""
    if type(value) is CellError:
        return 3, 0
    if isinstance(value, bool):
        return 2, value
    if isinstance(value, str):
        return 1, _text_key(value)
    return 0, serial(value) if isinstance(value, dt.datetime) else value


def sorted_rows(sheet, r0, r1, keys):
    """r0〜r1 行目を並べ替えたあとの、元の行の番号の並び。keys は [(列, 降順か)]。空のセルはいつも最後。

    フィルターで隠れている行は動かさない(Excel と同じ)。
    """
    shown = sheet.shown_rows(r0, r1)
    order = list(shown)
    for col, descending in reversed(keys):
        filled = [row for row in order if sheet.cell(row, col) is not None]
        empty = [row for row in order if sheet.cell(row, col) is None]
        order = sorted(filled, key=lambda row, col=col: sort_key(sheet.cell(row, col)), reverse=descending) + empty
    if len(order) == r1 - r0 + 1:
        return order
    everything = list(range(r0, r1 + 1))
    for place, row in zip(shown, order):
        everything[place - r0] = row
    return everything


def sort_command(sheet, rect, keys):
    """範囲を並べ替えるコマンド。もう並んでいれば None。"""
    r0, c0, r1, c1 = rect
    order = sorted_rows(sheet, r0, r1, keys)
    if order == list(range(r0, r1 + 1)):
        return None
    outside = [column for c, column in enumerate(sheet.columns) if not c0 <= c <= c1]
    if not any(value is not None for column in outside for value in column.cells[r0:r1 + 1]):
        # 行を丸ごと動かせるなら行の id も動くので、グラフで除外した点などが同じ行に付いていく
        command = SortRows(sheet.id, r0, order)
        moving = set(sheet.row_ids[r0:r1 + 1])
        kept = [PutStyles(sheet.id, r0, c, sheet.style_block(range(r0, r1 + 1), [c]) or [[PLAIN]] * len(order))
                for c, column in enumerate(sheet.columns) if not c0 <= c <= c1 and not moving.isdisjoint(column.styles)]
        return Group([command, *kept], command.text) if kept else command  # 範囲の外の書式は、元の場所に残す
    cols = range(c0, c1 + 1)
    commands = [SortCells(sheet.id, r0, c0, [[sheet.content(row, c) for c in cols] for row in order], order)]
    styles = sheet.style_block(order, cols)
    if styles is not None:
        commands.append(PutStyles(sheet.id, r0, c0, styles))
    return Group(commands, "並べ替え")


# 検索

def matcher(text, case=False, whole=False, new=""):
    """文字が合うかを返す関数と、合う所を new に置き換える関数。"""
    pattern = re.compile(re.escape(text), 0 if case else re.IGNORECASE)
    test = pattern.fullmatch if whole else pattern.search

    def replace(value):
        return pattern.sub(lambda _match: new, value) if test(value) else value

    return (lambda value: test(value) is not None), replace


def find_all(sheet, content_text, text, case=False, whole=False):
    """合うセル (行, 列) の並び(行ごと)。見えている文字と、編集するときの文字のどちらかが合えばよい。

    content_text(row, col) は編集するときの文字。
    """
    if not text:
        return []
    test, _replace = matcher(text, case, whole)
    found = []
    for col, column in enumerate(sheet.columns):
        styled = column.styles or column.style != PLAIN
        for row, value in enumerate(column.cells):
            if value is not None and (test(formatted(value, sheet.style(row, col).format if styled else "")) or
                                      (column.formulas or not isinstance(value, str)) and test(content_text(row, col))):
                found.append((row, col))
    return sorted(found)


def replaced(value, content, replace):
    """置き換えたあとに打ち込む文字。value はセルの値、content は編集するときの文字。変わらなければ None。

    数字のように見える文字(編集するときに ' が付くもの)は、置き換えても文字のままにする。
    """
    if isinstance(value, str) and content == "'" + value:
        new = replace(value)
        return None if new == value else new and "'" + new
    new = replace(content)
    return None if new == content else new
