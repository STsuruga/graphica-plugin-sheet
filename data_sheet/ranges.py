"""範囲の計算: Ctrl+方向キーの移動先、選択範囲のまとめ、タブ区切りの文字、連番、統計。"""
import csv
import datetime as dt
import io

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


def text_to_block(text):
    """クリップボードの文字を値の範囲にする。中身が無ければ None。"""
    if not text:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    # csv は空の行を [] にする
    rows = [row or [""] for row in csv.reader(io.StringIO(text), delimiter="\t")] or [[""]]
    width = max(len(row) for row in rows)
    return [[parse_text(cell) for cell in row] + [None] * (width - len(row)) for row in rows]


def tile(block, rows, cols):
    """貼り付け先が元の整数倍の大きさなら、敷き詰める(1つのセルなら全部に入る)。違えばそのまま。"""
    height, width = len(block), len(block[0])
    if rows % height or cols % width or (rows, cols) == (height, width):
        return block
    return [[block[r % height][c % width] for c in range(cols)] for r in range(rows)]


def series(first, second, count):
    """連番。2つ目があればその差、無ければ 1(日付は1日)ずつ増やす。続けられない値なら None。"""
    if is_number(first):
        step = second - first if is_number(second) else 1
        if isinstance(first, float) or isinstance(step, float):
            # 足し続けると 0.30000000000000004 のような端数が出るので、15 桁に丸める
            return [float(f"{first + step * i:.15g}") for i in range(count)]
        return [first + step * i for i in range(count)]
    if isinstance(first, dt.datetime):
        step = second - first if isinstance(second, dt.datetime) else dt.timedelta(days=1)
        try:
            return [first + step * i for i in range(count)]
        except OverflowError:
            return None
    return None


def statistics(values):
    """(空でないセルの数, 数値の数, 合計, 平均)。数値が無ければ合計と平均は None。"""
    filled = [value for value in values if value is not None]
    numbers = [value for value in filled if is_number(value)]
    if not numbers:
        return len(filled), 0, None, None
    total = sum(numbers)
    return len(filled), len(numbers), total, total / len(numbers)
