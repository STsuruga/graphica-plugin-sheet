"""見出しのボタンから開く、1列分のフィルターの小窓。結果は applied(条件か None)で返す。"""
from graphica.plugin import ui
from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QStackedWidget, QStyledItemDelegate,
    QVBoxLayout, QWidget,
)

from .buttons import IconButton, SegmentedChoice
from .filters import BLANK, OPERATORS, Compare, Values

_WIDTH, _LIST_HEIGHT = 300, 220


class ValueModel(QAbstractListModel):
    """先頭が「すべて選択」で、その下が値。検索している間は、見つかった値だけの別の選び方を持つ(Excel と同じ)。"""

    def __init__(self, texts, chosen, parent=None):
        super().__init__(parent)
        self.texts = texts
        self._base = set(chosen)
        self._chosen, self.rows, self.searching = self._base, texts, False

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows) + 1

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row = index.row()
        if role == Qt.ItemDataRole.DisplayRole:
            if row == 0:
                return "(見つかった値をすべて選択)" if self.searching else "(すべて選択)"
            text = self.rows[row - 1]
            return "(空白)" if text == BLANK else text.replace("\n", " ")
        if role == Qt.ItemDataRole.CheckStateRole:
            if row:
                return Qt.CheckState.Checked if self.rows[row - 1] in self._chosen else Qt.CheckState.Unchecked
            count = len(self._chosen)
            return Qt.CheckState.Unchecked if not count else \
                Qt.CheckState.Checked if count == len(self.rows) else Qt.CheckState.PartiallyChecked
        return None

    def flags(self, _index):
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable

    def toggle(self, row):
        if row:
            self._chosen ^= {self.rows[row - 1]}
        elif len(self._chosen) == len(self.rows):
            self._chosen.clear()
        else:
            self._chosen.update(self.rows)
        self.dataChanged.emit(self.index(0), self.index(len(self.rows)))

    def search(self, text):
        self.beginResetModel()
        wanted = text.strip().casefold()
        self.searching = bool(wanted)
        self.rows = [t for t in self.texts if wanted in (t or "(空白)").casefold()] if wanted else self.texts
        self._chosen = set(self.rows) if wanted else self._base
        self.endResetModel()

    def chosen(self):
        return frozenset(self._chosen)


class _ToggleDelegate(QStyledItemDelegate):
    """チェックの四角だけでなく、行のどこを押しても切り替える。"""

    def editorEvent(self, event, model, _option, index):
        pressed = event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space
        if pressed or event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            model.toggle(index.row())
            return True
        return event.type() == QEvent.Type.MouseButtonDblClick


class FilterPopup(QFrame):
    """Qt.Popup の窓では日本語の入力がうまく動かないので、ほかを押したら閉じる普通の窓にする。"""

    applied = Signal(object)
    sortRequested = Signal(bool)  # 降順か
    closed = Signal()

    def __init__(self, name, texts, condition, parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("filterPopup")
        self.setAccessibleName(f"{name} のフィルター")
        self.setFixedWidth(_WIDTH)
        self.setStyleSheet(f"#filterPopup {{ background: {ui.theme_color('surface')};"
                           f" border: 1px solid {ui.theme_color('border_strong')}; }}")
        self.condition = condition
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        title = QLabel(self.fontMetrics().elidedText(name.replace("\n", " "), Qt.TextElideMode.ElideRight, _WIDTH - 40))
        title.setStyleSheet("font-weight: 600;")
        layout.addWidget(title)
        order = QHBoxLayout()
        order.setSpacing(6)
        for text, icon, descending in (("昇順", "sort-ascending", False), ("降順", "sort-descending", True)):
            order.addWidget(IconButton(text, icon, lambda d=descending: self._sort(d), tool_tip="見えている行を並べ替える"), 1)
        layout.addLayout(order)
        modes = SegmentedChoice(["値で選ぶ", "条件で選ぶ"])
        self.value_mode, self.compare_mode = modes.buttons
        layout.addWidget(modes)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._value_page(texts, condition))
        self.pages.addWidget(self._compare_page(condition))
        layout.addWidget(self.pages)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.clear_button = IconButton("クリア", "x", lambda: self._finish(None), tool_tip="この列の条件を外す")
        self.clear_button.setEnabled(condition is not None)
        self.apply_button = IconButton("適用", "filter", self.apply, role="primary", tool_tip="絞り込む(Enter)")
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        self.compare_mode.toggled.connect(self._show_mode)
        self.compare_mode.setChecked(isinstance(condition, Compare))
        self._update_apply()

    def _value_page(self, texts, condition):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("値を検索")
        self.search_edit.setClearButtonEnabled(True)
        chosen = [t for t in texts if t in condition.shown] if isinstance(condition, Values) else texts
        self.values = ValueModel(texts, chosen, self)
        self.list = QListView()
        self.list.setModel(self.values)
        self.list.setItemDelegate(_ToggleDelegate(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setFixedHeight(_LIST_HEIGHT)
        self.list.setCurrentIndex(self.values.index(0))
        self.search_edit.textChanged.connect(self.values.search)
        self.values.dataChanged.connect(self._update_apply)
        self.values.modelReset.connect(self._update_apply)
        layout.addWidget(self.search_edit)
        layout.addWidget(self.list)
        return page

    def _compare_page(self, condition):
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        tests = list(condition.tests) if isinstance(condition, Compare) else []
        joint = SegmentedChoice(["かつ", "または"])
        self.either = joint.buttons[1]
        self.either.setChecked(isinstance(condition, Compare) and condition.either)
        self.tests = []
        for number, usual in enumerate((">=", "<=")):
            value, combo = QLineEdit(), QComboBox()
            value.setPlaceholderText("値" if number == 0 else "値(空なら使わない)")
            for symbol, text in OPERATORS:
                combo.addItem(text, symbol)
            symbol, typed = tests[number] if number < len(tests) else (usual, "")
            combo.setCurrentIndex(combo.findData(symbol))
            value.setText(typed)
            grid.addWidget(value, number * 2, 0)
            grid.addWidget(combo, number * 2, 1)
            self.tests.append((combo, value))
        grid.addWidget(joint, 1, 0, 1, 2)
        grid.setRowStretch(3, 1)
        return page

    def _show_mode(self, compare):
        self.pages.setCurrentIndex(int(compare))
        self._update_apply()
        (self.tests[0][1] if compare else self.search_edit).setFocus()

    def _update_apply(self, *_args):
        self.apply_button.setEnabled(self.compare_mode.isChecked() or bool(self.values.chosen()))

    def made(self):
        """今の画面の条件。絞り込まないなら None。"""
        if self.compare_mode.isChecked():
            tests = tuple((combo.currentData(), value.text().strip()) for combo, value in self.tests if value.text().strip())
            return Compare(tests, self.either.isChecked()) if tests else None
        chosen = self.values.chosen()
        if self.values.searching:
            return Values(chosen)
        if len(chosen) == len(self.values.texts):
            return None
        # ほかの列の条件で一覧に出ていない値の選び方は変えない
        away = self.condition.shown.difference(self.values.texts) if isinstance(self.condition, Values) else frozenset()
        return Values(chosen | away)

    def apply(self):
        if self.apply_button.isEnabled():
            self._finish(self.made())

    def _finish(self, condition):
        self.close()
        self.applied.emit(condition)

    def _sort(self, descending):
        self.close()
        self.sortRequested.emit(descending)

    def open_under(self, button, header):
        """header の中の button(四角)のすぐ下に開く。画面からはみ出すなら、入る所まで寄せる。"""
        self.adjustSize()
        corner = header.viewport().mapToGlobal(QPoint(button.right() + 1, header.height() + 1))
        area = (QApplication.screenAt(corner) or header.screen()).availableGeometry()
        x = min(max(corner.x() - self.width(), area.left()), area.right() - self.width())
        self.move(x, max(min(corner.y(), area.bottom() - self.height()), area.top()))
        self.show()
        self.activateWindow()
        (self.tests[0][1] if self.compare_mode.isChecked() else self.search_edit).setFocus()

    def closeEvent(self, event):
        super().closeEvent(event)
        self.closed.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.apply()
        else:
            super().keyPressEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isVisible() and not self.isActiveWindow() \
                and QApplication.activePopupWidget() is None:
            self.close()
