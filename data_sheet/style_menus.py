"""表示形式と色を選ぶメニュー。選んだ結果は choose(値) で返す。"""
import datetime as dt

from graphica.plugin import ui
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QGridLayout, QInputDialog, QMenu, QPushButton, QWidget, QWidgetAction

from .styles import FORMATS, formatted, is_date_format, normalized

_TEXT_COLORS = (("赤", "#d92d20"), ("オレンジ", "#e8590c"), ("黄土", "#b7791f"), ("緑", "#2b8a3e"), ("水色", "#0b7285"),
                ("青", "#1c6dd0"), ("紫", "#7048e8"), ("灰", "#868e96"))
_FILLS = (("赤", "#ffd8d8"), ("オレンジ", "#ffe0c2"), ("黄", "#fff0a8"), ("緑", "#cdeccf"), ("水色", "#c3eef2"),
          ("青", "#cfe2fb"), ("紫", "#e2d9fb"), ("灰", "#e3e6ea"))


def format_name(code):
    return next((name for name, known in FORMATS if known == code), "ユーザー設定")


def format_menu(parent, code, value, choose):
    """値の見え方を右に添える。code は今の表示形式、value は選んでいるセルの値。"""
    menu = QMenu(parent)
    for name, known in FORMATS:
        sample = value if isinstance(value, (int, float)) and not isinstance(value, bool) else 1234.5
        if is_date_format(known):
            sample = value if isinstance(value, dt.datetime) else dt.datetime(2026, 1, 31, 12, 34, 56)
        action = menu.addAction(f"{name}\t{formatted(sample, known)}")
        action.setCheckable(True)
        action.setChecked(known == code)
        action.triggered.connect(lambda _on=False, c=known: choose(c))
    menu.addSeparator()
    menu.addAction("ユーザー設定...").triggered.connect(lambda: _ask_format(parent, code, choose))
    return menu


def _ask_format(parent, code, choose):
    label = "表示形式(Excel と同じ書き方。例: 0.000、#,##0.0、0.0 nm、yyyy/mm/dd)"
    text = code or "0.00"
    while True:
        text, accepted = QInputDialog.getText(parent, "表示形式", label, text=text)
        text = text.strip()
        if not accepted:
            return
        made = normalized(text) if text else ""
        if made is not None:
            choose(made)
            return
        label = "この書き方は使えません。例: 0.000、#,##0.0、0.0 nm、yyyy/mm/dd"


def color_menu(parent, filling, color, choose):
    menu = QMenu(parent)
    menu.addAction("塗りつぶしなし" if filling else "自動").triggered.connect(lambda: choose(""))
    palette = QWidget()
    grid = QGridLayout(palette)
    grid.setContentsMargins(12, 6, 12, 6)
    grid.setSpacing(6)
    for number, (name, value) in enumerate(_FILLS if filling else _TEXT_COLORS):
        button = QPushButton()
        button.setFixedSize(26, 26)
        button.setToolTip(name)
        button.setAccessibleName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        ring = ui.theme_color("accent") if value == color else value
        button.setStyleSheet(
            f"QPushButton {{ background: {value}; border: 2px solid {ring}; border-radius: 6px; padding: 0; }}"
            f"QPushButton:hover, QPushButton:focus {{ border-color: {ui.theme_color('text_primary')}; }}")
        button.clicked.connect(lambda _on=False, v=value: (menu.close(), choose(v)))
        grid.addWidget(button, number // 4, number % 4)
    holder = QWidgetAction(menu)
    holder.setDefaultWidget(palette)
    menu.addAction(holder)
    menu.addAction("その他の色...").triggered.connect(lambda: _ask_color(parent, color, choose))
    return menu


def _ask_color(parent, color, choose):
    chosen = QColorDialog.getColor(QColor(color or "#ffffff"), parent, "色の選択")
    if chosen.isValid():
        choose(chosen.name())
