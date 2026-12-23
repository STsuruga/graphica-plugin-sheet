"""数式を打つ欄。関数の候補と引数の説明、F4 での $ の切り替え、表を押しての番地の入力を受け持つ。

セルの中の編集と、表の上の数式バーで同じものを使う。
"""
import re

from graphica.plugin import ui
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QInputMethodEvent, QPainter, QTextCharFormat
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QWidget

from .address import cell_label, range_label
from .buttons import mix
from .formula import cycle_dollars, references_in
from .functions import FUNCTIONS

# 数式の中で参照に付ける色(明るい画面でも暗い画面でも見える濃さ)
REFERENCE_COLORS = ("#3b82f6", "#ef6c4d", "#8b5cf6", "#16a34a", "#db2777", "#ca8a04")
_WORD = re.compile(r"(?<![\w.$!'])[A-Za-z][A-Za-z0-9.]*$")
_STRING = re.compile(r'"(?:[^"]|"")*"?')
_LIST_LENGTH = 8


class HintList(QListWidget):
    """入力欄の下に出す、関数の候補か、今の関数の引数の説明。フォーカスは取らない。"""

    def __init__(self, window):
        super().__init__(window)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        surface, chosen = mix("accent", "surface", 0.10), mix("accent", "surface", 0.30)
        self.setStyleSheet(
            f"QListWidget {{ background: {surface}; color: {ui.theme_color('text_primary')}; border-radius: 6px;"
            " padding: 4px; } QListWidget::item { padding: 3px 8px; border-radius: 4px; }"
            f"QListWidget::item:selected {{ background: {chosen}; color: {ui.theme_color('text_primary')}; }}")
        self.hide()

    def show_lines(self, lines, choosing, field):
        self.clear()
        self.addItems(lines)
        self.setCurrentRow(0 if choosing else -1)
        width = max(self.fontMetrics().horizontalAdvance(line) for line in lines) + 40
        height = sum(self.sizeHintForRow(i) for i in range(len(lines))) + 10
        window = self.parentWidget()
        width = min(width, window.width() - 8)
        self.resize(width, height)
        below = field.mapTo(window, QPoint(0, field.height() + 3))
        y = below.y() if below.y() + height <= window.height() else below.y() - field.height() - height - 6
        self.move(max(min(below.x(), window.width() - width - 4), 4), max(y, 0))
        self.show()
        self.raise_()


class FormulaInput(QLineEdit):
    """grid はこの欄に番地を入れる表。"""

    def __init__(self, grid, parent=None):
        super().__init__(parent)
        self.grid = grid
        self._hints = None
        self._choosing = False
        self._pointed = None  # 表を押して入れた番地の (始まり, 終わり)。続けて押すと入れ替わる
        self._composing = False  # 日本語入力の変換中
        self.textEdited.connect(self._edited)
        self.textChanged.connect(lambda _text: self.recolor())
        self.textChanged.connect(lambda _text: self.grid.viewport().update())
        self.cursorPositionChanged.connect(lambda _old, _new: self._refresh())

    def is_formula(self):
        return self.text()[:1] in ("=", "＝") and self.text() != ""

    def _edited(self, _text):
        self._pointed = None
        self._refresh()

    def _refresh(self):
        if self.hasFocus():
            self.grid.set_formula_input(self)
            self._update_hints()

    # 番地を表から入れる

    def can_point(self):
        """今、表を押したら番地が入る所か(= や ( や演算子のすぐ後ろか、押して入れたばかりの番地の後ろ)。"""
        if not self.is_formula() or self.isReadOnly():
            return False
        if self._pointed is not None and self._pointed[1] == self.cursorPosition():
            return True
        before = self.text()[:self.cursorPosition()]
        if before.count('"') % 2:  # 文字列の中
            return False
        before = before.rstrip()
        return bool(before) and before[-1] in "=＝(,+-*/^&<>:（，＋－＊／"

    def point(self, rect):
        r0, c0, r1, c1 = rect
        label = cell_label(r0, c0) if (r0, c0) == (r1, c1) else range_label(r0, c0, r1, c1)
        start, end = self._pointed or (self.cursorPosition(), self.cursorPosition())
        text = self.text()
        self._pointed = (start, start + len(label))
        self.setText(text[:start] + label + text[end:])
        self.setCursorPosition(start + len(label))

    def references(self):
        """今のシートの番地 [(文字の始まり, 終わり, 行の範囲, 列の範囲, 色)]。同じ場所の番地は同じ色にする。"""
        if not self.is_formula():
            return []
        colors, found = {}, []
        for start, end, rows, cols in references_in(self.text()):
            color = REFERENCE_COLORS[colors.setdefault((rows, cols), len(colors)) % len(REFERENCE_COLORS)]
            found.append((start, end, rows, cols, color))
        return found

    def is_colored(self):
        return True

    def recolor(self):
        """番地の文字を、表に出している枠と同じ色にする。"""
        if self._composing:
            return
        attributes = []
        for start, end, _rows, _cols, color in self.references() if self.is_colored() else ():
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            attributes.append(QInputMethodEvent.Attribute(
                QInputMethodEvent.AttributeType.TextFormat, start - self.cursorPosition(), end - start, style))
        # QLineEdit で文字の一部に色を付ける方法は、変換中の文字の書式として渡すことだけ
        super().inputMethodEvent(QInputMethodEvent("", attributes))

    def inputMethodEvent(self, event):
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        self.recolor()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._refresh()

    # 候補

    def _context(self):
        """(打ちかけの関数名か None, カーソルのある関数か None)。"""
        before = _STRING.sub(lambda m: "_" * len(m.group()), self.text()[:self.cursorPosition()])
        word = _WORD.search(before)
        depth, inside = 0, None
        for match in reversed(list(re.finditer(r"([A-Za-z][A-Za-z0-9.]*)?\(|\)", before))):
            if match.group() == ")":
                depth += 1
            elif depth:
                depth -= 1
            else:
                inside = (match.group(1) or "").upper()
                break
        return word.group().upper() if word else None, inside

    def _update_hints(self):
        lines, self._choosing = [], False
        if self.is_formula():
            word, inside = self._context()
            found = sorted(name for name in FUNCTIONS if name.startswith(word)) if word else []
            if found:
                lines, self._choosing = [_signature(name) for name in found[:_LIST_LENGTH]], True
            elif inside in FUNCTIONS:
                lines = [_signature(inside)]
        self._show(lines)

    def show_problem(self, text):
        self._choosing = False
        self._show([text])

    def _show(self, lines):
        if not lines:
            self.hide_hints()
            return
        if self._hints is None:
            self._hints = HintList(self.window())
            self._hints.itemClicked.connect(lambda _item: self._choosing and self._complete())
        self._hints.show_lines(lines, self._choosing, self)

    def hide_hints(self):
        if self._hints is not None:
            self._hints.hide()

    def _complete(self):
        name = self._hints.currentItem().text().split("(")[0]
        end = self.cursorPosition()
        start = end - len(_WORD.search(self.text()[:end]).group())
        text = self.text()
        rest = text[end:]
        self.setText(text[:start] + name + "(" + (rest[1:] if rest.startswith("(") else rest))
        self.setCursorPosition(start + len(name) + 1)

    # キー

    def take_key(self, event):
        """数式を打つためのキーなら処理して True。確定などのキーは False を返し、呼んだ側が決める。"""
        key = event.key()
        if self._choosing and self._hints is not None and self._hints.isVisible():
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                step = 1 if key == Qt.Key.Key_Down else -1
                self._hints.setCurrentRow((self._hints.currentRow() + step) % self._hints.count())
                return True
            if key == Qt.Key.Key_Tab:
                self._complete()
                return True
            if key == Qt.Key.Key_Escape:
                self._choosing = False
                self.hide_hints()
                return True
        if key == Qt.Key.Key_F4 and self.is_formula():
            changed = cycle_dollars(self.text(), self.cursorPosition())
            if changed is not None:
                self._pointed = None
                self.setText(changed[0])
                self.setCursorPosition(changed[1])
            return True
        return False

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if event.reason() not in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self.finish()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.finish()

    def finish(self):
        self._pointed = None
        self.hide_hints()
        self.grid.set_formula_input(None, self)

    def discard_hints(self):
        if self._hints is not None:
            self._hints.deleteLater()
            self._hints = None


def _signature(name):
    return f"{name}({FUNCTIONS[name].hint})"


class FormulaBar(QWidget):
    """表の上の1行。選んでいるセルの中身(数式なら式)を見せ、ここでも編集できる。"""

    committed = Signal(object, int, int)  # 文字(変えていなければ None), 確定したあとに動く行と列

    def __init__(self, grid, parent=None):
        super().__init__(parent)
        self.check = lambda text: None
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 6)
        row.setSpacing(8)
        mark = QLabel("fx")
        mark.setToolTip("選んでいるセルの中身。数式は = から始めます")
        mark.setStyleSheet(f"color: {ui.theme_color('text_muted')}; font-style: italic;")
        self.input = _BarInput(self, grid)
        self.input.setFrame(False)
        self.input.setAccessibleName("数式バー")
        self.input.setStyleSheet(
            f"QLineEdit {{ background: {mix('text_primary', 'surface', 0.05)}; border: none; border-radius: 5px;"
            " padding: 4px 8px; }")
        row.addWidget(mark)
        row.addWidget(self.input, 1)
        self._shown = ""

    def paintEvent(self, _event):
        QPainter(self).fillRect(self.rect(), QColor(ui.theme_color("surface")))

    def show_text(self, text):
        """選んだセルの中身に替える。打っている途中なら何もしない。"""
        self._shown = text
        if not self.input.hasFocus() and self.input.text() != text:
            self.input.setText(text)
            self.input.setCursorPosition(0)

    def show_typing(self, text):
        if not self.input.hasFocus():
            self.input.setText(text)

    def commit(self, d_row=0, d_col=0, force=False):
        """確定する。読めない数式なら理由を出して続ける(force なら、続けずに文字として入れる)。"""
        text = self.input.text()
        problem = self.check(text) if text != self._shown else None
        if problem and not force:
            self.input.show_problem(problem)
            return
        changed, self._shown = text != self._shown, text
        if d_row or d_col or changed:
            self.committed.emit(text if changed else None, d_row, d_col)

    def cancel(self):
        self.input.setText(self._shown)
        self.committed.emit(None, 0, 0)


class _BarInput(FormulaInput):
    def __init__(self, bar, grid):
        super().__init__(grid)
        self.bar = bar
        grid.formulaInputChanged.connect(self.recolor)

    def is_colored(self):
        return self.grid.is_typing_formula()  # 選んでいるだけのときは、表にも枠を出さないので色を付けない

    def event(self, event):
        if event.type() == event.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.keyPressEvent(event)  # 欄を移るキーになる前に受け取る
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        key = event.key()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self.take_key(event):
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.bar.commit(-1 if shift else 1, 0)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.bar.commit(0, -1 if key == Qt.Key.Key_Backtab or shift else 1)
        elif key == Qt.Key.Key_Escape:
            self.bar.cancel()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if event.reason() not in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self.bar.commit(force=True)
