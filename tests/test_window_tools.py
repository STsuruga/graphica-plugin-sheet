"""画面での書式、並べ替え、検索と置換。中身だけのテストは test_styles.py と test_arrange.py にある。"""
import datetime as dt
import sys

import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pytest.importorskip("graphica.plugin")
pytest.importorskip("PySide6.QtCore")

from graphica.plugin.testing import FakePluginContext
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from data_sheet import dialogs, links, style_menus
from data_sheet import window as window_module
from data_sheet.styles import PLAIN, Style
from data_sheet.workbook import AddSheet, ChangeStyles, SetCells
from driver import K, LEFT, M, wait_until

ROLE = Qt.ItemDataRole
BOLD = Style(bold=True)
PEOPLE = [["name", "score", "note"], ["b", 3, "x"], ["a", 1, "y"], ["c", 2, "z"]]


@pytest.fixture(autouse=True)
def no_errors_in_slots(monkeypatch):
    """Qt から呼ばれた関数の例外は握りつぶされるので、集めておいて最後に確かめる。"""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, value, _trace: errors.append(value))
    yield
    assert errors == []


@pytest.fixture
def menus(monkeypatch):
    """書式のメニューを、開かずに受け取る。"""
    opened = []
    monkeypatch.setattr(window_module.SheetWindow, "_open_under", lambda _self, _button, menu: opened.append(menu))
    return opened


def act(d, name):
    d.w.actions_by_name[name].trigger()


def shown(d, row, col, role=ROLE.DisplayRole):
    return d.w.model.index(row, col).data(role)


def pick(menu, name):
    next(a for a in menu.actions() if a.text().split("\t")[0] == name).trigger()


def pick_color(menu, name):
    next(b for b in menu.findChildren(QPushButton) if b.toolTip() == name).click()


def look(d, sheet=None):
    """シートの中身と書式の全部。"""
    sheet = sheet or d.w.sheet
    return [[(sheet.content(r, c), sheet.style(r, c)) for c in range(10)] for r in range(14)]


def style(d, *rects, **changes):
    d.w.book.run(ChangeStyles(d.w.sheet.id, list(rects), changes))


def put(d, row, col, rows):
    read = d.w.book.read_formula
    d.w.book.run(SetCells(d.w.sheet.id, row, col, [
        [read(v, row + i, col + j) or v for j, v in enumerate(line)] for i, line in enumerate(rows)]))


def column(d, col, count=4):
    return [d.value(r, col) for r in range(count)]


def drag_handle(d, row, col):
    view, start, end = d.w.grid.viewport(), d.w.grid.handle_point(), d.point(row, col)
    QTest.mousePress(view, LEFT, M.NoModifier, start)
    QApplication.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, end.toPointF(), view.mapToGlobal(end).toPointF(),
                                             Qt.MouseButton.NoButton, LEFT, M.NoModifier))
    QTest.mouseRelease(view, LEFT, M.NoModifier, end)


def check_undo_and_redo(d, before):
    """元に戻す1回で全部戻り、やり直すと同じになる。"""
    after = look(d)
    assert after != before
    d.w.undo()
    assert look(d) == before
    d.w.redo()
    assert look(d) == after
    d.w.undo()


# 書式

def test_bold_follows_the_active_cell(drive):
    d = drive()
    before = look(d)
    d.w.grid.select_range(0, 0, 1, 1)
    d.key(K.Key_B, modifiers=M.ControlModifier)
    assert [d.w.sheet.style(r, c).bold for r, c in ((0, 0), (1, 1), (2, 0), (0, 2))] == [True, True, False, False]
    assert shown(d, 1, 1, ROLE.FontRole).bold() and shown(d, 2, 0, ROLE.FontRole) is None
    d.w.grid.select_range(1, 0, 2, 0)       # 太字と標準が混ざっていれば、起点のセルの逆にそろえる
    act(d, "bold")
    assert not any(d.w.sheet.style(r, 0).bold for r in (1, 2)) and d.w.sheet.style(0, 0).bold
    d.w.undo()
    check_undo_and_redo(d, before)


def test_number_format_changes_only_what_is_shown(drive, menus):
    d = drive([[1234.5, "abc"], [0.25, dt.datetime(2026, 1, 2, 3, 4, 5)]])
    d.w.grid.select_range(0, 0, 1, 1)
    act(d, "format")
    pick(menus[-1], "数値")
    assert [shown(d, r, c) for r in (0, 1) for c in (0, 1)] == ["1234.50", "abc", "0.25", "46024.13"]
    assert column(d, 0, 2) == [1234.5, 0.25] and shown(d, 0, 0, ROLE.EditRole) == d.bar.text() == "1234.5"
    act(d, "format")
    assert [a.text().split("\t")[0] for a in menus[-1].actions() if a.isChecked()] == ["数値"]
    pick(menus[-1], "桁区切り")
    d.at(0, 0)
    d.type("9999.5")                        # 打ち直しても書式は残る
    d.key(K.Key_Return)
    assert shown(d, 0, 0) == "10,000" and d.value(0, 0) == 9999.5
    d.at(1, 1)
    act(d, "format")
    pick(menus[-1], "標準")
    assert shown(d, 1, 1) == "2026/01/02 03:04:05"


def test_formulas_use_the_whole_value_not_the_shown_text(drive):
    d = drive([[1.26]])
    put(d, 0, 1, [["=A1*100"]])
    style(d, (0, 0, 0, 0), format="0")
    d.w.book.run(SetCells(d.w.sheet.id, 0, 0, [[1.26]]))
    assert shown(d, 0, 0) == "1" and d.value(0, 1) == 126


def test_format_written_by_the_user(drive, menus, monkeypatch):
    d = drive([[1234.5]])
    answers, labels = ["# ?/?", " 0.000 "], []

    def ask(_parent, _title, label, text=""):
        labels.append((label, text))
        return answers.pop(0), True

    monkeypatch.setattr(style_menus.QInputDialog, "getText", ask)
    act(d, "format")
    pick(menus[-1], "ユーザー設定...")
    assert shown(d, 0, 0) == "1234.500" and d.w.format_button.text() == "ユーザー設定"
    assert labels[1][1] == "# ?/?" and "使えません" in labels[1][0]      # 断ったときは、打った文字を残して聞き直す
    monkeypatch.setattr(style_menus.QInputDialog, "getText", lambda *a, **k: ("0", False))
    act(d, "format")
    pick(menus[-1], "ユーザー設定...")
    assert d.w.sheet.style(0, 0).format == "0.000"


def test_more_and_fewer_decimals(drive):
    d = drive([[1.25, 3], [10, 20]])
    before = look(d)
    d.w.grid.select_range(0, 0, 1, 0)
    act(d, "more_decimals")
    assert [shown(d, 0, 0), shown(d, 1, 0), shown(d, 0, 1)] == ["1.250", "10.000", "3"]
    act(d, "less_decimals")
    act(d, "less_decimals")
    assert shown(d, 1, 0) == "10.0" and column(d, 0, 2) == [1.25, 10]
    for _ in range(3):
        d.w.undo()
    assert look(d) == before
    d.at(0, 1)
    act(d, "less_decimals")
    assert shown(d, 0, 1) == "3"


def test_decimals_do_not_break_a_date(drive):
    d = drive([[dt.datetime(2026, 1, 2)]])
    act(d, "more_decimals")
    assert shown(d, 0, 0) == "2026/01/02"


def test_text_color_and_fill(drive, menus, monkeypatch):
    d = drive()
    before = look(d)
    act(d, "color")
    pick_color(menus[-1], "赤")
    assert shown(d, 0, 0, ROLE.ForegroundRole) == QColor("#d92d20") and shown(d, 0, 0, ROLE.BackgroundRole) is None
    act(d, "fill_color")
    pick_color(menus[-1], "黄")
    assert shown(d, 0, 0, ROLE.BackgroundRole) == QColor("#fff0a8")
    assert d.w.sheet.style(0, 0) == Style(color="#d92d20", fill="#fff0a8") and d.value(0, 0) == 1
    monkeypatch.setattr(style_menus.QColorDialog, "getColor", lambda *_a: QColor())      # やめたとき
    act(d, "color")
    pick(menus[-1], "その他の色...")
    assert d.w.sheet.style(0, 0).color == "#d92d20"
    monkeypatch.setattr(style_menus.QColorDialog, "getColor", lambda *_a: QColor(1, 2, 3))
    act(d, "color")
    pick(menus[-1], "その他の色...")
    assert d.w.sheet.style(0, 0).color == "#010203"
    act(d, "color")
    pick(menus[-1], "自動")
    act(d, "fill_color")
    pick(menus[-1], "塗りつぶしなし")
    assert d.w.sheet.style(0, 0) == PLAIN
    for _ in range(5):
        d.w.undo()
    assert look(d) == before


def test_style_of_whole_columns_and_rows(drive):
    d = drive()
    before = look(d)
    d.w.grid.select_columns(1, 1)
    act(d, "bold")
    assert d.w.sheet.style(0, 1).bold and d.w.sheet.style(5000, 1).bold and not d.w.sheet.style(0, 0).bold
    assert d.w.sheet.row_count == 3         # 下の空の行を作らずに、列の書式として持つ
    d.at(8, 1)
    d.type("5")
    d.key(K.Key_Return)
    assert shown(d, 8, 1, ROLE.FontRole).bold()
    d.w.undo()
    d.at(1, 1)
    act(d, "bold")                          # 列の中の1つだけを外す
    assert [d.w.sheet.style(r, 1).bold for r in range(4)] == [True, False, True, True]
    d.w.undo()
    d.w.undo()
    assert look(d) == before
    d.w.grid.select_range(1, 0, 1, d.w.model.columnCount() - 1)
    act(d, "bold")
    assert [d.w.sheet.style(r, 1).bold for r in range(3)] == [False, True, False]
    check_undo_and_redo(d, before)


def test_separate_ranges_are_styled_together(drive):
    from PySide6.QtCore import QItemSelectionModel
    d = drive()
    before = look(d)
    d.at(0, 0)
    d.w.grid.selectionModel().select(d.w.model.index(2, 1), QItemSelectionModel.SelectionFlag.Select)
    act(d, "bold")
    assert [(r, c) for r in range(3) for c in range(2) if d.w.sheet.style(r, c).bold] == [(0, 0), (2, 1)]
    check_undo_and_redo(d, before)


def test_clearing_styles_and_clearing_values(drive):
    d = drive([[1.5, 2], [3, 4]])
    style(d, (0, 0, 1, 0), format="0.00", bold=True, color="#ff0000", fill="#00ff00")
    before = look(d)
    d.w.grid.select_range(0, 0, 1, 1)
    d.key(K.Key_Delete)                     # 値だけが消える
    assert column(d, 0, 2) == [None, None] and d.w.sheet.style(1, 0) == Style("0.00", True, "#ff0000", "#00ff00")
    d.type("7")
    d.key(K.Key_Return)
    assert shown(d, 0, 0) == "7.00"
    d.w.undo()
    check_undo_and_redo(d, before)
    d.w.grid.select_range(0, 0, 0, 1)
    act(d, "clear_styles")
    assert d.w.sheet.style(0, 0) == PLAIN and d.w.sheet.style(1, 0).bold and column(d, 0, 2) == [1.5, 3]
    check_undo_and_redo(d, before)


def test_buttons_show_the_style_of_the_active_cell(drive):
    d = drive()
    style(d, (0, 0, 0, 0), format="0.0%", bold=True)
    style(d, (1, 0, 1, 0), format="0.0000")

    def face():
        return d.w.format_button.text(), d.w.bold_button._on

    d.at(2, 0)
    assert face() == ("標準", False)
    d.click(0, 0)
    assert face() == ("パーセント", True)
    d.key(K.Key_Down)
    assert face() == ("ユーザー設定", False)
    d.key(K.Key_Up)
    act(d, "clear_styles")
    assert face() == ("標準", False)
    d.w.undo()
    assert face() == ("パーセント", True)
    d.w.add_sheet()
    assert face() == ("標準", False)
    d.w.tabs.setCurrentIndex(0)
    assert face() == ("パーセント", True)


def test_changing_the_style_while_typing_keeps_the_text(drive):
    d = drive()
    d.at(0, 0)
    d.type("12")
    d.w.bold_button.click()
    d.type("3")
    d.key(K.Key_Return)
    assert d.value(0, 0) == 123 and d.w.sheet.style(0, 0).bold


def test_changing_the_style_while_typing_in_the_bar_keeps_the_text(drive):
    d = drive()
    d.at(0, 0)
    d.bar.setFocus()
    d.bar.selectAll()
    d.type("12")
    d.w.bold_button.click()
    d.type("3")
    d.key(K.Key_Return)
    assert d.value(0, 0) == 123 and d.w.sheet.style(0, 0).bold


def test_styles_do_not_touch_the_linked_dataset(drive):
    ctx = FakePluginContext()
    d = drive(ctx=ctx)
    d.w._plot(window_module.PlotDialog(d.w.sheet, [0, 1], 0, None, d.w).make_links(), True)
    frame = ctx.datasets()[0].df
    d.w.grid.select_columns(0, 2)
    act(d, "bold")
    d.w.undo()
    assert ctx.datasets()[0].df is frame and d.w.manager.state(d.w.book.links[0]) == links.OK


# 書式が付いていく操作

STYLES = [[BOLD, Style("0.00")], [PLAIN, Style(fill="#cdeccf")]]


def styled(drive):
    """左上の4つのセルに書式があり、貼り付け先にする (4, 3) からの 3×3 は赤く塗ってある。"""
    d = drive([[1, 2], [3, 4]])
    style(d, (0, 0, 0, 0), bold=True)
    style(d, (0, 1, 0, 1), format="0.00")
    style(d, (1, 1, 1, 1), fill="#cdeccf")
    style(d, (4, 3, 6, 5), fill="#ffd8d8")
    d.w.grid.select_range(0, 0, 1, 1)
    return d


def test_copy_and_paste_with_styles(drive):
    d = styled(drive)
    before = look(d)
    act(d, "copy")
    d.at(4, 3)
    act(d, "paste")
    assert d.w.sheet.block(4, 3, 5, 4) == [[1, 2], [3, 4]] and d.w.sheet.style_block((4, 5), (3, 4)) == STYLES
    assert d.w.sheet.style(6, 3).fill and d.w.sheet.style(4, 5).fill        # 貼った範囲の外はそのまま
    check_undo_and_redo(d, before)
    d.w.grid.select_range(8, 0, 11, 1)      # 2倍の大きさには敷き詰める
    act(d, "paste")
    assert d.w.sheet.style_block(range(8, 12), (0, 1)) == STYLES * 2
    check_undo_and_redo(d, before)
    d.at(4, 3)
    act(d, "paste_values")
    assert d.value(5, 4) == 4 and all(d.w.sheet.style(r, c) == Style(fill="#ffd8d8") for r in (4, 5) for c in (3, 4))
    check_undo_and_redo(d, before)


def test_pasting_from_outside_keeps_the_styles_of_the_target(drive):
    d = styled(drive)
    QApplication.clipboard().setText("7\t8")
    d.at(0, 0)
    act(d, "paste")
    assert [d.value(0, 0), shown(d, 0, 1)] == [7, "8.00"] and d.w.sheet.style(0, 0) == BOLD


def test_an_empty_cell_carries_its_style(drive):
    d = drive([[1]])
    style(d, (3, 3, 3, 3), fill="#cdeccf")
    d.at(3, 3)
    act(d, "copy")
    d.at(0, 0)
    act(d, "paste")
    assert d.value(0, 0) is None and d.w.sheet.style(0, 0).fill == "#cdeccf"


def test_cut_and_paste_with_styles(drive):
    d = styled(drive)
    before = look(d)
    act(d, "cut")
    d.at(4, 3)
    act(d, "paste")
    assert d.w.sheet.style_block((4, 5), (3, 4)) == STYLES and d.value(0, 0) is None
    assert d.w.sheet.style_block((0, 1), (0, 1)) is None
    check_undo_and_redo(d, before)
    d.w.grid.select_range(0, 0, 1, 1)
    act(d, "cut")
    d.at(1, 1)                              # 重なる場所へ
    act(d, "paste")
    assert d.w.sheet.block(1, 1, 2, 2) == [[1, 2], [3, 4]] and d.w.sheet.style_block((1, 2), (1, 2)) == STYLES
    assert d.w.sheet.style(0, 0) == d.w.sheet.style(0, 1) == PLAIN
    check_undo_and_redo(d, before)


def test_cut_to_another_sheet_with_styles(drive):
    d = styled(drive)
    book, first = d.w.book, d.w.sheet
    book.run(AddSheet(book.create_sheet("二枚目")))
    second = book.sheets[1]
    d.show(first)
    before = look(d, first), look(d, second)
    d.w.grid.select_range(0, 0, 1, 1)
    act(d, "cut")
    d.show(second)
    d.at(1, 1)
    act(d, "paste")
    assert second.style_block((1, 2), (1, 2)) == STYLES and first.style_block((0, 1), (0, 1)) is None
    d.w.undo()
    assert (look(d, first), look(d, second)) == before


def test_fill_down_and_right_with_styles(drive):
    d = styled(drive)
    before = look(d)
    d.w.grid.select_range(0, 0, 3, 1)
    act(d, "fill_down")
    assert d.w.sheet.style_block(range(4), (0, 1)) == [STYLES[0]] * 4 and column(d, 1) == [2] * 4
    check_undo_and_redo(d, before)
    d.w.grid.select_range(0, 1, 1, 3)
    act(d, "fill_right")
    assert [d.w.sheet.style(1, c).fill for c in (1, 2, 3)] == ["#cdeccf"] * 3 and shown(d, 0, 3) == "2.00"
    check_undo_and_redo(d, before)
    d.at(5, 3)                              # 1つだけなら上のセルから。標準の書式も写す
    act(d, "fill_down")
    d.at(4, 2)
    act(d, "fill_down")
    assert d.value(5, 3) is None and d.w.sheet.style(4, 2) == PLAIN
    d.at(4, 3)
    act(d, "fill_down")
    assert d.w.sheet.style(4, 3) == PLAIN


def test_dragging_the_handle_repeats_the_styles(drive):
    d = styled(drive)
    before = look(d)
    d.w.grid.select_range(0, 0, 1, 1)
    drag_handle(d, 5, 1)
    assert column(d, 0, 6) == [1, 3, 5, 7, 9, 11] and d.w.sheet.style_block(range(6), (0, 1)) == STYLES * 3
    assert d.w.fill_button.text() == "コピーに変える" and not d.w.fill_button.isHidden()
    d.w.fill_button.click()
    assert column(d, 0, 6) == [1, 3] * 3 and d.w.sheet.style_block(range(6), (0, 1)) == STYLES * 3
    check_undo_and_redo(d, before)
    d.w.grid.select_range(4, 3, 5, 3)       # 上へ延ばしても、元の範囲の続きになる
    style(d, (5, 3, 5, 3), bold=True)
    drag_handle(d, 1, 3)
    assert [d.w.sheet.style(r, 3).bold for r in range(1, 6)] == [True, False, True, False, True]


def test_copying_a_whole_column_with_its_style(drive):
    d = drive()
    d.w.grid.select_columns(0, 1)
    act(d, "bold")
    act(d, "copy")
    d.w.grid.select_columns(3, 1)
    act(d, "paste")
    assert column(d, 3, 3) == [1, 2, 3] and d.w.sheet.style(2, 3).bold
    assert d.w.sheet.style(50, 3).bold


# 並べ替え

def test_one_cell_sorts_the_table_around_it(drive):
    d = drive([row + [None, i] for i, row in enumerate(PEOPLE)] + [[None] * 5, [9, 9, 9, None, None], [8, 8, 8, None, None]])
    before = look(d)
    d.at(2, 1)
    act(d, "sort_up")
    assert column(d, 0) == ["name", "a", "c", "b"] and column(d, 1) == ["score", 1, 2, 3] and column(d, 2) == ["note", "y", "z", "x"]
    assert column(d, 4) == [0, 1, 2, 3] and [d.value(r, 0) for r in (5, 6)] == [9, 8]    # 離れた表はそのまま
    assert "A2:C4" in d.notes[-1]
    check_undo_and_redo(d, before)
    d.at(3, 0)
    act(d, "sort_down")
    assert column(d, 0) == ["name", "c", "b", "a"] and column(d, 1) == ["score", 2, 3, 1]
    count = len(d.w.book._undo)
    act(d, "sort_down")
    assert "もうこの順" in d.notes[-1] and len(d.w.book._undo) == count


def test_a_table_without_a_heading_is_sorted_from_the_first_row(drive):
    d = drive([[3, "c"], [1, "a"], [None, "e"], [2, "b"]])
    d.at(0, 0)
    act(d, "sort_down")
    assert column(d, 0) == [3, 2, 1, None] and column(d, 1) == ["c", "b", "a", "e"]     # 空は降順でも最後


def test_selecting_some_columns_sorts_only_them(drive):
    d = drive([[3, "c", 10], [1, "a", 20], [2, "b", 30]])
    style(d, (0, 0, 0, 2), bold=True)
    put(d, 0, 3, [["=A1*10"], ["=A2*10"], ["=A3*10"]])
    before = look(d)
    d.w.grid.select_range(0, 0, 2, 1)
    act(d, "sort_up")
    assert column(d, 0, 3) == [1, 2, 3] and column(d, 1, 3) == ["a", "b", "c"] and column(d, 2, 3) == [10, 20, 30]
    assert column(d, 3, 3) == [10, 20, 30]
    assert [d.w.sheet.style(r, c).bold for r, c in ((0, 0), (2, 0), (2, 1), (0, 2), (2, 2))] == [False, True, True, True, False]
    check_undo_and_redo(d, before)
    d.w.grid.select_range(0, 0, 1, 1)       # 選んだ行だけ
    act(d, "sort_up")
    assert column(d, 0, 3) == [1, 3, 2]


def test_selecting_whole_columns(drive):
    d = drive(PEOPLE)
    before = look(d)
    d.w.grid.select_columns(1, 1)           # 1列だけなら、隣も一緒に動く
    act(d, "sort_up")
    assert column(d, 1) == ["score", 1, 2, 3] and column(d, 0) == ["name", "a", "c", "b"]
    check_undo_and_redo(d, before)
    d.w.grid.select_columns(0, 2)
    act(d, "sort_up")
    assert column(d, 0) == ["name", "a", "b", "c"] and column(d, 1) == ["score", 1, 3, 2]
    assert column(d, 2) == ["note", "x", "y", "z"]
    check_undo_and_redo(d, before)


def test_rows_carry_their_formulas_and_styles(drive):
    d = drive([[3, "c"], [1, "a"], [2, "b"]])
    put(d, 0, 2, [["=A1*10"], ["=A2*100"], ["=A3*1000"]])
    put(d, 6, 0, [["=A1"], ["=SUM(A1:A3)"]])
    style(d, (0, 0, 0, 2), bold=True)
    before = look(d)
    d.at(0, 0)
    act(d, "sort_up")
    assert [d.text(r, 2) for r in range(3)] == ["=A1*100", "=A2*1000", "=A3*10"] and column(d, 2, 3) == [100, 2000, 30]
    assert [d.w.sheet.style(r, 2).bold for r in range(3)] == [False, False, True]
    assert d.value(6, 0) == 1 and d.value(7, 0) == 6 and d.text(6, 0) == "=A1"          # 外の式は同じ番地を指す
    d.w._edit_cell(2, 0, "5")               # 並べ替えたあとも、計算がつながっている
    assert column(d, 2, 3) == [100, 2000, 50] and d.value(7, 0) == 8
    d.w.undo()
    check_undo_and_redo(d, before)
    assert column(d, 2, 3) == [30, 100, 2000]


def test_sorting_leaves_the_styles_outside_the_table(drive):
    d = drive([[3], [1], [2]])
    style(d, (0, 4, 0, 4), fill="#cdeccf")
    d.at(0, 0)
    act(d, "sort_up")
    assert column(d, 0, 3) == [1, 2, 3] and d.w.sheet.style(0, 4).fill == "#cdeccf"


def test_separate_ranges_and_empty_places_are_refused(drive):
    from PySide6.QtCore import QItemSelectionModel
    d = drive(PEOPLE)
    before = look(d)
    d.at(8, 8)
    act(d, "sort_up")
    assert "データの中" in d.notes[-1]
    d.at(1, 0)
    d.w.grid.selectionModel().select(d.w.model.index(3, 2), QItemSelectionModel.SelectionFlag.Select)
    act(d, "sort_up")
    assert "離れた範囲" in d.notes[-1] and look(d) == before


def choose_in_dialog(monkeypatch, change, accepted=True):
    def run(dialog):
        change(dialog)
        return dialog.DialogCode.Accepted if accepted else dialog.DialogCode.Rejected
    monkeypatch.setattr(dialogs.SortDialog, "exec", run)


def test_sort_dialog_with_three_keys(drive, monkeypatch):
    d = drive([["g", "h", "n"], ["b", 1, 1], ["a", 2, 2], ["a", 1, 3], ["b", 1, 4], ["a", 2, 5]])
    before = look(d)

    def change(dialog):
        assert dialog.heading_check.isChecked() and dialog.combos[0].currentData() == 1
        assert [dialog.combos[0].itemText(i) for i in range(3)] == ["A列  g", "B列  h", "C列  n"]
        assert not dialog.descending[1].isEnabled()
        for combo, col in zip(dialog.combos, (0, 1, 2)):
            combo.setCurrentIndex(combo.findData(col))
        dialog.descending[1].click()
        dialog.descending[2].click()
        assert dialog.keys() == [(0, False), (1, True), (2, True)]

    choose_in_dialog(monkeypatch, change, accepted=False)
    d.at(2, 1)
    act(d, "sort")
    assert look(d) == before
    choose_in_dialog(monkeypatch, change)
    act(d, "sort")
    assert [d.value(r, 2) for r in range(6)] == ["n", 5, 2, 3, 4, 1]
    check_undo_and_redo(d, before)


def test_sort_dialog_heading_and_repeated_keys(drive, monkeypatch):
    d = drive([["b", "x"], ["c", "y"], ["a", "z"]])

    def change(dialog):
        assert not dialog.heading_check.isChecked() and dialog.combos[0].itemText(0) == "A列"
        dialog.heading_check.setChecked(True)
        assert dialog.combos[0].itemText(0) == "A列  b"
        dialog.combos[1].setCurrentIndex(dialog.combos[1].findData(0))
        dialog.descending[1].click()
        assert dialog.keys() == [(0, False)]

    choose_in_dialog(monkeypatch, change)
    d.at(0, 0)
    act(d, "sort")
    assert column(d, 0, 3) == ["b", "a", "c"]
    choose_in_dialog(monkeypatch, lambda dialog: dialog.heading_check.setChecked(False))
    act(d, "sort")
    assert column(d, 0, 3) == ["a", "b", "c"]


@pytest.mark.parametrize("extra", [False, True])
def test_sorting_a_linked_sheet(drive, extra):
    """extra: 範囲の外にも値があり、行を丸ごとは動かせないとき。"""
    ctx = FakePluginContext()
    d = drive([["t", "v"], [3, 30], [1, 10], [2, 20]], ctx)
    d.w._plot(window_module.PlotDialog(d.w.sheet, [0, 1], 0, None, d.w).make_links(), True)
    ds, link = ctx.datasets()[0], d.w.book.links[0]
    old = ds.df.copy()
    if extra:
        put(d, 2, 5, [["離れた値"]])
    d.at(1, 0)
    act(d, "sort_up")
    QApplication.processEvents()
    ctx.fire_datasets_changed()
    assert [list(ds.df.iloc[:, c]) for c in (0, 1)] == [[1, 2, 3], [10, 20, 30]] and ds.name == "v"
    assert list(ds.df.index) == ([1, 2, 3] if extra else [2, 3, 1])     # 行ごと動けば、除外した点も付いていく
    assert d.w.manager.state(link) == links.OK and d.w.conflict_bar.isHidden()
    d.w._edit_cell(1, 1, "11")
    assert list(ds.df.iloc[:, 1]) == [11, 20, 30]
    d.w.undo()
    d.w.undo()
    ctx.fire_datasets_changed()
    assert ds.df.equals(old) and d.w.manager.state(link) == links.OK and len(ctx.undo_descriptions) == 1


def test_the_heading_of_a_linked_table_stays(drive):
    d = drive([["t", "v"], ["n/a", "n/a"], [2, 20], [1, 10]])       # 値からは見出しと分からない表
    dialog = window_module.PlotDialog(d.w.sheet, [0, 1], 0, None, d.w)
    dialog.header_check.setChecked(True)
    d.w._plot(dialog.make_links(), True)
    d.at(1, 1)
    act(d, "sort_up")
    assert column(d, 0) == ["t", 1, 2, "n/a"]


def test_whole_columns_with_empty_rows_above_the_table(drive):
    d = drive([[None] * 3, [None] * 3, *PEOPLE])
    d.w.grid.select_columns(0, 3)
    act(d, "sort_up")
    assert column(d, 0, 6) == [None, None, "name", "a", "b", "c"]


# 検索と置換

WORDS = [["apple", 10], ["Apple pie", 21], ["pear", 100], ["pineapple", "x"]]


def search(d, text, replacing=False):
    act(d, "replace" if replacing else "find")
    d.w.find_bar.text_edit.setText(text)
    d.w.find_bar.finish_typing()


def count(d):
    return d.w.find_bar.count_label.text()


def replace_with(d, text, everything=True):
    d.w.find_bar.new_edit.setText(text)
    d.w.replace(everything)


def test_find_bar_opens_and_steps(drive):
    d = drive(WORDS)
    bar = d.w.find_bar
    d.at(2, 0)
    d.key(K.Key_F, modifiers=M.ControlModifier)
    assert bar.isVisible() and bar.text_edit.hasFocus() and bar.text_edit.text() == "pear" and bar.new_edit.isHidden()
    d.type("apple")                         # 選んであるので、打つと入れ替わる
    d.key(K.Key_Return)                     # 打ってすぐの Enter は探すだけ
    assert d.w.grid.active() == (3, 0) and count(d) == "3 / 3 件" and bar.text_edit.hasFocus()
    d.key(K.Key_Return)                     # 最後の次は最初
    assert d.w.grid.active() == (0, 0) and count(d) == "1 / 3 件"
    d.key(K.Key_Return, modifiers=M.ShiftModifier)
    assert d.w.grid.active() == (3, 0)
    d.key(K.Key_Return, modifiers=M.ShiftModifier)
    assert d.w.grid.active() == (1, 0) and count(d) == "2 / 3 件"
    assert d.w.model.found == {(0, 0), (1, 0), (3, 0)} and shown(d, 0, 0, ROLE.BackgroundRole) == QColor("#ffe28a")
    d.at(2, 0)
    assert count(d) == "3 件"
    d.w.find_step(1)
    assert d.w.grid.active() == (3, 0)
    d.at(2, 0)
    d.w.find_step(-1)
    assert d.w.grid.active() == (1, 0)
    bar.text_edit.setFocus()
    d.key(K.Key_Escape)
    assert bar.isHidden() and d.w.grid.hasFocus() and d.w.model.found == frozenset() and d.w.grid.active() == (1, 0)
    assert shown(d, 0, 0, ROLE.BackgroundRole) is None


def test_the_bar_switches_between_find_and_replace(drive):
    d = drive(WORDS)
    bar = d.w.find_bar
    search(d, "pear")
    d.w.grid.setFocus()
    d.key(K.Key_H, modifiers=M.ControlModifier)     # 開いたままなら、探していた文字を残す
    assert bar.new_edit.isVisible() and bar.replace_row.isVisible() and bar.text_edit.text() == "pear"
    bar.whole_check.setFocus()
    d.key(K.Key_Escape)
    assert bar.isHidden() and d.w.grid.hasFocus()
    d.w.grid.select_range(0, 0, 1, 1)               # 範囲を選んでいれば、前に探した文字
    act(d, "find")
    assert bar.text_edit.text() == "pear" and bar.new_edit.isHidden() and bar.replace_row.isHidden()


def test_searching_starts_after_a_pause(drive):
    d = drive(WORDS)
    d.at(3, 1)
    act(d, "find")
    d.w.find_bar.text_edit.setText("21")
    assert d.w.model.found != {(1, 1)}
    assert wait_until(lambda: d.w.model.found == {(1, 1)})   # 待ち時間は、探すのにかかった時間で延びる
    assert d.w.grid.active() == (1, 1) and count(d) == "1 / 1 件"
    search(d, "none")
    assert count(d) == "見つかりません" and d.w.grid.active() == (1, 1)
    d.w.find_step(1)
    search(d, "")
    assert count(d) == "" and d.w.model.found == frozenset()


def test_find_conditions(drive):
    d = drive(WORDS)
    search(d, "Apple")
    d.w.find_bar.case_check.click()
    assert d.w._found == [(1, 0)] and count(d) == "1 / 1 件"
    d.w.find_bar.whole_check.click()
    assert d.w._found == [] and count(d) == "見つかりません"
    d.w.find_bar.case_check.click()
    assert d.w._found == [(0, 0)]
    search(d, "10")
    assert d.w._found == [(0, 1)]


def test_find_looks_at_the_shown_text_and_the_formula(drive):
    d = drive([[1234.5, 2], [None, None]])
    style(d, (0, 0, 0, 0), format="#,##0.00")
    put(d, 1, 0, [["=SUM(A1:B1)"]])
    for text, found in (("1,234", [(0, 0)]), ("sum", [(1, 0)]), ("1236.5", [(1, 0)]), ("34.5", [(0, 0)])):
        search(d, text)
        assert d.w._found == found, text
    d.at(1, 0)
    d.w.find_bar.close_bar()
    act(d, "find")                          # 数式のセルなら、前に探した文字のまま
    assert d.w.find_bar.text_edit.text() == "34.5"


def test_find_starts_with_the_text_of_the_cell(drive):
    d = drive([["001"], ["x"], ["001a"]])
    act(d, "find")
    d.w.find_bar.finish_typing()
    assert d.w._found == [(0, 0), (2, 0)]


def test_found_cells_follow_edits_and_sheets(drive):
    d = drive(WORDS)
    book = d.w.book
    book.run(AddSheet(book.create_sheet("二枚目", [["x"], ["an apple"]])))
    d.show(book.sheets[0])
    search(d, "apple")
    d.w.grid.setFocus()
    d.at(2, 0)
    d.type("apple")
    d.key(K.Key_Return)
    assert wait_until(lambda: d.w.model.found == {(0, 0), (1, 0), (2, 0), (3, 0)})
    assert count(d) == "4 / 4 件"
    assert d.w.grid.active() == (3, 0)      # 編集のあとの探し直しでは、セルを移らない
    d.w._edit_cell(0, 0, "z")
    d.w.find_step(1)                        # 探し直す前に押しても、古い所へは行かない
    assert d.w.grid.active() == (1, 0)
    d.w.undo()
    assert wait_until(lambda: count(d) == "2 / 4 件")
    d.w.tabs.setCurrentIndex(1)
    assert d.w.model.found == {(1, 0)} and count(d) == "1 件"
    d.w.find_step(1)
    assert d.w.grid.active() == (1, 0) and count(d) == "1 / 1 件"
    d.w.tabs.setCurrentIndex(0)
    assert len(d.w._found) == 4 and d.w.find_bar.isVisible()


def test_closing_the_bar_right_after_an_edit_removes_the_marks(drive):
    d = drive(WORDS)
    search(d, "apple")
    d.w._edit_cell(2, 0, "apple")
    d.w.find_bar.close_bar()
    QTest.qWait(260)
    assert d.w.model.found == frozenset()


def test_replacing_one_by_one(drive):
    d = drive([["aa", "b"], ["ba", None], ["c", "a"]])
    before = look(d)
    d.at(0, 1)
    search(d, "a", replacing=True)
    bar = d.w.find_bar
    assert bar.new_edit.isVisible() and bar.replace_row.isVisible() and d.w.grid.active() == (1, 0)
    d.at(0, 1)
    replace_with(d, "Z", everything=False)  # 見つかったセルにいなければ、まず移るだけ
    assert look(d) == before and d.w.grid.active() == (1, 0)
    bar.new_edit.setFocus()
    d.key(K.Key_Return)
    assert d.value(1, 0) == "bZ" and d.w.grid.active() == (2, 1) and count(d) == "2 / 2 件" and bar.new_edit.hasFocus()
    d.key(K.Key_Return)
    assert d.value(2, 1) == "Z" and d.w.grid.active() == (0, 0)
    d.key(K.Key_Return)
    assert d.value(0, 0) == "ZZ" and count(d) == "見つかりません"
    d.key(K.Key_Return)
    for _ in range(3):
        d.w.undo()
    assert look(d) == before


def test_replace_right_after_typing_only_moves_to_the_cell(drive):
    d = drive([["x"], ["a"], ["a"]])
    act(d, "replace")
    d.w.find_bar.text_edit.setText("a")
    replace_with(d, "b", everything=False)
    assert column(d, 0, 3) == ["x", "a", "a"] and d.w.grid.active() == (1, 0)


def test_replacing_with_text_that_contains_the_searched_text(drive):
    d = drive([["a"], ["a"]])
    search(d, "a", replacing=True)
    replace_with(d, "ab", everything=False)
    assert column(d, 0, 2) == ["ab", "a"] and d.w.grid.active() == (1, 0)
    replace_with(d, "\\1ab")                # 正規表現として読まない
    assert column(d, 0, 2) == ["\\1abb", "\\1ab"]


def test_replacing_everything(drive):
    d = drive([["apple", 10, True], ["Apple x apple", 210, None], ["001", None, None], ["n1", 0.5, dt.datetime(2026, 1, 10)]])
    style(d, (0, 0, 0, 1), bold=True)
    before = look(d)
    search(d, "apple", replacing=True)
    replace_with(d, "fig")
    assert column(d, 0) == ["fig", "fig x fig", "001", "n1"] and "2 個" in d.notes[-1] and d.w.sheet.style(0, 0).bold
    check_undo_and_redo(d, before)
    search(d, "1", replacing=True)
    replace_with(d, "2")
    assert column(d, 1) == [20, 220, None, 0.5] and d.value(3, 2) == dt.datetime(2026, 2, 20)
    assert column(d, 0) == ["apple", "Apple x apple", "002", "n2"]          # 「001」は文字のまま
    check_undo_and_redo(d, before)
    search(d, "n", replacing=True)
    replace_with(d, "")
    assert d.value(3, 0) == 1               # 打ち直したのと同じなので、数字だけになれば数値
    check_undo_and_redo(d, before)


def test_replacing_with_nothing_makes_empty_cells(drive):
    d = drive([["x", 5], ["y", 5]])
    before = look(d)
    search(d, "x", replacing=True)
    replace_with(d, "")
    search(d, "5", replacing=True)
    replace_with(d, "")
    assert [d.value(0, 0), d.value(0, 1), d.value(1, 1)] == [None] * 3 and d.w.sheet.used_columns() == 1
    d.w.undo()
    d.w.undo()
    assert look(d) == before


def test_replacing_number_like_text_with_nothing(drive):
    d = drive([["001"], ["x"]])
    search(d, "001", replacing=True)
    replace_with(d, "")
    assert d.value(0, 0) is None


def test_replacing_inside_formulas(drive):
    d = drive([[1, 10], [2, 20]])
    put(d, 0, 2, [["=A1*2"], ["=A2*2"], ["=SUM(A1:A2)"]])
    before = look(d)
    search(d, "A", replacing=True)
    replace_with(d, "B")
    assert [d.text(r, 2) for r in range(3)] == ["=B1*2", "=B2*2", "=SUM(B1:B2)"] and column(d, 2, 3) == [20, 40, 30]
    check_undo_and_redo(d, before)
    assert column(d, 2, 3) == [2, 4, 3]
    search(d, "*2", replacing=True)
    replace_with(d, "*")                    # 読めなくなる式はそのまま
    assert look(d) == before and "2 個は" in d.notes[-1] and "0 個のセル" in d.notes[-1]
    d.at(0, 2)
    replace_with(d, "*", everything=False)
    assert look(d) == before and "そのまま" in d.notes[-1] and d.w.grid.active() == (1, 2)


def test_replacing_skips_what_matches_only_on_the_screen(drive):
    d = drive([[1234.5], ["1,235"]])
    style(d, (0, 0, 0, 0), format="#,##0")
    search(d, "1,235", replacing=True)
    assert d.w._found == [(0, 0), (1, 0)]
    replace_with(d, "7")
    assert column(d, 0, 2) == [1234.5, "7"] and "1 個は" in d.notes[-1]


def test_replacing_updates_the_linked_dataset_once(drive, monkeypatch):
    ctx = FakePluginContext()
    d = drive([[1, 5], [2, 50], [3, 7], [4, 55]], ctx)
    d.w._plot(window_module.PlotDialog(d.w.sheet, [0, 1], 0, None, d.w).make_links(), True)
    drawn = []
    monkeypatch.setattr(ctx, "redraw", lambda *a, **k: drawn.append(1))
    search(d, "5", replacing=True)
    replace_with(d, "6")
    assert list(ctx.datasets()[0].df.iloc[:, 1]) == [6, 60, 7, 66] and len(drawn) == 1


# 読めないプロジェクト

ACTIONS = ("bold", "more_decimals", "clear_styles", "format", "color", "fill_color", "sort_up", "sort_down", "sort",
           "paste", "paste_values", "fill_down", "fill_right", "clear")


@pytest.mark.parametrize("newer", [True, False])
def test_nothing_changes_when_locked(drive, monkeypatch, menus, newer):
    """newer: 新しい版のデータの入ったプロジェクト。そうでなければ、値のあるシートで同じ印だけを立てる。"""
    ctx = FakePluginContext(project_data={"format": 99} if newer else None)
    d = drive(None if newer else PEOPLE, ctx)
    if not newer:
        style(d, (1, 0, 1, 1), bold=True, format="0.0")
        d.w.locked = True
    assert d.w.locked
    before, revision, stored = look(d), d.w.book.revision, ctx.project_data()
    choose_in_dialog(monkeypatch, lambda dialog: None)
    QApplication.clipboard().setText("7\t8\n9\t10")
    for name in ACTIONS:
        first = 2 if name == "sort_down" else 1     # もう並んでいる所では、確かめたことにならない
        d.w.grid.select_range(first, 0, first + 1, 1)
        act(d, name)
        if name == "format":
            pick(menus[-1], "パーセント")
        elif name in ("color", "fill_color"):
            pick_color(menus[-1], "赤")
        assert look(d) == before, name
    d.w.grid.select_range(1, 0, 2, 1)
    act(d, "copy")
    d.at(5, 5)
    act(d, "paste")
    d.w.grid.select_range(1, 0, 2, 1)
    act(d, "cut")
    d.at(5, 5)
    act(d, "paste")
    d.w.fill_drag((1, 0, 2, 1), (3, 0, 5, 1))
    for everything in (False, True):
        d.at(2, 0)
        search(d, "a", replacing=True)
        replace_with(d, "z", everything)
    assert look(d) == before and d.w.book.revision == revision
    d.w.store()
    assert newer is False or ctx.project_data() == stored


def test_a_selected_range_limits_find_and_replace(drive):
    d = drive([["1,5", "2,5"], ["3,5", "4,5"], ["5,5", "6,5"]])
    d.w.grid.select_range(0, 1, 1, 1)
    d.key(K.Key_H, modifiers=M.ControlModifier)
    bar = d.w.find_bar
    assert bar.scope_check.isVisible() and bar.scope_check.text() == "B1:B2 だけ"
    bar.text_edit.setText(",")
    bar.new_edit.setText(".")
    d.w.replace(everything=True)
    assert [[d.value(r, c) for c in range(2)] for r in range(3)] == [["1,5", 2.5], ["3,5", 4.5], ["5,5", "6,5"]]
    bar.scope_check.setChecked(False)
    assert len(d.w._found) == 4


def test_opening_the_bar_does_not_move_the_selection(drive):
    d = drive([["a", None], ["b", None], ["a", None]])
    d.at(0, 0)
    d.key(K.Key_F, modifiers=M.ControlModifier)
    d.w.find_bar.close_bar()
    d.at(1, 1)
    d.key(K.Key_F, modifiers=M.ControlModifier)
    QTest.qWait(200)
    assert d.w.grid.active() == (1, 1) and d.w._found == [(0, 0), (2, 0)]


def test_masked_points_follow_their_data_when_only_a_part_is_sorted(drive):
    from data_sheet import frames
    d = drive([[3, 30, None, 1], [1, 10, None, 2], [2, 20, None, 3]])      # D 列に別の表があるので、行ごとは動かせない
    d.w._plot([frames.make_link(d.w.sheet, 0, 1, 0, 2, None)], True)
    ds = d.w.ctx.datasets()[0]
    ds.masked_row_indices = [0]                                            # (3, 30)
    d.at(0, 0)
    d.w.sort(False)
    assert ds.df.loc[ds.masked_row_indices].iloc[0].tolist() == [3, 30] and d.value(0, 3) == 1
    d.w.undo()
    assert ds.masked_row_indices == [0] and ds.df.loc[0].tolist() == [3, 30]
    d.w.redo()
    assert ds.masked_row_indices == [2]


def test_opening_a_file_keeps_the_name_of_its_first_sheet(drive):
    from data_sheet import fileio
    d = drive(None)
    d.w._add_tables([fileio.TableData("Sheet1", [[1]])])
    assert [s.name for s in d.w.book.sheets] == ["Sheet1"]
