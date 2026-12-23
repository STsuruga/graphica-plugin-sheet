"""フィルター。どの列をどの条件で絞り込むかと、その結果の隠す行。Qt にも本体にも依存しない。

Excel と同じく、値を直しても隠す行はその場では変わらず、かけ直したときに変わる。
グラフには見えている行だけを渡すので、表とグラフの点はいつも同じになる。
"""
import datetime as dt
import operator
from dataclasses import dataclass, field, replace

from .functions import serial
from .styles import PLAIN, formatted
from .values import CellError, display_text, full_text, is_number, parse_text
from .workbook import SetFilter, shifted_by_delete, shifted_by_insert

BLANK = ""  # 値の一覧の中での、空のセル

_ORDERS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt}
# (記号, 値の後ろに続けて読む名前)
OPERATORS = ((">=", "以上"), (">", "より大きい"), ("<=", "以下"), ("<", "より小さい"), ("=", "に等しい"), ("<>", "に等しくない"),
             ("contains", "を含む"), ("lacks", "を含まない"), ("begins", "で始まる"), ("ends", "で終わる"))


@dataclass(frozen=True)
class Values:
    """見せる値を、表に見えている文字で選んだもの。"""
    shown: frozenset

    def test(self):
        return lambda _value, text: text in self.shown


@dataclass(frozen=True)
class Compare:
    """値との比べ方を1つか2つ。tests は (記号, 打った文字) の並び、either ならどちらかに合えばよい。"""
    tests: tuple
    either: bool = False

    def test(self):
        made = [_comparison(*entry) for entry in self.tests]
        combine = any if self.either else all
        return lambda value, text: combine(test(value, text) for test in made)


def _comparison(name, typed):
    target = parse_text(typed)
    if name in _ORDERS:
        return lambda value, _text: _in_order(_ORDERS[name], value, target)
    wanted = full_text(target).casefold()
    if name in ("=", "<>"):
        def same(value, text):
            if _is_scalar(target) and _is_scalar(value):
                return isinstance(target, dt.datetime) == isinstance(value, dt.datetime) and _scalar(value) == _scalar(target) \
                    or text.casefold() == typed.strip().casefold()
            return text.casefold() == wanted
        return same if name == "=" else lambda value, text: not same(value, text)
    find = {"contains": str.__contains__, "lacks": lambda text, part: part not in text,
            "begins": str.startswith, "ends": str.endswith}[name]
    return lambda _value, text: find(text.casefold(), wanted)


def _is_scalar(value):
    return is_number(value) or isinstance(value, dt.datetime)


def _scalar(value):
    return serial(value) if isinstance(value, dt.datetime) else value


def _in_order(compare, value, target):
    """種類の違うもの(数値と文字、数値と日付)は、どちらが大きいとも言えないので合わない。"""
    if value is None or type(value) is CellError or isinstance(value, bool):
        return False
    if isinstance(target, str):
        return isinstance(value, str) and compare(value.casefold(), target.casefold())
    if not _is_scalar(value) or isinstance(target, dt.datetime) != isinstance(value, dt.datetime):
        return False
    return compare(_scalar(value), _scalar(target))


@dataclass(frozen=True)
class Filter:
    """last_row が None なら列の最後まで。列は id で覚え、間に入れた列も含める。

    conditions は {列の id: Values か Compare}。書き換えずに、いつも新しいものを作る。
    """
    first_row: int
    last_row: int | None
    column_ids: tuple
    conditions: dict = field(default_factory=dict)

    def columns(self, sheet):
        """今の列の番号。"""
        found = [col for col in map(sheet.column_index, self.column_ids) if col is not None]
        return range(min(found), max(found) + 1) if found else range(0)

    def rows(self, sheet):
        end = sheet.used_rows(self.columns(sheet)) if self.last_row is None else min(self.last_row + 1, sheet.row_count)
        return range(self.first_row, max(end, self.first_row))

    def with_condition(self, column_id, condition):
        conditions = {i: c for i, c in self.conditions.items() if i != column_id}
        return replace(self, conditions=conditions | ({} if condition is None else {column_id: condition}))

    def rows_inserted(self, at, count):
        first, last = shifted_by_insert(self.first_row, self.last_row, at, count)
        return replace(self, first_row=first, last_row=last)

    def rows_deleted(self, at, count):
        first, last = shifted_by_delete(self.first_row, self.last_row, at, count)
        return replace(self, first_row=first, last_row=last)


def filter_for(sheet, rect, heading):
    """rect の範囲のフィルター。heading なら先頭の行は見出しなので、絞り込まない。"""
    r0, c0, r1, c1 = rect
    first = r0 + bool(heading and r1 > r0)
    whole = sheet.used_rows(range(c0, c1 + 1)) <= r1 + 1  # 下に何も無ければ、後から足した行も含める
    return Filter(first, None if whole else r1, tuple(column.id for column in sheet.columns[c0:c1 + 1]))


def without_columns(sheet, removed):
    """removed の番号の列を消したあとのフィルター。変えなくてよければ今のもの、列が残らなければ None。"""
    chosen, gone = sheet.filter, {sheet.columns[col].id for col in removed}
    if all(sheet.column_index(i) is None or i in gone for i in chosen.column_ids):
        return None
    if gone.isdisjoint(chosen.conditions):
        return chosen
    return replace(chosen, conditions={i: c for i, c in chosen.conditions.items() if i not in gone})


def cell_text(sheet, row, col, plain=False):
    """値の一覧に出す、表に見えている文字。plain は列に書式が無いとき(速い)。"""
    value = sheet.columns[col].cells[row]
    if value is None:
        return BLANK
    return display_text(value) if plain else formatted(value, sheet.style(row, col).format)


def _is_plain(column):
    return not column.styles and column.style == PLAIN


def hidden_ids(sheet, chosen, ignoring=None):
    """条件に合わない行の id。ignoring はその列の条件を使わない(その列の値の一覧を作るため)。"""
    rows, hidden = list(chosen.rows(sheet)), set()
    for column_id, condition in chosen.conditions.items():
        col = sheet.column_index(column_id)
        if col is None or column_id == ignoring:
            continue
        column, test, plain = sheet.columns[col], condition.test(), _is_plain(sheet.columns[col])
        hidden.update(sheet.row_ids[row] for row in rows if not test(column.cells[row], cell_text(sheet, row, col, plain)))
    return frozenset(hidden)


def listed_values(sheet, chosen, col, key):
    """値の一覧 [文字]。ほかの列の条件で隠れている行の分は出さない。key は並べる順、空のセルは最後。"""
    away = hidden_ids(sheet, chosen, ignoring=sheet.columns[col].id)
    column, plain, found = sheet.columns[col], _is_plain(sheet.columns[col]), {}
    for row in chosen.rows(sheet):
        if sheet.row_ids[row] not in away:
            found.setdefault(cell_text(sheet, row, col, plain), column.cells[row])
    blank = found.pop(BLANK, BLANK) is None
    return sorted(found, key=lambda text: key(found[text])) + [BLANK] * blank


def set_filter(sheet, chosen, text="フィルター"):
    """chosen をかけるコマンド。None なら外して、全部の行を見せる。"""
    return SetFilter(sheet.id, chosen, frozenset() if chosen is None else hidden_ids(sheet, chosen), text)
