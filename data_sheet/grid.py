"""表の部品: モデル、列の見出し(記号と名前)、Excel と同じキー操作のビュー。

QTableView と QAbstractTableModel なので、描くのは見えているセルだけ。編集はすべて host(ウィンドウ)に頼む。
"""
import datetime as dt
from bisect import bisect_left

from graphica.plugin import ui
from PySide6.QtCore import (
    QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QPoint, QPointF, QRect, QSize, Qt, QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QRegion
from PySide6.QtWidgets import (
    QAbstractItemDelegate, QAbstractItemView, QApplication, QHeaderView, QLineEdit, QStyle, QStyledItemDelegate,
    QStyleOptionHeader, QStyleOptionViewItem, QTableView, QToolTip,
)

from . import ranges
from .address import column_letters
from .buttons import mix, paint_icon
from .formula_edit import FormulaInput
from .styles import PLAIN, formatted
from .values import CellError, edit_text, is_number

MIN_ROWS, MIN_COLUMNS = 100, 26
SPARE_ROWS, SPARE_COLUMNS = 50, 5
DEFAULT_COLUMN_WIDTH = 96
_FOUND_FILL = "#ffe28a"

_ARROWS = {
    Qt.Key.Key_Up: (-1, 0), Qt.Key.Key_Down: (1, 0), Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1),
}
_EDGE = 6  # 見出しの境目として扱う幅(px)
_FROZEN_SHARE = 0.7  # 固定した行・列が表に占めてよい割合。残りが無いとスクロールしても何も見えない
_Select = QItemSelectionModel.SelectionFlag
# 選択のたびにセルの数だけ聞かれるので、その場で組み立てない
_CELL_FLAGS = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable


class SheetModel(QAbstractTableModel):
    """データより広い表を見せる(空の行と列に続けて書けるように)。大きさは増えるだけで、シートを替えると戻る。"""

    def __init__(self, sheet, parent=None):
        super().__init__(parent)
        self.sheet = sheet
        self.edit_cell = lambda row, col, text: None
        self.formula_text = lambda row, col: None  # 数式のセルなら「=…」
        self.found = frozenset()  # 検索で見つかったセル
        self._bold = QFont()
        self._bold.setBold(True)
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
            row, col = index.row(), index.column()
            return formatted(self.sheet.cell(row, col), self.sheet.style(row, col).format)
        if role == Qt.ItemDataRole.EditRole:
            return self.content_text(index.row(), index.column())
        if role == Qt.ItemDataRole.TextAlignmentRole:
            value = self.sheet.cell(index.row(), index.column())
            side = Qt.AlignmentFlag.AlignRight if is_number(value) or isinstance(value, dt.datetime) \
                else Qt.AlignmentFlag.AlignHCenter if isinstance(value, (bool, CellError)) else Qt.AlignmentFlag.AlignLeft
            return side | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.BackgroundRole and (index.row(), index.column()) in self.found:
            return QColor(_FOUND_FILL)
        if role in (Qt.ItemDataRole.FontRole, Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.BackgroundRole):
            return self._style_data(index.row(), index.column(), role)
        return None

    def _style_data(self, row, col, role):
        style = self.sheet.style(row, col)
        if role == Qt.ItemDataRole.ForegroundRole and (row, col) in self.found:
            return QColor("#1f1f1f")
        if style == PLAIN:
            return None
        if role == Qt.ItemDataRole.FontRole:
            return self._bold if style.bold else None
        if role == Qt.ItemDataRole.BackgroundRole:
            return QColor(style.fill) if style.fill else None
        if style.color:
            return QColor(style.color)
        # 塗りだけを付けたセルは、画面の配色によらず読める色にする
        return QColor("#1f1f1f" if QColor(style.fill).lightnessF() > 0.5 else "#ffffff") if style.fill else None

    def content_text(self, row, col):
        """編集するときの文字。"""
        return self.formula_text(row, col) or edit_text(self.sheet.cell(row, col))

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


def _keep_clear(editor, left, top):
    """固定した所(左 left、上 top まで)に、編集欄が重ならないようにする。"""
    x, y = max(left - editor.x(), 0), max(top - editor.y(), 0)
    if x or y:
        editor.setMask(QRegion(x, y, 10000, 10000))
    else:
        editor.clearMask()


class FrozenHeader(QHeaderView):
    """先頭の frozen 個を、スクロールしても残す見出し。残した所の描画とマウスだけを、ずらして扱う。"""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.frozen = 0
        self._anchor = None   # 見出しのドラッグを始めたときのアクティブセル
        self.resizing = None  # 固定した所の境目をドラッグしている間の (番号, 押した位置, 元の大きさ)

    def frozen_size(self):
        return self.sectionPosition(self.frozen) if self.frozen else 0

    def _along(self, position):
        return position.x() if self.orientation() == Qt.Orientation.Horizontal else position.y()

    def logicalIndexAt(self, position):
        at = int(position if isinstance(position, (int, float)) else self._along(position))
        return super().logicalIndexAt(at - self.offset() if 0 <= at < self.frozen_size() else at)

    def sectionViewportPosition(self, section):
        return self.sectionPosition(section) if section < self.frozen else super().sectionViewportPosition(section)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.frozen:
            return
        painter = QPainter(self.viewport())
        horizontal, area = self.orientation() == Qt.Orientation.Horizontal, self.viewport().rect()
        if self.offset():
            for section in range(self.frozen):
                start, size = self.sectionPosition(section), self.sectionSize(section)
                if not size:
                    continue
                rect = QRect(start, 0, size, area.height()) if horizontal else QRect(0, start, area.width(), size)
                painter.save()
                painter.setClipRect(rect)
                self.paintSection(painter, rect, section)
                painter.restore()
        painter.setPen(QColor(ui.theme_color("text_muted")))
        edge = self.frozen_size() - 1
        painter.drawLine(*((edge, 0, edge, area.height()) if horizontal else (0, edge, area.width(), edge)))
        painter.end()

    def _is_moved(self, at):
        return 0 <= at < self.frozen_size() and self.offset() > 0

    def _edge_at(self, at):
        """固定した所の、幅を変えられる境目。押した位置に無ければ None。"""
        section = self.logicalIndexAt(at)
        if section < 0 or self.sectionResizeMode(section) != QHeaderView.ResizeMode.Interactive:
            return None
        start = self.sectionViewportPosition(section)
        if start + self.sectionSize(section) - at < _EDGE:
            return section
        return section - 1 if at - start < _EDGE and section else None

    def _select(self, handler, event):
        """見出しでの選択。Qt は固定を知らず、隠れているセルをアクティブにして表を動かすので、後で直す。"""
        view = self.parent()
        if not self.frozen and not view.is_frozen():
            handler(event)
            return
        view.setAutoScroll(False)
        before = view.currentIndex()
        handler(self._shifted(event))
        view.setAutoScroll(True)
        if view.currentIndex() != before:
            view.show_current_from_header(self.orientation(), self._anchor if event.type() == QEvent.Type.MouseMove else None)
        if event.type() != QEvent.Type.MouseMove:
            self._anchor = view.active()

    def _shifted(self, event):
        """固定した所のマウスの位置を、スクロールで隠れている本来の位置に直す。"""
        if not self._is_moved(self._along(event.position())):
            return event
        shift = self.offset()
        moved = QPointF(shift, 0) if self.orientation() == Qt.Orientation.Horizontal else QPointF(0, shift)
        return QMouseEvent(event.type(), event.position() - moved, event.globalPosition(), event.button(),
                           event.buttons(), event.modifiers())

    def mousePressEvent(self, event):
        at = self._along(event.position())
        edge = self._edge_at(at) if self._is_moved(at) and event.button() == Qt.MouseButton.LeftButton else None
        if edge is not None:
            self.resizing = (edge, at, self.sectionSize(edge))
            return
        self._select(super().mousePressEvent, event)

    def mouseMoveEvent(self, event):
        at = self._along(event.position())
        if self.resizing is not None:
            section, start, size = self.resizing
            self.resizeSection(section, max(int(size + at - start), self.minimumSectionSize()))
            return
        if self._is_moved(at) and not event.buttons():  # Qt は隠れている位置を無視するので、カーソルの形も自分で変える
            if self._edge_at(at) is not None:
                self.viewport().setCursor(Qt.CursorShape.SplitHCursor)
            else:
                self.viewport().unsetCursor()
            return
        self._select(super().mouseMoveEvent, event)

    def mouseReleaseEvent(self, event):
        if self.resizing is not None:
            self.resizing = None
            self.parent().fit_frozen()
            return
        super().mouseReleaseEvent(self._shifted(event))

    def mouseDoubleClickEvent(self, event):
        super().mouseDoubleClickEvent(self._shifted(event))


class ColumnHeader(FrozenHeader):
    """上に記号、下に名前。ダブルクリックか F2 で名前を編集し、選んだ列をドラッグすると並べ替える。"""

    nameEdited = Signal(int, str)
    columnsDropped = Signal(int, int, int)  # 先頭の列, 列の数, 入れる位置
    filterRequested = Signal(int)           # フィルターのボタン
    _BUTTON = 18  # フィルターのボタンの大きさ(px)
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
        self.filters = {}      # {フィルターのボタンを出す列: 条件があるか}
        self._over_button = False

    def set_filters(self, filters):
        if filters != self.filters:
            self.filters = filters
            self.viewport().update()

    def button_rect(self, section):
        """名前の欄の右端に置く、フィルターのボタン。"""
        return self._button_in(QRect(self.sectionViewportPosition(section), 0, self.sectionSize(section), self.height()))

    def _button_in(self, rect):
        half = rect.height() // 2
        return QRect(rect.right() - self._BUTTON - 2, half + (half - self._BUTTON) // 2, self._BUTTON, self._BUTTON)

    def _button_at(self, position):
        section = self.logicalIndexAt(position)
        return section if section in self.filters and self.button_rect(section).contains(position) else None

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
        room = self._BUTTON + 4 if logical in self.filters else 0
        if name:
            painter.setPen(QColor(ui.theme_color("text_primary")))
            text = self.fontMetrics().elidedText(name.replace("\n", " "), Qt.TextElideMode.ElideRight, rect.width() - 10 - room)
            painter.drawText(rect.adjusted(4, half, -4 - room, 0), Qt.AlignmentFlag.AlignCenter, text)
        if room:
            on, button = self.filters[logical], self._button_in(rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(mix("accent", "surface", 0.24) if on else mix("text_secondary", "surface", 0.16)))
            painter.drawRoundedRect(button, 4, 4)
            paint_icon(painter, button.adjusted(2, 2, -2, -2), "filter" if on else "chevron-down",
                       ui.theme_color("accent_fg" if on else "text_secondary"))
        painter.restore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drop_at is not None:
            x = self._edge_x(self._drop_at)
            painter = QPainter(self.viewport())
            painter.setPen(QPen(QColor(ui.theme_color("accent")), 3))
            painter.drawLine(x, 0, x, self.viewport().height())

    def _edge_x(self, column):
        if column < self.count() and not (column and column == self.frozen):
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
        editor = QLineEdit(self.viewport())
        editor.setText(self.model().sheet.column_name(section))
        editor.setAccessibleName("列名")
        editor.installEventFilter(self)
        editor.setProperty("section", section)
        self._editor = editor
        self.place_editor()
        editor.show()
        editor.selectAll()
        editor.setFocus()

    def place_editor(self):
        editor = self._editor
        if editor is None:
            return
        section, half = editor.property("section"), self.height() // 2
        left = self.sectionViewportPosition(section)
        editor.setGeometry(QRect(left, half - 2, max(self.sectionSize(section), 80), self.height() - half + 2))
        _keep_clear(editor, 0 if section < self.frozen else self.frozen_size(), 0)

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
        if self._button_at(event.position().toPoint()) is not None:
            return
        x = event.position().toPoint().x()
        if event.button() == Qt.MouseButton.LeftButton and not self._on_handle(x):
            self._drag = None
            self.edit_name(self.logicalIndexAt(x))
            return
        super().mouseDoubleClickEvent(event)

    # 列のドラッグ

    def mousePressEvent(self, event):
        section = self._button_at(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else None
        if section is not None:
            self.filterRequested.emit(section)
            return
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
            over = not event.buttons() and self._button_at(event.position().toPoint()) is not None
            if over != self._over_button:
                self._over_button = over
                if over:
                    self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    self.viewport().unsetCursor()
            if not over:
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

    def paint(self, painter, option, index):
        selected = QStyle.StateFlag.State_Selected
        if not option.state & selected or index.data(Qt.ItemDataRole.BackgroundRole) is None:
            super().paint(painter, option, index)
            return
        # 塗ったセルは、選んでいる間も塗りの色が分かるようにする(付けた色をその場で確かめられる)
        option.state &= ~selected
        super().paint(painter, option, index)
        shade = QColor(ui.theme_color("accent"))
        shade.setAlpha(60)
        painter.fillRect(option.rect, shade)

    def createEditor(self, parent, option, index):
        view = self.parent()
        editor = FormulaInput(view, parent)
        editor.setFrame(False)
        editor.textChanged.connect(view.cellTyping)
        editor.textChanged.connect(lambda _text: self._fit(editor, index))
        return editor

    def updateEditorGeometry(self, editor, option, index):
        super().updateEditorGeometry(editor, option, index)
        self._fit(editor, index)

    def _fit(self, editor, index):
        """長い数式が見えるよう、欄を右へ広げる。"""
        cell = self.parent().visualRect(index)
        wanted = editor.fontMetrics().horizontalAdvance(editor.text()) + 32
        room = self.parent().viewport().width() - cell.left()
        editor.resize(max(cell.width(), min(wanted, room)), editor.height())

    def destroyEditor(self, editor, index):
        editor.finish()
        editor.discard_hints()
        super().destroyEditor(editor, index)

    def setEditorData(self, editor, index):
        # 書式の変更などで表が描き直されるたびに呼ばれるので、打っている文字を消さないよう最初の1回だけ入れる
        if not editor.property("loaded"):
            editor.setProperty("loaded", True)
            editor.setText(index.data(Qt.ItemDataRole.EditRole))

    def setModelData(self, editor, model, index):
        if editor.text() != index.data(Qt.ItemDataRole.EditRole):
            model.setData(index, editor.text())

    def eventFilter(self, editor, event):
        if event.type() == QEvent.Type.KeyPress:
            view, key = self.parent(), event.key()
            if editor.take_key(event):
                return True
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            step = None
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                step = (-1 if shift else 1, 0)
            elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                step = (0, -1 if key == Qt.Key.Key_Backtab or shift else 1)
            elif key in _ARROWS and editor.is_formula():
                if view.point_by_key(*_ARROWS[key], shift):
                    return True
            elif key in _ARROWS and view.typing and not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
                step = _ARROWS[key]
            if step is not None:
                problem = view.check_text(editor.text())
                if problem:
                    editor.show_problem(problem)
                    return True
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
    fillRequested = Signal(object, object, bool)   # 元の範囲, 埋める範囲((r0, c0, r1, c1)), Ctrl を押しているか
    fillDownRequested = Signal()                   # つまみのダブルクリック
    formulaInputChanged = Signal()                 # 数式の欄に入ったか、出た
    cellTyping = Signal(str)                       # セルの中で打っている文字
    filterKeyPressed = Signal(int)                 # Alt+↓(アクティブセルの列)

    _HANDLE = 7       # 右下のつまみの大きさ(px)
    _HANDLE_GRAB = 6  # つまみの中心から、つかめる距離(px)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.fill_preview = lambda source, target, ctrl: ""
        self.check_text = lambda text: None  # 読めない数式なら、その理由
        self._formula_input = None  # 今、数式を打っている欄
        self._point = None          # 番地を入れるために押したセルと、広げた先
        self._pointing = False      # そのためにドラッグしている間
        self._fill = None        # つまみをドラッグしている間の、元の範囲
        self._fill_target = None
        self._fill_shown, self._fill_text = None, ""
        self._fill_timer = QTimer(self)
        self._fill_timer.setInterval(50)
        self._fill_timer.timeout.connect(self._scroll_fill)
        self.setMouseTracking(True)  # つまみの上でカーソルの形を変える
        self._wanted_frozen = (0, 0)
        self._hidden = []  # 隠している行。昇順
        self.setHorizontalHeader(ColumnHeader(self))
        self.setVerticalHeader(FrozenHeader(Qt.Orientation.Vertical, self))
        self.verticalHeader().setSectionsClickable(True)
        self.verticalHeader().setHighlightSections(True)
        self.horizontalHeader().sectionResized.connect(lambda *_args: self.fit_frozen())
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
        self._drag_point = QPoint()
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
        """active(既定は左上の見えているセル)を起点に選ぶ。"""
        self.model().grow_to(r1 + 1, c1 + 1)
        row, col = active or (r0, c0)
        shown = self.shown_row(row)
        self._set_current_quietly(self.model().index(shown, col))
        self._select_rect(r0, c0, r1, c1)
        self._extent = (r1 if row == r0 else r0, c1 if col == c0 else c0)
        self.scrollTo(self.model().index(shown, col))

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
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        accent = QColor(ui.theme_color("accent"))
        painter = QPainter(self.viewport())  # 同時に2つ作ると落ちるので、1つを使い回す
        header, side = self.horizontalHeader(), self.verticalHeader()
        width, height = header.frozen_size(), side.frozen_size()
        area = self.viewport().rect()
        # (見える範囲, ずらす量, 固定した行か, 固定した列か)。先に描いたセルが次の区画へはみ出すので、この順で描く
        panes = [(QRect(width, height, area.width() - width, area.height() - height), 0, 0, False, False)]
        if height:
            panes.append((QRect(width, 0, area.width() - width, height), 0, side.offset(), True, False))
        if width:
            panes.append((QRect(0, height, width, area.height() - height), header.offset(), 0, False, True))
        if width and height:
            panes.append((QRect(0, 0, width, height), header.offset(), side.offset(), True, True))
        for clip, dx, dy, top, left in panes:
            painter.save()
            painter.setClipRect(clip)
            painter.translate(dx, dy)
            if top or left:
                painter.fillRect(clip.translated(-dx, -dy), QColor(ui.theme_color("surface")))
                self._paint_cells(painter, self._sections(side, top, height, area.height()),
                                  self._sections(header, left, width, area.width()))
                painter.setClipRect(clip.translated(-dx, -dy))
            self._paint_marks(painter, accent)
            painter.restore()
        painter.setPen(QColor(ui.theme_color("text_muted")))
        if height:
            painter.drawLine(0, height - 1, area.width(), height - 1)
        if width:
            painter.drawLine(width - 1, 0, width - 1, area.height())
        painter.end()

    @staticmethod
    def _sections(header, frozen, start, end):
        if frozen:
            return range(header.frozen)
        last = header.logicalIndexAt(end - 1)
        return range(max(header.logicalIndexAt(start), 0), (header.count() if last < 0 else last + 1))

    def _paint_cells(self, painter, rows, cols):
        """固定した行・列のセル。スクロールした表の上に描き重ねる。"""
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        hint = self.style().styleHint(QStyle.StyleHint.SH_Table_GridLineColor, option, self)
        line, state = QColor.fromRgba(hint & 0xFFFFFFFF), option.state
        model, chosen, delegate = self.model(), self.selectionModel(), self.itemDelegate()
        for row in rows:
            if self.isRowHidden(row):
                continue
            for col in cols:
                index = model.index(row, col)
                option.rect = rect = self._place((row, col, row, col))
                option.state = state | QStyle.StateFlag.State_Selected if chosen.isSelected(index) else state
                # Qt は半透明の選択の色を、行とセルで2回塗る。普通のセルと同じ濃さにする
                self.style().drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewRow, option, painter, self)
                delegate.paint(painter, option, index)
                painter.setPen(line)
                painter.drawLine(rect.right() + 1, rect.top(), rect.right() + 1, rect.bottom() + 1)
                painter.drawLine(rect.left(), rect.bottom() + 1, rect.right() + 1, rect.bottom() + 1)

    def _place(self, rect):
        """固定を考えない、スクロールしたままの位置。描く側が区画ごとにずらす。"""
        r0, c0, r1, c1 = rect
        header, side, place = self.horizontalHeader(), self.verticalHeader(), QHeaderView.sectionViewportPosition
        x, y = place(header, c0), place(side, r0)
        return QRect(x, y, place(header, c1) + header.sectionSize(c1) - x - 1,
                     place(side, r1) + side.sectionSize(r1) - y - 1)

    def _paint_marks(self, painter, accent):
        """アクティブセルの枠、つまみ、数式の参照先、ドラッグ中の範囲。"""
        if self.currentIndex().isValid():
            row, col = self.active()
            painter.setPen(QPen(accent, 2))
            painter.drawRect(self._place((row, col, row, col)).adjusted(0, 0, -1, -1))
        if self.handle_point() is not None:
            corner = self._handle_cell()
            half, cell = self._HANDLE // 2, self._place((*corner, *corner))
            square = QRect(cell.right() - half, cell.bottom() - half, self._HANDLE, self._HANDLE)
            painter.fillRect(square.adjusted(-1, -1, 1, 1), QColor(ui.theme_color("surface")))
            painter.fillRect(square, accent)
        if self._formula_input is not None:
            self._paint_references(painter)
        if self._fill_target is not None:
            painter.setPen(QPen(accent, 2, Qt.PenStyle.DashLine))
            painter.drawRect(self._place(self._fill_target).adjusted(0, 0, -1, -1))

    # フィルターで隠した行

    def set_hidden(self, rows):
        """rows(昇順)だけを隠す。"""
        side = self.verticalHeader()
        if rows == self._hidden and side.hiddenSectionCount() == len(rows):
            return
        wanted, changed = set(rows), set(rows).union(self._hidden)
        if side.hiddenSectionCount() != len(self._hidden):  # シートを替えたあとなど、控えと違うとき
            changed = range(side.count())
        side.blockSignals(True)  # 1行ごとに並べ直させない
        for row in changed:
            if row < side.count() and side.isSectionHidden(row) != (row in wanted):
                side.setSectionHidden(row, row in wanted)
        side.blockSignals(False)
        self._hidden = list(rows)
        self.updateGeometries()
        self.fit_frozen()
        self.viewport().update()
        side.viewport().update()

    def shown_row(self, row, step=1):
        """row か、隠れていれば step の向きで最初の見えている行。その向きに無ければ逆の向き。"""
        if self._hidden:
            for direction in (step, -step):
                found = row
                while 0 <= found < self.model().rowCount() and self.isRowHidden(found):
                    found += direction
                if 0 <= found < self.model().rowCount():
                    return found
        return row

    def leave_hidden_row(self):
        """アクティブセルが隠れた行にあれば、見えている行へ移す。範囲を選んでいれば、選択はそのままにする。"""
        row, col = self.active()
        if self._hidden and self.isRowHidden(row):
            rects = self.rects()
            if rects == [(row, col, row, col)]:
                self.set_active(self.shown_row(row), col)
            else:
                self._set_current_quietly(self.model().index(self.shown_row(row), col))

    def step_row(self, row, step):
        """見えている行だけを数えて step 行動いた先。端で止まる。"""
        if not self._hidden:
            return max(row + step, 0)
        direction = 1 if step > 0 else -1
        for _ in range(abs(step)):
            following = row + direction
            while self.isRowHidden(following) and following >= 0:
                following += direction
            if following < 0:
                break
            row = following
        return row

    def _shown_before(self, row):
        return row - bisect_left(self._hidden, row)

    # 固定した行と列。同じ表の中で、先頭の行と列の位置だけを読み替える

    def set_frozen(self, rows, cols):
        self._wanted_frozen = (rows, cols)
        self.model().grow_to(rows + 1, cols + 1)
        self.fit_frozen()

    def fit_frozen(self):
        """表が小さくて入りきらない分は、固定しない。"""
        if self.horizontalHeader().resizing is not None:
            return  # ドラッグの途中で固定が外れると、つかんでいる列が飛ぶ
        for header, wanted, room in ((self.verticalHeader(), self._wanted_frozen[0], self.viewport().height()),
                                     (self.horizontalHeader(), self._wanted_frozen[1], self.viewport().width())):
            count = min(wanted, max(header.count() - 1, 0))
            while count and header.sectionPosition(count) > room * _FROZEN_SHARE:
                count -= 1
            changed, header.frozen = count != header.frozen, count
            if changed:
                self.viewport().update()
            if wanted or changed:
                header.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_frozen()

    def is_frozen(self):
        return bool(self.verticalHeader().frozen or self.horizontalHeader().frozen)

    def show_current_from_header(self, orientation, anchor=None):
        """見出しで選んだあと、アクティブセルを固定した先頭の行(列)に移し、選んだ列(行)が見えるようにする。

        anchor はドラッグの起点。Qt は今のアクティブセルから範囲を作り直すので、起点に戻しておく。
        """
        row, col = self.active()
        if orientation == Qt.Orientation.Horizontal and self.verticalHeader().frozen:
            row = 0
        elif orientation == Qt.Orientation.Vertical and self.horizontalHeader().frozen:
            col = 0
        index = self.model().index(row, col)
        self._set_current_quietly(self.model().index(*anchor) if anchor else index)
        self.scrollTo(index)

    def setSelection(self, rect, command):
        """ドラッグの起点は、スクロールして固定した所の裏に入っても、押したセルのままにする。"""
        start = self._pressed
        if self._is_dragging() and start.isValid() and self.is_frozen():
            end = self.indexAt(self._drag_point)
            if end.isValid():
                rows, cols = sorted((start.row(), end.row())), sorted((start.column(), end.column()))
                model = self.model()
                self.selectionModel().select(QItemSelection(model.index(rows[0], cols[0]),
                                                            model.index(rows[1], cols[1])), command)
                return
        super().setSelection(rect, command)

    def _is_dragging(self):
        return self.state() == QAbstractItemView.State.DragSelectingState

    def updateEditorGeometries(self):
        super().updateEditorGeometries()
        index = self.currentIndex()
        editor = self.indexWidget(index) if index.isValid() else None
        if editor is not None:
            header, side = self.horizontalHeader(), self.verticalHeader()
            _keep_clear(editor, 0 if index.column() < header.frozen else header.frozen_size(),
                        0 if index.row() < side.frozen else side.frozen_size())

    def rowAt(self, y):
        return self.verticalHeader().logicalIndexAt(y)

    def columnAt(self, x):
        return self.horizontalHeader().logicalIndexAt(x)

    def indexAt(self, point):
        if not self.is_frozen():
            return super().indexAt(point)
        row, col = self.rowAt(point.y()), self.columnAt(point.x())
        return self.model().index(row, col) if row >= 0 and col >= 0 else QModelIndex()

    def visualRect(self, index):
        rect = super().visualRect(index)
        header, side = self.horizontalHeader(), self.verticalHeader()
        if index.isValid() and (index.row() < side.frozen or index.column() < header.frozen):
            rect.translate(header.offset() if index.column() < header.frozen else 0,
                           side.offset() if index.row() < side.frozen else 0)
        return rect

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):
        if not self.is_frozen() or not index.isValid():
            super().scrollTo(index, hint)
            return
        header, side = self.horizontalHeader(), self.verticalHeader()
        across, down = self.horizontalScrollBar(), self.verticalScrollBar()
        x, y = across.value(), down.value()
        super().scrollTo(index, hint)
        # 固定した行・列はいつも見えているので動かさない。ほかのセルは、固定した所の下に隠れないようにする
        if index.column() < header.frozen:
            across.setValue(x)
        else:
            across.setValue(min(across.value(), header.sectionPosition(index.column()) - header.frozen_size()))
        if index.row() < side.frozen:
            down.setValue(y)
        else:
            down.setValue(min(down.value(), self._shown_before(index.row()) - self._shown_before(side.frozen)))

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if self.is_frozen():  # 画面の絵をずらすだけでは、固定した所も一緒に動いてしまう
            self.viewport().update()
            self.horizontalHeader().viewport().update()
            self.verticalHeader().viewport().update()
            self.updateEditorGeometries()
            self.horizontalHeader().place_editor()

    # 数式を打っている間、表を押して番地を入れる

    def set_formula_input(self, field, leaving=None):
        """数式の欄に入った(field)か、出た(leaving)。番地を入れられる間は、表を押しても欄から抜けないようにする。"""
        if field is None and leaving is not self._formula_input:
            return
        changed, self._formula_input = field is not self._formula_input, field
        if changed:
            self.formulaInputChanged.emit()
        if field is None:
            self._point, self._pointing = None, False
        pointing = field is not None and field.can_point()
        if not pointing:
            self._point = None
        policy = Qt.FocusPolicy.NoFocus if pointing else Qt.FocusPolicy.StrongFocus
        self.setFocusPolicy(policy)
        self.viewport().setFocusPolicy(policy)
        self.viewport().update()

    def is_typing_formula(self):
        return self._formula_input is not None

    def _point_to(self, start, end):
        self._point = (start, end)
        (r0, c0), (r1, c1) = start, end
        self._formula_input.point((min(r0, r1), min(c0, c1), max(r0, r1), max(c0, c1)))
        self._point = (start, end)

    def point_by_key(self, d_row, d_col, extending):
        """矢印キーで番地を選ぶ。番地を入れられる所でなければ False(欄の中のカーソルが動く)。"""
        if self._formula_input is None or not self._formula_input.can_point():
            return False
        start, end = self._point or (self.active(), self.active())
        end = (self.step_row(end[0], d_row), max(end[1] + d_col, 0))
        self.model().grow_to(end[0] + 1, end[1] + 1)
        self._point_to(start if extending else end, end)
        self.scrollTo(self.model().index(*end))
        return True

    def _pointed_cell(self, event):
        index = self.indexAt(event.position().toPoint())
        return (index.row(), index.column()) if index.isValid() else None

    def _paint_references(self, painter):
        model = self.model()
        for rows, cols, name in dict.fromkeys(found[2:] for found in self._formula_input.references()):
            (r0, r1), (c0, c1) = rows or (0, model.rowCount() - 1), cols or (0, model.columnCount() - 1)
            if r0 >= model.rowCount() or c0 >= model.columnCount():
                continue
            rect = self._place((r0, c0, min(r1, model.rowCount() - 1), min(c1, model.columnCount() - 1)))
            color = QColor(name)
            painter.setPen(QPen(color, 2))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            color.setAlpha(28)
            painter.fillRect(rect, color)

    def _rect_on_screen(self, rect):
        r0, c0, r1, c1 = rect
        r0, r1 = self.shown_row(r0), self.shown_row(r1, -1)  # 隠れている行の visualRect は空
        model = self.model()
        return self.visualRect(model.index(r0, c0)).united(self.visualRect(model.index(r1, c1)))

    # キー

    def move_active(self, d_row, d_col):
        row, col = self.active()
        self.set_active(self.step_row(row, d_row), max(col + d_col, 0))

    def _arrow_target(self, d_row, d_col, to_edge, extending):
        """広げるときは、アクティブセルの行・列の上でデータの端を探す(Excel と同じ)。"""
        active_row, active_col = self.active()
        row, col = self.extent() if extending else (active_row, active_col)
        if not to_edge:
            return self.step_row(row, d_row), max(col + d_col, 0)
        sheet = self.model().sheet
        if d_row and self._hidden:
            rows = [r for r in range(self.model().rowCount()) if not self.isRowHidden(r)]
            at = ranges.data_edge(lambda i: sheet.cell(rows[i], active_col) is not None,
                                  bisect_left(rows, self.shown_row(row)), d_row, len(rows) - 1)
            return rows[at], col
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
            if key == Qt.Key.Key_Down:
                self.filterKeyPressed.emit(self.active()[1])
                return
            super().keyPressEvent(event)
            return
        if self._fill is not None:
            if key == Qt.Key.Key_Escape:
                self._end_fill()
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
            return (self.shown_row(0), 0) if ctrl else (row, 0)
        if key == Qt.Key.Key_End:
            if ctrl:
                return self.shown_row(max(sheet.used_rows() - 1, 0), -1), max(sheet.used_columns() - 1, 0)
            filled = [c for c in range(sheet.column_count) if sheet.cell(row, c) is not None]
            return row, max(filled, default=col)
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and not ctrl:
            side = self.verticalHeader()
            page = max((self.viewport().height() - side.frozen_size()) // side.defaultSectionSize() - 1, 1)
            moved = self.step_row(row, page if key == Qt.Key.Key_PageDown else -page)
            return min(moved, self.model().rowCount() - 1), col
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

    def selectionChanged(self, selected, deselected):
        super().selectionChanged(selected, deselected)
        self.viewport().update()  # つまみは選択の外へはみ出しているので、変わった所だけの描き直しでは残る

    # つまみ(フィルハンドル)

    def _handle_cell(self):
        """つまみを出すセル。列全体・行全体や、離れた範囲の選択では出さない。"""
        rects = self.rects()
        if len(rects) != 1 or self.is_whole_columns() or self.is_whole_rows():
            return None
        r0, _c0, r1, c1 = rects[0]
        return max(self.shown_row(r1, -1), r0), c1

    def handle_point(self):
        """画面に見えている、つまみの中心。"""
        cell = self._handle_cell()
        if cell is None:
            return None
        corner = self.visualRect(self.model().index(*cell))
        point = QPoint(corner.right(), corner.bottom())
        header, side = self.horizontalHeader(), self.verticalHeader()
        if (cell[0] >= side.frozen and point.y() < side.frozen_size()) or \
                (cell[1] >= header.frozen and point.x() < header.frozen_size()):
            return None  # 固定した行・列の下に隠れている
        return point if corner.isValid() and self.viewport().rect().contains(point) else None

    def _on_fill_handle(self, position):
        point = self.handle_point()
        return point is not None and (position - point).manhattanLength() <= self._HANDLE_GRAB + 2 \
            and self.state() != QAbstractItemView.State.EditingState

    def _drag_fill(self, position, ctrl):
        """元の範囲から、マウスのある向き(縦か横の、はみ出しの大きい方)へ延ばす。"""
        r0, c0, r1, c1 = self._fill
        area = self.viewport().rect()
        x = min(max(position.x(), 0), area.right())
        y = min(max(position.y(), 0), area.bottom())
        row, col = self.rowAt(y), self.columnAt(x)
        row = self.model().rowCount() - 1 if row < 0 else row
        col = self.model().columnCount() - 1 if col < 0 else col
        source = self._rect_on_screen(self._fill)
        down, up = y - source.bottom() if row > r1 else 0, source.top() - y if row < r0 else 0
        right, left = x - source.right() if col > c1 else 0, source.left() - x if col < c0 else 0
        farthest = max(down, up, right, left)
        target = None
        if farthest > 0:
            target = ((r1 + 1, c0, row, c1) if farthest == down else (row, c0, r0 - 1, c1) if farthest == up
                      else (r0, c1 + 1, r1, col) if farthest == right else (r0, col, r1, c0 - 1))
        if (target, ctrl) != self._fill_shown:  # 値を作るのは、行き先が変わったときだけ
            self._fill_shown = (target, ctrl)
            self._fill_target = target
            self._fill_text = self.fill_preview(self._fill, target, ctrl) if target else ""
            self.viewport().update()
        text = self._fill_text
        if text:
            QToolTip.showText(self.viewport().mapToGlobal(QPoint(x, y)) + QPoint(14, 10), text, self)
        else:
            QToolTip.hideText()

    def _scroll_fill(self):
        """表の外へドラッグしている間、その向きへ動かし続ける。"""
        position = self.viewport().mapFromGlobal(self.cursor().pos())
        area, model = self.viewport().rect(), self.model()
        if area.contains(position):
            return
        for bar, before, after in ((self.verticalScrollBar(), position.y() < 0, position.y() > area.bottom()),
                                   (self.horizontalScrollBar(), position.x() < 0, position.x() > area.right())):
            if after and bar.value() == bar.maximum():
                if bar is self.verticalScrollBar():
                    model.grow_to(model.rowCount() + SPARE_ROWS, 0)
                else:
                    model.grow_to(0, model.columnCount() + SPARE_COLUMNS)
            if before or after:
                bar.setValue(bar.value() + bar.singleStep() * (1 if after else -1))
        self._drag_fill(position, bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier))

    def _end_fill(self):
        source, target = self._fill, self._fill_target
        self._fill = self._fill_target = self._fill_shown = None
        self._fill_timer.stop()
        QToolTip.hideText()
        self.viewport().update()
        return source, target

    # マウス

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_fill_handle(event.position().toPoint()):
            self._end_fill()
            self.fillDownRequested.emit()
            return
        if self._formula_input is not None and self._formula_input.can_point():
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        if self._formula_input is not None and self._formula_input.can_point():
            cell = self._pointed_cell(event)
            if event.button() == Qt.MouseButton.LeftButton and cell is not None:
                self._pointing = True
                shift = event.modifiers() == Qt.KeyboardModifier.ShiftModifier and self._point is not None
                self._point_to(self._point[0] if shift else cell, cell)
            return
        if event.button() == Qt.MouseButton.LeftButton and self._on_fill_handle(event.position().toPoint()):
            self._fill = self.rects()[0]
            self._fill_timer.start()
            return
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
        position = event.position().toPoint()
        if self._pointing:
            cell = self._pointed_cell(event)
            if cell is not None and self._point is not None and cell != self._point[1]:
                self._point_to(self._point[0], cell)
            return
        if self._fill is not None:
            self._drag_fill(position, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            return
        if not event.buttons():
            if self._on_fill_handle(position):
                self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.viewport().unsetCursor()
        self._drag_point = position
        if self._shift_dragging:
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                self.extend_to(index.row(), index.column())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pointing:
            self._pointing = False
            return
        if self._fill is not None:
            source, target = self._end_fill()
            if target is not None:
                self.fillRequested.emit(source, target, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
            return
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
