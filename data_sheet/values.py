"""セルの値。None(空)・数値・文字列・真偽値・日時・数式のエラーのどれか。型は列ではなくセルごとに持つ。"""
import datetime as dt
import math
import re

_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
_INTEGER = re.compile(r"[+-]?\d{1,15}", re.ASCII)
_GROUPED = re.compile(r"[+-]?\d{1,3}(,\d{3})+(\.\d*)?", re.ASCII)
# 年月日がそろったものだけを日付にする(「1-2」「3/4」は試料番号などのことが多いので文字のまま)
_DATE = re.compile(
    r"(\d{4})(?:-(\d{1,2})-(\d{1,2})|/(\d{1,2})/(\d{1,2})|年(\d{1,2})月(\d{1,2})日)"
    r"(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6})\d*)?)?)?",
    re.ASCII,
)


class CellError(str):
    """数式の結果のエラー(#DIV/0! など)。文字の一種なので、グラフでは欠損になる。"""
    __slots__ = ()


ERRORS = frozenset(("#DIV/0!", "#VALUE!", "#REF!", "#NUM!", "#NAME?", "#N/A", "#NULL!", "#CIRC!"))


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_text(text):
    """入力・貼り付け・txt / csv の文字を値にする。先頭が ' なら、残りをそのまま文字にする(Excel と同じ)。"""
    if text is None:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    if stripped[0] == "'":
        return stripped[1:]
    if stripped[0] in "+-.0123456789\u2212":
        candidate = stripped.replace("\u2212", "-")
        if _INTEGER.fullmatch(candidate):
            return int(candidate)
        if _NUMBER.fullmatch(candidate):
            number = float(candidate)
            return number if math.isfinite(number) else text
        if _GROUPED.fullmatch(candidate):
            number = float(candidate.replace(",", ""))
            return int(number) if number.is_integer() and "." not in candidate else number
        if len(candidate) >= 8:
            moment = _parse_date(candidate)
            if moment is not None:
                return moment
        return text
    upper = stripped.upper()
    if upper == "TRUE":
        return True
    if upper == "FALSE":
        return False
    if upper in ERRORS:
        return CellError(upper)
    return text


def _parse_date(text):
    match = _DATE.fullmatch(text)
    if match is None:
        return None
    year, *rest, hour, minute, second, fraction = match.groups()
    month, day = [part for part in rest if part is not None]
    try:
        return dt.datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0),
                           int((fraction or "0").ljust(6, "0")))
    except ValueError:
        return None


def date_text(value):
    text = f"{value.year:04d}/{value.month:02d}/{value.day:02d}"
    if value.time() == dt.time():
        return text
    text += f" {value.hour:02d}:{value.minute:02d}:{value.second:02d}"
    if value.microsecond:
        text += f".{value.microsecond:06d}".rstrip("0")
    return text


def full_text(value):
    """桁を落とさない文字(コピー・CSV 用)。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, dt.datetime):
        return date_text(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return str(value)


def display_text(value):
    """セルに見せる文字。小数は 10 桁まで(値は丸めない)。"""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e11:
            return str(int(value))
        return f"{value:.10g}"
    return full_text(value)


def edit_text(value):
    """編集を始めたときの文字。そのまま確定したら同じ値に戻る形にする。"""
    text = full_text(value)
    if isinstance(value, str) and (parse_text(value) != value or value[:1] in ("=", "＝")):
        return "'" + value
    return text


def from_foreign(value):
    """pandas・numpy・openpyxl の値をセルの値にする。"""
    if value is None:
        return None
    if isinstance(value, (bool, int, str)):
        return value if value != "" else None
    if type(value).__name__ in ("NAType", "NaTType"):
        return None
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    elif hasattr(value, "item"):
        value = value.item()
        if isinstance(value, (bool, int, str)):
            return value
    if isinstance(value, float):
        if math.isnan(value):
            return None
        return value if math.isfinite(value) else ("inf" if value > 0 else "-inf")
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day)
    return str(value)
