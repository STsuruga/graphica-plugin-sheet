"""表の部品: モデル、列の見出し(記号と名前)、Excel と同じキー操作のビュー。

QTableView と QAbstractTableModel なので、描くのは見えているセルだけ。編集はすべて host(ウィンドウ)に頼む。
"""
import datetime as dt

from graphica.plugin import ui
from PySide6.QtCore import (
    QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QRect, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemDelegate, QAbstractItemView, QApplication, QHeaderView, QLineEdit, QStyle, QStyledItemDelegate,
    QStyleOptionHeader, QTableView,
)

from . import ranges
from .address import column_letters
from .values import display_text, edit_text, is_number

MIN_ROWS, MIN_COLUMNS = 100, 26
SPARE_ROWS, SPARE_COLUMNS = 50, 5
DEFAULT_COLUMN_WIDTH = 96

_ARROWS = {
    Qt.Key.Key_Up: (-1, 0), Qt.Key.Key_Down: (1, 0), Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1),
}
_Select = QItemSelectionModel.SelectionFlag
# 選択のたびにセルの数だけ聞かれるので、その場で組み立てない
_CELL_FLAGS = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable


class SheetModel(QAbstractTableModel):
    """データより広い表を見せる(空の行と列に続けて書けるように)。大きさは増えるだけで、シートを替えると戻る。"""

    def __init__(self, sheet, parent=None):
        super().__init__(parent)
        self.sheet = sheet
        self.edit_cell = lambda row, col, text: None
        self._rows, self._cols = self._wanted_size()

    def _wanted_size(self):
        return (max(MIN_ROWS, self.sheet.row_count + SPARE_ROWS),
                max(MIN_COLUMNS, self.sheet.column_count + SPARE_COLUMNS))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._rows

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._cols

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return display_text(self.sheet.cell(index.row(), index.column()))
        if role == Qt.ItemDataRole.EditRole:
            return edit_text(self.sheet.cell(index.row(), index.column()))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            value = self.sheet.cell(index.row(), index.column())
            side = Qt.AlignmentFlag.AlignRight if is_number(value) or isinstance(value, dt.datetime) \
                else Qt.AlignmentFlag.AlignHCenter if isinstance(value, bool) else Qt.AlignmentFlag.AlignLeft
            return side | Qt.AlignmentFlag.AlignVCenter
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole:
            return False
        self.edit_cell(index.row(), index.column(), value)
        return True

    def flags(self, index):
        return _CELL_FLAGS

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return column_letters(section) if orientation == Qt.Orientation.Horizontal else str(section + 1)
        if role == Qt.ItemDataRole.ToolTipRole and orientation == Qt.Orientation.Horizontal:
            return self.sheet.column_name(section) or None
        return None

    def set_sheet(self, sheet):
        self.beginResetModel()
        self.sheet = sheet
        self._rows, self._cols = self._wanted_size()
        self.endResetModel()

    def grow_to(self, rows, cols):
        if rows > self._rows:
            self.beginInsertRows(QModelIndex(), self._rows, rows - 1)
            self._rows = rows
            self.endInsertRows()
        if cols > self._cols:
            self.beginInsertColumns(QModelIndex(), self._cols, cols - 1)
            self._cols = cols
            self.endInsertColumns()

    def refresh(self):
        """中身が変わったあとに呼ぶ。選択と表示位置はそのまま。"""
        self.grow_to(*self._wanted_size())
        self.dataChanged.emit(self.index(0, 0), self.index(self._rows - 1, self._cols - 1))
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, self._cols - 1)


class ColumnHeader(QHeaderView):
    """上に記号、下に名前。ダブルクリックか F2 で名前を編集し、選んだ列をドラッグすると並べ替える。"""

    nameEdited = Signal(int, str)
    columnsDropped = Signal(int, int, int)  # 先頭の列, 列の数, 入れる位置
    _HANDLE = 5  # 幅を変える境目として扱う幅(px)

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setHighlightSections(True)
        self.setDefaultSectionSize(DEFAULT_COLUMN_WIDTH)
        self.setMinimumSectionSize(24)
        self._editor = None
        self._drag = None      # (先頭の列, 列の数, 押した x)
        self._drop_at = None

    def sizeHint(self):
        return QSize(super().sizeHint().width(), self.fontMetrics().height() * 2 + 14)

    def paintSection(self, painter, rect, logical):
        if not rect.isValid():
            return
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        # initStyleOptionForIndex は列全体の選択かどうかを全部の行に聞くので、大きな表では使えない
        option.section = logical
        option.rect = rect
        option.text = ""
        chosen = any(c0 <= logical <= c1 for _r0, c0, _r1, c1 in self.parent().rects())
        painter.save()
        self.style().drawControl(QStyle.ControlElement.CE_Header, option, painter, self)
        painter.restore()
        half = rect.height() // 2
        painter.save()
        painter.setPen(QColor(ui.theme_color("accent_fg" if chosen else "text_muted")))
        painter.drawText(rect.adjusted(4, 0, -4, -half), Qt.AlignmentFlag.AlignCenter, column_letters(logical))
        name = self.model().sheet.column_name(logical)
        if name:
            painter.setPen(QColor(ui.theme_color("text_primary")))
            text = self.fontMetrics().elidedText(name.replace("\n", " "), Qt.TextElideMode.ElideRight, rect.width() - 10)
            painter.drawText(rect.adjusted(4, half, -4, 0), Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drop_at is not None:
            x = self._edge_x(self._drop_at)
            painter = QPainter(self.viewport())
            painter.setPen(QPen(QColor(ui.theme_color("accent")), 3))
            painter.drawLine(x, 0, x, self.viewport().height())

    def _edge_x(self, column):
        if column < self.count():
            return self.sectionViewportPosition(column)
        return self.sectionViewportPosition(column - 1) + self.sectionSize(column - 1)

    def _on_handle(self, x):
        section = self.logicalIndexAt(x)
        if section < 0:
            return True
        left = self.sectionViewportPosition(section)
        return x - left < self._HANDLE or left + self.sectionSize(section) - x < self._HANDLE

    # 名前の編集

    def edit_name(self, section):
        self.finish_editing()
        view = self.parent()
        view.scrollTo(self.model().index(max(view.rowAt(0), 0), section))
        half = self.height() // 2
        editor = QLineEdit(self.viewport())
        editor.setText(self.model().sheet.column_name(section))
        editor.setPlaceholderText("名前")
        editor.setGeometry(QRect(self.sectionViewportPosition(section), half - 2,
                                 max(self.sectionSize(section), 80), self.height() - half + 2))
        editor.installEventFilter(self)
        editor.setProperty("section", section)
        self._editor = editor
        editor.show()
        editor.selectAll()
        editor.setFocus()

    def finish_editing(self, commit=True):
        editor, self._editor = self._editor, None
        if editor is None:
            return
        section, text = editor.property("section"), editor.text()
        editor.removeEventFilter(self)
        editor.hide()
        editor.deleteLater()
        if commit and text != self.model().sheet.column_name(section):
            self.nameEdited.emit(section, text)

    def eventFilter(self, watched, event):
        if watched is self._editor and watched is not None:
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()
                section = watched.property("section")
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
                    self.finish_editing(commit=key != Qt.Key.Key_Escape)
                    self.parent().setFocus()
                    return True
                if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    following = section + (1 if key == Qt.Key.Key_Tab else -1)
                    self.finish_editing()
                    if 0 <= following < self.count():
                        self.edit_name(following)
                    return True
            elif event.type() == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
                self.finish_editing()
        return super().eventFilter(watched, event)

    def mouseDoubleClickEvent(self, event):
        x = event.position().toPoint().x()
        if event.button() == Qt.MouseButton.LeftButton and not self._on_handle(x):
            self._drag = None
            self.edit_name(self.logicalIndexAt(x))
            return
        super().mouseDoubleClickEvent(event)

    # 列のドラッグ

    def mousePressEvent(self, event):
        x = event.position().toPoint().x()
        if (event.button() == Qt.MouseButton.LeftButton and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not self._on_handle(x)):
            block = self.parent().whole_column_block(self.logicalIndexAt(x))
            if block is not None:
                self._drag = (*block, x)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is None:
            super().mouseMoveEvent(event)
            return
        x = event.position().toPoint().x()
        if self._drop_at is None and abs(x - self._drag[2]) < QApplication.startDragDistance():
            return
        section = self.logicalIndexAt(x)
        if section < 0:
            section = self.count() - 1
        middle = self.sectionViewportPosition(section) + self.sectionSize(section) / 2
        self._drop_at = section + (1 if x > middle else 0)
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        self.viewport().update()

    def mouseReleaseEvent(self, event):
        if self._drag is None:
            super().mouseReleaseEvent(event)
            return
        first, count, x = self._drag
        target, self._drag, self._drop_at = self._drop_at, None, None
        self.viewport().unsetCursor()
        self.viewport().update()
        if target is None:
            # 動かさずに放した: 普通のクリックと同じく、その列だけを選ぶ
            self.parent().selectColumn(self.logicalIndexAt(x))
        elif not first <= target <= first + count:
            self.columnsDropped.emit(first, count, target)


class CellDelegate(QStyledItemDelegate):
    """確定のしかたを Excel に合わせる。打ち始めた編集では矢印キーで確定して移り、F2 の編集では文字の中を動く。"""

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setFrame(False)
        return editor

    def setEditorData(self, editor, index):
        editor.setText(index.data(Qt.ItemDataRole.EditRole))

    def setModelData(self, editor, model, index):
        if editor.text() != index.data(Qt.ItemDataRole.EditRole):
            model.setData(index, editor.text())

    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.KeyPress:
            view, key = self.parent(), event.key()
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            step = None
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                step = (-1 if shift else 1, 0)
            elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                step = (0, -1 if key == Qt.Key.Key_Backtab or shift else 1)
            elif key in _ARROWS and view.typing and not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
                step = _ARROWS[key]
            if step is not None:
                self.commitData.emit(editor)
                self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
                view.move_active(*step)
                return True
        return super().eventFilter(editor, event)


class GridView(QTableView):
    """選択の起点(アクティブセル)は currentIndex のままにし、広げた先は _extent に持つ(Excel と同じ)。

    Qt の既定では広げた先が currentIndex になり、そのまま文字を打つと選択の反対側の端に入ってしまう。
    """

    clearRequested = Signal()

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.setHorizontalHeader(ColumnHeader(self))
        self.setModel(model)
        self.setItemDelegate(CellDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setWordWrap(False)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 9)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.typing = False
        self._extent = None
        self._pressed = QModelIndex()
        self._shift_dragging = False

    # 選択

    def active(self):
        index = self.currentIndex()
        return (index.row(), index.column()) if index.isValid() else (0, 0)

    def extent(self):
        return self._extent or self.active()

    def rects(self):
        """選択範囲 (r0, c0, r1, c1) の並び。無ければアクティブセル。"""
        found = [(r.top(), r.left(), r.bottom(), r.right()) for r in self.selectionModel().selection()]
        if not found:
            row, col = self.active()
            found = [(row, col, row, col)]
        return found

    def merged_selection(self):
        """(r0, r1, 列の番号の並び)。行のそろわない範囲を選んでいれば None。"""
        return ranges.merge_rects(self.rects())

    def is_whole_columns(self):
        """選んだあとに表が下へ広がっても、データより下まで選んでいれば列全体とみなす。"""
        end = max(self.model().sheet.row_count, MIN_ROWS - 1)
        return all(r0 == 0 and r1 >= end for r0, _c0, r1, _c1 in self.rects())

    def is_whole_rows(self):
        end = max(self.model().sheet.column_count, MIN_COLUMNS - 1)
        return all(c0 == 0 and c1 >= end for _r0, c0, _r1, c1 in self.rects())

    def whole_column_block(self, column):
        """column を含む、列全体の選択のひと続き (先頭の列, 列の数)。列全体の選択でなければ None。"""
        if column < 0 or not self.selectionModel().hasSelection() or not self.is_whole_columns():
            return None
        cols = {c for _r0, c0, _r1, c1 in self.rects() for c in range(c0, c1 + 1)}
        if column not in cols:
            return None
        first = last = column
        while first - 1 in cols:
            first -= 1
        while last + 1 in cols:
            last += 1
        return first, last - first + 1

    def set_active(self, row, col):
        self.model().grow_to(row + 1, col + 1)
        self._extent = None
        self.selectionModel().setCurrentIndex(self.model().index(row, col), _Select.ClearAndSelect)

    def select_range(self, r0, c0, r1, c1, active=None):
        """active(既定は左上)を起点に選ぶ。"""
        self.model().grow_to(r1 + 1, c1 + 1)
        self._set_current_quietly(self.model().index(*(active or (r0, c0))))
        self._select_rect(r0, c0, r1, c1)
        row, col = active or (r0, c0)
        self._extent = (r1 if row == r0 else r0, c1 if col == c0 else c0)
        self.scrollTo(self.model().index(*(active or (r0, c0))))

    def select_columns(self, first, count):
        self.select_range(0, first, self.model().rowCount() - 1, first + count - 1)

    def _select_rect(self, r0, c0, r1, c1):
        model = self.model()
        self.selectionModel().select(QItemSelection(model.index(r0, c0), model.index(r1, c1)), _Select.ClearAndSelect)

    def _set_current_quietly(self, index):
        """選択と表示位置を変えずに、アクティブセルだけを移す。"""
        self.setAutoScroll(False)
        self.selectionModel().setCurrentIndex(index, _Select.NoUpdate)
        self.setAutoScroll(True)

    def extend_to(self, row, col):
        """アクティブセルから (row, col) までを選ぶ。列全体・行全体の選択は、全体のまま広げる。"""
        self.model().grow_to(row + 1, col + 1)
        has_selection = self.selectionModel().hasSelection()
        whole_columns = has_selection and self.is_whole_columns()
        whole_rows = has_selection and self.is_whole_rows()
        active_row, active_col = self.active()
        r0, r1 = sorted((active_row, row))
        c0, c1 = sorted((active_col, col))
        if whole_columns:
            r0, r1 = 0, self.model().rowCount() - 1
        if whole_rows:
            c0, c1 = 0, self.model().columnCount() - 1
        self._select_rect(r0, c0, r1, c1)
        self._extent = (row, col)
        self.scrollTo(self.model().index(row, col))

    def currentChanged(self, current, previous):
        super().currentChanged(current, previous)
        self._extent = None
        for index in (current, previous):
            self.viewport().update(self.visualRect(index).adjusted(-2, -2, 2, 2))

    def paintEvent(self, event):
        super().paintEvent(event)
        rect = self.visualRect(self.currentIndex())
        if rect.isValid():
            painter = QPainter(self.viewport())
            painter.setPen(QPen(QColor(ui.theme_color("accent")), 2))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))

    # キー

    def move_active(self, d_row, d_col):
        row, col = self.active()
        self.set_active(max(row + d_row, 0), max(col + d_col, 0))

    def _arrow_target(self, d_row, d_col, to_edge, extending):
        """広げるときは、アクティブセルの行・列の上でデータの端を探す(Excel と同じ)。"""
        active_row, active_col = self.active()
        row, col = self.extent() if extending else (active_row, active_col)
        if not to_edge:
            return max(row + d_row, 0), max(col + d_col, 0)
        sheet = self.model().sheet
        if d_row:
            return ranges.data_edge(lambda r: sheet.cell(r, active_col) is not None, row, d_row,
                                    self.model().rowCount() - 1), col
        return row, ranges.data_edge(lambda c: sheet.cell(active_row, c) is not None, col, d_col,
                                     self.model().columnCount() - 1)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if modifiers & Qt.KeyboardModifier.AltModifier:
            super().keyPressEvent(event)
            return
        target = self._navigation_target(key, ctrl, shift)
        if target is not None:
            (self.extend_to if shift else self.set_active)(*target)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.move_active(-1 if shift else 1, 0)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not ctrl:
            self.move_active(0, -1 if shift or key == Qt.Key.Key_Backtab else 1)
        elif key == Qt.Key.Key_Space and ctrl and not shift:
            row, col = self.active()
            cols = {c for _r0, c0, _r1, c1 in self.rects() for c in (c0, c1)}
            self.select_range(0, min(cols), self.model().rowCount() - 1, max(cols), active=(row, col))
        elif key == Qt.Key.Key_Space and shift and not ctrl:
            row, col = self.active()
            rows = {r for r0, _c0, r1, _c1 in self.rects() for r in (r0, r1)}
            self.select_range(min(rows), 0, max(rows), self.model().columnCount() - 1, active=(row, col))
        elif key == Qt.Key.Key_F2:
            self.start_editing()
        elif key == Qt.Key.Key_Delete:
            self.clearRequested.emit()
        elif key == Qt.Key.Key_Backspace:
            self.edit(self.currentIndex(), QAbstractItemView.EditTrigger.AnyKeyPressed, None)
            editor = self.indexWidget(self.currentIndex()) or self.focusWidget()
            if isinstance(editor, QLineEdit):
                editor.clear()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def _navigation_target(self, key, ctrl, shift):
        if key in _ARROWS:
            return self._arrow_target(*_ARROWS[key], ctrl, shift)
        row, col = self.extent() if shift else self.active()
        sheet = self.model().sheet
        if key == Qt.Key.Key_Home:
            return (0, 0) if ctrl else (row, 0)
        if key == Qt.Key.Key_End:
            if ctrl:
                return max(sheet.used_rows() - 1, 0), max(sheet.used_columns() - 1, 0)
            filled = [c for c in range(sheet.column_count) if sheet.cell(row, c) is not None]
            return row, max(filled, default=col)
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and not ctrl:
            page = max(self.viewport().height() // self.verticalHeader().defaultSectionSize() - 1, 1)
            moved = row + (page if key == Qt.Key.Key_PageDown else -page)
            return min(max(moved, 0), self.model().rowCount() - 1), col
        return None

    def focusNextPrevChild(self, _forward):
        return False  # Tab は次のセルへ

    # 編集

    def start_editing(self):
        """F2: 列全体を選んでいれば名前、そうでなければセルの編集。"""
        if self.selectionModel().hasSelection() and self.is_whole_columns():
            self.horizontalHeader().edit_name(self.active()[1])
        else:
            self.edit(self.currentIndex(), QAbstractItemView.EditTrigger.EditKeyPressed, None)

    def edit(self, index, trigger=QAbstractItemView.EditTrigger.AllEditTriggers, event=None):
        triggers = QAbstractItemView.EditTrigger
        if trigger in (triggers.EditKeyPressed, triggers.AnyKeyPressed, triggers.DoubleClicked):
            self.typing = trigger == triggers.AnyKeyPressed
            if event is None:
                trigger = triggers.AllEditTriggers  # start_editing などから。必ず編集を始める
        return super().edit(index, trigger, event)

    # マウス

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if (event.button() == Qt.MouseButton.LeftButton and event.modifiers() == Qt.KeyboardModifier.ShiftModifier
                and index.isValid()):
            self._shift_dragging = True
            self._select_rect(*self.active(), *self.active())
            self.extend_to(index.row(), index.column())
            return
        self._pressed = index if event.button() == Qt.MouseButton.LeftButton else QModelIndex()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._shift_dragging:
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                self.extend_to(index.row(), index.column())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._shift_dragging:
            self._shift_dragging = False
            return
        super().mouseReleaseEvent(event)
        end, pressed = self.currentIndex(), self._pressed
        self._pressed = QModelIndex()
        if pressed.isValid() and end.isValid() and end != pressed and self.selectionModel().isSelected(pressed):
            extent = (end.row(), end.column())
            self._set_current_quietly(pressed)
            self._extent = extent
