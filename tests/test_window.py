import os

import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pytest.importorskip("graphica.plugin")
QtCore = pytest.importorskip("PySide6.QtCore")

from graphica.plugin.testing import FakePluginContext
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from data_sheet import dialogs, fileio, links
from data_sheet import window as window_module
from data_sheet.window import SheetWindow

K, M = Qt.Key, Qt.KeyboardModifier


@pytest.fixture
def make(monkeypatch):
    windows = []

    def build(rows=None, ctx=None):
        window = SheetWindow(ctx or FakePluginContext())
        windows.append(window)
        if rows is not None:
            window._add_tables([fileio.TableData("data", [list(r) for r in rows])])
        window.show()
        window.activateWindow()
        window.grid.setFocus()
        QApplication.processEvents()
        return window

    yield build
    for window in windows:
        window.hide()
        window.deleteLater()
    QApplication.processEvents()


@pytest.fixture
def no_boxes(monkeypatch):
    shown = []
    monkeypatch.setattr(window_module.QMessageBox, "information", lambda _p, _t, text, *a: shown.append(text))
    monkeypatch.setattr(window_module.QMessageBox, "warning", lambda _p, _t, text, *a: shown.append(text))
    return shown


def press(window, key, modifiers=M.NoModifier):
    QTest.keyClick(QApplication.focusWidget() or window.grid, key, modifiers)


def type_text(window, text):
    for ch in text:
        QTest.keyClicks(QApplication.focusWidget() or window.grid, ch)


def column(window, col, count=None):
    return [window.sheet.cell(r, col) for r in range(count or window.sheet.used_rows())]


TABLE = [[0, 10, None, 5], [1, 11, None, 6], [2, 12, None, 7]]


def test_typing_enter_and_tab(make):
    w = make()
    type_text(w, "12")
    press(w, K.Key_Return)
    assert w.sheet.cell(0, 0) == 12 and w.grid.active() == (1, 0)
    type_text(w, "abc")
    press(w, K.Key_Tab)
    assert w.sheet.cell(1, 0) == "abc" and w.grid.active() == (1, 1)
    type_text(w, "5")
    press(w, K.Key_Up)                                    # 打ち始めた編集では、矢印で確定して移る
    assert w.sheet.cell(1, 1) == 5 and w.grid.active() == (0, 1)
    type_text(w, "9")
    press(w, K.Key_Escape)
    assert w.sheet.cell(0, 1) is None


def test_f2_keeps_the_text_and_arrows_stay_inside(make):
    w = make([["abc", 1]])
    press(w, K.Key_F2)
    editor = QApplication.focusWidget()
    assert isinstance(editor, QLineEdit) and editor.text() == "abc"
    editor.end(False)
    press(w, K.Key_Left)
    type_text(w, "X")
    press(w, K.Key_Return)
    assert w.sheet.cell(0, 0) == "abXc"


def test_opening_the_editor_without_changes_keeps_the_value(make):
    w = make([[0.1 + 0.2]])
    press(w, K.Key_F2)
    press(w, K.Key_Return)
    assert w.sheet.cell(0, 0) == 0.1 + 0.2 and w.book.undo_text == "ファイルを開く"


def test_moving_and_extending(make):
    w = make(TABLE)
    press(w, K.Key_Down, M.ControlModifier)
    assert w.grid.active() == (2, 0)
    press(w, K.Key_Home, M.ControlModifier)
    press(w, K.Key_Right, M.ControlModifier)
    assert w.grid.active() == (0, 1)
    press(w, K.Key_Down, M.ControlModifier | M.ShiftModifier)
    assert w.grid.rects() == [(0, 1, 2, 1)] and w.grid.active() == (0, 1)
    press(w, K.Key_Right, M.ShiftModifier)
    assert w.grid.rects() == [(0, 1, 2, 2)]
    press(w, K.Key_Up, M.ShiftModifier)
    assert w.grid.rects() == [(0, 1, 1, 2)]
    type_text(w, "7")                                     # 入るのは選択の反対側の端ではなく、起点のセル
    press(w, K.Key_Return)
    assert w.sheet.cell(0, 1) == 7
    press(w, K.Key_End, M.ControlModifier)
    assert w.grid.active() == (2, 3)


def test_select_column_and_row_with_space(make):
    w = make(TABLE)
    press(w, K.Key_Down)
    press(w, K.Key_Space, M.ControlModifier)
    assert w.grid.is_whole_columns() and not w.grid.is_whole_rows() and w.grid.active() == (1, 0)
    press(w, K.Key_Right, M.ShiftModifier)
    assert w.grid.is_whole_columns() and w._column_groups() == [(0, 2)]
    w.grid.set_active(1, 1)
    press(w, K.Key_Space, M.ShiftModifier)
    assert w.grid.is_whole_rows() and w._row_span() == (1, 1, 1)


def test_mouse_drag_keeps_the_start_as_active_cell(make):
    w = make(TABLE)
    viewport = w.grid.viewport()

    def center(row, col):
        return w.grid.visualRect(w.model.index(row, col)).center()

    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=center(0, 0))
    QTest.mouseMove(viewport, center(1, 1))
    QTest.mouseMove(viewport, center(2, 1))
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=center(2, 1))
    assert w.grid.rects() == [(0, 0, 2, 1)] and w.grid.active() == (0, 0)
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, M.ShiftModifier, center(1, 3))
    QTest.mouseClick(w.address_label, Qt.MouseButton.LeftButton)   # Shift を離した状態に戻す(次のテストに残る)
    assert w.grid.rects() == [(0, 0, 1, 3)] and w.grid.active() == (0, 0)


def header_point(w, col):
    header = w.grid.horizontalHeader()
    return QPoint(header.sectionViewportPosition(col) + header.sectionSize(col) // 2, header.height() - 8)


def test_header_click_and_name_editing(make):
    w = make(TABLE)
    header = w.grid.horizontalHeader()
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=header_point(w, 1))
    assert w.grid.is_whole_columns() and w._column_groups() == [(1, 1)]
    QTest.mouseDClick(header.viewport(), Qt.MouseButton.LeftButton, pos=header_point(w, 1))
    header._editor.setText("電流")
    QTest.keyClick(header._editor, K.Key_Tab)
    assert w.sheet.columns[1].name == "電流"
    header._editor.setText("x")
    QTest.keyClick(header._editor, K.Key_Escape)
    assert w.sheet.columns[2].name == ""
    w.grid.select_columns(3, 1)
    w.grid.setFocus()
    press(w, K.Key_F2)
    header._editor.setText("last")
    QTest.keyClick(header._editor, K.Key_Return)
    assert w.sheet.columns[3].name == "last"
    w.undo()
    w.undo()
    assert [c.name for c in w.sheet.columns] == ["", "", "", ""]


def test_dragging_a_selected_column_moves_it_with_its_width(make):
    w = make(TABLE)
    header = w.grid.horizontalHeader()
    header.resizeSection(0, 150)
    QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=header_point(w, 0))
    QTest.mousePress(header.viewport(), Qt.MouseButton.LeftButton, pos=header_point(w, 0))
    target = header_point(w, 1) + QPoint(20, 0)
    QTest.mouseMove(header.viewport(), target)
    QTest.mouseRelease(header.viewport(), Qt.MouseButton.LeftButton, pos=target)
    assert column(w, 0) == [10, 11, 12] and column(w, 1) == [0, 1, 2]
    assert header.sectionSize(1) == 150 and header.sectionSize(0) != 150
    assert w._column_groups() == [(1, 1)]
    w.undo()
    assert column(w, 0) == [0, 1, 2] and header.sectionSize(0) == 150


def test_insert_as_many_as_selected(make):
    w = make(TABLE)
    w.grid.select_range(0, 0, 1, 0)
    w.insert_rows(below=True)
    assert column(w, 0) == [0, 1, None, None, 2]
    w.undo()
    w.insert_rows(below=False)
    w.undo()
    w.grid.select_columns(0, 2)
    w.insert_columns(right=True)
    assert [w.sheet.cell(0, c) for c in range(6)] == [0, 10, None, None, None, 5]
    w.undo()
    w.grid.select_columns(1, 2)
    w.delete_selected()
    assert [w.sheet.cell(0, c) for c in range(2)] == [0, 5]
    w.undo()
    w.grid.select_range(0, 0, 1, w.model.columnCount() - 1)
    w.delete_selected()
    assert column(w, 0) == [2]


def test_copy_cut_paste(make):
    w = make(TABLE)
    w.grid.select_range(0, 0, 2, 1)
    w.copy()
    assert QApplication.clipboard().text().replace("\r\n", "\n") == "0\t10\n1\t11\n2\t12\n"
    w.grid.set_active(4, 0)
    w.paste()
    assert w.sheet.cell(6, 1) == 12 and w.grid.rects() == [(4, 0, 6, 1)]
    w.undo()
    w.grid.select_range(0, 0, 0, 1)
    w.copy(cut=True)
    assert w.sheet.cell(0, 0) == 0                        # 貼るまでは消えない
    w.grid.set_active(1, 0)
    w.paste()
    assert column(w, 0) == [None, 0, 2]
    w.undo()
    assert column(w, 0) == [0, 1, 2]
    QApplication.clipboard().setText("7")
    w.grid.select_range(0, 2, 2, 2)
    w.paste()
    assert column(w, 2) == [7, 7, 7]


def test_copy_keeps_types_inside_the_sheet(make):
    w = make([["007", 0.1 + 0.2]])
    w.grid.select_range(0, 0, 0, 1)
    w.copy()
    w.grid.set_active(1, 0)
    w.paste()
    assert [w.sheet.cell(1, c) for c in (0, 1)] == ["007", 0.1 + 0.2]


def test_copy_whole_column_stops_at_the_data(make):
    w = make(TABLE)
    w.grid.select_columns(0, 1)
    w.copy(names=True)
    assert QApplication.clipboard().text().replace("\r\n", "\n") == "A列\n0\n1\n2\n"


def test_fill_down_and_clear(make):
    w = make([[1, 5], [3, 6], [None, None], [None, None]])
    w.grid.select_range(1, 1, 3, 1)
    w.fill(down=True)
    assert column(w, 1) == [5, 6, 6, 6]
    press(w, K.Key_Delete)
    assert column(w, 1, 4) == [5, None, None, None]
    w.grid.set_active(1, 1)
    w.fill(down=True)
    assert w.sheet.cell(1, 1) == 5


def drag_handle(w, row, col, modifiers=M.NoModifier):
    viewport, start = w.grid.viewport(), w.grid.handle_point()
    target = w.grid.visualRect(w.model.index(row, col)).center()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, modifiers, start)
    for point in ((start + target) / 2, target):
        QApplication.sendEvent(viewport, QMouseEvent(
            QtCore.QEvent.Type.MouseMove, QtCore.QPointF(point), QtCore.QPointF(viewport.mapToGlobal(point)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, modifiers))
    shown = w.grid._fill_text
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, modifiers, target)
    return shown


def test_dragging_the_handle_copies_one_number_and_continues_two(make):
    w = make([[1, 5], [3, None]])
    w.grid.set_active(0, 1)
    assert drag_handle(w, 3, 1) == "5"
    assert column(w, 1) == [5, 5, 5, 5] and w.grid.rects() == [(0, 1, 3, 1)] and w.grid.active() == (0, 1)
    w.grid.select_range(0, 0, 1, 0)
    assert drag_handle(w, 4, 0) == "9"
    assert column(w, 0) == [1, 3, 5, 7, 9]
    w.undo()
    assert column(w, 0, 3) == [1, 3, None]


def test_dragging_other_ways(make):
    w = make([[None] * 5, [None, None, 7, None, None], [None] * 5])
    w.grid.set_active(1, 2)
    drag_handle(w, 1, 4, M.ControlModifier)                 # 右へ、Ctrl で連続データ
    assert [w.sheet.cell(1, c) for c in range(5)] == [None, None, 7, 8, 9]
    w.grid.set_active(1, 2)
    drag_handle(w, 1, 0, M.ControlModifier)                 # 左へ
    assert [w.sheet.cell(1, c) for c in range(5)] == [5, 6, 7, 8, 9]
    w.grid.set_active(1, 2)
    drag_handle(w, 0, 2)                                    # 上へ
    assert w.sheet.cell(0, 2) == 7
    QTest.mouseClick(w.address_label, Qt.MouseButton.LeftButton)


def test_switching_the_fill_afterwards(make):
    w = make([[1]])
    w.grid.set_active(0, 0)
    drag_handle(w, 2, 0)
    assert not w.fill_button.isHidden() and w.fill_button.text() == "連続データに変える"
    w.fill_button.click()
    assert column(w, 0) == [1, 2, 3] and w.fill_button.text() == "コピーに変える"
    w.undo()
    assert column(w, 0) == [1] and w.fill_button.isHidden()  # ドラッグは1回で元に戻る
    drag_handle(w, 2, 0)
    w.grid.set_active(5, 5)
    assert w.fill_button.isHidden()


def test_double_click_on_the_handle_follows_the_neighbor(make):
    w = make([[0, 1], [1, 2], [2, None], [3, None]])
    w.grid.select_range(0, 1, 1, 1)
    QTest.mouseDClick(w.grid.viewport(), Qt.MouseButton.LeftButton, M.NoModifier, w.grid.handle_point())
    assert column(w, 1) == [1, 2, 3, 4]


def test_escape_cancels_the_drag(make):
    w = make([[1]])
    w.grid.set_active(0, 0)
    QTest.mousePress(w.grid.viewport(), Qt.MouseButton.LeftButton, M.NoModifier, w.grid.handle_point())
    w.grid._drag_fill(w.grid.visualRect(w.model.index(3, 0)).center(), False)
    QTest.keyClick(w.grid, K.Key_Escape)
    QTest.mouseRelease(w.grid.viewport(), Qt.MouseButton.LeftButton)
    assert column(w, 0) == [1]


def test_make_series_by_count_and_by_stop_value(make, monkeypatch):
    w = make([[None, 1], [None, 2], [None, 3]])
    seen = []

    def by_count(dialog):
        assert dialog.count_spin.value() == 3               # 隣のデータの長さに合わせてある
        dialog.start_edit.setText("0.1")
        dialog.step_edit.setText("0.1")
        seen.append(dialog.summary.text())

    accept(monkeypatch, dialogs.SeriesDialog, by_count)
    w.grid.set_active(0, 0)
    w.make_series()
    assert column(w, 0) == [0.1, 0.2, 0.3] and "A1:A3" in seen[0]

    def by_stop(dialog):
        assert dialog.start_edit.text() == "1" and dialog.right_choice.isChecked() is False
        dialog.step_edit.setText("-0.5")
        dialog.stop_edit.setText("0")
        dialog.stop_choice.setChecked(True)
        dialog.right_choice.setChecked(True)
        assert "上書き" in dialog.summary.text()

    accept(monkeypatch, dialogs.SeriesDialog, by_stop)
    w.grid.set_active(0, 1)
    w.make_series()
    assert [w.sheet.cell(0, c) for c in range(5)] == [0.1, 1, 0.5, 0, None]


@pytest.mark.parametrize("start,step,stop,ok", [
    ("0", "1", "5", True), ("0", "1", "-5", False), ("abc", "1", "5", False), ("0", "x", "5", False),
    ("0", "1", "", False), ("0", "1e-9", "5", False), ("2026/12/01", "7", "2026/12/31", True), ("2026/12/01", "1", "5", False),
])
def test_series_dialog_checks_input(make, start, step, stop, ok):
    w = make()
    dialog = dialogs.SeriesDialog(w.sheet, 0, 0, None, None, 10, False, w)
    dialog.start_edit.setText(start)
    dialog.step_edit.setText(step)
    dialog.stop_choice.setChecked(True)
    dialog.stop_edit.setText(stop)
    assert dialog.buttons.button(dialogs.QDialogButtonBox.StandardButton.Ok).isEnabled() is ok


def test_statistics_label(make):
    w = make(TABLE)
    w.grid.select_range(0, 0, 2, 1)
    w._update_statistics()
    assert w.statistics_label.text() == "平均 6    合計 36    個数 6"
    assert w.address_label.text() == "A1:B3"


def test_row_to_names(make):
    w = make([["t", "a"], [1, 2]])
    w.row_to_names()
    assert [c.name for c in w.sheet.columns[:2]] == ["t", "a"] and column(w, 0) == [1]
    w.undo()
    assert w.sheet.columns[0].name == "" and column(w, 0) == ["t", 1]


def test_sheets_tabs(make):
    w = make(TABLE)
    assert [w.tabs.tabText(i) for i in range(w.tabs.count())] == ["data"]   # 空の最初のシートは置き換わる
    w.grid.select_range(1, 1, 2, 1)
    w.add_sheet()
    assert w.tabs.count() == 2 and w.sheet.used_rows() == 0
    w.tabs.setCurrentIndex(0)
    assert w.grid.rects() == [(1, 1, 2, 1)]
    w.remove_sheet()
    assert w.tabs.count() == 1
    w.remove_sheet()
    assert w.tabs.count() == 1 and w.sheet.used_rows() == 0
    w.undo()
    w.undo()
    assert w.tabs.count() == 2 and column(w, 0) == [0, 1, 2]
    w.tabs.moveTab(0, 1)
    QApplication.processEvents()
    assert [w.tabs.tabText(i) for i in range(2)] == [s.name for s in w.book.sheets] and w.book.sheets[1].name == "data"


def accept(monkeypatch, dialog_class, change=None):
    def run(dialog):
        if change:
            change(dialog)
        return dialog_class.DialogCode.Accepted
    monkeypatch.setattr(dialog_class, "exec", run)


def test_plot_and_edit(make, monkeypatch, no_boxes):
    w = make([["t", "a", "b"], [0, 1, 2], [1, 3, 4]])
    accept(monkeypatch, dialogs.PlotDialog)
    w.plot_selection()                                    # 1つのセルだけなら表の全体
    assert [(d.name, d.x_col_name) for d in w.ctx.datasets()] == [("a", "t"), ("b", "t")]
    assert w.ctx.datasets()[0].color != w.ctx.datasets()[1].color
    w.grid.set_active(1, 1)
    type_text(w, "100")
    press(w, K.Key_Return)
    assert list(w.ctx.datasets()[0].y_data) == [100, 3]
    assert w.ctx.undo_descriptions == ["シートの範囲からプロット"]


def test_plot_dialog_roles(make, monkeypatch, no_boxes):
    w = make([[0, 1, 0, 5], [1, 3, 2, 6]])

    def change(dialog):
        assert not dialog.header_check.isChecked()
        dialog.role_combos[2].setCurrentIndex(dialog.role_combos[2].findData("x"))
        dialog.link_check.setChecked(False)

    accept(monkeypatch, dialogs.PlotDialog, change)
    w.grid.select_range(0, 0, 1, 3)
    w.plot_selection()
    a, b = w.ctx.datasets()
    assert list(a.x_data) == [0, 1] and list(b.x_data) == [0, 2] and w.book.links == []


def test_plot_dialog_can_merge_the_columns(make, monkeypatch, no_boxes):
    w = make([["t", "a", "b"], [0, 1, 2], [1, 3, 4]])

    def change(dialog):
        assert dialog.split_choice.isChecked() and "2 個" in dialog.summary.text()
        dialog.merge_choice.setChecked(True)
        assert "1 個" in dialog.summary.text() and "「a」" in dialog.hint.text()
        dialog.role_combos[2].setCurrentIndex(dialog.role_combos[2].findData("-"))
        assert not dialog.merge_choice.isEnabled() and not dialog.is_merged()   # Y が1列なら選ぶ意味が無い
        dialog.role_combos[2].setCurrentIndex(dialog.role_combos[2].findData("y"))

    accept(monkeypatch, dialogs.PlotDialog, change)
    w.plot_selection()
    ds, = w.ctx.datasets()
    assert (list(ds.df.columns), ds.y_col_name) == (["t", "a", "b"], "a")
    w.grid.set_active(1, 2)
    type_text(w, "7")
    press(w, K.Key_Return)
    assert list(ds.df["b"]) == [7, 4]


def test_plot_of_nothing_is_refused(make, no_boxes):
    w = make()
    w.plot_selection()
    assert no_boxes == ["選んだ範囲に値がありません。"] and w.ctx.datasets() == []


def test_conflict_bar(make, monkeypatch, no_boxes):
    w = make([[0, 1], [1, 3]])
    accept(monkeypatch, dialogs.PlotDialog)
    w.plot_selection()
    ds, = w.ctx.datasets()
    assert w.conflict_bar.isHidden()
    ds.df.iloc[1, 1] = 50
    w.ctx.fire_datasets_changed()
    assert not w.conflict_bar.isHidden()
    w.conflict_bar.buttons[0].click()
    assert w.conflict_bar.isHidden() and w.sheet.cell(1, 1) == 50


def test_links_dialog(make, monkeypatch, no_boxes):
    w = make([[0, 1], [1, 3]])
    accept(monkeypatch, dialogs.PlotDialog)
    w.plot_selection()
    dialog = dialogs.LinksDialog(w.manager, w.show_link_range, w)
    dialog.table.selectRow(0)
    assert dialog.table.item(0, 2).text() == "連動中"
    dialog.show_button.click()
    dialog.cut_button.click()
    assert w.book.links == [] and dialog.table.rowCount() == 0


def test_project_round_trip(make, monkeypatch, no_boxes):
    ctx = FakePluginContext()
    w = make([[0, 1], [1, 3]], ctx)
    accept(monkeypatch, dialogs.PlotDialog)
    w.plot_selection()
    data = ctx.save_project()
    assert data["sheets"][0]["name"] == "data"
    calls = []
    monkeypatch.setattr(ctx, "set_project_data", calls.append)
    w.store()
    assert calls == []                                    # 変わっていなければ渡さない
    ctx.load_project(data, ctx.datasets())
    assert column(w, 1) == [1, 3] and w.manager.state(w.book.links[0]) == links.OK
    ctx.load_project(None, [])
    assert w.book.is_blank()


def test_newer_project_data_is_never_overwritten(make):
    ctx = FakePluginContext(project_data={"format": 99})
    w = make(None, ctx)
    assert w.locked and not w.locked_bar.isHidden()
    type_text(w, "1")
    press(w, K.Key_Return)
    assert w.sheet.cell(0, 0) is None
    w.store()
    assert ctx.project_data() == {"format": 99}


def test_open_files_and_export(make, monkeypatch, no_boxes, tmp_path):
    w = make()
    book = str(tmp_path / "in.xlsx")
    fileio.write_xlsx(book, [("one", TABLE, None), ("two", [["a"], [1]], None)])
    w.open_files([book, str(tmp_path / "none.csv")])
    assert [s.name for s in w.book.sheets] == ["one", "two"] and len(no_boxes) == 1
    assert w.sheet.name == "one"

    def save(extension, scope=None):
        path = str(tmp_path / f"out{extension}")
        accept(monkeypatch, dialogs.ExportDialog,
               lambda d: scope and d.scope_buttons[scope].setChecked(True))
        monkeypatch.setattr(window_module.QFileDialog, "getSaveFileName",
                            lambda *a, **k: (os.path.splitext(path)[0], f"x (*{extension})"))
        w.export()
        return fileio.read_file(path)

    assert save(".csv")[0].rows == TABLE
    assert [t.name for t in save(".xlsx", "all")] == ["one", "two"]
    w.grid.select_range(0, 1, 1, 1)
    monkeypatch.setattr(w, "_confirm_overwrite", lambda path, *_a: True)
    assert save(".csv", "selection")[0].rows == [[10], [11]]


def test_open_dataset(make, monkeypatch, no_boxes):
    import pandas as pd
    from graphica.plugin import Dataset
    ds = Dataset(name="s", df=pd.DataFrame({"x": [1.0, 2.0], "y": [3.0, 4.0]}), x_col_name="x", y_col_name="y")
    w = make(None, FakePluginContext(datasets=[ds]))
    accept(monkeypatch, dialogs.DatasetsDialog, lambda d: d.list.selectAll())
    w.open_datasets()
    assert [c.name for c in w.sheet.columns] == ["x", "y"] and len(w.book.sheets) == 1
    w.grid.set_active(0, 1)
    type_text(w, "30")
    press(w, K.Key_Return)
    assert ds.df["y"].tolist() == [30, 4] and no_boxes == []
    w.open_datasets()                                     # もう開いているものは増やさない
    assert len(w.book.sheets) == 1


def test_text_options_dialog(make, tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"1;2\n3;4\n")
    dialog = dialogs.TextOptionsDialog(str(path), {"encoding": "utf-8-sig", "delimiter": ","})
    assert dialog.table_data.rows == [["1;2"], ["3;4"]]
    dialog.delimiter_combo.setCurrentIndex(dialog.delimiter_combo.findData(";"))
    assert dialog.table_data.rows == [[1, 2], [3, 4]] and dialog.preview.columnCount() == 2


def test_buttons_have_icons_that_follow_the_theme(make, monkeypatch):
    from PySide6.QtCore import QEvent
    from data_sheet.buttons import IconButton
    w = make()
    buttons = w.findChildren(IconButton)
    assert len(buttons) == 22 and all(not b.icon().isNull() for b in buttons)

    def pixels(button):
        return button.icon().pixmap(button.iconSize()).toImage()

    before = pixels(buttons[0])
    monkeypatch.setattr(window_module.ui, "theme_color", lambda _name: "#ff0000")
    QApplication.sendEvent(buttons[0], QEvent(QEvent.Type.StyleChange))
    assert pixels(buttons[0]) != before


def test_calling_the_sheet_restores_a_minimized_window(make):
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    ctx = FakePluginContext()
    type(ctx).parent_widget, original = property(lambda _self: parent), type(ctx).parent_widget
    try:
        w = window_module.open_window(ctx)
        w.showMinimized()
        assert window_module.open_window(ctx) is w and not w.isMinimized() and w.isVisible()
        w.close()
        assert window_module.open_window(ctx) is w and w.isVisible()
    finally:
        type(ctx).parent_widget = original
        parent.deleteLater()


def test_add_button_sits_next_to_the_last_tab(make):
    w = make()
    for _ in range(3):
        QApplication.processEvents()
        gap = w.add_button.geometry().left() - w.tabs.mapTo(w, w.tabs.tabRect(w.tabs.count() - 1).topRight()).x()
        assert 0 <= gap <= 12
        w.add_sheet()
    for _ in range(30):
        w.add_sheet()
    QApplication.processEvents()
    assert w.add_button.geometry().right() < w.address_label.geometry().left() + 1 and w.width() < 1200


def test_plot_dialog_does_not_move_when_the_choice_changes(make):
    w = make([["t", "とても長い名前の電流の列 (mA/cm2)", "b"], [0, 1, "x"], [1, 3, 4]])
    dialog = dialogs.PlotDialog(w.sheet, [0, 1, 2], 0, None, w)
    dialog.resize(dialog.minimumWidth(), 420)
    dialog.show()
    places = []
    for button in (dialog.split_choice, dialog.merge_choice):
        button.click()
        QApplication.processEvents()
        places.append((dialog.link_check.geometry(), dialog.hint.geometry(), dialog.size()))
        assert dialog.hint.sizeHint().width() <= dialog.hint.width()
    assert places[0] == places[1]
    dialog.close()


def test_export_dialog_scope(make):
    dialog = dialogs.ExportDialog("CV", None, 1, False)
    assert dialog.scope() == "sheet" and not dialog.scope_buttons["selection"].isEnabled()
    dialog = dialogs.ExportDialog("CV", "A1:B2", 2, False)
    dialog.scope_buttons["all"].click()
    assert dialog.scope() == "all" and not dialog.scope_buttons["sheet"].isChecked()
