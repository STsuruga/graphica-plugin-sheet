import datetime as dt
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data_sheet import ranges
from data_sheet.address import cell_label, column_index, column_letters, range_label
from data_sheet.values import display_text, edit_text, from_foreign, full_text, parse_text


@pytest.mark.parametrize("index,letters", [(0, "A"), (25, "Z"), (26, "AA"), (701, "ZZ"), (702, "AAA")])
def test_column_letters_round_trip(index, letters):
    assert column_letters(index) == letters
    assert column_index(letters.lower()) == index


def test_labels():
    assert cell_label(0, 1) == "B1"
    assert range_label(1, 0, 9, 1) == "A2:B10"
    assert range_label(0, 0, None, 1) == "A:B"


@pytest.mark.parametrize("text,value", [
    ("", None), ("  ", None), ("5", 5), (" -3.5 ", -3.5), ("1e-3", 0.001), ("1,234,567", 1234567), ("1,234.5", 1234.5),
    ("\u22122", -2), ("TRUE", True), ("false", False), ("abc", "abc"), ("'007", "007"), ("'=A1", "=A1"),
    ("1-2", "1-2"), ("3/4", "3/4"), ("12-23", "12-23"), ("1,2", "1,2"), ("5%", "5%"), ("nan", "nan"), ("1e999", "1e999"),
    ("2026-12-23", dt.datetime(2026, 12, 23)), ("2026/1/2 3:04", dt.datetime(2026, 1, 2, 3, 4)),
    ("2026年12月23日", dt.datetime(2026, 12, 23)), ("2026-12-23T10:30:15.25", dt.datetime(2026, 12, 23, 10, 30, 15, 250000)),
    ("2026-13-01", "2026-13-01"), ("2026-12", "2026-12"), ("１２", "１２"),
])
def test_parse_text(text, value):
    result = parse_text(text)
    assert result == value and type(result) is type(value)


@pytest.mark.parametrize("value", [None, 5, 0.1 + 0.2, 1e-300, 1.5e20, True, "abc", "007", "2026-12-23", "'x", "TRUE",
                                   dt.datetime(2026, 1, 2), dt.datetime(2026, 1, 2, 3, 4, 5, 60)])
def test_editing_without_changes_keeps_the_value(value):
    assert parse_text(edit_text(value)) == value


def test_display_rounds_but_full_text_does_not():
    assert display_text(0.1 + 0.2) == "0.3"
    assert full_text(0.1 + 0.2) == "0.30000000000000004"
    assert display_text(3.0) == "3"


def test_from_foreign():
    np = pytest.importorskip("numpy")
    pd = pytest.importorskip("pandas")
    assert from_foreign(np.float64("nan")) is None
    assert from_foreign(pd.NaT) is None and from_foreign(pd.NA) is None
    assert type(from_foreign(np.int64(3))) is int and from_foreign(np.bool_(True)) is True
    assert from_foreign(pd.Timestamp("2026-01-02")) == dt.datetime(2026, 1, 2)
    assert from_foreign(np.datetime64("2026-01-02T03:04:05")) == dt.datetime(2026, 1, 2, 3, 4, 5)


FILLED = [1, 1, 1, 0, 0, 1, 0, 1, 1, 0]


@pytest.mark.parametrize("position,step,expected", [
    (0, 1, 2), (2, 1, 5), (5, 1, 7), (8, 1, 9), (9, 1, 9), (3, 1, 5), (9, -1, 8), (8, -1, 7), (5, -1, 2), (0, -1, 0),
])
def test_data_edge_like_excel(position, step, expected):
    assert ranges.data_edge(lambda i: bool(FILLED[i]), position, step, 9) == expected


def test_merge_rects():
    assert ranges.merge_rects([(0, 0, 4, 0), (0, 2, 4, 3)]) == (0, 4, [0, 2, 3])
    assert ranges.merge_rects([(0, 0, 1, 0), (2, 0, 4, 0)]) == (0, 4, [0])
    assert ranges.merge_rects([(0, 0, 4, 0), (1, 2, 4, 2)]) is None
    assert ranges.merge_rects([(0, 0, 1, 0), (3, 0, 4, 0)]) is None


def test_clipboard_round_trip():
    block = [[1, "a\tb"], [None, 'say "hi"\nthere'], [2.5, "x"]]
    assert ranges.text_to_block(ranges.block_to_text(block)) == block
    assert ranges.block_to_text([[1], [None], [3]]) == "1\r\n\r\n3\r\n"
    assert ranges.text_to_block("1\r\n\r\n3\r\n") == [[1], [None], [3]]
    assert ranges.text_to_block("1\t2\n3") == [[1, 2], [3, None]]
    assert ranges.text_to_block("") is None


def test_tile():
    assert ranges.tile([[7]], 2, 3) == [[7, 7, 7], [7, 7, 7]]
    assert ranges.tile([[1], [2]], 4, 1) == [[1], [2], [1], [2]]
    assert ranges.tile([[1], [2]], 3, 1) == [[1], [2]]


def test_arithmetic():
    assert ranges.arithmetic(0.1, 0.1, 4) == [0.1, 0.2, 0.3, 0.4]
    assert ranges.arithmetic(5, -2, 3) == [5, 3, 1]
    assert ranges.arithmetic(dt.datetime(2026, 12, 31), 1, 2) == [dt.datetime(2026, 12, 31), dt.datetime(2027, 1, 1)]
    assert ranges.arithmetic("a", 1, 3) is None


@pytest.mark.parametrize("first,step,last,count", [
    (0, 0.05, 1, 21), (0, 0.1, 0.35, 4), (10, -2, 1, 5), (0, 1, -1, 0), (0, 0, 5, 0), (3, 1, 3, 1),
    (dt.datetime(2026, 12, 1), 7, dt.datetime(2026, 12, 31), 5),
])
def test_count_until(first, step, last, count):
    assert ranges.count_until(first, step, last) == count


D = dt.datetime


@pytest.mark.parametrize("values,automatic,expected", [
    ([5], False, [5, 5, 5]), ([1, 2], True, [3, 4, 5]), ([0, 0.05], True, [0.1, 0.15, 0.2]),
    ([0.1, 0.2, 0.3], True, [0.4, 0.5, 0.6]), ([10, 8], True, [6, 4, 2]), ([4, 4], True, [4, 4, 4]),
    (["a"], False, ["a"] * 3), (["試料1"], True, ["試料2", "試料3", "試料4"]), (["S08", "S09"], True, ["S10", "S11", "S12"]),
    (["a1", "b1"], True, ["a2", "b2", "a3"]), ([1, "x"], False, [1, "x", 1]), ([True], False, [True] * 3), ([None, 1], False, [None, 1, None]),
    ([D(2026, 12, 30)], True, [D(2026, 12, 31), D(2027, 1, 1), D(2027, 1, 2)]),
    ([D(2026, 1, 1), D(2026, 1, 8)], True, [D(2026, 1, 15), D(2026, 1, 22), D(2026, 1, 29)]),
])
def test_dragging_continues_like_excel(values, automatic, expected):
    assert ranges.continues(values) is automatic
    assert ranges.extend(values, 3, automatic) == expected


def test_extend_other_choices():
    assert ranges.extend([5], 3, True) == [6, 7, 8]
    assert ranges.extend([5], 2, True, backward=True) == [4, 3]
    assert ranges.extend([1, 2], 3, False) == [1, 2, 1]
    assert ranges.extend([1, 2, 4], 1, True) == [5.33333333333]   # Excel と同じ最小二乗の直線
    assert ranges.extend(["x2"], 3, True, backward=True) == ["x1", "x0", "x1"]


def test_statistics():
    assert ranges.statistics([1, 2.0, None, "x", True]) == (4, 2, 3.0, 1.5)
    assert ranges.statistics(["x"]) == (1, 0, None, None)
