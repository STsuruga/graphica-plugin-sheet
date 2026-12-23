"""フィルターの画面。隠れた行を飛ばす操作と、見出しのボタンから開く小窓。"""
import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pytest.importorskip("graphica.plugin")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from data_sheet import filters, frames
from data_sheet.filters import Compare, Values
from driver import LEFT, K, M

ROWS = [["x", "y", "種類"]] + [[i, i * 10, "ab"[i % 2]] for i in range(1, 9)]   # 奇数は b、偶数は a


@pytest.fixture
def odd(drive):
    """奇数の行だけ(シートの 1, 3, 5, 7 行目)を見せる。"""
    d = drive(ROWS)
    d.at(1, 1)
    d.w.toggle_filter()
    d.w._run_filter(d.w.sheet.filter.with_condition(d.w.sheet.columns[2].id, Values(frozenset(["b"]))))
    return d


def column(d, col):
    return [d.value(r, col) for r in range(1, 9)]


def popup(d, col):
    header = d.w.grid.horizontalHeader()
    QTest.mouseClick(header.viewport(), LEFT, M.NoModifier, header.button_rect(col).center())
    return d.w._filter_popup[0]


def test_rows_buttons_and_label(odd):
    grid = odd.w.grid
    assert [r for r in range(12) if not grid.isRowHidden(r)] == [0, 1, 3, 5, 7, 9, 10, 11]
    assert grid.horizontalHeader().filters == {0: False, 1: False, 2: True}
    assert odd.w.filter_label.text() == "8 行中 4 行を表示" and odd.w.actions_by_name["filter"].isChecked()
    odd.w.undo()
    odd.w.undo()
    assert not grid.verticalHeader().hiddenSectionCount() and not grid.horizontalHeader().filters
    odd.w.redo()
    odd.w.redo()
    odd.w.toggle_filter()
    assert odd.w.sheet.filter is None and not grid.verticalHeader().hiddenSectionCount() and odd.w.filter_label.text() == ""


def test_keys_skip_hidden_rows(odd):
    w = odd.w
    odd.at(1, 1)
    odd.key(K.Key_Down)
    assert w.grid.active() == (3, 1)
    odd.key(K.Key_Return, K.Key_Return, K.Key_Up)
    assert w.grid.active() == (5, 1)
    odd.key(K.Key_Down, modifiers=M.ControlModifier)
    assert w.grid.active() == (7, 1)
    odd.key(K.Key_Up, modifiers=M.ControlModifier)
    assert w.grid.active() == (0, 1)
    odd.key(K.Key_End, modifiers=M.ControlModifier)
    assert w.grid.active() == (7, 2)
    odd.key(K.Key_PageDown)
    odd.key(K.Key_PageUp)
    assert not w.grid.isRowHidden(w.grid.active()[0])


def test_operations_leave_hidden_rows_alone(odd):
    w = odd.w
    w.grid.select_range(1, 1, 7, 1)
    w._update_statistics()
    assert "合計 160" in w.statistics_label.text() and "個数 4" in w.statistics_label.text()
    w.copy()
    assert QApplication.clipboard().text().split() == ["10", "30", "50", "70"]
    w.toggle_bold()
    assert [w.sheet.style(r, 1).bold for r in range(1, 9)] == [True, False] * 4
    w.clear_cells()
    assert column(odd, 1) == [None, 20, None, 40, None, 60, None, 80]
    w.undo()
    odd.at(1, 0)
    w.copy()
    w.grid.select_range(1, 1, 7, 1)
    w.paste()                                                       # 1つのセルを、見えている行だけに
    assert column(odd, 1) == [1, 20, 1, 40, 1, 60, 1, 80]
    w.undo()
    w.grid.select_range(1, 0, 7, 0)
    w.copy()
    odd.at(1, 3)
    w.paste()                                                       # 見えている4行が、見えている4行に
    assert column(odd, 3) == [1, None, 3, None, 5, None, 7, None] and w.grid.rects() == [(1, 3, 7, 3)]
    w.undo()
    w.grid.select_range(1, 1, 7, 1)
    w.fill(down=True)
    assert column(odd, 1) == [10, 20, 10, 40, 10, 60, 10, 80]
    w.undo()
    w.grid.select_range(3, 0, 7, 0)
    w.delete_rows()
    assert [odd.value(r, 0) for r in range(1, 6)] == [1, 2, 4, 6, 8]
    w.undo()
    assert column(odd, 0) == list(range(1, 9))


def test_dragging_the_handle_skips_hidden_rows(odd):
    w = odd.w
    odd.type("")
    w.run(__import__("data_sheet.workbook", fromlist=["SetCells"]).SetCells(w.sheet.id, 1, 3, [[1], [None], [2]]))
    w.fill_drag((1, 3, 3, 3), (4, 3, 7, 3))
    assert column(odd, 3) == [1, None, 2, None, 3, None, 4, None]
    odd.at(1, 4)
    w._edit_cell(1, 4, "=A2*2")
    w.fill_drag((1, 4, 1, 4), (2, 4, 7, 4))
    assert column(odd, 4) == [2, None, 6, None, 10, None, 14, None] and odd.text(5, 4) == "=A6*2"


def test_selection_starting_at_a_hidden_row_is_kept(drive):
    d = drive([[i, i] for i in range(1, 7)])
    w = d.w
    w.sheet.columns[0].name = "x"
    d.at(0, 0)
    w.toggle_filter()
    w._run_filter(w.sheet.filter.with_condition(w.sheet.columns[0].id, Compare((("=", "2"), (">=", "5")), True)))
    assert w.grid.active() == (1, 0)
    w.grid.select_columns(1, 1)
    w.toggle_bold()
    w.toggle_bold()
    assert w.grid.is_whole_columns() and w.grid.active() == (1, 1)
    header = w.grid.horizontalHeader()
    QTest.mouseClick(header.viewport(), LEFT, M.NoModifier, QPoint(header.sectionViewportPosition(0) + 20, 5))
    assert w.grid.is_whole_columns() and w.grid.active() == (1, 0)
    d.key(K.Key_Home, modifiers=M.ControlModifier)
    assert w.grid.active() == (1, 0)
    w.grid.select_range(0, 0, 5, 1)
    w.toggle_bold()
    w.delete_rows()
    assert [d.value(r, 0) for r in range(3)] == [1, 3, 4] and d.w.sheet.row_count == 3


def test_find_and_replace_only_in_sight(odd):
    odd.w.open_find(True)
    odd.w.find_bar.text_edit.setText("0")
    odd.w.find_bar.new_edit.setText("5")
    odd.w.replace(True)
    assert column(odd, 1) == [15, 20, 35, 40, 55, 60, 75, 80]


def test_mouse_hits_the_rows_in_sight(odd):
    odd.click(5, 0)
    assert odd.w.grid.active() == (5, 0)
    odd.drag((1, 0), (7, 1))
    assert odd.w.grid.rects() == [(1, 0, 7, 1)] and odd.w.grid.handle_point() is not None
    odd.w.grid.select_range(1, 0, 6, 1)                             # 端が隠れた行でも、つまみは見えている端に出る
    assert odd.w.grid.handle_point().y() == odd.w.grid.visualRect(odd.w.model.index(5, 1)).bottom()


def test_with_frozen_rows(odd):
    odd.w.freeze(1, 0)
    odd.w.grid.resize(500, 160)
    QApplication.processEvents()
    for row in (7, 1, 5):
        odd.at(row, 0)
        rect = odd.w.grid.visualRect(odd.w.model.index(row, 0))
        assert rect.top() >= odd.w.grid.verticalHeader().frozen_size() and odd.w.grid.indexAt(rect.center()).row() == row
    odd.w.grid.grab()


def test_sheets_have_their_own_filters(odd):
    first = odd.w.sheet
    odd.w.add_sheet()
    assert not odd.w.grid.verticalHeader().hiddenSectionCount() and not odd.w.grid.horizontalHeader().filters
    odd.show(first)
    assert odd.w.grid.verticalHeader().hiddenSectionCount() == 4


def test_choosing_values_in_the_popup(odd):
    p = popup(odd, 0)
    assert p.values.texts == ["1", "3", "5", "7"] and p.values.chosen() == frozenset(p.values.texts)   # ほかの列で隠れた値は無い
    spot = p.list.visualRect(p.values.index(2)).center()
    QTest.mouseClick(p.list.viewport(), LEFT, M.NoModifier, spot)       # 行の文字を押しても切り替わる
    QTest.keyClick(p.search_edit, K.Key_Return)
    assert [r for r in range(1, 9) if not odd.w.grid.isRowHidden(r)] == [1, 5, 7]
    p = popup(odd, 2)
    assert p.values.texts == ["b"] and p.clear_button.isEnabled()
    p.clear_button.click()
    assert [r for r in range(1, 9) if not odd.w.grid.isRowHidden(r)] == [1, 5, 7]                       # x の条件は残る
    p = popup(odd, 2)
    p.search_edit.setText("B")
    assert p.made() == Values(frozenset(["b"]))
    p.values.toggle(0)
    assert not p.apply_button.isEnabled()
    p.search_edit.clear()
    assert p.made() is None
    QTest.keyClick(p, K.Key_Escape)
    assert not p.isVisible()


def test_conditions_in_the_popup(odd):
    odd.at(1, 1)
    odd.key(K.Key_Down, modifiers=M.AltModifier)
    p = odd.w._filter_popup[0]
    p.compare_mode.click()
    p.tests[0][1].setText("30")
    p.tests[1][1].setText("50")
    p.apply_button.click()
    assert [r for r in range(1, 9) if not odd.w.grid.isRowHidden(r)] == [3, 5]
    p = popup(odd, 1)
    assert p.compare_mode.isChecked() and p.made() == Compare(((">=", "30"), ("<=", "50")))
    p.close()
    odd.w.clear_filter()
    assert not odd.w.sheet.hidden and odd.w.sheet.filter is not None


def test_sorting_from_the_popup(odd):
    popup(odd, 0).sortRequested.emit(True)
    assert column(odd, 0) == [7, 2, 5, 4, 3, 6, 1, 8]


def test_button_does_not_select_or_rename(odd):
    odd.at(3, 0)
    header = odd.w.grid.horizontalHeader()
    popup(odd, 1).close()
    QTest.mouseDClick(header.viewport(), LEFT, M.NoModifier, header.button_rect(1).center())
    assert odd.w.grid.active() == (3, 0) and header._editor is None
    QTest.mouseClick(header.viewport(), LEFT, M.NoModifier, QPoint(header.sectionViewportPosition(1) + 20, 5))
    assert odd.w.grid.is_whole_columns()


def test_deleting_a_filtered_column(odd):
    odd.w.grid.select_columns(2, 1)
    odd.w.delete_columns()
    assert not odd.w.sheet.hidden and list(odd.w.grid.horizontalHeader().filters) == [0, 1]
    odd.w.undo()
    assert len(odd.w.sheet.hidden) == 4 and odd.w.grid.horizontalHeader().filters[2]


@pytest.mark.parametrize("rows,names,first", [
    ([[1, 2], [3, 4]], (), 0), ([["a", "b"], ["c", "d"]], (), 1), ([["a", "b"], ["c", "d"]], ("p", "q"), 0),
    ([["x", "y"], [1, 2]], (), 1),
])
def test_which_row_is_the_heading(drive, rows, names, first):
    d = drive(rows)
    for col, name in enumerate(names):
        d.w.sheet.columns[col].name = name
    d.at(0, 0)
    d.w.toggle_filter()
    assert d.w.sheet.filter.first_row == first


def test_plotting_filtered_rows_and_the_notice(odd):
    odd.w._plot([frames.make_link(odd.w.sheet, 0, 1, 1, None, 0)], True)
    ds, = odd.w.ctx.datasets()
    assert list(ds.x_data) == [1, 3, 5, 7]
    odd.w.toggle_filter()
    assert list(ds.x_data) == list(range(1, 9))


def test_locked_project_does_not_open_the_popup(odd):
    odd.w.locked = True
    odd.w.open_filter(0)
    assert odd.w._filter_popup is None
    odd.w.toggle_filter()
    assert odd.w.sheet.filter is not None and filters.OPERATORS and Qt is not None
