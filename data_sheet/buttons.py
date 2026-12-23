"""アイコン付きのボタン。アイコンの色はテーマに追従する。"""
import os
from functools import lru_cache

from graphica.plugin import ui
from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QSizePolicy, QWidget

_ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_SIZE = 16
_GAP = 5  # アイコンと文字の間。Qt の既定では詰まりすぎるので、絵の右に余白を持たせる


@lru_cache(maxsize=100)
def _renderer(name, color):
    with open(os.path.join(_ICONS_DIR, f"{name}.svg"), encoding="utf-8") as f:
        return QSvgRenderer(QByteArray(f.read().replace("currentColor", color).encode("utf-8")))


def paint_icon(painter, rect, name, color):
    _renderer(name, color).render(painter, QRectF(rect))


def load_icon(name, color):
    renderer, icon = _renderer(name, color), QIcon()
    for scale in (1, 1.25, 1.5, 2, 3):  # 画面の拡大率ごとに描き、にじませない
        side = round(_SIZE * scale)
        pixmap = QPixmap(round((_SIZE + _GAP) * scale), side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter, QRectF(0, 0, side, side))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def mix(front, back, amount):
    """テーマの色 front を back に amount(0〜1)だけ混ぜた色。"""
    a, b = QColor(ui.theme_color(front)), QColor(ui.theme_color(back))
    return QColor(*(round(y + (x - y) * amount) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))).name()


def _look(role):
    """(地, ホバー, 押下, 文字, アイコン)の色。線で囲まず、地の濃さだけで押せる場所だと分かるようにする。"""
    if role == "primary":
        return (mix("accent", "surface", 1), mix("accent", "surface", 0.88), mix("accent", "surface", 0.78),
                ui.theme_color("on_accent"), ui.theme_color("on_accent"))
    if role in ("soft", "soft_main"):  # 色の付いた帯や、ダイアログの灰色の地の上。暗い配色では、帯より明るくしないと凹んで見える
        dark = QColor(ui.theme_color("surface")).lightness() < 128
        base, hover, pressed = (0.20, 0.28, 0.36) if dark else (0, 0.10, 0.18)
        front = "text_secondary" if dark else "accent"
        main = role == "soft_main"
        return (mix(front, "surface", base), mix(front, "surface", hover), mix(front, "surface", pressed),
                ui.theme_color("accent_fg" if main else "text_primary"),
                ui.theme_color("accent_fg" if main else "text_secondary"))
    return (mix("text_secondary", "surface", 0.10), mix("text_secondary", "surface", 0.17),
            mix("text_secondary", "surface", 0.25), ui.theme_color("text_primary"), ui.theme_color("text_secondary"))


class IconButton(QPushButton):
    """role は "primary"(1つの画面に1つだけ)、"tonal"、"soft"、"soft_main"。色はテーマに追従する。"""

    def __init__(self, text, icon_name, slot, role="tonal", tool_tip="", parent=None):
        super().__init__(text, parent)
        self._icon_name, self._role, self._colors, self._on = icon_name, role, None, False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(_SIZE + _GAP, _SIZE))
        self.setAutoDefault(False)
        self.setToolTip(tool_tip)
        self.clicked.connect(lambda: slot())
        self._apply_colors()

    def set_face(self, text, icon_name):
        self.setText(text)
        self._icon_name, self._colors = icon_name, None
        self._apply_colors()

    def set_on(self, on):
        """入っている(太字など)ことを、地の色で見せる。"""
        self._on = on
        self._apply_colors()

    def _apply_colors(self):
        colors = _look(self._role)
        if self._on:
            colors = (mix("accent", "surface", 0.24), mix("accent", "surface", 0.32), mix("accent", "surface", 0.40),
                      ui.theme_color("accent_fg"), ui.theme_color("accent_fg"))
        if colors == self._colors:
            return
        self._colors = colors  # setStyleSheet も changeEvent を呼ぶので、先に覚える
        base, hover, pressed, text, icon = colors
        padding = "0 11px 0 9px" if self.text() else f"0 {8 - _GAP}px 0 8px"  # 絵だけのときは真ん中に置く
        weight = 600 if self._role in ("primary", "soft_main") else 400
        self.setStyleSheet(
            f"QPushButton {{ background: {base}; color: {text}; border: 1px solid {base}; border-radius: 6px;"
            f" padding: {padding}; min-height: 26px; max-height: 26px; font-weight: {weight}; }}"
            f"QPushButton:hover {{ background: {hover}; border-color: {hover}; }}"
            f"QPushButton:pressed {{ background: {pressed}; border-color: {pressed}; }}"
            f"QPushButton:focus {{ border-color: {ui.theme_color('accent')}; }}"
            f"QPushButton:disabled {{ color: {ui.theme_color('text_muted')}; }}")
        self.setIcon(load_icon(self._icon_name, icon))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._apply_colors()


class SegmentedChoice(QWidget):
    """1つだけ選ぶ、つながった切り替えボタン。buttons は渡した文字の順(isChecked / setChecked / toggled を使う)。"""

    def __init__(self, texts, parent=None):
        super().__init__(parent)
        self._colors = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setObjectName("segmentedChoice")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self.buttons = []
        for text in texts:
            button = QPushButton(text)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._group.addButton(button)
            layout.addWidget(button)
            self.buttons.append(button)
        self.buttons[0].setChecked(True)
        self._apply_colors()

    def _apply_colors(self):
        dark = QColor(ui.theme_color("surface")).lightness() < 128
        track, hover, chosen = (0.12, 0.22, 0.36) if dark else (0.20, 0.10, 0)
        colors = [mix("text_secondary", "surface", amount) for amount in (track, hover, chosen)]
        colors += [ui.theme_color(name) for name in ("text_secondary", "accent_fg", "text_muted", "accent")]
        if colors == self._colors:
            return
        self._colors = colors  # setStyleSheet も changeEvent を呼ぶので、先に覚える
        track, hover, chosen, text, chosen_text, muted, focus = colors
        self.setStyleSheet(
            f"#segmentedChoice {{ background: {track}; border-radius: 8px; }}"
            f"QPushButton {{ background: transparent; color: {text}; border: 1px solid transparent; border-radius: 6px;"
            f" padding: 0 14px; min-height: 24px; max-height: 24px; font-weight: 400; }}"
            f"QPushButton:hover:enabled {{ background: {hover}; }}"
            f"QPushButton:checked {{ background: {chosen}; color: {chosen_text}; }}"
            f"QPushButton:checked:hover {{ background: {chosen}; }}"
            f"QPushButton:focus {{ border-color: {focus}; }}"
            f"QPushButton:disabled {{ color: {muted}; }}")

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._apply_colors()
