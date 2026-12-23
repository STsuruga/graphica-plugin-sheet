"""範囲の計算: Ctrl+方向キーの移動先、選択範囲のまとめ、タブ区切りの文字、連番、統計。"""
import csv
import datetime as dt
import io
import re

from .values import full_text, is_number, parse_text


def data_edge(is_filled, position, step, limit):
    """Ctrl+方向キーの移動先。is_filled(i) は i 番目のセルが空でないか、limit は最後の番号。

    データの中ならその端へ、端か空のセルなら次のデータの始まりへ。無ければシートの端へ(Excel と同じ)。
    """
    def inside(i):
        return 0 <= i <= limit

    following = position + step
    if not inside(following):
        return position
    if is_filled(position) and is_filled(following):
        while inside(following + step) and is_filled(following + step):
            following += step
        return following
    while inside(following) and not is_filled(following):
        following += step
    return following if inside(following) else (0 if step < 0 else limit)


def merge_rects(rects):
    """選択範囲(r0, c0, r1, c1 の並び)を、同じ行の範囲を持つ列の集まりにまとめる。

    離れた列を選んでいても行がそろっていれば (r0, r1, 列の番号の並び)、そろっていなければ None。
    """
    by_column = {}
    for r0, c0, r1, c1 in rects:
        for col in range(c0, c1 + 1):
            by_column.setdefault(col, []).append((r0, r1))
    spans = set()
    for intervals in by_column.values():
        intervals.sort()
        merged = [list(intervals[0])]
        for r0, r1 in intervals[1:]:
            if r0 <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], r1)
            else:
                merged.append([r0, r1])
        if len(merged) != 1:
            return None
        spans.add(tuple(merged[0]))
    if len(spans) != 1:
        return None
    r0, r1 = spans.pop()
    return r0, r1, sorted(by_column)


def runs(numbers):
    """昇順の番号を、続いているものごとの (始まり, 数) にする。"""
    found = []
    for number in numbers:
        if found and number == found[-1][0] + found[-1][1]:
            found[-1][1] += 1
        else:
            found.append([number, 1])
    return [tuple(run) for run in found]


def block_to_text(block):
    """Excel に貼り付けられるタブ区切りの文字。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\r\n")
    for row in block:
        texts = [full_text(value) for value in row]
        # 空の1列の行を csv は "" と書くので、そのまま改行だけにする
        if texts == [""]:
            buffer.write("\r\n")
        else:
            writer.writerow(texts)
    return buffer.getvalue()


def text_to_block(text, parse=parse_text):
    """クリップボードの文字を値の範囲にする。中身が無ければ None。"""
    if not text:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    # csv は空の行を [] にする
    rows = [row or [""] for row in csv.reader(io.StringIO(text), delimiter="\t")] or [[""]]
    width = max(len(row) for row in rows)
    return [[parse(cell) for cell in row] + [None] * (width - len(row)) for row in rows]


def tile(block, rows, cols):
    """貼り付け先が元の整数倍の大きさなら、敷き詰める(1つのセルなら全部に入る)。違えばそのまま。"""
    height, width = len(block), len(block[0])
    if rows % height or cols % width or (rows, cols) == (height, width):
        return block
    return [[block[r % height][c % width] for c in range(cols)] for r in range(rows)]


def arithmetic(first, step, count):
    """first から step ずつ増やした count 個。日付なら step は日数か timedelta。続けられない値なら None。"""
    if is_number(first) and is_number(step):
        if isinstance(first, float) or isinstance(step, float):
            # 足し続けると 0.30000000000000004 のような端数が出るので、15 桁に丸める
            return [float(f"{first + step * i:.15g}") for i in range(count)]
        return [first + step * i for i in range(count)]
    if isinstance(first, dt.datetime):
        try:
            step = step if isinstance(step, dt.timedelta) else dt.timedelta(days=step)
            return [first + step * i for i in range(count)]
        except (OverflowError, TypeError):
            return None
    return None


def count_until(first, step, last):
    """first から step ずつ増やして last を越えない個数。届かない向きなら 0。"""
    distance = last - first
    if isinstance(distance, dt.timedelta):
        distance /= dt.timedelta(days=1)
    if step == 0 or distance / step < 0:
        return 0
    return int(distance / step + 1e-9) + 1


_NUMBERED = re.compile(r"(.*?)([0-9]+)", re.DOTALL)


def _even_step(values):
    """差がそろっていればその差、そろっていなければ None。"""
    steps = [b - a for a, b in zip(values, values[1:])]
    if isinstance(steps[0], dt.timedelta):
        return steps[0] if len(set(steps)) == 1 else None
    mean = (values[-1] - values[0]) / len(steps)
    size = max(abs(v) for v in values)
    if any(abs(step - mean) > 1e-9 * abs(mean) + 1e-14 * size for step in steps):
        return None
    return steps[0] if all(isinstance(v, int) for v in values) else float(f"{mean:.12g}")


def _trend(values, count):
    """差のそろわない数値は、Excel と同じく最小二乗の直線で延ばす。"""
    n = len(values)
    center, mean = (n - 1) / 2, sum(values) / n
    slope = sum((i - center) * (v - mean) for i, v in enumerate(values)) / sum((i - center) ** 2 for i in range(n))
    return [float(f"{mean + slope * (n + i - center):.12g}") for i in range(count)]


def _numbered(text, amount):
    """末尾の数字を amount だけ進めた文字(桁数は保つ)。"""
    head, digits = _NUMBERED.fullmatch(text).groups()
    return head + str(abs(int(digits) + amount)).zfill(len(digits))


def continues(values):
    """ドラッグしたとき、何もしなくても連続データになる並びか(Excel と同じ。数値1つはコピー)。"""
    if all(is_number(v) for v in values):
        return len(values) > 1
    return all(isinstance(v, dt.datetime) for v in values) or \
        any(isinstance(v, str) and _NUMBERED.fullmatch(v) for v in values)


def extend(values, count, as_series, backward=False):
    """values の続きを count 個。as_series でなければ同じ並びの繰り返し。backward は上や左へ延ばすとき(values は逆順)。"""
    n, sign = len(values), -1 if backward else 1
    if as_series and all(is_number(v) for v in values):
        step = sign if n == 1 else _even_step(values)
        return _trend(values, count) if step is None else arithmetic(values[0], step, n + count)[n:]
    if as_series and all(isinstance(v, dt.datetime) for v in values):
        step = dt.timedelta(days=sign) if n == 1 else _even_step(values)
        made = None if step is None else arithmetic(values[0], step, n + count)
        if made is not None:
            return made[n:]
    elif as_series:
        matches = [_NUMBERED.fullmatch(v) if isinstance(v, str) else None for v in values]
        if all(matches) and len({m.group(1) for m in matches}) == 1:
            step = sign if n == 1 else _even_step([int(m.group(2)) for m in matches])
            if step is not None:
                return [_numbered(values[-1], step * (i + 1)) for i in range(count)]
        return [_numbered(values[i % n], sign * (i // n + 1)) if matches[i % n] else values[i % n]
                for i in range(count)]
    return [values[i % n] for i in range(count)]


def statistics(values):
    """(空でないセルの数, 数値の数, 合計, 平均)。数値が無ければ合計と平均は None。"""
    filled = [value for value in values if value is not None]
    numbers = [value for value in filled if is_number(value)]
    if not numbers:
        return len(filled), 0, None, None
    total = sum(numbers)
    return len(filled), len(numbers), total, total / len(numbers)
