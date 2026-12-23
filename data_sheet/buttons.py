"""アイコン付きのボタン。アイコンの色はテーマに追従する。"""
import os

from graphica.plugin import ui
from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QPushButton

_ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_SIZE = 16
_GAP = 5  # アイコンと文字の間。Qt の既定では詰まりすぎるので、絵の右に余白を持たせる


def load_icon(name, color):
    with open(os.path.join(_ICONS_DIR, f"{name}.svg"), encoding="utf-8") as f:
        renderer = QSvgRenderer(QByteArray(f.read().replace("currentColor", color).encode("utf-8")))
    icon = QIcon()
    for scale in (1, 1.25, 1.5, 2, 3):  # 画面の拡大率ごとに描き、にじませない
        side = round(_SIZE * scale)
        pixmap = QPixmap(round((_SIZE + _GAP) * scale), side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter, QRectF(0, 0, side, side))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


class IconButton(QPushButton):
    """primary なら強調の色で塗る(本体の QSS が見るプロパティ)。それ以外は枠付きの普通のボタン。"""

    def __init__(self, text, icon_name, slot, primary=False, tool_tip="", parent=None):
        super().__init__(text, parent)
        self._icon_name, self._primary, self._icon_color = icon_name, primary, None
        if primary:
            self.setProperty("primaryButton", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(_SIZE + _GAP, _SIZE))
        self.setAutoDefault(False)
        self.setToolTip(tool_tip)
        self.clicked.connect(lambda: slot())
        self._update_icon()

    def _update_icon(self):
        color = ui.theme_color("on_accent" if self._primary else "accent_fg")
        if color != self._icon_color:
            self._icon_color = color
            self.setIcon(load_icon(self._icon_name, color))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._update_icon()
