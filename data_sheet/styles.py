"""セルの書式(表示形式・太字・文字の色・塗り)。Qt にも本体にも依存しない。

表示形式は Excel の書き方(0.00、#,##0、0.0%、0.00E+00、yyyy/mm/dd など)で持つ。空なら標準。
"""
import datetime as dt
import re
from functools import lru_cache
from typing import NamedTuple

from .functions import FUNCTIONS, guarded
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
        text = guarded(FUNCTIONS["TEXT"].call, value, code)
        if type(text) is not CellError:
            return text
    return display_text(value)


@lru_cache(maxsize=256)
def is_usable(code):
    return type(guarded(FUNCTIONS["TEXT"].call, 1234.5, code)) is not CellError


def is_date_format(code):
    return bool(re.search("[ymdhs]", re.sub(r'"[^"]*"', "", code), re.IGNORECASE)) and "0" not in code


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


@lru_cache(maxsize=256)
def from_excel(code):
    """xlsx の表示形式を、ここで使える形にする。使えないものは標準(空)。"""
    if not code or code.lower() in ("general", "@", "mm-dd-yy"):  # mm-dd-yy は「今の地域の短い日付」の印
        return ""
    code = re.sub(r"\[[^\]]*\]|_.|\*.", "", code.split(";")[0]).replace("\\", "").strip()
    return code if code and is_usable(code) else ""
