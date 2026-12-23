"""シートの範囲から、データセットの表(DataFrame)を作る。"""
import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .address import column_letters, range_label
from .values import full_text, is_number
from .workbook import Link, LinkColumn

ROW_NUMBER_NAME = "行番号"
X, Y, UNUSED = "x", "y", "-"
_MISSING_WORDS = {"nan", "na", "n/a", "#n/a", "-", "--", "null", "none"}


def to_series(values, index=None):
    """列の値を描ける型にそろえる。(Series, 数値・日時にできず欠損にしたセルの数)。

    数値と文字が混ざったまま渡すと本体の描画が例外になるので、数値の列に混ざった文字は欠損にする。
    文字だけの列はそのまま(カテゴリ軸になる)。
    """
    numbers = sum(is_number(v) or isinstance(v, bool) for v in values)
    dates = sum(isinstance(v, dt.datetime) for v in values)
    texts = sum(isinstance(v, str) for v in values)
    if texts and not numbers and not dates:
        return pd.Series(values, index=index, dtype=object), 0
    if dates > numbers:
        kept = [v if isinstance(v, dt.datetime) else None for v in values]
        try:
            series = pd.Series(pd.to_datetime(pd.Series(kept, dtype=object)).to_numpy(), index=index)
            return series, numbers + _lost_texts(values)
        except (ValueError, OverflowError):  # pandas の日時に入らない年
            return pd.Series(np.full(len(values), np.nan), index=index), dates + numbers
    data = np.array([float(v) if is_number(v) or isinstance(v, bool) else np.nan for v in values], dtype=float)
    return pd.Series(data, index=index), dates + _lost_texts(values)


def _lost_texts(values):
    """欠損を表す決まり文句は、文字が混ざったとは数えない。"""
    return sum(isinstance(v, str) and not _is_missing_word(v) for v in values)


def _is_missing_word(value):
    return isinstance(value, str) and value.strip().lower() in _MISSING_WORDS


def raw_series(values, index=None):
    """描画に使わない列。種類がそろっていれば to_series と同じ、混ざっていればそのまま。"""
    kinds = {"text" if isinstance(v, str) else "date" if isinstance(v, dt.datetime) else "number"
             for v in values if v is not None}
    if len(kinds) > 1:
        return pd.Series(values, index=index, dtype=object)
    return to_series(values, index)[0]


def different_rows(a, b):
    """同じ長さの2つの列で、値の違う行の真偽の配列。欠損どうしは同じとみなし、型の違いは問わない。"""
    left, right = np.asarray(a), np.asarray(b)
    if left.dtype.kind in "fiub" and right.dtype.kind in "fiub":
        left, right = left.astype(float), right.astype(float)
        return ~((left == right) | (np.isnan(left) & np.isnan(right)))
    left_missing, right_missing = np.asarray(pd.isna(a)), np.asarray(pd.isna(b))
    if left.dtype.kind == right.dtype.kind == "M":
        return ~((left == right) | (left_missing & right_missing))
    left, right = pd.Series(a).astype(object).to_numpy(), pd.Series(b).astype(object).to_numpy()
    equal = np.fromiter((bool(x == y) for x, y in zip(left, right)), dtype=bool, count=len(left))
    return ~(equal | (left_missing & right_missing))


@dataclass
class LinkFrame:
    df: pd.DataFrame        # index は行の id、列は link.columns の順
    names: list             # link.columns に対応する df の列名
    lost: int               # 欠損として描くセルの数
    missing: list           # シートから消えた列の番号(link.columns の中の)


def title_of(sheet, link_column, header_row):
    """列の名前: 名前の欄 → 見出しの行のセル → 最後に分かっていた名前 → 列の記号。"""
    if link_column.column_id is None:
        return ROW_NUMBER_NAME
    index = sheet.column_index(link_column.column_id)
    if index is None:
        return link_column.title or link_column.name
    name = sheet.columns[index].name
    if not name.strip():
        name = ""
    if not name and header_row is not None:
        name = full_text(sheet.cell(header_row, index)).strip()
    return name or link_column.title or f"{column_letters(index)}列"


def row_range(sheet, link):
    """つながりの行(終わりは含まない)。列の最後までのつながりは、値のある最後の行まで。"""
    if link.last_row is not None:
        end = min(link.last_row + 1, sheet.row_count)
    else:
        cols = [sheet.column_index(c.column_id) for c in link.columns if c.column_id is not None]
        end = sheet.used_rows([c for c in cols if c is not None])
    return link.first_row, max(end, link.first_row)


def build_frame(sheet, link):
    start, end = row_range(sheet, link)
    index = pd.Index(sheet.row_ids[start:end], dtype="int64")
    # 列の型は全部の行で決め、隠れている行はその後で除く(絞り込むだけで、数値の列が文字の列に変わらないように)
    shown = None if not sheet.hidden else ~index.isin(sheet.hidden)
    if shown is not None and shown.all():
        shown = None
    names, series, missing, lost = [], [], [], 0
    for position, link_column in enumerate(link.columns):
        title = title_of(sheet, link_column, link.header_row)
        name, number = title, 2
        while name in names:
            name, number = f"{title} ({number})", number + 1
        names.append(name)
        if link_column.column_id is None:
            series.append(pd.Series(np.arange(1, len(index) + 1, dtype=float), index=index))
            continue
        col = sheet.column_index(link_column.column_id)
        if col is None:
            missing.append(position)
            series.append(None)
            continue
        cells = sheet.columns[col].cells[start:end]
        if link_column.raw:
            series.append(raw_series(cells, index))
            continue
        data, lost_here = to_series(cells, index)
        series.append(data)
        if shown is not None and lost_here:
            lost_here = sum(gone and see and value is not None and not _is_missing_word(value)
                            for value, gone, see in zip(cells, data.isna(), shown))
        lost += lost_here
    df = pd.DataFrame({n: s for n, s in zip(names, series) if s is not None}, index=index)
    if shown is not None:
        df = df[shown]
    return LinkFrame(df, names, lost, missing)


def link_label(sheet, link):
    """「Sheet1!A2:B50」。離れた列は「A2:A50, C2:C50」。"""
    if link.is_empty:
        return f"{sheet.name}!(行がありません)"
    cols = sorted({sheet.column_index(c.column_id) for c in link.columns if c.column_id is not None} - {None})
    if not cols:
        return f"{sheet.name}!(列がありません)"
    groups = [[cols[0], cols[0]]]
    for col in cols[1:]:
        if col == groups[-1][1] + 1:
            groups[-1][1] = col
        else:
            groups.append([col, col])
    whole = link.last_row is None
    parts = [range_label(link.first_row, a, None if whole else link.last_row, b) for a, b in groups]
    if whole and link.first_row:
        parts[-1] += f"({link.first_row + 1} 行目から)"
    return f"{sheet.name}!{', '.join(parts)}"


# 選択からのプロット

def guess_header(sheet, cols, r0, r1):
    """選択の1行目が見出しらしいか: 1行目が文字だけで、2行目より下に数値か日時がある。"""
    first = [sheet.cell(r0, c) for c in cols]
    if not any(isinstance(v, str) for v in first) or any(v is not None and not isinstance(v, str) for v in first):
        return False
    end = min(r1 + 1, sheet.row_count, r0 + 200)
    return any(is_number(v) or isinstance(v, dt.datetime)
               for c in cols if c < sheet.column_count for v in sheet.columns[c].cells[r0 + 1:end])


def default_roles(cols):
    """左端が X、残りが Y。1列だけなら Y(X は行番号)。"""
    return [Y] if len(cols) == 1 else [X] + [Y] * (len(cols) - 1)


def pair_columns(cols, roles):
    """(X の列, Y の列) の並び。Y はそれより左でいちばん近い X と組む。X が左に無ければ最初の X、1つも無ければ行番号。"""
    first_x = next((c for c, role in zip(cols, roles) if role == X), None)
    pairs, current = [], first_x
    for col, role in zip(cols, roles):
        if role == X:
            current = col
        elif role == Y:
            pairs.append((current, col))
    return pairs


def make_link(sheet, x_col, y_col, first_row, last_row, header_row):
    """データセットにまだ結び付いていないつながり(dataset_id は空)。"""
    return _link(sheet, (x_col, y_col), first_row, last_row, header_row)


def make_merged_link(sheet, cols, roles, first_row, last_row, header_row):
    """使う列を全部1つのデータセットに入れるつながり。並びは、描く X、Y の列、残りの X。Y が無ければ None。"""
    pairs = pair_columns(cols, roles)
    if not pairs:
        return None
    x_col = pairs[0][0]
    others = [col for col, role in zip(cols, roles) if role == X and col != x_col]
    return _link(sheet, [x_col] + [y for _x, y in pairs] + others, first_row, last_row, header_row)


def _link(sheet, cols, first_row, last_row, header_row):
    columns = []
    for col in cols:
        column = LinkColumn(None if col is None else sheet.columns[col].id, "")
        column.title = "" if col is None else _header_text(sheet, col, header_row)
        columns.append(column)
    link = Link("", sheet.id, columns, first_row, last_row, header_row)
    for column, name in zip(link.columns, build_frame(sheet, link).names):
        column.name = name
    return link


def _header_text(sheet, col, header_row):
    return "" if header_row is None else full_text(sheet.cell(header_row, col)).strip()
