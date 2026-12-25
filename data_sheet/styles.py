"""セルの書式(表示形式・太字・文字の色・塗り)。Qt にも本体にも依存しない。

表示形式は Excel の書き方(0.00、#,##0、0.0%、0.00E+00、yyyy/mm/dd など)で持つ。空なら標準。
"""
import datetime as dt
import re
from functools import lru_cache
from typing import NamedTuple

from .functions import _DATE_CODES, _DATE_PIECE, _ELAPSED, _NUMBER_CODE, FUNCTIONS, guarded, is_date_code, protect
from .values import CellError, display_text, is_number


class Style(NamedTuple):
    format: str = ""
    bold: bool = False
    color: str = ""  # "#rrggbb"。空なら画面の色
    fill: str = ""


PLAIN = Style()
# (名前, 表示形式)。メニューに出す順
FORMATS = (("標準", ""), ("数値", "0.00"), ("桁区切り", "#,##0"), ("パーセント", "0.0%"), ("指数", "0.00E+00"),
           ("日付", "yyyy/mm/dd"), ("日時", "yyyy/mm/dd hh:mm:ss"), ("時刻", "hh:mm:ss"))
_DECIMALS = re.compile(r"0(?:\.(0+))?(?=[^0.]*$|E)")
MAX_DECIMALS = 15


def formatted(value, code):
    """表示形式を付けた文字。数値と日付のほかや、使えない表示形式なら標準の文字。"""
    if code and (is_number(value) or isinstance(value, dt.datetime)):
        text = _quick(value, code)
        if text is None:
            text = guarded(FUNCTIONS["TEXT"].call, value, code)
        if type(text) is not CellError:
            return text
    return display_text(value)


@lru_cache(maxsize=256)
def _simple(code):
    match = re.fullmatch(r"(#,##)?0(?:\.(0+))?(E\+00)?(%)?", code)
    return match and (bool(match[1]), len(match[2] or ""), bool(match[3]), bool(match[4]))


def _quick(value, code):
    """よくある形を速く作る(検索と描画で、セルの数だけ呼ばれる)。TEXT 関数と違う結果になりうるときは None。"""
    simple = _simple(code)
    if not simple or isinstance(value, dt.datetime):
        return None
    comma, places, exponent, percent = simple
    if exponent:
        mantissa = f"{abs(value):.14E}".partition("E")[0].rstrip("0")
        if percent or comma or len(mantissa) == places + 3 and mantissa[-1] == "5":
            return None  # 四捨五入の境目
        return f"{value or 0:.{places}E}"
    if percent:
        value = value * 100
    digits = f"{value:.15g}"
    if "e" in digits or "n" in digits:
        return None
    rest = digits.partition(".")[2]
    if len(rest) == places + 1 and rest[-1] == "5":
        return None  # 四捨五入の境目。2進の端数で逆に丸まることがある
    text = f"{value:{',' if comma else ''}.{places}f}"
    if text[0] == "-" and not text.strip("-0.,"):
        text = text[1:]
    return text + "%" if percent else text


@lru_cache(maxsize=256)
def normalized(code):
    """Excel でそのまま使える書き方に直す(0.0 nm → 0.0 "nm")。使えない書き方なら None。

    Excel は、読めない表示形式が1つでもあると、ファイルを丸ごと開けない。
    """
    code, restore = protect(code.strip())
    if not code or len(code) > 100 or re.search(r'["\\;\[\]_*]', code):
        return None

    def quoted(text, plain):
        made = ""
        for ch in text:
            if ch in plain:
                made += ch
                continue
            ch = restore(ch)
            if ch == '"':
                made += '\\"'
            else:
                made = made[:-1] + ch + _OPEN if made.endswith(_OPEN) else f'{made}"{ch}{_OPEN}'
        return made.replace(_OPEN, '"')

    if is_date_code(code):
        made = ""
        for piece in _DATE_CODES.findall(code):
            if _DATE_PIECE.fullmatch(piece):
                lower = piece.lower()
                limit = {"y": 4, "m": 4, "d": 4, "h": 2}.get(lower[0], 99)
                lower = "yyyy" if lower == "yyy" else "yy" if lower == "y" else lower[:limit]
                made += "AM/PM" if lower == "am/pm" else re.sub("^s+", lambda m: m[0][:2], lower)
            else:
                made += piece if piece in ":/-, ." else quoted(piece, "")
        return made.replace('""', "")
    match = _NUMBER_CODE.fullmatch(re.sub(r"e(?=[+-]0)", "E", code))
    if match is None or not re.search("[0#?]", code):
        return None
    head, whole, point, decimals, exponent, sign, digits, percent, tail = (part or "" for part in match.groups())
    scale = len(tail) - len(tail.lstrip(","))
    if whole.startswith(","):
        return None
    return quoted(head, "-+() $%") + whole + point + decimals + exponent + sign + digits + percent \
        + tail[:scale] + quoted(tail[scale:], "-+() $%")


_OPEN = "\uf8ff"  # 閉じていない引用符の印


def is_date_format(code):
    return is_date_code(protect(code)[0])


def with_decimals(code, value, step):
    """小数の桁を step だけ増減した表示形式。標準のときは、今見えている桁数から数える。"""
    if is_date_format(code) or (not code and isinstance(value, dt.datetime)):
        return code
    if not code:
        text = display_text(value) if is_number(value) else "0"
        mantissa, e, _exponent = text.partition("e")
        digits = len(mantissa.partition(".")[2])
        code = "0" + ("." + "0" * digits if digits else "") + ("E+00" if e else "")
    match = _DECIMALS.search(code)
    if match is None:
        return code
    digits = min(max(len(match.group(1) or "") + step, 0), MAX_DECIMALS)
    return code[:match.start()] + "0" + ("." + "0" * digits if digits else "") + code[match.end():]


_EXCEL_PARTS = re.compile(r'"[^"]*"|\\.|\[\$([^\]-]*)[^\]]*\]|\[[^\]]*\]|_.|\*.', re.DOTALL)
_SPECIAL = {  # 名前や地域の設定で決まる形。日本語版の Excel の見え方に合わせる
    "general": "", "g/標準": "", "@": "", "mm-dd-yy": "", "m/d/yy h:mm": "yyyy/m/d h:mm", "m/d/yy": "yyyy/m/d",
    "mmss.0": "mm:ss.0",
}


@lru_cache(maxsize=1024)
def from_excel(code):
    """xlsx の表示形式を、ここで使える形にする。使えないものは標準(空)。"""
    if not code or code.lower() in _SPECIAL:
        return _SPECIAL.get((code or "@").lower())
    upper = code.upper()
    if "[$-F800]" in upper or "[$-F400]" in upper:
        return 'yyyy"年"m"月"d"日"' if "F800" in upper else "h:mm:ss"
    if _ELAPSED.search(code):
        return ""  # 24 時間を超える経過時間

    def part(match):
        if match[0][0] in '"\\':
            return match[0]
        return f'"{match[1]}"' if match[1] else ""  # 通貨の記号のほかの、色・条件・すき間は使わない

    code = _EXCEL_PARTS.sub(part, _first_section(code)).strip()
    plain, _restore = protect(code)
    if "g" in plain.lower() or re.search("(?i)e(?![+-])", plain) and re.search("(?i)[md]", plain):
        code = re.sub('(?i)("[^"]*"|\\\\.)|g*e+|g+', lambda m: m[1] or "yyyy", code)  # 元号は西暦で見せる
    return normalized(code) or ""


def elapsed_text(span, code):
    """xlsx の経過時間(1日を越えても 36:00 のように数える)の、見えている文字。"""
    text_of, days = FUNCTIONS["TEXT"].call, span.total_seconds() / 86400
    text = guarded(text_of, days, _first_section(code))
    if type(text) is CellError:
        text = guarded(text_of, days, "[h]:mm:ss")
    return str(span) if type(text) is CellError else text


def _first_section(code):
    """; で区切った最初(正の数)の形。"""
    return re.match(r'(?:"[^"]*"|\\.|\[[^\]]*\]|[^;"\\\[])*', code, re.DOTALL)[0]
