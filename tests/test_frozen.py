"""ウィンドウ枠の固定: 縦横にスクロールした状態での選択、編集、見出し、描画、保存。"""
import json

import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pytest.importorskip("graphica.plugin")
pytest.importorskip("PySide6.QtCore")

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from data_sheet import storage
from data_sheet import window as window_module
from data_sheet.formula_edit import FormulaInput
from driver import LEFT, K, M

ROWS = [[r * 100 + c for c in range(12)] for r in range(60)]
TOP, ACROSS = 20, 250
COUNTS = [(r, c) for r in range(3) for c in range(3)]
every_count = pytest.mark.parametrize("rows, cols", COUNTS)


class Frozen:
    """固定してスクロールした表。位置は grid.visualRect に頼らず、見出しの寸法から求める。"""

    def __init__(self, d, rows, cols, size=(700, 500)):
        self.d, self.w, self.g = d, d.w, d.w.grid
        self.side, self.header = self.g.verticalHeader(), self.g.horizontalHeader()
        self.w.resize(*size)
        QApplication.processEvents()
        self.w.freeze(rows, cols)
        self.scroll()

    def scroll(self, top=TOP, across=ACROSS):
        self.g.verticalScrollBar().setValue(top)
        self.g.horizontalScrollBar().setValue(across)
        QApplication.processEvents()

    @property
    def bars(self):
        return self.g.verticalScrollBar().value(), self.g.horizontalScrollBar().value()

    @staticmethod
    def start(header, section):
        return header.sectionPosition(section) - (0 if section < header.frozen else header.offset())

    def rect(self, row, col):
        return QRect(self.start(self.header, col), self.start(self.side, row),
                     self.header.sectionSize(col) - 1, self.side.sectionSize(row) - 1)

    def spot(self, row, col):
        return self.rect(row, col).center()

    def visible_cells(self):
        """左上の隅、固定した行、固定した列、残りから1つずつ。"""
        return [(r, c) for r in ({0, self.side.frozen - 1} if self.side.frozen else set()) | {TOP + 5}
                for c in ({0, self.header.frozen - 1} if self.header.frozen else set()) | {5}]

    def is_uncovered(self, row, col):
        """セルの全体が見えていて、固定した行・列の下に隠れていない。"""
        rect, area = self.rect(row, col), self.g.viewport().rect()
        left = 0 if col < self.header.frozen else self.header.sectionPosition(self.header.frozen)
        top = 0 if row < self.side.frozen else self.side.sectionPosition(self.side.frozen)
        return rect.left() >= left and rect.top() >= top and area.contains(rect)

    def click(self, row, col, modifiers=M.NoModifier):
        QTest.mouseClick(self.g.viewport(), LEFT, modifiers, self.spot(row, col))

    def head(self, section, side=False):
        if side:
            return QPoint(6, self.start(self.side, section) + self.side.sectionSize(section) // 2)
        return QPoint(self.start(self.header, section) + self.header.sectionSize(section) // 2, self.header.height() - 8)

    def screen(self):
        """描き直しを頼まずに、今画面に出ているもの。"""
        QApplication.processEvents()
        return self.w.screen().grabWindow(self.w.winId()).toImage().convertToFormat(QImage.Format.Format_RGB32)


def move(widget, position, buttons=LEFT):
    event = QMouseEvent(QMouseEvent.Type.MouseMove, position.toPointF(), widget.mapToGlobal(position).toPointF(),
                        Qt.MouseButton.NoButton, buttons, M.NoModifier)
    QApplication.sendEvent(widget, event)


def drag(widget, *path):
    QTest.mousePress(widget, LEFT, M.NoModifier, path[0])
    for position in path[1:]:
        move(widget, position)
    QTest.mouseRelease(widget, LEFT, M.NoModifier, path[-1])


@pytest.fixture
def freeze(drive):  # noqa: F811
    return lambda rows, cols, **kwargs: Frozen(drive(ROWS), rows, cols, **kwargs)


# 選択と編集

@every_count
def test_clicking_selects_the_cell_that_is_shown_there(freeze, rows, cols):
    f = freeze(rows, cols)
    assert (f.side.frozen, f.header.frozen) == (rows, cols) and f.bars == (TOP, ACROSS)
    for cell in f.visible_cells():
        f.click(*cell)
        assert f.g.active() == cell and f.g.visualRect(f.g.model().index(*cell)) == f.rect(*cell)
        assert f.bars == (TOP, ACROSS)


@every_count
def test_shift_click_and_dragging_select_across_the_edge(freeze, rows, cols):
    f = freeze(rows, cols)
    first, last = (0 if rows else TOP + 2, 0 if cols else 4), (TOP + 6, 6)
    chosen = [(*first, *last)]
    f.click(*first)
    f.click(*last, M.ShiftModifier)
    assert f.g.rects() == chosen and f.g.active() == first and f.g.extent() == last
    f.click(TOP + 9, 5)
    drag(f.g.viewport(), f.spot(*first), f.spot(TOP + 4, 5), f.spot(*last))
    assert f.g.rects() == chosen and f.g.active() == first and f.g.extent() == last
    drag(f.g.viewport(), f.spot(*last), f.spot(TOP + 4, 5), f.spot(*first))
    assert f.g.rects() == chosen and f.g.active() == last and f.bars == (TOP, ACROSS)


def test_dragging_keeps_its_start_while_the_table_scrolls(freeze):
    f = freeze(2, 1)
    QTest.mousePress(f.g.viewport(), LEFT, M.NoModifier, f.spot(TOP + 10, 5))
    found = []
    for top in range(TOP, TOP + 13):
        f.g.verticalScrollBar().setValue(top)
        move(f.g.viewport(), f.spot(top + 13, 6))
        found.append(f.g.rects())
    QTest.mouseRelease(f.g.viewport(), LEFT, M.NoModifier, f.spot(TOP + 25, 6))
    assert found == [[(TOP + 10, 5, top + 13, 6)] for top in range(TOP, TOP + 13)]


@every_count
def test_the_editor_opens_on_the_cell(freeze, rows, cols):
    f = freeze(rows, cols)
    for cell in f.visible_cells():
        f.click(*cell)
        QTest.mouseDClick(f.g.viewport(), LEFT, M.NoModifier, f.spot(*cell))
        editor = QApplication.focusWidget()
        assert isinstance(editor, FormulaInput) and editor.text() == str(ROWS[cell[0]][cell[1]])
        assert editor.geometry().topLeft() == f.rect(*cell).topLeft()
        f.d.key(K.Key_Escape)
        f.d.type("7")
        editor = QApplication.focusWidget()
        assert editor.text() == "7" and editor.geometry().topLeft() == f.rect(*cell).topLeft()
        f.d.key(K.Key_Tab)
        assert f.d.value(*cell) == 7
        f.scroll()


def test_the_editor_of_a_frozen_cell_stays_while_scrolling(freeze):
    f = freeze(2, 1)
    f.click(1, 0)
    f.d.type("7")
    f.scroll(TOP + 5, ACROSS + 50)
    assert QApplication.focusWidget().geometry().topLeft() == f.rect(1, 0).topLeft() == QPoint(0, f.side.sectionSize(0))
    f.d.key(K.Key_Return)
    assert f.d.value(1, 0) == 7


def test_the_editor_does_not_cover_the_frozen_rows(freeze):
    f = freeze(2, 1)
    f.click(TOP + 4, 5)
    f.d.type("7")
    editor = QApplication.focusWidget()
    f.scroll(TOP + 3)                   # 編集中のセルが、ちょうど固定した2行目の裏に来る
    height = f.side.sectionPosition(2)
    assert editor.isVisible() and editor.mask().translated(editor.pos()).boundingRect().top() >= height


def test_pointing_at_frozen_cells_while_typing_a_formula(freeze):
    f = freeze(2, 2)
    f.click(TOP + 5, 6)
    f.d.type("=")
    f.click(1, 0)
    assert QApplication.focusWidget().text() == "=A2"
    f.d.type("+")
    f.click(0, 5)
    f.d.type("+")
    f.click(TOP + 6, 1)
    f.d.type("+SUM(")
    drag(f.g.viewport(), f.spot(1, 5), f.spot(TOP + 4, 5))
    assert QApplication.focusWidget().text() == "=A2+F1+B27+SUM(F2:F25" and f.bars == (TOP, ACROSS)
    f.d.key(K.Key_Return)
    assert f.d.text(TOP + 5, 6) == "=A2+F1+B27+SUM(F2:F25)"


@every_count
def test_dragging_the_fill_handle(freeze, rows, cols):
    f = freeze(rows, cols)
    for row, col in f.visible_cells():
        f.click(row, col)
        handle = f.g.handle_point()
        assert handle == f.rect(row, col).bottomRight()
        drag(f.g.viewport(), handle, f.spot(TOP + 8, col))
        assert {f.d.value(r, col) for r in range(row, TOP + 9)} == {ROWS[row][col]}
        assert f.g.rects() == [(row, col, TOP + 8, col)]
        f.w.undo()
        f.scroll()


def test_the_fill_handle_is_not_grabbed_under_the_frozen_rows(freeze):
    f = freeze(2, 1)
    f.g.set_active(TOP + 1, 5)
    f.scroll()
    assert f.g.handle_point() is None
    drag(f.g.viewport(), f.rect(1, 5).bottomRight() - QPoint(2, 2), f.spot(TOP + 6, 5))
    assert f.g.active() == (1, 5) and f.d.value(TOP + 6, 5) == ROWS[TOP + 6][5]


def test_right_click_keeps_the_selection_and_picks_the_section_shown(freeze, monkeypatch):
    f = freeze(2, 2)
    shown = []
    monkeypatch.setattr(f.w, "_popup", lambda names, position: shown.append(position))
    f.click(1, 1)
    QTest.mouseClick(f.g.viewport(), Qt.MouseButton.RightButton, M.NoModifier, f.spot(1, 5))
    f.w._cell_menu(f.spot(1, 5))
    assert f.g.active() == (1, 5) and shown == [f.g.viewport().mapToGlobal(f.spot(1, 5))]
    f.w._column_menu(f.head(1))
    assert f.g.is_whole_columns() and [r[1::2] for r in f.g.rects()] == [(1, 1)]
    f.w._row_menu(f.head(0, side=True))
    assert f.g.is_whole_rows() and [r[::2] for r in f.g.rects()] == [(0, 0)]


# キー

@every_count
def test_keys_never_leave_the_active_cell_under_the_frozen_part(freeze, rows, cols):
    f = freeze(rows, cols)
    f.click(TOP + 8, 6)
    path = [K.Key_Up] * 12 + [K.Key_Left] * 4 + [K.Key_PageDown] * 3 + [K.Key_Right] * 6 + [K.Key_PageUp] * 2 \
        + [K.Key_Down] * 3 + [K.Key_Left] * 3
    for key in path:
        f.d.key(key)
        assert f.is_uncovered(*f.g.active()), (key, f.g.active(), f.bars)
    for key in (K.Key_Down, K.Key_Right, K.Key_Up, K.Key_Left, K.Key_End, K.Key_Home, K.Key_Down):
        f.d.key(key, modifiers=M.ControlModifier)
        assert f.is_uncovered(*f.g.active()), (key, f.g.active(), f.bars)
    f.d.key(K.Key_Home, modifiers=M.ControlModifier)
    assert f.g.active() == (0, 0)


def test_moving_into_the_frozen_part_does_not_scroll_the_rest(freeze):
    f = freeze(2, 2)
    f.g.set_active(TOP + 5, 5)
    f.scroll()
    f.d.key(K.Key_Home)
    assert f.g.active() == (TOP + 5, 0) and f.bars == (TOP, ACROSS)
    f.d.key(K.Key_Up, modifiers=M.ControlModifier)
    assert f.g.active() == (0, 0) and f.bars == (TOP, ACROSS)
    f.d.key(K.Key_Down, K.Key_Right)
    assert f.g.active() == (1, 1) and f.bars == (TOP, ACROSS)
    f.d.key(K.Key_Down)                 # 固定の外へ出ると、すぐ下の行まで戻る
    assert f.g.active() == (2, 1) and f.bars == (0, ACROSS)


def test_page_down_does_not_skip_rows(freeze):
    f = freeze(6, 0)
    f.g.set_active(6, 5)
    f.scroll(0)
    seen = set()
    for _ in range(4):
        seen |= {r for r in range(6, 60) if f.is_uncovered(r, 5)}
        f.d.key(K.Key_PageDown)
    assert seen == set(range(6, max(seen) + 1))


# 見出し

@every_count
def test_pressing_a_header_selects_the_column_or_row_shown_there(freeze, rows, cols):
    f = freeze(rows, cols)
    for col in {0, cols - 1, 5, 6} if cols else {4, 6}:
        QTest.mouseClick(f.header.viewport(), LEFT, M.NoModifier, f.head(col))
        assert f.g.is_whole_columns() and [r[1::2] for r in f.g.rects()] == [(col, col)]
        f.g.set_active(TOP + 5, 5)
        f.scroll()
    for row in {0, rows - 1, TOP + 3} if rows else {TOP + 3}:
        QTest.mouseClick(f.side.viewport(), LEFT, M.NoModifier, f.head(row, side=True))
        assert f.g.is_whole_rows() and [r[::2] for r in f.g.rects()] == [(row, row)]
        f.g.set_active(TOP + 5, 5)
        f.scroll()


@pytest.mark.parametrize("side", [False, True])
def test_pressing_a_header_keeps_the_view_and_shows_the_active_cell(freeze, side):
    f = freeze(2, 2)
    header, section = (f.side, TOP + 6) if side else (f.header, 5)
    QTest.mouseClick(header.viewport(), LEFT, M.NoModifier, f.head(section, side))
    assert f.bars == (TOP, ACROSS) and f.is_uncovered(*f.g.active())


def test_dragging_over_the_headers_selects_across_the_edge(freeze):
    f = freeze(2, 2)
    drag(f.header.viewport(), f.head(1), f.head(4), f.head(5))
    assert f.g.is_whole_columns() and [r[1::2] for r in f.g.rects()] == [(1, 5)]
    f.g.set_active(TOP + 5, 5)
    f.scroll()
    drag(f.side.viewport(), f.head(1, True), f.head(TOP + 4, True), f.head(TOP + 5, True))
    assert f.g.is_whole_rows() and [r[::2] for r in f.g.rects()] == [(1, TOP + 5)]


@pytest.mark.parametrize("across", [
    0, pytest.param(ACROSS)])
def test_dragging_the_edge_of_a_frozen_column(freeze, across):
    f = freeze(0, 2)
    f.scroll(0, across)
    view, edge = f.header.viewport(), QPoint(f.header.sectionSize(0) - 2, 10)
    move(view, edge, Qt.MouseButton.NoButton)
    shape = view.cursor().shape()
    drag(view, edge, edge + QPoint(15, 0), edge + QPoint(30, 0))
    assert f.header.sectionSize(0) == window_module.DEFAULT_COLUMN_WIDTH + 30 and shape == Qt.CursorShape.SplitHCursor


def test_dragging_the_edge_of_other_columns(freeze):
    f = freeze(0, 2)
    edge = QPoint(f.start(f.header, 6) - 2, 10)
    drag(f.header.viewport(), edge, edge + QPoint(30, 0))
    widths = [f.header.sectionSize(c) - window_module.DEFAULT_COLUMN_WIDTH for c in range(8)]
    assert widths == [0, 0, 0, 0, 0, 30, 0, 0]


def test_renaming_a_frozen_column(freeze):
    f = freeze(2, 2)
    QTest.mouseDClick(f.header.viewport(), LEFT, M.NoModifier, f.head(1))
    editor = f.header._editor
    assert editor.x() == f.start(f.header, 1) and f.bars[1] == ACROSS
    editor.setText("電圧")
    QTest.keyClick(editor, K.Key_Return)
    assert f.w.sheet.column_name(1) == "電圧"
    QTest.mouseDClick(f.header.viewport(), LEFT, M.NoModifier, f.head(5))
    assert f.header._editor.property("section") == 5 and f.header._editor.x() == f.start(f.header, 5)
    f.header.finish_editing(commit=False)


def test_the_name_editor_of_a_frozen_column_stays_while_scrolling(freeze):
    f = freeze(0, 2)
    f.header.edit_name(1)
    f.scroll(TOP, ACROSS + 60)
    assert f.header._editor.x() == f.start(f.header, 1)


def test_dragging_columns_in_and_out_of_the_frozen_part(freeze):
    f = freeze(0, 2)

    def names():
        return [f.w.sheet.cell(0, c) for c in range(7)]

    f.g.select_columns(5, 1)
    f.scroll()
    drag(f.header.viewport(), f.head(5), f.head(3), f.head(0) - QPoint(20, 0))
    assert names() == [5, 0, 1, 2, 3, 4, 6] and [r[1::2] for r in f.g.rects()] == [(0, 0)]
    f.w.undo()
    f.g.select_columns(0, 1)
    f.scroll()
    drag(f.header.viewport(), f.head(0), f.head(4), f.head(5) + QPoint(20, 0))
    assert names() == [1, 2, 3, 4, 5, 0, 6]
    assert f.header.frozen == 2


def test_the_drop_line_at_the_edge_of_the_frozen_columns(freeze):
    f = freeze(0, 2)
    f.g.select_columns(5, 1)
    f.scroll()
    QTest.mousePress(f.header.viewport(), LEFT, M.NoModifier, f.head(5))
    move(f.header.viewport(), f.head(1) + QPoint(20, 0))
    target, line = f.header._drop_at, f.header._edge_x(f.header._drop_at)
    QTest.mouseRelease(f.header.viewport(), LEFT, M.NoModifier, f.head(1) + QPoint(20, 0))
    assert target == 2 and line == f.header.sectionPosition(2)


# シート、保存、大きさ

def test_each_sheet_keeps_its_own_and_it_is_saved(freeze):
    f = freeze(2, 1)
    first = f.w.sheet
    f.w.add_sheet()
    second = f.w.sheet
    assert (f.side.frozen, f.header.frozen) == (0, 0)
    f.w.freeze(0, 2)
    f.d.show(first)
    assert (f.side.frozen, f.header.frozen) == (2, 1) and f.bars == (TOP, ACROSS)
    f.d.show(second)
    assert (f.side.frozen, f.header.frozen) == (0, 2)
    saved = json.loads(json.dumps(storage.to_data(f.w.book)))
    assert [s.frozen for s in storage.from_data(saved).sheets] == [(2, 1), (0, 2)]
    f.w.freeze(0, 0)
    saved = json.loads(json.dumps(storage.to_data(f.w.book)))
    assert [s.frozen for s in storage.from_data(saved).sheets] == [(2, 1), (0, 0)]


def test_a_project_opens_with_the_frozen_part(freeze):
    f = freeze(2, 1)
    before = f.w._stored_revision
    f.w.store()
    assert f.w._stored_revision != before
    f.w.freeze(0, 0)
    f.w.load()
    assert f.w.sheet.frozen == (2, 1) and (f.side.frozen, f.header.frozen) == (2, 1)


def test_unfreezing_brings_back_the_normal_table(freeze):
    f = freeze(2, 2)
    f.w.freeze(0, 0)
    assert (f.side.frozen, f.header.frozen) == (0, 0) and f.bars == (TOP, ACROSS)
    f.click(TOP + 1, 5)
    assert f.g.active() == (TOP + 1, 5)
    f.w.freeze(0, 0)
    assert "選んでください" in f.d.notes[-1]


def test_a_small_window_freezes_what_fits(freeze):
    f = freeze(8, 4, size=(900, 600))
    assert (f.side.frozen, f.header.frozen) == (8, 4)
    f.w.resize(450, 300)
    QApplication.processEvents()
    area = f.g.viewport().size()
    assert 0 < f.side.frozen < 8 and 0 < f.header.frozen < 4 and f.w.sheet.frozen == (8, 4)
    assert f.side.sectionPosition(f.side.frozen) < area.height()
    assert f.header.sectionPosition(f.header.frozen) < area.width()
    f.w.freeze(8, 4)
    assert "入りきらない" in f.d.notes[-1]
    f.w.resize(900, 600)
    QApplication.processEvents()
    assert (f.side.frozen, f.header.frozen) == (8, 4)


def test_wide_columns_are_counted_when_the_sheet_is_shown_again(freeze):
    f = freeze(0, 2)
    first = f.w.sheet
    f.header.resizeSection(0, 300)
    f.header.resizeSection(1, 300)
    assert f.header.frozen == 1         # 2列では表の7割を超える
    f.w.add_sheet()
    f.d.show(first)
    assert f.header.sectionSize(1) == 300 and f.header.frozen == 1


@every_count
def test_inserting_and_deleting_keeps_working(freeze, rows, cols):
    f = freeze(rows, cols)
    for select, insert, delete in (
            (lambda: f.g.select_range(0, 0, 1, f.g.model().columnCount() - 1), f.w.insert_rows, f.w.delete_rows),
            (lambda: f.g.select_columns(0, 2), f.w.insert_columns, f.w.delete_columns)):
        select()
        insert(False)
        f.scroll()
        assert (f.side.frozen, f.header.frozen) == (rows, cols)
        f.click(TOP + 5, 5)
        assert f.g.active() == (TOP + 5, 5)
        f.w.undo()
        select()
        delete()
        f.scroll()
        f.g.grab()
        f.w.undo()
    assert f.d.value(0, 0) == 0 and f.d.value(59, 11) == 5911


# 描画

def different(a, b):
    return {(x, y) for y in range(a.height()) for x in range(a.width()) if a.pixel(x, y) != b.pixel(x, y)}


def test_frozen_cells_look_like_the_others(freeze):
    f = freeze(0, 0, size=(500, 330))
    f.g.set_active(8, 3)
    f.w.model.found = frozenset({(0, 2), (4, 0)})
    f.scroll(0, 0)
    plain = f.g.viewport().grab().toImage()
    f.w.freeze(2, 1)
    lines = (f.header.sectionPosition(1) - 1, f.side.sectionPosition(2) - 1)
    frozen = f.g.viewport().grab().toImage()
    found = different(plain, frozen)
    assert found and all(x == lines[0] or y == lines[1] for x, y in found)      # 違うのは境目の線だけ


def test_the_selection_has_the_same_color_in_the_frozen_part(freeze):
    f = freeze(2, 1, size=(500, 330))
    palette = f.g.palette()             # 本体の配色と同じく、選択の色を半透明にする
    palette.setColor(QPalette.ColorRole.Highlight, QColor(0, 90, 100, 60))
    f.g.setPalette(palette)
    f.g.select_range(0, 0, 4, 3)
    f.scroll(0, 0)
    image = f.g.viewport().grab().toImage()
    colors = {image.pixel(f.rect(*cell).topLeft() + QPoint(8, 3)) for cell in ((1, 2), (3, 0), (3, 2))}
    assert len(colors) == 1


@pytest.mark.parametrize("change", [
    lambda f: f.g.set_active(0, 0), lambda f: f.g.select_range(1, 0, TOP + 5, 5), lambda f: f.scroll(TOP + 4, 330),
    lambda f: f.w.freeze(1, 2),
    pytest.param(lambda f: f.w.freeze(0, 0))],
    ids=["active", "select", "scroll", "refreeze", "unfreeze"])
def test_nothing_old_stays_on_the_screen(freeze, change):
    f = freeze(2, 1, size=(500, 330))
    f.g.set_active(TOP + 5, 5)
    f.scroll()
    before = f.screen()
    change(f)
    shown = f.screen()
    for part in (f.g, f.header, f.side):
        part.viewport().update()
    area = QRect(f.g.mapTo(f.w, QPoint(0, 0)), f.g.size())
    assert before != shown and f.screen().copy(area) == shown.copy(area)
