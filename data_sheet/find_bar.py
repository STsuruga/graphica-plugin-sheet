"""検索と置換の帯。表の上に出し、表を見ながら使う。探すのも書き換えるのもウィンドウに頼む。"""
from graphica.plugin import ui
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QCheckBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QWidget

from .buttons import IconButton, mix

_DELAY_MS = 150


class FindBar(QWidget):
    changed = Signal()           # 探す文字か条件が変わった(打ち終わってから)
    stepped = Signal(int)        # 次(1)か前(-1)へ
    replaceRequested = Signal(bool)  # すべてか
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 2, 10, 8)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        self.text_edit, self.new_edit = self._field("検索"), self._field("置換後の文字(空なら消す)")
        self.count_label = QLabel()
        self.count_label.setMinimumWidth(self.fontMetrics().horizontalAdvance("99999 / 99999 件"))
        self.case_check = QCheckBox("大文字と小文字を区別")
        self.whole_check = QCheckBox("セル全体が一致")
        self.scope_check = QCheckBox()  # 範囲を選んで開いたときだけ出す
        find_row, self.replace_row = QHBoxLayout(), QWidget()
        find_row.setSpacing(6)
        find_row.addWidget(IconButton("", "chevron-up", lambda: self.stepped.emit(-1), tool_tip="前を検索(Shift+Enter)"))
        find_row.addWidget(IconButton("", "chevron-down", lambda: self.stepped.emit(1), tool_tip="次を検索(Enter)"))
        for widget in (self.count_label, self.case_check, self.whole_check, self.scope_check):
            find_row.addWidget(widget)
        find_row.addStretch(1)
        find_row.addWidget(IconButton("", "x", self.close_bar, tool_tip="閉じる(Esc)"))
        buttons = QHBoxLayout(self.replace_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        buttons.addWidget(IconButton("置換", "replace", lambda: self.replaceRequested.emit(False),
                                     tool_tip="選んでいるセルを置き換えて次へ(Enter)"))
        buttons.addWidget(IconButton("すべて置換", "replace", lambda: self.replaceRequested.emit(True),
                                     tool_tip="見つかった全部を置き換える"))
        buttons.addStretch(1)
        grid.addWidget(self.text_edit, 0, 0)
        grid.addLayout(find_row, 0, 1)
        grid.addWidget(self.new_edit, 1, 0)
        grid.addWidget(self.replace_row, 1, 1)
        grid.setColumnStretch(1, 1)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_DELAY_MS)
        self._timer.timeout.connect(self.changed)
        self.text_edit.textChanged.connect(lambda _text: self._timer.start())
        for check in (self.case_check, self.whole_check, self.scope_check):
            check.toggled.connect(lambda _on: self.changed.emit())
        self.hide()

    def _field(self, name):
        field = QLineEdit()
        field.setPlaceholderText(name)
        field.setAccessibleName(name)
        field.setFixedWidth(230)
        field.setFrame(False)
        field.setStyleSheet(f"QLineEdit {{ background: {mix('text_primary', 'surface', 0.05)}; border: none;"
                            " border-radius: 5px; padding: 5px 8px; }")
        return field

    def open_bar(self, replacing, text, scope=""):
        """text は、選んでいるセルの文字。空なら前に探した文字のまま。scope は選んでいる範囲の名前。"""
        self.set_scope(scope)
        self.new_edit.setVisible(replacing)
        self.replace_row.setVisible(replacing)
        if text:
            self.text_edit.setText(text)
        self.show()
        self.text_edit.setFocus()
        self.text_edit.selectAll()
        self._timer.stop()  # 開いただけでは選択を動かさない

    def set_scope(self, scope):
        self.scope_check.blockSignals(True)
        self.scope_check.setText(f"{scope} だけ")
        self.scope_check.setChecked(bool(scope))
        self.scope_check.setVisible(bool(scope))
        self.scope_check.blockSignals(False)

    def close_bar(self):
        self._timer.stop()
        self.hide()
        self.closed.emit()

    def set_extra_delay(self, milliseconds):
        self._timer.setInterval(_DELAY_MS + milliseconds)

    def conditions(self):
        return self.text_edit.text(), self.case_check.isChecked(), self.whole_check.isChecked()

    def finish_typing(self):
        """打ってすぐ Enter を押したとき、待たずに探す。"""
        if self._timer.isActive():
            self._timer.stop()
            self.changed.emit()
            return True
        return False

    def show_count(self, number, total):
        """number は今のセルが何件目か(違えば 0)。"""
        self.count_label.setText("" if not self.text_edit.text() else "見つかりません" if not total
                                 else f"{number} / {total} 件" if number else f"{total} 件")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close_bar()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.new_edit.hasFocus():
                self.replaceRequested.emit(False)
            elif not self.finish_typing():
                self.stepped.emit(-1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event):
        QPainter(self).fillRect(self.rect(), QColor(ui.theme_color("surface")))
