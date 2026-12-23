"""セルの番地(A1 形式)。行と列の番号は 0 始まり。"""


def column_letters(index):
    letters = ""
    index += 1
    while index > 0:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def column_index(letters):
    index = 0
    for ch in letters.upper():
        if not "A" <= ch <= "Z":
            raise ValueError(f"列の記号ではありません: {letters!r}")
        index = index * 26 + ord(ch) - ord("A") + 1
    if index == 0:
        raise ValueError("列の記号が空です")
    return index - 1


def cell_label(row, col):
    return f"{column_letters(col)}{row + 1}"


def range_label(r0, c0, r1, c1):
    """r1 が None なら列全体(A:B)。"""
    if r1 is None:
        return f"{column_letters(c0)}:{column_letters(c1)}"
    if (r0, c0) == (r1, c1):
        return cell_label(r0, c0)
    return f"{cell_label(r0, c0)}:{cell_label(r1, c1)}"
