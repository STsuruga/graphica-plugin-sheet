"""数式の演算子と関数。名前と動きは Excel の英語名に合わせる。

引数は、ふつうの値か Table(範囲や配列)で受け取る。エラーは Problem を投げて知らせ、呼び出し側が CellError にする。
"""
import datetime as dt
import math
import random
import re
import statistics
from bisect import bisect_left
from decimal import ROUND_HALF_UP, Context, Decimal

import numpy as np

from .values import CellError, full_text, is_number, parse_text

DIV0, VALUE, REF = CellError("#DIV/0!"), CellError("#VALUE!"), CellError("#REF!")
NUM, NAME, NA, CIRC = CellError("#NUM!"), CellError("#NAME?"), CellError("#N/A"), CellError("#CIRC!")
_EPOCH = dt.datetime(1899, 12, 30)
_NUMERIC = frozenset((int, float))


class Problem(Exception):
    def __init__(self, error):
        super().__init__(error)
        self.error = error


class Table:
    """2次元の値。範囲(recalc.RangeTable)と、計算の途中の配列の共通の形。"""

    def __init__(self, rows):
        self.data = rows
        self.height, self.width = len(rows), len(rows[0]) if rows else 0

    def get(self, i, j):
        return self.data[i][j]

    def cells(self):
        """値の並び(行ごと)。空のセルは None。"""
        for row in self.data:
            yield from row

    def numbers(self):
        """数値と日時(通し番号)だけの並び。文字・真偽値・空は飛ばす。"""
        return _numbers_in(self.cells())

    def filled_count(self):
        return sum(value is not None for value in self.cells())


def _numbers_in(cells):
    found = []
    for value in cells:
        kind = type(value)
        if kind in _NUMERIC:
            found.append(value)
        elif kind is CellError:
            raise Problem(value)
        elif kind is dt.datetime:
            found.append(serial(value))
    return found


# 値の変換

def serial(moment):
    """Excel の日付の通し番号(1900年3月1日以降で一致)。"""
    delta = moment - _EPOCH
    return delta.days + (delta.seconds + delta.microseconds / 1e6) / 86400


def moment_of(number):
    try:
        # 1日の端数を ミリ秒 に丸める(0.1 日などで 59.999999 秒にならないように)
        return _EPOCH + dt.timedelta(milliseconds=round(number * 86_400_000))
    except OverflowError:
        raise Problem(NUM) from None


def to_number(value):
    kind = type(value)
    if kind in _NUMERIC:
        return value
    if value is None:
        return 0
    if kind is bool:
        return int(value)
    if kind is dt.datetime:
        return serial(value)
    if kind is CellError:
        raise Problem(value)
    if isinstance(value, str):
        text = value.strip()
        percent = text.endswith("%")
        parsed = parse_text(text[:-1] if percent else text)
        if is_number(parsed):
            return parsed / 100 if percent else parsed
        if isinstance(parsed, dt.datetime):
            return serial(parsed)
    raise Problem(VALUE)


def to_int(value):
    return math.floor(to_number(value))


def digits15(number):
    """有効 15 桁に丸めた値。Excel は、比べるときと整数に切り捨てるときに、この桁までしか見ない。"""
    return float(f"{number:.15g}")


def whole(number):
    """INT の切り捨て。0.29*100 = 28.999999999999996 を 28 にしない。

    1E15 からは、丸めると 1 の位が消えるので丸めない(Excel も同じ)。
    """
    size = abs(number)
    if size >= 1e15:
        return math.floor(number)
    return math.floor(math.copysign(math.floor(size + 0.5), number) if size >= 1e14 else digits15(number))


_SLACK = 2 ** -22  # Excel が、位置や個数の引数を整数とみなす幅


def to_whole(value):
    """位置や個数の引数。0.3/0.1 = 2.9999999999999996 は 3 とみなす。

    Excel でも関数によって違い、MID・REPT・CHOOSE・COMBIN などは端数をそのまま切り捨てる(to_int)。
    """
    return math.floor(to_number(value) + _SLACK)


def to_text(value):
    if type(value) is CellError:
        raise Problem(value)
    if type(value) is dt.datetime:
        return number_text(serial(value))
    if is_number(value):
        return number_text(value)
    return full_text(value)


def number_text(number):
    """文字にした数値。15桁に丸め、長くなりすぎるものだけ 1E+20 の形にする(Excel と同じ)。"""
    digits, exponent = f"{number:.14E}".split("E")
    digits, exponent = digits.rstrip("0").rstrip("."), int(exponent)
    if number == 0:
        return "0"
    places = max(len(digits.lstrip("-").replace(".", "")) - 1 - exponent, 0)
    if (0 <= exponent or places < 19) and exponent < 20:
        return f"{float(f'{number:.15g}'):.{places}f}"
    return f"{digits}E{'-' if exponent < 0 else '+'}{abs(exponent):02d}"


def to_bool(value):
    if type(value) is CellError:
        raise Problem(value)
    if isinstance(value, str):
        if value.upper() in ("TRUE", "FALSE"):
            return value.upper() == "TRUE"
        raise Problem(VALUE)
    return bool(to_number(value))


def checked(number):
    """計算の結果の数値。"""
    if isinstance(number, complex) or number != number:
        raise Problem(NUM)
    number = float(number)
    if math.isinf(number):
        raise Problem(NUM)
    return number


# 演算子(どちらかが Table なら要素ごと)

def _order(value):
    """大小の種類。Excel では 数値 < 文字 < 真偽値。"""
    if type(value) is CellError:
        raise Problem(value)
    if type(value) is bool:
        return 2, value
    if isinstance(value, str):
        return 1, value.casefold()
    return 0, serial(value) if type(value) is dt.datetime else value


def compare(a, b):
    """-1 / 0 / 1。空のセルは、相手に合わせて 0・""・FALSE とみなす。"""
    if a is None and b is None:
        return 0
    if a is None:
        a = "" if isinstance(b, str) and type(b) is not CellError else False if type(b) is bool else 0
    if b is None:
        b = "" if isinstance(a, str) and type(a) is not CellError else False if type(a) is bool else 0
    (kind_a, x), (kind_b, y) = _order(a), _order(b)
    if kind_a != kind_b:
        return -1 if kind_a < kind_b else 1
    if x == y:
        return 0
    if kind_a == 0 and abs(x - y) <= 1.1e-14 * max(abs(x), abs(y)) and digits15(x) == digits15(y):
        return 0  # 0.1+0.2 と 0.3 は等しい
    return -1 if x < y else 1


def _add(a, b):
    if type(a) is dt.datetime and type(b) is not dt.datetime:
        return moment_of(serial(a) + to_number(b))
    if type(b) is dt.datetime and type(a) is not dt.datetime:
        return moment_of(serial(b) + to_number(a))
    return checked(to_number(a) + to_number(b))


def _subtract(a, b):
    if type(a) is dt.datetime and type(b) is not dt.datetime:
        return moment_of(serial(a) - to_number(b))
    return checked(to_number(a) - to_number(b))


def _divide(a, b):
    a, b = to_number(a), to_number(b)
    if b == 0:
        raise Problem(DIV0)
    return checked(a / b)


def power(a, b):
    a, b = to_number(a), to_number(b)
    if a == 0 and b <= 0:
        raise Problem(DIV0 if b < 0 else NUM)
    if a < 0 and b != int(b) and round(1 / b) % 2 and abs(1 / b - round(1 / b)) < 1e-9:
        return checked(-(-a) ** b)  # (-8)^(1/3) は -2(奇数乗根だけは負の数でも計算する)
    return checked(float(a) ** b)


OPERATORS = {
    "+": _add, "-": _subtract, "*": lambda a, b: checked(to_number(a) * to_number(b)), "/": _divide, "^": power,
    "&": lambda a, b: to_text(a) + to_text(b),
    "=": lambda a, b: compare(a, b) == 0, "<>": lambda a, b: compare(a, b) != 0,
    "<": lambda a, b: compare(a, b) < 0, ">": lambda a, b: compare(a, b) > 0,
    "<=": lambda a, b: compare(a, b) <= 0, ">=": lambda a, b: compare(a, b) >= 0,
}


def guarded(function, *args):
    try:
        return function(*args)
    except Problem as problem:
        return problem.error
    except ZeroDivisionError:
        return DIV0
    except (ValueError, OverflowError, ArithmeticError):
        return NUM


def elementwise(function, args):
    """引数に Table があれば要素ごとに計算して Table に、無ければそのまま計算する。"""
    tables = [arg for arg in args if isinstance(arg, Table)]
    if not tables:
        return function(*args)
    height, width = max(t.height for t in tables), max(t.width for t in tables)
    if any(t.height not in (1, height) or t.width not in (1, width) for t in tables):
        raise Problem(NA)

    def pick(arg, i, j):
        if not isinstance(arg, Table):
            return arg
        return arg.get(i if arg.height > 1 else 0, j if arg.width > 1 else 0)

    def at(i, j):
        value = guarded(function, *(pick(arg, i, j) for arg in args))
        return 0.0 if value is None else value  # 計算の途中の配列では、空のセルは 0

    return Table([[at(i, j) for j in range(width)] for i in range(height)])


# 関数の一覧

def argument_problem(name, count):
    """引数の数が合わなければ、利用者に見せる理由。Excel は数の合わない式のあるファイルを開けない。"""
    definition = FUNCTIONS.get(name)
    if name in ("ROW", "COLUMN"):
        least, most, hint = 0, 1, "[範囲]"
    elif definition is None:
        return None
    else:
        least, most, hint = definition.least, definition.most, definition.hint
    if least <= count <= most:
        return None
    return f"{name} の引数が{'足りません' if count < least else '多すぎます'}: {name}({hint})"


class Function:
    """kind: "scalar"(値を受け取る。範囲なら要素ごと)、"table"(参照を範囲のまま受け取る)、"lazy"(要る引数だけ計算する)。"""
    __slots__ = ("call", "least", "most", "kind", "volatile", "hint")

    def __init__(self, call, least, most, kind, volatile, hint):
        self.call, self.least, self.most, self.kind, self.volatile, self.hint = call, least, most, kind, volatile, hint


FUNCTIONS = {}


def define(names, hint, kind="scalar", volatile=False):
    """hint は引数の説明("数値, [桁数]" の形)。[ ] は省ける引数、… はいくつでも。"""
    parts = [part.strip() for part in hint.split(",")] if hint else []
    least = sum(not part.startswith("[") and part != "…" for part in parts)
    most = 255 if "…" in parts else len(parts)

    def register(function):
        for name in names.split():
            FUNCTIONS[name] = Function(function, least, most, kind, volatile, hint)
        return function
    return register


def _math(names, function, hint="数値"):
    define(names, hint)(lambda *values: checked(function(*map(to_number, values))))


def _flatten(args):
    """SUM などの引数。範囲の中の文字は飛ばし、直接書いた文字は数値として読む。"""
    if len(args) == 1 and isinstance(args[0], Table):
        return args[0].numbers()
    found = []
    for arg in args:
        if isinstance(arg, Table):
            found.extend(arg.numbers())
        else:
            found.append(to_number(arg))
    return found


def _dates_first(args):
    """最初の数値か日時が日時なら、結果(最大・平均など)も日時で返す。"""
    for arg in args:
        for value in arg.cells() if isinstance(arg, Table) else (arg,):
            if value is not None and type(value) is dt.datetime or is_number(value):
                return type(value) is dt.datetime
    return False


def _aggregate(names, function, least=1, error=DIV0, dated=False, hint="数値, …"):
    def run(*args):
        numbers = _flatten(args)
        if len(numbers) < least:
            raise Problem(error)
        result = checked(function(numbers))
        return moment_of(result) if dated and _dates_first(args) else result
    define(names, hint, "table")(run)


# 数学

_math("ABS", abs)
_math("SIGN", lambda x: (x > 0) - (x < 0))
_math("SQRT", math.sqrt)
_math("EXP", math.exp)
_math("LN", math.log)
_math("LOG10", math.log10)
_math("SIN", math.sin, "角度(ラジアン)")
_math("COS", math.cos, "角度(ラジアン)")
_math("TAN", math.tan, "角度(ラジアン)")
_math("ASIN", math.asin)
_math("ACOS", math.acos)
_math("ATAN", math.atan)
_math("ATAN2", lambda x, y: math.atan2(y, x) if x or y else 1 / 0, "x, y")
_math("SINH", math.sinh)
_math("COSH", math.cosh)
_math("TANH", math.tanh)
_math("ASINH", math.asinh)
_math("ACOSH", math.acosh)
_math("ATANH", math.atanh)
_math("DEGREES", math.degrees, "ラジアン")
_math("RADIANS", math.radians, "度")
_math("INT", whole)
_math("FACT", lambda x: math.factorial(math.floor(x + _SLACK)) if 0 <= x < 171 - _SLACK else math.nan)


def _ways(function):
    def run(n, k):
        n, k = int(n), int(k)
        return function(n, k) if k <= n else math.nan
    return run


_math("COMBIN", _ways(math.comb), "総数, 選ぶ数")
_math("PERMUT", _ways(math.perm), "総数, 選ぶ数")
_math("QUOTIENT", lambda a, b: math.trunc(a / b), "割られる数, 割る数")
_math("ERF ERF.PRECISE", math.erf)
_math("ERFC ERFC.PRECISE", math.erfc)
_math("GAMMA", math.gamma)
_math("GAMMALN GAMMALN.PRECISE", lambda x: math.lgamma(x) if x > 0 else math.nan)
_math("EVEN", lambda x: math.copysign(math.ceil(abs(x) / 2) * 2, x))
_math("ODD", lambda x: math.copysign(max(math.ceil((abs(x) - 1) / 2) * 2 + 1, 1), x))
define("POWER", "数値, 指数")(power)
define("PI", "")(lambda: math.pi)


@define("LOG", "数値, [底]")
def _log(x, base=10):
    base = to_number(base)
    return checked(math.log10(to_number(x)) if base == 10 else math.log(to_number(x)) / math.log(base))


@define("MOD", "割られる数, 割る数")
def _mod(a, b):
    a, b = to_number(a), to_number(b)
    if b == 0:
        raise Problem(DIV0)
    return checked(a - b * math.floor(a / b)) if isinstance(a, float) or isinstance(b, float) else float(a % b)


def _rounded(x, digits, how):
    x, digits = to_number(x), int(to_number(digits))
    if x == 0 or not -308 < digits < 308:
        return float(x) if digits > 0 else 0.0
    # 1.005 などが 2 進の端数で逆に丸まらないよう、15 桁に直してから桁をずらす
    scaled = float(f"{abs(x) * 10.0 ** digits:.15g}")
    return math.copysign(float(f"{how(scaled) / 10.0 ** digits:.15g}"), x)


def _places(digits):
    return int(digits + math.copysign(_SLACK, digits))


define("ROUND", "数値, 桁数")(lambda x, d: _rounded(x, _places(to_number(d)), lambda v: math.floor(v + 0.5)))
define("ROUNDUP", "数値, 桁数")(lambda x, d: _rounded(x, d, math.ceil))
define("ROUNDDOWN", "数値, 桁数")(lambda x, d: _rounded(x, d, math.floor))
define("TRUNC", "数値, [桁数]")(lambda x, d=0: _rounded(x, d, math.floor))


def _to_multiple(how, signed=True, at_zero=0.0):
    """signed: 基準値の符号をそのまま使う(負どうしなら 0 から見た向きが逆になる。正と負の組は #NUM!)。"""
    def run(x, step=1):
        x, step = to_number(x), to_number(step)
        step = step if signed else abs(step)
        if step == 0 or x == 0:
            if x and at_zero is not None or not x:
                return 0.0
            raise Problem(DIV0)
        if x > 0 > step:
            raise Problem(NUM)
        return checked(float(f"{how(float(f'{x / step:.15g}')) * step:.15g}"))
    return run


def _round_to_multiple(x, step):
    if to_number(x) < 0 < to_number(step):
        raise Problem(NUM)
    return _to_multiple(lambda v: math.floor(v + 0.5))(x, step)


define("CEILING", "数値, 基準値")(_to_multiple(math.ceil))
define("FLOOR", "数値, 基準値")(_to_multiple(math.floor, at_zero=None))
define("CEILING.MATH", "数値, [基準値]")(_to_multiple(math.ceil, signed=False))
define("FLOOR.MATH", "数値, [基準値]")(_to_multiple(math.floor, signed=False))
define("MROUND", "数値, 倍数")(_round_to_multiple)
_aggregate("GCD", lambda v: math.gcd(*(int(x) for x in v)), hint="整数, …")
_aggregate("LCM", lambda v: math.lcm(*(int(x) for x in v)), hint="整数, …")
_aggregate("SUMSQ", lambda v: math.fsum(x * x for x in v), 0)
_aggregate("PRODUCT", lambda v: math.prod(v) if len(v) else 0, 0)


@define("SUM", "数値, …", "table")
def _sum(*args):
    total = 0.0
    for arg in args:
        if isinstance(arg, Table):
            numbers = arg.numbers()
            total += float(numbers.sum()) if isinstance(numbers, np.ndarray) else math.fsum(numbers)
        else:
            total += to_number(arg)
    return checked(total)


@define("SUMPRODUCT", "配列, …", "table")
def _sumproduct(*args):
    tables = [arg if isinstance(arg, Table) else Table([[arg]]) for arg in args]
    if len({(t.height, t.width) for t in tables}) != 1:
        raise Problem(VALUE)
    total = []
    for values in zip(*(t.cells() for t in tables)):
        product = 1.0
        for value in values:
            if type(value) is CellError:
                raise Problem(value)
            product *= value if is_number(value) else serial(value) if type(value) is dt.datetime else 0
        total.append(product)
    return checked(math.fsum(total))


define("RAND", "", volatile=True)(random.random)
define("RANDBETWEEN", "最小, 最大", volatile=True)(
    lambda a, b: float(random.randint(math.ceil(to_number(a)), math.floor(to_number(b)))))


# 統計

def _mean(v):
    return float(np.mean(v))


def _deviation(ddof, root):
    def run(v):
        spread = float(np.var(np.asarray(v, dtype=float), ddof=ddof))
        return math.sqrt(spread) if root else spread
    return run


def _quantile(v, k):
    if not 0 <= k <= 1:
        raise Problem(NUM)
    return float(np.quantile(np.asarray(v, dtype=float), k))


_aggregate("AVERAGE", _mean, dated=True)
_aggregate("MEDIAN", lambda v: float(np.median(v)), error=NUM, dated=True)
_aggregate("MAX", lambda v: np.max(v) if len(v) else 0, 0, dated=True)
_aggregate("MIN", lambda v: np.min(v) if len(v) else 0, 0, dated=True)
_aggregate("STDEV STDEV.S", _deviation(1, True), 2)
_aggregate("STDEVP STDEV.P", _deviation(0, True))
_aggregate("VAR VAR.S", _deviation(1, False), 2)
_aggregate("VARP VAR.P", _deviation(0, False))
_aggregate("GEOMEAN", lambda v: math.exp(math.fsum(map(math.log, v)) / len(v)), error=NUM)
_aggregate("HARMEAN", lambda v: statistics.harmonic_mean([float(x) for x in v]) if min(v) > 0 else math.nan, error=NUM)
_aggregate("AVEDEV", lambda v: float(np.mean(np.abs(np.asarray(v, dtype=float) - np.mean(v)))), error=NUM)
_aggregate("DEVSQ", lambda v: float(np.var(np.asarray(v, dtype=float)) * len(v)), error=NUM)


def _skew(v):
    x = np.asarray(v, dtype=float)
    n, s = len(x), np.std(x, ddof=1)
    if s == 0:
        raise Problem(DIV0)
    return n / ((n - 1) * (n - 2)) * float((((x - x.mean()) / s) ** 3).sum())


def _kurt(v):
    x = np.asarray(v, dtype=float)
    n, s = len(x), np.std(x, ddof=1)
    if s == 0:
        raise Problem(DIV0)
    return n * (n + 1) / ((n - 1) * (n - 2) * (n - 3)) * float((((x - x.mean()) / s) ** 4).sum()) \
        - 3 * (n - 1) ** 2 / ((n - 2) * (n - 3))


_aggregate("SKEW", _skew, 3)
_aggregate("KURT", _kurt, 4)


@define("MODE MODE.SNGL", "数値, …", "table")
def _mode(*args):
    numbers = []
    for arg in args:  # 同じ回数なら先に出た値。広い範囲の numbers() は列ごとに並ぶので、行ごとの cells() から読む
        if isinstance(arg, Table):
            numbers.extend(arg.numbers() if arg.width == 1 else _numbers_in(arg.cells()))
        else:
            numbers.append(to_number(arg))
    numbers = np.asarray(numbers, dtype=float)
    values, first, counts = np.unique(numbers, return_index=True, return_counts=True)
    if len(values) == 0 or counts.max() < 2:
        raise Problem(NA)
    return float(numbers[first[counts == counts.max()].min()])


@define("COUNT", "値, …", "table")
def _count(*args):
    count = 0
    for arg in args:
        if isinstance(arg, Table):
            count += sum(type(v) in _NUMERIC or type(v) is dt.datetime for v in arg.cells())
        else:
            count += not isinstance(guarded(to_number, arg), CellError)
    return float(count)


define("COUNTA", "値, …", "table")(
    lambda *args: float(sum(a.filled_count() if isinstance(a, Table) else 1 for a in args)))


def _table(arg):
    return arg if isinstance(arg, Table) else Table([[arg]])


define("COUNTBLANK", "範囲", "table")(
    lambda a: float(sum(value is None or value == "" for value in _table(a).cells())))


def _nth(largest):
    def run(values, k):
        numbers, k = sorted(_flatten([values]), reverse=largest), to_number(_single(k))
        if not 1 <= k <= len(numbers):
            raise Problem(NUM)
        return checked(numbers[(math.ceil(k) if largest else math.floor(k)) - 1])
    return run


define("LARGE", "範囲, 順位", "table")(_nth(True))
define("SMALL", "範囲, 順位", "table")(_nth(False))


def _some(values, error=NUM):
    numbers = _flatten([values])
    if len(numbers) == 0:
        raise Problem(error)
    return numbers


define("PERCENTILE PERCENTILE.INC", "範囲, 率(0〜1)", "table")(
    lambda v, k: _quantile(_some(v), to_number(_single(k))))
define("QUARTILE QUARTILE.INC", "範囲, 位置(0〜4)", "table")(
    lambda v, k: _quantile(_some(v), int(to_number(_single(k))) / 4))


@define("TRIMMEAN", "範囲, 除く割合", "table")
def _trimmean(values, share):
    numbers, share = np.sort(np.asarray(_some(values), dtype=float)), to_number(_single(share))
    if not 0 <= share < 1:
        raise Problem(NUM)
    cut = int(len(numbers) * share / 2)
    return float(numbers[cut:len(numbers) - cut].mean())


def _rank(tie):
    def run(x, values, ascending=0):
        x, numbers = to_number(_single(x)), np.asarray(_flatten([values]), dtype=float)
        same = int((numbers == x).sum())
        if not same:
            raise Problem(NA)
        before = int((numbers < x).sum() if to_number(_single(ascending)) else (numbers > x).sum())
        return before + (1 if tie == "eq" else (same + 1) / 2) * 1.0
    return run


define("RANK RANK.EQ", "数値, 範囲, [昇順なら1]", "table")(_rank("eq"))
define("RANK.AVG", "数値, 範囲, [昇順なら1]", "table")(_rank("avg"))


def _pairs(ys, xs, least=2):
    """両方が数値の組だけ。"""
    a, b = list(_table(ys).cells()), list(_table(xs).cells())
    if len(a) != len(b):
        raise Problem(NA)
    kept = []
    for pair in zip(a, b):
        for value in pair:
            if type(value) is CellError:
                raise Problem(value)
        if all(type(v) in _NUMERIC or type(v) is dt.datetime for v in pair):
            kept.append([to_number(v) for v in pair])
    if len(kept) < least:
        raise Problem(DIV0)
    y, x = np.asarray(kept, dtype=float).T
    return y, x


def _line(ys, xs):
    y, x = _pairs(ys, xs)
    dx = x - x.mean()
    spread = float((dx * dx).sum())
    if spread == 0:
        raise Problem(DIV0)
    slope = float((dx * (y - y.mean())).sum()) / spread
    return slope, float(y.mean()) - slope * float(x.mean()), y, x


def _correlation(ys, xs):
    y, x = _pairs(ys, xs)
    dy, dx = y - y.mean(), x - x.mean()
    size = math.sqrt(float((dy * dy).sum()) * float((dx * dx).sum()))
    if size == 0:
        raise Problem(DIV0)
    return float((dy * dx).sum()) / size


def _steyx(ys, xs):
    slope, intercept, y, x = _line(ys, xs)
    if len(y) < 3:
        raise Problem(DIV0)
    return math.sqrt(float(((y - slope * x - intercept) ** 2).sum()) / (len(y) - 2))


def _covariance(ddof):
    def run(ys, xs):
        y, x = _pairs(ys, xs, 1 + ddof)
        return float(((y - y.mean()) * (x - x.mean())).sum()) / (len(y) - ddof)
    return run


def _forecast(at, ys, xs):
    slope, intercept, _y, _x = _line(ys, xs)
    return checked(slope * to_number(_single(at)) + intercept)


define("SLOPE", "yの範囲, xの範囲", "table")(lambda ys, xs: _line(ys, xs)[0])
define("INTERCEPT", "yの範囲, xの範囲", "table")(lambda ys, xs: _line(ys, xs)[1])
define("RSQ", "yの範囲, xの範囲", "table")(lambda ys, xs: _correlation(ys, xs) ** 2)
define("CORREL PEARSON", "範囲1, 範囲2", "table")(_correlation)
define("STEYX", "yの範囲, xの範囲", "table")(_steyx)
define("COVARIANCE.S", "範囲1, 範囲2", "table")(_covariance(1))
define("COVARIANCE.P COVAR", "範囲1, 範囲2", "table")(_covariance(0))
define("FORECAST FORECAST.LINEAR", "x, yの範囲, xの範囲", "table")(_forecast)

_NORMAL = statistics.NormalDist()


def _normal(x, mean, sd, cumulative):
    x, mean, sd = to_number(x), to_number(mean), to_number(sd)
    if sd <= 0:
        raise Problem(NUM)
    if to_bool(cumulative):
        return math.erfc((mean - x) / (sd * math.sqrt(2))) / 2  # NormalDist.cdf は、下の端で桁落ちして 0 になる
    return statistics.NormalDist(mean, sd).pdf(x)


def _normal_inverse(p, mean=0, sd=1):
    p, sd = to_number(p), to_number(sd)
    if not 0 < p < 1 or sd <= 0:
        raise Problem(NUM)
    return to_number(mean) + sd * _NORMAL.inv_cdf(p)


def _t_inverse(p, freedom):
    from scipy.special import stdtrit
    p, freedom = to_number(p), int(to_number(freedom))
    if not 0 < p < 1 or freedom < 1:
        raise Problem(NUM)
    return float(stdtrit(freedom, p))


def _t_two_tailed(x, freedom):
    from scipy.special import stdtr
    x, freedom = to_number(x), int(to_number(freedom))
    if x < 0 or freedom < 1:
        raise Problem(NUM)
    return 2 * float(stdtr(freedom, -x))


def _half_two_tailed(p):
    p = to_number(p)
    if not 0 < p <= 1:
        raise Problem(NUM)
    return p / 2


define("NORM.DIST NORMDIST", "x, 平均, 標準偏差, 累積ならTRUE")(_normal)
define("NORM.S.DIST", "z, 累積ならTRUE")(lambda z, c: _normal(z, 0, 1, c))
define("NORMSDIST", "z")(lambda z: _normal(z, 0, 1, True))
define("NORM.INV NORMINV", "確率, 平均, 標準偏差")(_normal_inverse)
define("NORM.S.INV NORMSINV", "確率")(_normal_inverse)
define("T.INV", "確率, 自由度")(_t_inverse)
define("T.INV.2T TINV", "確率, 自由度")(lambda p, n: -_t_inverse(_half_two_tailed(p), n) if to_number(p) < 1 else 0.0)
define("T.DIST.2T", "t, 自由度")(_t_two_tailed)
define("CONFIDENCE.NORM CONFIDENCE", "有意水準, 標準偏差, 個数")(
    lambda a, sd, n: -_normal_inverse(_half_two_tailed(a)) * to_number(sd) / math.sqrt(int(to_number(n))))
define("CONFIDENCE.T", "有意水準, 標準偏差, 個数")(
    lambda a, sd, n: -_t_inverse(_half_two_tailed(a), to_int(n) - 1) * to_number(sd) / math.sqrt(to_int(n)))


# 条件つきの集計

def _criterion(condition):
    """「">=5"」「"試料*"」などの条件を、値が合うかを返す関数にする。"""
    if isinstance(condition, Table):
        condition = _single(condition)
    if is_number(condition):
        return _equal_number(condition)
    if not isinstance(condition, str) or type(condition) is CellError:
        target = 0 if condition is None else condition
        return lambda v: v is not None and type(v) is not CellError and _same_kind(v, target) and compare(v, target) == 0
    op, text = re.match(r"(<>|<=|>=|<|>|=)?(.*)", condition, re.DOTALL).groups()
    target = parse_text(text)
    if op in ("<", ">", "<=", ">=") and target is not None:
        test = {"<": lambda c: c < 0, ">": lambda c: c > 0, "<=": lambda c: c <= 0, ">=": lambda c: c >= 0}[op]
        return lambda v: v is not None and type(v) is not CellError and _same_kind(v, target) and test(compare(v, target))
    if target is None:
        matches = (lambda v: v is None) if op else (lambda v: v is None or v == "")
    elif isinstance(target, str):
        pattern = _wildcard(text)

        def matches(v):
            return isinstance(v, str) and type(v) is not CellError and pattern.fullmatch(v) is not None
    else:
        matches = _equal_number(target, read_text=op != "<>" or not is_number(target))
    return (lambda v: not matches(v)) if op == "<>" else matches


def _equal_number(target, read_text=True):
    """target と等しいか。Excel は、文字として入った数字も等しいとみなす(「<>」で除くのは本当の数値だけ)。"""
    def matches(v):
        if read_text and isinstance(v, str) and type(v) is not CellError:
            v = parse_text(v)
        return v is not None and type(v) is not CellError and _same_kind(v, target) and compare(v, target) == 0
    return matches


def _same_kind(a, b):
    return _order(a)[0] == _order(b)[0]


def _wildcard(text):
    pieces, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "~" and i + 1 < len(text) and text[i + 1] in "*?~":
            i += 1
            pieces.append(re.escape(text[i]))
        else:
            pieces.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
        i += 1
    return re.compile("".join(pieces), re.IGNORECASE | re.DOTALL)


def _chosen(conditions):
    """(範囲, 条件), … の全部に合う位置。"""
    if len(conditions) % 2:
        raise Problem(NA)
    size, kept = None, None
    for table, condition in zip(conditions[::2], conditions[1::2]):
        table = _table(table)
        if size not in (None, (table.height, table.width)):
            raise Problem(VALUE)
        size, test = (table.height, table.width), _criterion(condition)
        found = {i for i, value in enumerate(table.cells()) if test(value)}
        kept = found if kept is None else kept & found
    return kept, size


def _values_at(table, kept, size):
    table = _table(table)
    if (table.height, table.width) != size:
        raise Problem(VALUE)
    return _numbers_in(value for i, value in enumerate(table.cells()) if i in kept)


def _conditional(function, least, target_first):
    def run(*args):
        if target_first:
            target, conditions = args[0], args[1:]
        else:
            target, conditions = args[2] if len(args) > 2 else args[0], args[:2]
        kept, size = _chosen(conditions)
        numbers = _values_at(target, kept, size)
        if len(numbers) < least:
            raise Problem(DIV0)
        return checked(function(numbers))
    return run


define("COUNTIF", "範囲, 条件", "table")(lambda *a: float(len(_chosen(a)[0])))
define("COUNTIFS", "範囲, 条件, …", "table")(lambda *a: float(len(_chosen(a)[0])))
define("SUMIF", "範囲, 条件, [合計する範囲]", "table")(_conditional(math.fsum, 0, False))
define("AVERAGEIF", "範囲, 条件, [平均する範囲]", "table")(_conditional(_mean, 1, False))
define("SUMIFS", "合計する範囲, 範囲, 条件, …", "table")(_conditional(math.fsum, 0, True))
define("AVERAGEIFS", "平均する範囲, 範囲, 条件, …", "table")(_conditional(_mean, 1, True))
define("MAXIFS", "最大を求める範囲, 範囲, 条件, …", "table")(_conditional(lambda v: max(v, default=0), 0, True))
define("MINIFS", "最小を求める範囲, 範囲, 条件, …", "table")(_conditional(lambda v: min(v, default=0), 0, True))


# 論理(引数は関数で受け取り、呼ぶと計算される)

@define("IF", "条件, 真の場合, [偽の場合]", "lazy")
def _if(test, yes, no=lambda: False):
    condition = test()
    if isinstance(condition, Table):
        return elementwise(lambda c, a, b: a if to_bool(c) else b, (condition, yes(), no()))
    return yes() if to_bool(condition) else no()


def _fallback(matches):
    def run(value, other):
        result = value()
        if isinstance(result, Table):
            return elementwise(lambda v, o: o if matches(v) else v, (result, other()))
        return other() if matches(result) else result
    return run


define("IFERROR", "値, エラーの場合の値", "lazy")(_fallback(lambda v: type(v) is CellError))
define("IFNA", "値, #N/Aの場合の値", "lazy")(_fallback(lambda v: v is not None and type(v) is CellError and v == NA))


@define("IFS", "条件, 値, …", "lazy")
def _ifs(*args):
    for test, value in zip(args[::2], args[1::2]):
        if to_bool(_single(test())):
            return value()
    raise Problem(NA)


@define("SWITCH", "値, 比べる値, 結果, …", "lazy")
def _switch(value, *cases):
    value = _single(value())
    for case, result in zip(cases[::2], cases[1::2]):
        if compare(value, _single(case())) == 0:
            return result()
    if len(cases) % 2:
        return cases[-1]()
    raise Problem(NA)


@define("CHOOSE", "番号, 値, …", "lazy")
def _choose(index, *values):
    index = to_int(_single(index()))
    if not 1 <= index <= len(values):
        raise Problem(VALUE)
    return values[index - 1]()


def _truths(args):
    found = []
    for arg in args:
        if isinstance(arg, Table):
            for value in arg.cells():
                if type(value) is CellError:
                    raise Problem(value)
                if value is not None and not isinstance(value, str):
                    found.append(bool(value))
        else:
            found.append(to_bool(arg))
    if not found:
        raise Problem(VALUE)
    return found


define("AND", "条件, …", "table")(lambda *a: all(_truths(a)))
define("OR", "条件, …", "table")(lambda *a: any(_truths(a)))
define("XOR", "条件, …", "table")(lambda *a: sum(_truths(a)) % 2 == 1)
define("NOT", "条件")(lambda v: not to_bool(v))
define("TRUE", "")(lambda: True)
define("FALSE", "")(lambda: False)


# 種類を調べる

def _is(names, test):
    define(names, "値")(test)


_is("ISNUMBER", lambda v: is_number(v) or type(v) is dt.datetime)
_is("ISTEXT", lambda v: isinstance(v, str) and type(v) is not CellError)
_is("ISNONTEXT", lambda v: not isinstance(v, str) or type(v) is CellError)
_is("ISBLANK", lambda v: v is None)
_is("ISLOGICAL", lambda v: type(v) is bool)
_is("ISERROR", lambda v: type(v) is CellError)
_is("ISERR", lambda v: type(v) is CellError and v != NA)
_is("ISNA", lambda v: type(v) is CellError and v == NA)
_is("ISEVEN", lambda v: int(abs(to_number(v)) + 1e-10) % 2 == 0)
_is("ISODD", lambda v: int(abs(to_number(v)) + 1e-10) % 2 == 1)


@define("NA", "")
def _na():
    raise Problem(NA)


@define("N", "値")
def _n(value):
    if type(value) is CellError:
        raise Problem(value)
    return 0 if isinstance(value, str) else to_number(value)


# 検索

def _single(value):
    if isinstance(value, Table):
        if value.height == value.width == 1:
            return value.get(0, 0)
        raise Problem(VALUE)
    return value


def _line_cells(table):
    """1行か1列の範囲の値。"""
    if table.height > 1 and table.width > 1:
        raise Problem(NA)
    return list(table.cells())


def _exact(value, cells, table=None):
    """値の等しい最初の位置。「=」と違い、15 桁に丸めずに比べる(Excel と同じ)。"""
    if type(value) is CellError:
        raise Problem(value)
    if isinstance(value, str) and any(ch in value for ch in "*?~"):
        pattern = _wildcard(value)
        return next((i for i, v in enumerate(cells) if isinstance(v, str) and pattern.fullmatch(v)), None)
    find = getattr(table, "find", None)
    if find is not None:
        return find(value)
    return next((i for i, v in enumerate(cells) if v is not None and type(v) is not CellError
                 and _order(v) == _order(value)), None)


def _approximate(value, cells, descending=False):
    """昇順(降順)に並んでいるとみなし、value を越えない(下回らない)最後の位置。"""
    if type(value) is CellError:
        raise Problem(value)
    usable = [(i, v) for i, v in enumerate(cells) if v is not None and type(v) is not CellError and _same_kind(v, value)]
    keys = [_order(v)[1] for _i, v in usable]
    target = _order(value)[1]
    if descending:
        at = next((k for k, key in enumerate(keys) if key < target), len(keys))
    else:
        at = bisect_left([key > target for key in keys], True)
    return usable[at - 1][0] if at else None


@define("MATCH", "検索する値, 範囲, [型(0で完全一致)]", "table")
def _match(value, table, mode=1):
    table, mode = _table(table), to_number(_single(mode))
    value = 0 if _single(value) is None else _single(value)
    cells = _line_cells(table)
    found = _exact(value, cells, table) if mode == 0 else _approximate(value, cells, mode < 0)
    if found is None:
        raise Problem(NA)
    return float(found + 1)


@define("INDEX", "範囲, 行の番号, [列の番号]", "table")
def _index(table, row, *rest):
    table, row = _table(table), to_whole(_single(row))
    if rest:
        col = to_whole(_single(rest[0]))
    elif table.height == 1:
        row, col = 1, row
    elif table.width == 1:
        col = 1
    else:
        raise Problem(REF)
    if row < 0 or col < 0:
        raise Problem(VALUE)
    if row > table.height or col > table.width:
        raise Problem(REF)
    if row == 0 or col == 0:
        rows = range(table.height) if row == 0 else (row - 1,)
        cols = range(table.width) if col == 0 else (col - 1,)
        return Table([[table.get(i, j) for j in cols] for i in rows])
    return table.get(row - 1, col - 1)


def _lookup_table(vertical):
    def run(value, table, number, near=True):
        table, number, value = _table(table), to_whole(_single(number)), _single(value)
        size, depth = (table.height, table.width) if vertical else (table.width, table.height)
        if number < 1:
            raise Problem(VALUE)
        if number > depth:
            raise Problem(REF)
        value = 0 if value is None else value
        near = near is None or to_bool(_single(near))
        line = table.part(0, 0) if vertical and hasattr(table, "part") else None
        if near:
            cells = [table.get(i, 0) if vertical else table.get(0, i) for i in range(size)]
            found = _approximate(value, cells)
        else:
            cells = [] if line is not None and not _has_wildcard(value) else \
                [table.get(i, 0) if vertical else table.get(0, i) for i in range(size)]
            found = _exact(value, cells, line)
        if found is None:
            raise Problem(NA)
        return table.get(found, number - 1) if vertical else table.get(number - 1, found)
    return run


def _has_wildcard(value):
    return isinstance(value, str) and any(ch in value for ch in "*?~")


define("VLOOKUP", "検索する値, 範囲, 列の番号, [近似一致ならTRUE]", "table")(_lookup_table(True))
define("HLOOKUP", "検索する値, 範囲, 行の番号, [近似一致ならTRUE]", "table")(_lookup_table(False))


@define("LOOKUP", "検索する値, 検索する範囲, [結果の範囲]", "table")
def _lookup(value, table, results=None):
    table = _table(table)
    cells = _line_cells(table)
    found = _approximate(_single(value), cells)
    if found is None:
        raise Problem(NA)
    return cells[found] if results is None else _line_cells(_table(results))[found]


@define("XLOOKUP", "検索する値, 検索する範囲, 結果の範囲, [無い場合の値], [型(0で完全一致)]", "table")
def _xlookup(value, table, results, missing=None, mode=0):
    table, results, value = _table(table), _table(results), _single(value)
    cells, mode = _line_cells(table), to_number(_single(mode))
    value = 0 if value is None else value
    if _has_wildcard(value) and mode != 2:
        found = next((i for i, v in enumerate(cells) if isinstance(v, str) and v.casefold() == value.casefold()), None)
    else:
        found = _exact(value, cells, table)
    if found is None and mode in (-1, 1):
        usable = [(v, i) for i, v in enumerate(cells) if v is not None and type(v) is not CellError and _same_kind(v, value)
                  and (_order(v) > _order(value) if mode > 0 else _order(v) < _order(value))]
        found = min(usable, key=lambda pair: abs(to_number(pair[0]) - to_number(value)))[1] if usable else None
    if found is None:
        if missing is None:
            raise Problem(NA)
        return _single(missing)
    vertical = table.height >= table.width
    if (results.height if vertical else results.width) != len(cells):
        raise Problem(VALUE)
    if (results.width if vertical else results.height) == 1:
        return results.get(found, 0) if vertical else results.get(0, found)
    return Table([[results.get(found, j) for j in range(results.width)]] if vertical
                 else [[results.get(i, found)] for i in range(results.height)])


define("ROWS", "範囲", "table")(lambda a: float(_table(a).height))
define("COLUMNS", "範囲", "table")(lambda a: float(_table(a).width))


# 文字

def _length(value, read=to_int):
    count = 1 if value is None else read(value)
    if count < 0:
        raise Problem(VALUE)
    return count


define("LEN", "文字")(lambda t: float(len(to_text(t))))
define("LEFT", "文字, [数]")(lambda t, n=1: to_text(t)[:_length(n, to_whole)])
define("UPPER", "文字")(lambda t: to_text(t).upper())
define("LOWER", "文字")(lambda t: to_text(t).lower())
define("PROPER", "文字")(lambda t: re.sub(r"[^\W\d_]+", lambda m: m.group().capitalize(), to_text(t)))
define("TRIM", "文字")(lambda t: re.sub(" +", " ", to_text(t).strip(" ")))
define("CLEAN", "文字")(lambda t: re.sub(r"[\x00-\x1f]", "", to_text(t)))
define("EXACT", "文字1, 文字2")(lambda a, b: to_text(a) == to_text(b))
define("REPT", "文字, 回数")(lambda t, n: _limited(to_text(t), _length(n)))
define("CHAR UNICHAR", "番号")(lambda n: chr(to_int(n)))
define("VALUE", "文字")(lambda t: float(to_number(t)))
define("T", "値")(lambda v: v if isinstance(v, str) else "")


def _limited(text, times):
    if len(text) * times > 32767:
        raise Problem(VALUE)
    return text * times


@define("CODE UNICODE", "文字")
def _code(text):
    text = to_text(text)
    if not text:
        raise Problem(VALUE)
    return float(ord(text[0]))


@define("RIGHT", "文字, [数]")
def _right(text, count=1):
    text, count = to_text(text), _length(count, to_whole)
    return text[max(len(text) - count, 0):]


@define("MID", "文字, 開始位置, 数")
def _mid(text, start, count):
    start = to_int(start)
    if start < 1:
        raise Problem(VALUE)
    return to_text(text)[start - 1:start - 1 + _length(count)]


def _finder(wild):
    def run(what, text, start=1):
        what, text, start = to_text(what), to_text(text), to_whole(start)
        if start < 1 or start > len(text) + 1:
            raise Problem(VALUE)
        if wild:
            found = _wildcard(what).search(text, start - 1)
            at = -1 if found is None else found.start()
        else:
            at = text.find(what, start - 1)
        if at < 0:
            raise Problem(VALUE)
        return float(at + 1)
    return run


define("FIND", "探す文字, 対象, [開始位置]")(_finder(False))
define("SEARCH", "探す文字, 対象, [開始位置]")(_finder(True))


@define("SUBSTITUTE", "文字, 探す文字, 置き換える文字, [何番目]")
def _substitute(text, old, new, which=None):
    text, old, new = to_text(text), to_text(old), to_text(new)
    if not old:
        return text
    if which is None:
        return text.replace(old, new)
    pieces, which = text.split(old), to_whole(which)
    if which < 1:
        raise Problem(VALUE)
    if which >= len(pieces):
        return text
    return old.join(pieces[:which]) + new + old.join(pieces[which:])


@define("REPLACE", "文字, 開始位置, 数, 置き換える文字")
def _replace(text, start, count, new):
    text, start = to_text(text), to_whole(start)
    if start < 1:
        raise Problem(VALUE)
    return text[:start - 1] + to_text(new) + text[start - 1 + _length(count, to_whole):]


def _texts(args):
    return [to_text(value) for arg in args for value in (arg.cells() if isinstance(arg, Table) else (arg,))]


define("CONCAT CONCATENATE", "文字, …", "table")(lambda *a: "".join(_texts(a)))


@define("TEXTJOIN", "区切り, 空を飛ばすならTRUE, 文字, …", "table")
def _textjoin(separator, skip, *args):
    texts = _texts(args)
    return to_text(_single(separator)).join([t for t in texts if t] if to_bool(_single(skip)) else texts)


# 表示形式。"…" と \x は、解釈しない文字
_LITERALS = re.compile(r'"([^"]*)"|\\(.)', re.DOTALL)
_DATE_CODES = re.compile(r"am/pm|aaaa|aaa|y+|m+|d+|h+|s+(?:\.0+)?|.", re.IGNORECASE | re.DOTALL)
_DATE_PIECE = re.compile(r"am/pm|aaaa?|[ymdh]+|s+(?:\.0+)?", re.IGNORECASE)
_NUMBER_CODE = re.compile(r"([^0#?.]*)([0#?,]*)(?:(\.)([0#?]*))?(?:(E)([+-])(0+))?(%?)([^0#?]*)", re.DOTALL)
_ELAPSED = re.compile(r"\[(h+|m+|s+)\]", re.IGNORECASE)
_ELAPSED_CODES = re.compile(r"\[(?:h+|m+|s+)\](?:\.0+)?|am/pm|[yda]+|h+|m+|s+(?:\.0+)?|.", re.IGNORECASE | re.DOTALL)
_WEEKDAYS = "月火水木金土日"


def protect(code):
    """解釈しない文字を、ほかと混ざらない文字に置き換える。(置き換えた文字, 元に戻す関数)。"""
    kept = []

    def keep(match):
        text = match.group(1) if match.group(1) is not None else match.group(2)
        kept.extend(text)
        return "".join(chr(0xE000 + len(kept) - len(text) + i) for i in range(len(text)))

    code = _LITERALS.sub(keep, code)

    def restore(text):
        return "".join(kept[ord(ch) - 0xE000] if 0 <= ord(ch) - 0xE000 < len(kept) else ch for ch in text)

    return code, restore


def is_date_code(code):
    """protect した表示形式が日付か(0.0 nm のような単位と見分ける)。"""
    return bool(_DATE_PIECE.search(code)) and not re.search("[0#?]", re.sub(r"(?i)s\.0+", "s", code))


@define("TEXT", "値, 表示形式")
def _text(value, code):
    """よく使う形だけ: 0 / 0.00 / #,##0 / 0% / 0.00E+00 と、yyyy/mm/dd hh:mm:ss の組み合わせ。"""
    code = to_text(code)
    if isinstance(value, bool) or isinstance(value, str) and type(value) is not CellError \
            and isinstance(guarded(to_number, value), CellError):
        return to_text(value)
    number = to_number(value)
    if code.upper() in ("GENERAL", "G/標準", "@", ""):
        return number_text(number) if code else ""
    code, restore = protect(code)
    if _ELAPSED.search(code):
        return restore(_elapsed_format(number, code))
    if is_date_code(code):
        if number < 0:
            raise Problem(VALUE)
        return restore(_date_format(moment_of(number), code))
    match = _NUMBER_CODE.fullmatch(code)
    if match is None or ";" in code:
        raise Problem(VALUE)
    head, whole, _point, decimals, exponent, sign, digits, percent, tail = match.groups()
    places, optional = len(decimals or ""), len((decimals or "")) - len((decimals or "").rstrip("#?"))
    # 数字の後ろのカンマは、1つごとに 1/1000 で見せる
    scale = len(tail) - len(tail.lstrip(",")) + len(whole) - len(whole.rstrip(","))
    whole, tail = whole.rstrip(","), tail.lstrip(",")
    number = number * 100 if percent or "%" in head + tail else number
    number = number / 1000 ** scale if scale else number
    if exponent:
        body, shown = _scientific(abs(number), whole, places)
        body = _without_zeros(body, optional) + "E" + ("-" if shown < 0 else "+" if sign == "+" else "") + str(abs(shown)).zfill(len(digits))
    else:
        rounded = _rounded(abs(number), places, lambda v: math.floor(v + 0.5))
        body = f"{rounded:{',' if ',' in whole else ''}.{places}f}"
        integer, dot, rest = _without_zeros(body, optional).partition(".")
        least = whole.count("0")
        integer = "" if integer == "0" and least == 0 else integer.zfill(least)
        body = integer + dot + rest
    return ("-" if number < 0 and re.search("[1-9]", body) else "") + restore(head) + body + (percent or "") + restore(tail)


def _without_zeros(body, optional):
    """小数の終わりの 0 を、optional(# の桁の数)個まで落とす。"""
    integer, dot, rest = body.partition(".")
    for _ in range(optional):
        if not rest.endswith("0"):
            break
        rest = rest[:-1]
    return integer + dot + rest


_HALF_UP = Context(prec=400, rounding=ROUND_HALF_UP)


def _scientific(number, whole, places):
    """指数の形の (仮数, 指数)。整数部の桁が n 個(##0 なら 3)なら、指数は n の倍数にする。"""
    slots = whole.replace(",", "") or "0"
    size, value = len(slots), Decimal(f"{number:.14E}")

    def mantissa(shown):
        return value.scaleb(-shown).quantize(Decimal(1).scaleb(-places), context=_HALF_UP)

    shown = value.adjusted() // size * size if number else 0
    if mantissa(shown) >= 10 ** size:  # 丸めて桁が増えた(999.95 → 1.0E+3)
        shown += size
    integer, dot, rest = f"{mantissa(shown):f}".partition(".")
    if not number:
        integer = "0" * size  # 0 だけは、# の桁も 0 で埋まる
    integer = "".join({"0": "0", "?": " "}.get(slot, "") for slot in slots[:size - len(integer)]) + integer
    if "," in whole:
        integer = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", integer)
    return integer + dot + rest, shown


def _elapsed_format(number, code):
    """[h]:mm など、24 時間や 60 分を越えて数える時間。code は protect したもの。"""
    pieces = [piece.lower() if len(piece) > 1 or piece in "hmsHMS" else piece for piece in _ELAPSED_CODES.findall(code)]
    counted = [piece for piece in pieces if piece[0] == "[" and len(piece) > 1]
    others = [piece for piece in pieces if piece[0] in "hms"]
    smaller = {"h": "ms", "m": "s", "s": ""}[counted[0][1]]
    if len(counted) > 1 or any(piece[0] not in smaller or len(piece.partition(".")[0]) > 2 for piece in others) \
            or any(piece[0] in "ydaYDA0#?;" for piece in pieces):
        raise Problem(VALUE)
    places = max(len(piece.partition(".")[2]) for piece in counted + others)
    if number < 0 and (others or places):
        raise Problem(VALUE)
    seconds, part = divmod(math.floor(abs(number) * 86400 * 10 ** places + 0.5), 10 ** places)
    made = []
    for piece in pieces:
        if piece not in counted and piece not in others:
            made.append(piece)
            continue
        letters, _dot, zeros = piece.partition(".")
        letters = letters.strip("[]")
        value = seconds // {"h": 3600, "m": 60, "s": 1}[letters[0]]
        value = value if piece in counted else value % 60
        made.append(f"{value:0{len(letters)}d}" + (f".{part // 10 ** (places - len(zeros)):0{len(zeros)}d}" if zeros else ""))
    return ("-" if number < 0 else "") + "".join(made)


def _date_format(moment, code):
    """code は protect したもの。時刻は、見せる桁(小数が無ければ秒)に丸める。"""
    places = max((len(piece.partition(".")[2]) for piece in _DATE_CODES.findall(code) if piece[0] in "sS"), default=0)
    if places < 6:
        moment += dt.timedelta(microseconds=5 * 10 ** (5 - places))
    pieces = _DATE_CODES.findall(code)
    codes = [p.lower() for p in pieces]
    half_day = "am/pm" in codes
    made, previous = [], ""
    for i, (piece, lower) in enumerate(zip(pieces, codes)):
        kind, size = lower[0], len(lower)
        following = next((p for p in codes[i + 1:] if p[0] in "ymdhs"), "")
        if lower == "am/pm":
            made.append("AM" if moment.hour < 12 else "PM")
        elif lower in ("aaa", "aaaa"):
            made.append(_WEEKDAYS[moment.weekday()] + ("曜日" if size == 4 else ""))
        elif kind == "m" and size < 3 and (previous.startswith("h") or following.startswith("s")):
            made.append(f"{moment.minute:0{size}d}")
        elif kind == "m" and size > 2:
            made.append(moment.strftime("%B" if size == 4 else "%b"))
        elif kind == "d" and size > 2:
            made.append(moment.strftime("%a" if size == 3 else "%A"))
        elif kind == "y":
            made.append(f"{moment.year % 100:02d}" if size < 3 else f"{moment.year:04d}")
        elif kind == "s" and "." in lower:
            whole, _dot, places = lower.partition(".")
            made.append(f"{moment.second:0{min(len(whole), 2)}d}." + f"{moment.microsecond:06d}".ljust(len(places), "0")[:len(places)])
        elif kind in "mdhs" and _DATE_PIECE.fullmatch(lower):
            hour = (moment.hour % 12 or 12) if half_day else moment.hour
            value = {"m": moment.month, "d": moment.day, "h": hour, "s": moment.second}[kind]
            made.append(f"{value:0{min(size, 2)}d}")
        else:
            made.append(piece)
        if kind in "ymdhs":
            previous = lower
    return "".join(made)


# 日付と時刻

def to_moment(value):
    if type(value) is dt.datetime:
        return value
    number = to_number(value)
    if number < 0:
        raise Problem(NUM)
    return moment_of(number)


def _to_second(value):
    """秒に丸めた時刻。"""
    return (to_moment(value) + dt.timedelta(milliseconds=500)).replace(microsecond=0)


def _month_shift(moment, months):
    index = moment.year * 12 + moment.month - 1 + months
    year, month = divmod(index, 12)
    if not 1 <= year <= 9998:
        raise Problem(NUM)
    last = (dt.datetime(year + (month == 11), (month + 1) % 12 + 1, 1) - dt.timedelta(days=1)).day
    return year, month + 1, last


@define("DATE", "年, 月, 日")
def _date(year, month, day):
    year, month, day = to_int(year), to_whole(month), to_whole(day)
    year += 1900 if 0 <= year < 1900 else 0
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return dt.datetime(year, month, 1) + dt.timedelta(days=day - 1)


define("TODAY", "", volatile=True)(lambda: dt.datetime.combine(dt.date.today(), dt.time()))
define("NOW", "", volatile=True)(lambda: dt.datetime.now().replace(microsecond=0))
define("YEAR", "日付")(lambda d: float(to_moment(d).year))
define("MONTH", "日付")(lambda d: float(to_moment(d).month))
define("DAY", "日付")(lambda d: float(to_moment(d).day))
define("HOUR", "時刻")(lambda d: float(_to_second(d).hour))
define("MINUTE", "時刻")(lambda d: float(_to_second(d).minute))
define("SECOND", "時刻")(lambda d: float(_to_second(d).second))
define("TIME", "時, 分, 秒")(
    lambda h, m, s: (to_whole(h) * 3600 + to_whole(m) * 60 + to_whole(s)) % 86400 / 86400)
define("DAYS", "終わりの日付, 始めの日付")(lambda b, a: float((to_moment(b).date() - to_moment(a).date()).days))
define("DATEVALUE", "文字")(lambda t: to_moment(t).replace(hour=0, minute=0, second=0, microsecond=0))


@define("WEEKDAY", "日付, [種類(1で日曜が1)]")
def _weekday(value, kind=1):
    monday, kind = to_moment(value).weekday(), to_whole(kind)
    if 11 <= kind <= 17:  # 11 は月曜、17 は日曜が 1
        return float((monday - (kind - 11)) % 7 + 1)
    if kind not in (1, 2, 3):
        raise Problem(NUM)
    return float({1: (monday + 1) % 7 + 1, 2: monday + 1, 3: monday}[kind])


@define("EDATE", "日付, 月数")
def _edate(value, months):
    moment = to_moment(value)
    year, month, last = _month_shift(moment, math.trunc(to_number(months)))
    return dt.datetime(year, month, min(moment.day, last))


@define("EOMONTH", "日付, 月数")
def _eomonth(value, months):
    return dt.datetime(*_month_shift(to_moment(value), math.trunc(to_number(months))))
