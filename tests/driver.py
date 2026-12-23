"""画面のテストで、マウスとキーで表を動かす道具。"""
import time

from data_sheet import fileio
from data_sheet.window import SheetWindow
from graphica.plugin.testing import FakePluginContext
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

K, M = Qt.Key, Qt.KeyboardModifier
LEFT = Qt.MouseButton.LeftButton
TABLE = [[1, 10], [2, 20], [3, 30]]


def wait_until(condition, seconds=5):
    """condition が成り立つまで待つ。決まった時間だけ待つと、遅いマシン(CI)で落ちる。"""
    limit = time.monotonic() + seconds
    while not condition() and time.monotonic() < limit:
        QTest.qWait(10)
    return condition()


class Driver:
    def __init__(self, rows=TABLE, ctx=None):
        self.w = SheetWindow(ctx or FakePluginContext())
        if rows is not None:
            self.w._add_tables([fileio.TableData("data", [list(r) for r in rows])])
        self.w.show()
        self.w.activateWindow()
        self.w.grid.setFocus()
        QApplication.processEvents()

    def key(self, *keys, modifiers=M.NoModifier):
        for key in keys:
            QTest.keyClick(QApplication.focusWidget() or self.w.grid, key, modifiers)

    def type(self, text):
        for ch in text:
            QTest.keyClicks(QApplication.focusWidget() or self.w.grid, ch)

    def point(self, row, col):
        return self.w.grid.visualRect(self.w.model.index(row, col)).center()

    def click(self, row, col, modifiers=M.NoModifier):
        QTest.mouseClick(self.w.grid.viewport(), LEFT, modifiers, self.point(row, col))

    def drag(self, start, end):
        view = self.w.grid.viewport()
        QTest.mousePress(view, LEFT, M.NoModifier, self.point(*start))
        position = QPoint(self.point(*end))
        event = QMouseEvent(QMouseEvent.Type.MouseMove, position.toPointF(), view.mapToGlobal(position).toPointF(),
                            Qt.MouseButton.NoButton, LEFT, M.NoModifier)
        QApplication.sendEvent(view, event)
        QTest.mouseRelease(view, LEFT, M.NoModifier, position)

    def at(self, row, col):
        self.w.grid.set_active(row, col)

    def show(self, sheet):
        self.w.book.active_id = sheet.id
        self.w._show_active_sheet()

    def text(self, row, col):
        return self.w._formula_text(row, col)

    def value(self, row, col):
        return self.w.sheet.cell(row, col)

    @property
    def bar(self):
        return self.w.formula_bar.input
