"""数式の読み取りと、文字への書き戻し。eval / exec は使わない。

式の中の参照は「式のあるセルから見た位置」で持つ($ の付いた側だけは番地そのもの)。下へコピーした式は全部同じ Formula に
なるので、5万行にコピーしても中身は1つで済み、再計算も列ごとにまとめてできる。
"""
import re
import weakref
from typing import NamedTuple

from .address import column_index, column_letters
from .functions import FUNCTIONS, argument_problem
from .values import CellError

MAX_ROWS, MAX_COLUMNS = 1_048_576, 16_384


class FormulaSyntaxError(Exception):
    """利用者に見せる理由を持つ。"""


class Ref(NamedTuple):
    """1つのセル。sheet が None なら式と同じシート。*_abs でない側は、式のセルからの差。"""
    sheet: int | None
    row: int
    row_abs: bool
    col: int
    col_abs: bool


class Area(NamedTuple):
    """範囲。r0 と r1 が None なら列全体(A:B)、c0 と c1 が None なら行全体(1:2)。"""
    sheet: int | None
    r0: int | None
    r0_abs: bool
    c0: int | None
    c0_abs: bool
    r1: int | None
    r1_abs: bool
    c1: int | None
    c1_abs: bool


class BadRef(NamedTuple):
    """指していた先が消えた参照。"""
    text: str = "#REF!"


class Formula:
    """parts は文字と参照の並び(つなぐと元の式)、refs はそのうちの参照、tree は計算の木(参照は refs の番号で指す)。"""
    __slots__ = ("parts", "refs", "tree", "names", "__weakref__")

    def __init__(self, parts, tree, names):
        self.parts, self.tree, self.names = parts, tree, names
        self.refs = tuple(part for part in parts if not isinstance(part, str))

    def __repr__(self):
        return f"<Formula {formula_text(self, 0, 0, lambda sheet_id: f'#{sheet_id}')}>"


_known = weakref.WeakValueDictionary()  # 同じ中身の式は同じ Formula にする(比べるのは is で済む)


def _intern(parts, tree, names):
    formula = _known.get(parts)
    if formula is None:
        formula = _known[parts] = Formula(parts, tree, names)
    return formula


# 読み取り

_CELL = r"(\$?)([A-Za-z]{1,3})(\$?)([1-9][0-9]{0,6})(?![A-Za-z0-9_.(])"
_CELL_TEXT = r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}(?![A-Za-z0-9_.(])"
_SHEET = r"(?:'(?:[^']|'')+'|[^\W\d][\w.]*)!"
_TOKEN = re.compile(rf"""
    (?P<space>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<error>\#(?:REF!|N/A|DIV/0!|VALUE!|NUM!|NAME\?|NULL!|CIRC!))
  | (?P<area>(?:{_SHEET})?{_CELL_TEXT}\s*:\s*{_CELL_TEXT})
  | (?P<columns>(?:{_SHEET})?\$?[A-Za-z]{{1,3}}\s*:\s*\$?[A-Za-z]{{1,3}}(?![A-Za-z0-9_.(]))
  | (?P<rows>(?:{_SHEET})?\$?[1-9][0-9]{{0,6}}\s*:\s*\$?[1-9][0-9]{{0,6}}(?![A-Za-z0-9_.]))
  | (?P<cell>(?:{_SHEET})?{_CELL_TEXT})
  | (?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)
  | (?P<call>[A-Za-z_][A-Za-z0-9_.]*)\s*\(
  | (?P<name>(?:{_SHEET})?[^\W\d][\w.]*)
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),])
""", re.VERBOSE)
_ONE_CELL = re.compile(_CELL)
# 全角で打たれた記号・英数字(文字列の中は変えない)
_WIDE = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)} | {0x3000: 0x20, 0x2212: 0x2D}
_STRING_OR_REST = re.compile(r'"(?:[^"]|"")*"?|[^"]+')

_BINARY = {"=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1, "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5}


def looks_like_formula(text):
    return len(text) > 1 and text[0] in "=＝"


def _to_ascii(text):
    if text.isascii():
        return text
    text = text.replace("”", '"').replace("“", '"').replace("＂", '"')
    return "".join(piece if piece[0] == '"' or "'" in piece else piece.translate(_WIDE)
                   for piece in _STRING_OR_REST.findall(text))


def parse_formula(text, row, col, sheet_id_of):
    """「=…」を Formula にする。row / col は式を入れるセル。sheet_id_of(名前) は無ければ None を返す関数。"""
    return _Parser(_to_ascii(text.strip())[1:], row, col, sheet_id_of).run()


class _Parser:
    def __init__(self, text, row, col, sheet_id_of):
        self.row, self.col, self.sheet_id_of = row, col, sheet_id_of
        self.parts, self.tokens, self.refs, self.names = ["="], [], 0, set()
        self._tokenize(text)
        self.at = 0

    def run(self):
        if not self.tokens:
            raise FormulaSyntaxError("式の中身がありません。")
        tree = self._expression(0)
        if self.at < len(self.tokens):
            raise FormulaSyntaxError(f"「{self.tokens[self.at][2]}」の所が読めません。")
        merged = []
        for part in self.parts:
            if isinstance(part, str) and merged and isinstance(merged[-1], str):
                merged[-1] += part
            else:
                merged.append(part)
        return _intern(tuple(merged), tree, frozenset(self.names))

    def _tokenize(self, text):
        at = 0
        while at < len(text):
            match = _TOKEN.match(text, at)
            if match is None:
                raise FormulaSyntaxError(f"「{text[at:at + 10]}」の所が読めません。")
            kind, raw = match.lastgroup, match.group()
            at = match.end()
            if kind == "space":
                self.parts.append(raw)
            elif kind in ("area", "columns", "rows", "cell"):
                self._add_reference(kind, raw)
            elif kind == "call":
                name = match.group("call").upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
                self.names.add(name)
                self.parts.append(name + "(")
                self.tokens += [("call", name, raw), ("op", "(", "(")]
            elif kind == "name":
                self._add_name(raw)
            elif kind == "string":
                self._add(kind, raw[1:-1].replace('""', '"'), raw)
            elif kind == "error":
                self._add(kind, CellError(raw), raw)
            else:
                self._add(kind, float(raw) if kind == "number" else raw, raw)

    def _add(self, kind, value, raw):
        self.parts.append(raw)
        self.tokens.append((kind, value, raw))

    def _add_name(self, raw):
        if raw.upper() in ("TRUE", "FALSE"):
            self._add("bool", raw.upper() == "TRUE", raw.upper())
        else:
            self.names.add(raw)  # 名前の定義には対応していない。関数の一覧にも無いので #NAME? になる
            self._add("error", CellError("#NAME?"), raw)

    def _add_reference(self, kind, raw):
        prefix, bang, body = raw.rpartition("!")
        sheet = None
        if bang:
            name = prefix[1:-1].replace("''", "'") if prefix[0] == "'" else prefix
            sheet = self.sheet_id_of(name)
            if sheet is None:
                raise FormulaSyntaxError(f"「{name}」というシートがありません。")
        ends = [end.strip() for end in body.split(":")]
        if kind == "cell":
            reference = Ref(sheet, *self._corner(ends[0]))
        elif kind == "area":
            r0, r0_abs, c0, c0_abs = self._corner(ends[0])
            r1, r1_abs, c1, c1_abs = self._corner(ends[1])
            reference = Area(sheet, r0, r0_abs, c0, c0_abs, r1, r1_abs, c1, c1_abs)
        elif kind == "columns":
            (c0, c0_abs), (c1, c1_abs) = (self._axis(column_index(end.lstrip("$")), "$" in end, self.col, MAX_COLUMNS)
                                          for end in ends)
            reference = Area(sheet, None, True, c0, c0_abs, None, True, c1, c1_abs)
        else:
            (r0, r0_abs), (r1, r1_abs) = (self._axis(int(end.lstrip("$")) - 1, "$" in end, self.row, MAX_ROWS)
                                          for end in ends)
            reference = Area(sheet, r0, r0_abs, None, True, r1, r1_abs, None, True)
        self.parts.append(_ordered(reference, self.row, self.col))
        self.tokens.append(("ref", self.refs, raw))
        self.refs += 1

    def _corner(self, text):
        col_mark, letters, row_mark, digits = _ONE_CELL.match(text).groups()
        return (*self._axis(int(digits) - 1, row_mark, self.row, MAX_ROWS),
                *self._axis(column_index(letters), col_mark, self.col, MAX_COLUMNS))

    @staticmethod
    def _axis(value, mark, origin, limit):
        if value >= limit:
            raise FormulaSyntaxError("Excel の上限を越える番地があります。")
        return (value, True) if mark else (value - origin, False)

    # 文法

    def _peek(self):
        return self.tokens[self.at][:2] if self.at < len(self.tokens) else (None, None)

    def _expression(self, level):
        left = self._unary()
        while True:
            kind, op = self._peek()
            if kind != "op" or _BINARY.get(op, 0) <= level:
                return left
            self.at += 1
            left = ("bin", op, left, self._expression(_BINARY[op]))

    def _unary(self):
        # Excel では符号が ^ より先(-2^2 は 4)
        kind, op = self._peek()
        if kind == "op" and op in "+-":
            self.at += 1
            inner = self._unary()
            return ("neg", inner) if op == "-" else ("pos", inner)
        node = self._primary()
        while self._peek() == ("op", "%"):
            self.at += 1
            node = ("percent", node)
        return node

    def _primary(self):
        if self.at >= len(self.tokens):
            raise FormulaSyntaxError("式が途中で終わっています。")
        kind, value, raw = self.tokens[self.at]
        self.at += 1
        if kind in ("number", "string", "bool", "error"):
            return ("value", value)
        if kind == "ref":
            return ("ref", value)
        if kind == "call":
            self.at += 1
            arguments = self._arguments()
            problem = argument_problem(value, len(arguments))
            if problem:
                raise FormulaSyntaxError(problem)
            return ("call", value, arguments)
        if value == "(":
            inner = self._expression(0)
            self._close()
            # 式の最後の足し算・引き算だけ桁落ちを 0 にする(recalc)ので、かっこの中のものは見分けられるようにする
            return ("pos", inner) if inner[0] == "bin" and inner[1] in "+-" else inner
        raise FormulaSyntaxError(f"「{raw}」の所が読めません。")

    def _arguments(self):
        if self._peek() == ("op", ")"):
            self.at += 1
            return ()
        arguments = []
        while True:
            arguments.append(("empty",) if self._peek() in (("op", ","), ("op", ")")) else self._expression(0))
            if self._peek() != ("op", ","):
                self._close()
                return tuple(arguments)
            self.at += 1

    def _close(self):
        if self._peek() == ("op", ")"):
            self.at += 1
        elif self.at >= len(self.tokens):
            self.parts.append(")")  # 閉じ忘れは補う(Excel と同じ)
        else:
            raise FormulaSyntaxError(f"「{self.tokens[self.at][2]}」の前に「)」か「,」が要ります。")


# 打っている途中の文字の中の番地

def _reference_matches(text):
    at, found = 1, []
    while at < len(text):
        match = _TOKEN.match(text, at)
        if match is None:
            at += 1
            continue
        if match.lastgroup in ("area", "columns", "rows", "cell"):
            found.append(match)
        at = match.end()
    return found


def references_in(text):
    """同じシートの番地の [(文字の始まり, 終わり, (最初の行, 最後の行) か None, (最初の列, 最後の列) か None)]。書いてある順。"""
    found = []
    for match in _reference_matches(_to_ascii(text)):
        if "!" in match.group():
            continue
        ends = [re.fullmatch(r"([A-Z]*)([0-9]*)", end.strip().replace("$", "").upper()).groups()
                for end in match.group().split(":")]
        rows = sorted(int(digits) - 1 for _letters, digits in ends) if ends[0][1] else None
        cols = sorted(column_index(letters) for letters, _digits in ends) if ends[0][0] else None
        found.append((match.start(), match.end(), rows and (rows[0], rows[-1]), cols and (cols[0], cols[-1])))
    return found


def cycle_dollars(text, position):
    """カーソルの所の番地の $ を A1 → $A$1 → A$1 → $A1 の順に切り替えた (文字, カーソル)。番地でなければ None。"""
    match = next((m for m in _reference_matches(text) if m.start() <= position <= m.end()), None)
    if match is None:
        return None
    prefix, bang, body = match.group().rpartition("!")
    ends = body.split(":")
    marks = [("$" if end.strip().startswith("$") else "", "$" if "$" in end.strip()[1:] else "") for end in ends]
    order = [("", ""), ("$", "$"), ("", "$"), ("$", "")]
    if match.lastgroup in ("columns", "rows"):
        following = ("", "") if marks[0][0] else ("$", "")
    else:
        following = order[(order.index(marks[0]) + 1) % 4]
    changed = []
    for end in ends:
        letters, digits = re.fullmatch(r"([A-Za-z]*)([0-9]*)", end.strip().replace("$", "")).groups()
        changed.append(following[0] + letters + following[1] + digits)
    made = prefix + bang + ":".join(changed)
    return text[:match.start()] + made + text[match.end():], match.start() + len(made)


def needs_array(formula):
    """範囲のまま計算する所があるか(「SUM(A1:A3*2)」など)。

    ファイルには配列数式として書かないと、Excel は同じ行の1つのセルだけを使って計算する。
    """
    def walk(tree, whole):
        kind = tree[0]
        if kind == "ref":
            return not whole and isinstance(formula.refs[tree[1]], Area)
        if kind == "call":
            taken = tree[1] in ("ROW", "COLUMN") or tree[1] in FUNCTIONS and FUNCTIONS[tree[1]].kind == "table"
            return any(walk(argument, taken) for argument in tree[2])
        return any(walk(part, False) for part in tree[1:] if isinstance(part, tuple))

    return formula.tree[0] != "ref" and walk(formula.tree, False)


# 位置

def bounds(reference, row, col):
    """(行の (最初, 最後) か None, 列の (最初, 最後) か None)。表の外にはみ出していれば、負の数などになる。"""
    if isinstance(reference, Ref):
        r = reference.row if reference.row_abs else row + reference.row
        c = reference.col if reference.col_abs else col + reference.col
        return (r, r), (c, c)
    _sheet, r0, r0_abs, c0, c0_abs, r1, r1_abs, c1, c1_abs = reference
    rows = cols = None
    if r0 is not None:
        a, b = r0 if r0_abs else row + r0, r1 if r1_abs else row + r1
        rows = (a, b) if a <= b else (b, a)
    if c0 is not None:
        a, b = c0 if c0_abs else col + c0, c1 if c1_abs else col + c1
        cols = (a, b) if a <= b else (b, a)
    return rows, cols


def inside(rows, cols):
    return (rows is None or 0 <= rows[0] and rows[1] < MAX_ROWS) and \
        (cols is None or 0 <= cols[0] and cols[1] < MAX_COLUMNS)


def _ordered(area, row, col):
    """「B2:A1」を「A1:B2」にそろえる($ は番地に付いていく)。"""
    if isinstance(area, Ref):
        return area
    sheet, r0, r0_abs, c0, c0_abs, r1, r1_abs, c1, c1_abs = area
    if r0 is not None and (r0 if r0_abs else row + r0) > (r1 if r1_abs else row + r1):
        r0, r0_abs, r1, r1_abs = r1, r1_abs, r0, r0_abs
    if c0 is not None and (c0 if c0_abs else col + c0) > (c1 if c1_abs else col + c1):
        c0, c0_abs, c1, c1_abs = c1, c1_abs, c0, c0_abs
    return Area(sheet, r0, r0_abs, c0, c0_abs, r1, r1_abs, c1, c1_abs)


def _placed(reference, sheet, rows, cols, row, col):
    """番地 rows / cols を指す、(row, col) から見た参照。$ の付き方は reference と同じ。"""
    def relative(value, absolute, origin):
        return None if value is None else value if absolute else value - origin

    if isinstance(reference, Ref):
        return Ref(sheet, relative(rows[0], reference.row_abs, row), reference.row_abs,
                   relative(cols[0], reference.col_abs, col), reference.col_abs)
    rows, cols = rows or (None, None), cols or (None, None)
    return Area(sheet, relative(rows[0], reference.r0_abs, row), reference.r0_abs,
                relative(cols[0], reference.c0_abs, col), reference.c0_abs,
                relative(rows[1], reference.r1_abs, row), reference.r1_abs,
                relative(cols[1], reference.c1_abs, col), reference.c1_abs)


def move_formula(formula, old, new, own_sheet, new_sheet, move):
    """式を old から new のセルに移し、参照を付け替える。同じ番地を指し続けるのが基本。

    move(シートの id, rows, cols) は参照の新しい (シートの id, rows, cols)。消えたなら None。
    """
    changed, parts = False, []
    for part in formula.parts:
        if isinstance(part, (Ref, Area)):
            rows, cols = bounds(part, *old)
            if inside(rows, cols):
                source = own_sheet if part.sheet is None else part.sheet
                target = move(source, rows, cols)
                if target is None:
                    replaced = BadRef()
                else:
                    sheet, rows, cols = target
                    # シート名の無い参照は、式と同じシートにある間は無いまま
                    keep = sheet == new_sheet and (part.sheet is None or own_sheet != new_sheet)
                    replaced = _placed(part, None if keep else sheet, rows, cols, *new)
            else:
                replaced = BadRef()
            changed = changed or replaced != part
            part = replaced
        parts.append(part)
    return _intern(tuple(parts), formula.tree, formula.names) if changed else formula


# 書き戻し

_PLAIN_SHEET = re.compile(r"[^\W\d]\w*")


def quoted_sheet(name):
    if _PLAIN_SHEET.fullmatch(name) and not re.fullmatch(r"[A-Za-z]{1,3}[0-9]+|[Rr][0-9]*[Cc]?[0-9]*|[Cc][0-9]*", name) \
            and name.upper() not in ("TRUE", "FALSE"):
        return name
    return "'" + name.replace("'", "''") + "'"


def reference_text(reference, row, col, sheet_name_of):
    """sheet_name_of(id) は、無くなったシートなら None を返す関数。"""
    if isinstance(reference, BadRef):
        return reference.text
    rows, cols = bounds(reference, row, col)
    if not inside(rows, cols):
        return "#REF!"
    prefix = ""
    if reference.sheet is not None:
        name = sheet_name_of(reference.sheet)
        if name is None:
            return "#REF!"
        prefix = quoted_sheet(name) + "!"

    def corner(r, r_abs, c, c_abs):
        return (("" if c is None else ("$" if c_abs else "") + column_letters(c))
                + ("" if r is None else ("$" if r_abs else "") + str(r + 1)))

    if isinstance(reference, Ref):
        return prefix + corner(rows[0], reference.row_abs, cols[0], reference.col_abs)
    a_row, b_row = (reference.r0_abs, reference.r1_abs)
    a_col, b_col = (reference.c0_abs, reference.c1_abs)
    r0, r1 = rows or (None, None)
    c0, c1 = cols or (None, None)
    if r0 is not None and r0 != (reference.r0 if a_row else row + reference.r0):
        a_row, b_row = b_row, a_row
    if c0 is not None and c0 != (reference.c0 if a_col else col + reference.c0):
        a_col, b_col = b_col, a_col
    return f"{prefix}{corner(r0, a_row, c0, a_col)}:{corner(r1, b_row, c1, b_col)}"


def formula_text(formula, row, col, sheet_name_of):
    return "".join(part if isinstance(part, str) else reference_text(part, row, col, sheet_name_of)
                   for part in formula.parts)
