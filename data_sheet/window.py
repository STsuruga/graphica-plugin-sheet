"""データシートのウィンドウ。本体のタブごとに1つで、閉じるボタンでは隠すだけ(次に開くと続きから)。"""
import logging
import os
import time
from bisect import bisect_left, bisect_right
from dataclasses import replace

from graphica.plugin import ui
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu, QMenuBar, QMessageBox,
    QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from . import arrange, exchange, fileio, filters, frames, links, ranges, storage
from .address import cell_label, column_letters, range_label
from .buttons import IconButton, mix
from .dialogs import DatasetsDialog, ExportDialog, LinksDialog, PlotDialog, SeriesDialog, SortDialog, TextOptionsDialog
from .filter_popup import FilterPopup
from .find_bar import FindBar
from .formula import Formula, FormulaSyntaxError, looks_like_formula
from .formula_edit import FormulaBar
from .grid import DEFAULT_COLUMN_WIDTH, GridView, SheetModel
from .style_menus import color_menu, format_menu, format_name
from .styles import PLAIN, with_decimals
from .taskbar import show_in_taskbar
from .values import display_text, from_foreign, parse_text
from .workbook import (
    AddSheet, ChangeStyles, DeleteColumns, DeleteRows, Group, InsertColumns, InsertRows, MoveCells, MoveColumns, MoveSheet,
    PutStyles, RemoveSheet, RenameSheet, SetCells, SetNames,
)

logger = logging.getLogger(__name__)

WINDOW_TITLE = "データシート"
_READ_FILTER = "表のファイル (*.csv *.txt *.tsv *.dat *.xlsx *.xlsm *.xls);;すべてのファイル (*)"
_STATISTICS_DELAY_MS = 60
_FIND_DELAY_MS = 200
_MAX_FIND_WAIT_MS = 1500
_REOPEN_SECONDS = 0.3  # ボタンを押して小窓が閉じた直後の、同じ押下では開き直さない


class _FormulaText(str):
    """貼り付けた文字のうち、数式として読むもの。"""


def _keep_formula(text):
    return _FormulaText(text.strip()) if looks_like_formula(text.strip()) else parse_text(text)


class HeaderBar(QWidget):
    """メニューの下の帯。左に操作、右に主ボタン。幅が足りなければ、メニューにもある optional を隠す。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(10, 7, 10, 8)
        self.row.setSpacing(6)
        self.optional = QWidget()
        self.optional_row = QHBoxLayout(self.optional)
        self.optional_row.setContentsMargins(10, 0, 10, 0)
        self.optional_row.setSpacing(6)

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if not self.optional.isHidden():
            size.setWidth(size.width() - self.optional.sizeHint().width() - self.row.spacing())
        return size

    def resizeEvent(self, event):
        super().resizeEvent(event)
        needed = self.minimumSizeHint().width() + self.optional.sizeHint().width() + self.row.spacing()
        self.optional.setVisible(self.width() >= needed)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(ui.theme_color("surface")))


class NoticeBar(QWidget):
    """表の上に出す知らせ。buttons は (文字, アイコン, 押したときの関数)で、最初の1つを勧める。"""

    def __init__(self, buttons, parent=None, recommend=True):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(22, 6, 16, 14)
        row.setSpacing(6)
        self.label = QLabel()
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1)
        self.buttons = []
        for text, icon, slot in buttons:
            button = IconButton(text, icon, slot, role="soft_main" if recommend and not self.buttons else "soft")
            row.addWidget(button)
            self.buttons.append(button)
        self.hide()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(ui.theme_color("surface")))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(mix("accent", "surface", 0.10)))
        painter.drawRoundedRect(self.rect().adjusted(10, 0, -10, -8), 8, 8)

    def set_text(self, text):
        self.label.setText(text or "")
        self.setVisible(bool(text))


class SheetTabs(QTabBar):
    def minimumSizeHint(self):
        # 既定の最小幅はタブ1つより広く、シートが少ないと「+」との間が空く
        return super().minimumSizeHint().boundedTo(self.sizeHint())


class SheetWindow(QWidget):
    def __init__(self, ctx):
        super().__init__(ctx.parent_widget, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle(WINDOW_TITLE)
        self.setAcceptDrops(True)
        self.resize(980, 680)
        self.ctx = ctx
        self.locked = False           # 読めないデータの入ったプロジェクト。上書きしないよう編集を止める
        self._stored_revision = None
        self._clip = None             # 最後にコピーしたもの(型を保って貼り付けるため)
        self._view_states = {}        # シートの id → 選択と表示位置
        self._last_folder = ""
        self.book = storage.from_data(None)
        self.manager = None

        self.model = SheetModel(self.book.active, self)
        self.model.edit_cell = self._edit_cell
        self.model.formula_text = self._formula_text
        self.grid = GridView(self.model, self)
        self.grid.clearRequested.connect(self.clear_cells)
        self.grid.fillRequested.connect(self.fill_drag)
        self.grid.fillDownRequested.connect(self.fill_to_neighbor)
        self.grid.fill_preview = self._fill_preview
        self.formula_bar = FormulaBar(self.grid, self)
        self.formula_bar.committed.connect(self._bar_committed)
        self.formula_bar.check = self.grid.check_text = self._formula_problem
        self.grid.cellTyping.connect(self.formula_bar.show_typing)
        self.grid.itemDelegate().closeEditor.connect(lambda *_args: self._show_content())
        self.find_bar = FindBar(self)
        self.find_bar.changed.connect(lambda: self._find(go=True))
        self.find_bar.stepped.connect(self.find_step)
        self.find_bar.replaceRequested.connect(self.replace)
        self.find_bar.closed.connect(self._find_closed)
        self._find_rects = None  # 範囲を選んで検索を開いたときの、その範囲
        self._found = []        # 検索で見つかったセル(行ごと)
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.setInterval(_FIND_DELAY_MS)
        self._find_timer.timeout.connect(self._find)
        self._last_fill = None  # 直前のドラッグ (元の範囲, 埋めた範囲, 連続データにしたか, シート, revision)
        self.fill_button = IconButton("", "copy", self.switch_fill, parent=self.grid.viewport())
        self.fill_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 押した後も、表のキー操作を続けられるようにする
        self.fill_button.hide()
        for bar in (self.grid.verticalScrollBar(), self.grid.horizontalScrollBar()):
            bar.valueChanged.connect(self.fill_button.hide)
        self.grid.selectionModel().selectionChanged.connect(self._selection_changed)
        self.grid.selectionModel().currentChanged.connect(self._selection_changed)
        header = self.grid.horizontalHeader()
        header.nameEdited.connect(lambda col, name: self.run(SetNames(self.sheet.id, {col: name})))
        header.columnsDropped.connect(self.move_columns)
        header.filterRequested.connect(self.open_filter)
        self.grid.filterKeyPressed.connect(self.open_filter)
        self._filter_popup = None
        header.sectionResized.connect(self._width_changed)
        for widget, slot in ((self.grid, self._cell_menu), (header, self._column_menu),
                             (self.grid.verticalHeader(), self._row_menu)):
            widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(slot)

        self.conflict_bar = NoticeBar((("グラフの値を使う", "chart-line", self._take_conflict),
                                       ("シートの値を使う", "table", self._restore_conflict),
                                       ("連動を解除", "unlink", self._cut_conflict)), self)
        self.stale_bar = NoticeBar((("閉じる", "x", lambda: self.manager.dismiss_stale()),), self, recommend=False)
        self.locked_bar = NoticeBar((), self)

        self.tabs = SheetTabs(self)
        self.tabs.setMovable(True)
        self.tabs.setExpanding(False)
        self.tabs.setShape(QTabBar.Shape.RoundedSouth)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_menu)
        self.tabs.currentChanged.connect(self._tab_selected)
        self.tabs.tabMoved.connect(self._tab_moved)
        self.tabs.tabBarDoubleClicked.connect(lambda index: index >= 0 and self.rename_sheet())
        self.add_button = QToolButton(self)
        self.add_button.setText("+")
        self.add_button.setToolTip("シートを追加")
        self.add_button.clicked.connect(self.add_sheet)
        self.address_label, self.statistics_label, self.filter_label = QLabel(), QLabel(), QLabel()
        self.statistics_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self._build_actions()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.setMenuBar(self.menu_bar)
        layout.addWidget(self.header_bar)
        for bar in (self.locked_bar, self.conflict_bar, self.stale_bar):
            layout.addWidget(bar)
        layout.addWidget(self.formula_bar)
        layout.addWidget(self.find_bar)
        layout.addWidget(self.grid, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(4, 0, 10, 4)
        bottom.addWidget(self.tabs)
        bottom.addWidget(self.add_button)
        bottom.addStretch(1)
        bottom.addWidget(self.filter_label)
        bottom.addSpacing(16)
        bottom.addWidget(self.address_label)
        bottom.addSpacing(16)
        bottom.addWidget(self.statistics_label)
        layout.addLayout(bottom)

        self._statistics_timer = QTimer(self)
        self._statistics_timer.setSingleShot(True)
        self._statistics_timer.setInterval(_STATISTICS_DELAY_MS)
        self._statistics_timer.timeout.connect(self._update_statistics)

        ctx.on_datasets_changed(self._datasets_changed)
        ctx.on_project_saving(self.store)
        ctx.on_project_loaded(self.load)
        self.load()

    # メニュー

    def _build_actions(self):
        self.menu_bar = QMenuBar(self)
        self.menu_bar.setNativeMenuBar(False)
        self.header_bar = HeaderBar(self)
        self.actions_by_name = {}
        std = QKeySequence.StandardKey
        menus = (
            ("ファイル", (
                ("open", "開く...", self.open_files, std.Open),
                ("open_text", "形式を指定して開く...", self.open_text_with_options, None),
                ("open_dataset", "データセットから開く...", self.open_datasets, None),
                None,
                ("export", "エクスポート...", self.export, std.Save),
                None,
                ("close", "閉じる", self.close, std.Close),
            )),
            ("編集", (
                ("undo", "元に戻す", self.undo, std.Undo),
                ("redo", "やり直す", self.redo, None),
                None,
                ("cut", "切り取り", lambda: self.copy(cut=True), std.Cut),
                ("copy", "コピー", self.copy, std.Copy),
                ("copy_names", "列名付きでコピー", lambda: self.copy(names=True), "Ctrl+Shift+C"),
                ("paste", "貼り付け", self.paste, std.Paste),
                ("paste_values", "値だけ貼り付け", lambda: self.paste(values_only=True), "Ctrl+Shift+V"),
                ("clear", "クリア", self.clear_cells, None),
                None,
                ("fill_down", "下方向へコピー", lambda: self.fill(down=True), "Ctrl+D"),
                ("fill_right", "右方向へコピー", lambda: self.fill(down=False), "Ctrl+R"),
                ("series", "連続データを作成...", self.make_series, None),
                None,
                ("find", "検索...", self.open_find, "Ctrl+F"),
                ("replace", "置換...", lambda: self.open_find(replacing=True), "Ctrl+H"),
                None,
                ("select_all", "すべて選択", self.select_all, std.SelectAll),
            )),
            ("行・列", (
                ("rows_above", "上に行を挿入", lambda: self.insert_rows(below=False), None),
                ("rows_below", "下に行を挿入", lambda: self.insert_rows(below=True), None),
                ("columns_left", "左に列を挿入", lambda: self.insert_columns(right=False), None),
                ("columns_right", "右に列を挿入", lambda: self.insert_columns(right=True), None),
                ("insert", "選択した行・列の数だけ挿入", self.insert_selected, "Ctrl++"),
                None,
                ("delete_rows", "行を削除", self.delete_rows, None),
                ("delete_columns", "列を削除", self.delete_columns, None),
                ("delete", "選択した行・列を削除", self.delete_selected, "Ctrl+-"),
                None,
                ("column_left", "列を左へ移動", lambda: self.shift_columns(-1), None),
                ("column_right", "列を右へ移動", lambda: self.shift_columns(1), None),
                None,
                ("rename_column", "列名を変更 (F2)", self.rename_column, None),
                ("row_to_names", "この行を列名にする", self.row_to_names, None),
            )),
            ("書式", (
                ("format", "表示形式...", self.choose_format, "Ctrl+1"),
                ("more_decimals", "小数点以下の桁数を増やす", lambda: self.change_decimals(1), None),
                ("less_decimals", "小数点以下の桁数を減らす", lambda: self.change_decimals(-1), None),
                None,
                ("bold", "太字", self.toggle_bold, "Ctrl+B"),
                ("color", "文字の色...", lambda: self.choose_color(filling=False), None),
                ("fill_color", "塗りつぶしの色...", lambda: self.choose_color(filling=True), None),
                None,
                ("clear_styles", "書式のクリア", self.clear_styles, None),
            )),
            ("データ", (
                ("sort_up", "昇順で並べ替え", lambda: self.sort(False), None),
                ("sort_down", "降順で並べ替え", lambda: self.sort(True), None),
                ("sort", "並べ替え...", self.sort_with_options, None),
                None,
                ("filter", "フィルター", self.toggle_filter, "Ctrl+Shift+L"),
                ("filter_clear", "フィルターの条件をクリア", self.clear_filter, None),
                ("filter_again", "フィルターを再適用", self.reapply_filter, "Ctrl+Alt+L"),
            )),
            ("表示", (
                ("freeze_row", "先頭行の固定", lambda: self.freeze(1, 0), None),
                ("freeze_column", "先頭列の固定", lambda: self.freeze(0, 1), None),
                ("freeze_here", "選択セルの上と左を固定", lambda: self.freeze(*self.grid.active()), None),
                ("unfreeze", "固定の解除", lambda: self.freeze(0, 0), None),
            )),
            ("グラフ", (
                ("plot", "選択範囲をプロット...", self.plot_selection, "Ctrl+Return"),
                ("links", "連動の管理...", self.show_links, None),
            )),
        )
        self._menus = []  # メニューとその項目は、参照を持ち続けないと Qt 側が先に消えることがある
        for title, entries in menus:
            menu = self.menu_bar.addMenu(title)
            self._menus.append((menu, menu.menuAction()))
            for entry in entries:
                if entry is None:
                    menu.addSeparator()
                    continue
                name, text, slot, shortcut = entry
                action = QAction(text, self)
                if shortcut is not None:
                    action.setShortcut(QKeySequence(shortcut))
                action.triggered.connect(lambda _checked=False, run=slot: run())
                menu.addAction(action)
                self.actions_by_name[name] = action
        self.actions_by_name["filter"].setCheckable(True)
        self.actions_by_name["redo"].setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.actions_by_name["insert"].setShortcuts([QKeySequence("Ctrl++"), QKeySequence("Ctrl+Shift++"),
                                                     QKeySequence("Ctrl+Shift+;")])
        for text, icon, slot, tip in (
                ("開く", "folder", self.open_files, "csv / txt / xlsx などを開く(Ctrl+O)"),
                ("エクスポート", "file-export", self.export, "csv / xlsx に保存(Ctrl+S)"),
                ("連動", "link", self.show_links, "グラフのデータセットとの連動を管理")):
            self.header_bar.row.addWidget(IconButton(text, icon, slot, tool_tip=tip))
        self.format_button = IconButton("ユーザー設定", "number", self.choose_format, tool_tip="表示形式(Ctrl+1)")
        self.format_button.setFixedWidth(self.format_button.sizeHint().width())  # 名前の長さで隣が動かないようにする
        self.bold_button = IconButton("", "bold", self.toggle_bold, tool_tip="太字(Ctrl+B)")
        self.color_button = IconButton("", "typography", lambda: self.choose_color(False), tool_tip="文字の色")
        self.fill_color_button = IconButton("", "paint", lambda: self.choose_color(True), tool_tip="塗りつぶしの色")
        for button in (self.format_button,
                       IconButton("", "decimal-more", lambda: self.change_decimals(1), tool_tip="小数点以下の桁数を増やす"),
                       IconButton("", "decimal-less", lambda: self.change_decimals(-1), tool_tip="小数点以下の桁数を減らす"),
                       self.bold_button, self.color_button, self.fill_color_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 押した後も、表のキー操作を続けられるようにする
            self.header_bar.optional_row.addWidget(button)
        self.header_bar.row.addWidget(self.header_bar.optional)
        self.filter_button = IconButton("", "filter", self.toggle_filter, tool_tip="フィルター(Ctrl+Shift+L)")
        self.header_bar.row.addWidget(self.filter_button)
        self.header_bar.row.addWidget(IconButton("", "search", self.open_find, tool_tip="検索(Ctrl+F)、置換(Ctrl+H)"))
        self.header_bar.row.addStretch(1)
        self.header_bar.row.addWidget(IconButton("プロット", "chart-line", self.plot_selection, role="primary",
                                                 tool_tip="選択範囲からグラフを作る(Ctrl+Enter)"))

    def _popup(self, names, position):
        menu = QMenu(self)
        for name in names:
            if name is None:
                menu.addSeparator()
            else:
                menu.addAction(self.actions_by_name[name])
        menu.exec(position)
        menu.deleteLater()

    def _cell_menu(self, position):
        self._popup(("plot", None, "cut", "copy", "copy_names", "paste", "paste_values", "clear", None, "fill_down", "series", None,
                     "rows_above", "rows_below", "columns_left", "columns_right", None, "delete_rows", "delete_columns",
                     None, "sort_up", "sort_down", "filter", None, "format", "row_to_names"), self.grid.viewport().mapToGlobal(position))

    def _column_menu(self, position):
        header = self.grid.horizontalHeader()
        section = header.logicalIndexAt(position)
        if section >= 0 and self.grid.whole_column_block(section) is None:
            self.grid.select_columns(section, 1)
        self._popup(("plot", None, "rename_column", None, "columns_left", "columns_right", "delete_columns", None,
                     "column_left", "column_right", None, "sort_up", "sort_down", "filter", None, "format", None, "cut", "copy",
                     "copy_names", "paste", "paste_values", "clear"),
                    header.viewport().mapToGlobal(position))

    def _row_menu(self, position):
        header = self.grid.verticalHeader()
        section = header.logicalIndexAt(position)
        chosen = any(r0 <= section <= r1 for r0, _c0, r1, _c1 in self.grid.rects())
        if section >= 0 and not (chosen and self.grid.is_whole_rows()):
            self.grid.select_range(section, 0, section, self.model.columnCount() - 1)
        self._popup(("rows_above", "rows_below", "delete_rows", None, "row_to_names", None, "cut", "copy", "paste",
                     "paste_values", "clear"), header.viewport().mapToGlobal(position))

    # ブックと本体

    @property
    def sheet(self):
        return self.book.active

    def load(self):
        """プロジェクトに入っているシートを読む(ウィンドウを開いたときと、別のプロジェクトを開いたとき)。"""
        try:
            book, self.locked, message = storage.from_data(self.ctx.project_data()), False, None
        except storage.StorageError as e:
            book, self.locked, message = storage.from_data(None), True, str(e)
        self.locked_bar.set_text(message)
        self.formula_bar.input.setReadOnly(self.locked)
        self.book = book
        self._stored_revision = book.revision
        self._view_states.clear()
        self._clip = None
        self.manager = links.LinkManager(self.ctx, book, self._links_changed, lambda f: QTimer.singleShot(0, f))
        book.listeners.append(self._book_changed)
        self._show_active_sheet()
        self._links_changed()

    def store(self):
        """保存の直前に呼ばれる。変わっていなければ何もしない(大きな表では変換に時間がかかる)。"""
        if self.locked or self.book.revision == self._stored_revision:
            return
        self.ctx.set_project_data(storage.to_data(self.book))
        self._stored_revision = self.book.revision

    def run(self, command):
        if self.locked:
            self._notify("このプロジェクトのシートは編集できません。")
            return
        self.grid.horizontalHeader().finish_editing(commit=False)
        self.book.run(command)

    def undo(self):
        command = self.book.undo()
        if command is not None:
            self._notify(f"元に戻しました: {command.text}")

    def redo(self):
        command = self.book.redo()
        if command is not None:
            self._notify(f"やり直しました: {command.text}")

    def _book_changed(self, changes):
        kinds = {change.kind for change in changes}
        if "sheets" in kinds or self.model.sheet is not self.book.active:
            self._show_active_sheet()
        else:
            self.model.refresh()
            self._show_filter()
            if self.find_bar.isVisible():
                self._find_timer.start()
            if "columns" in kinds:
                self._apply_column_widths()
        self._update_history_actions()
        self._selection_changed()
        try:
            self.manager.sheet_changed(changes)
        except Exception as e:
            logger.exception("グラフへの反映に失敗しました")
            QMessageBox.warning(self, WINDOW_TITLE, f"グラフに反映できませんでした: {e}")

    def _datasets_changed(self):
        if self.manager is not None:
            self.manager.reconcile()

    def _links_changed(self):
        if self.manager is None:
            return
        conflicts = self.manager.conflicts()
        text = None
        if conflicts:
            ds = self.manager.dataset(conflicts[0])
            others = f"(ほか {len(conflicts) - 1} 件)" if len(conflicts) > 1 else ""
            text = f"「{ds.name}」の値がシートとグラフで違います。どちらを使いますか?{others}"
        self.conflict_bar.set_text(text)
        stale = self.manager.stale_results()
        self.stale_bar.set_text(
            "、".join(f"「{ds.name}」のフィットなど {count} 件" for ds, count in stale)
            + "は、編集や絞り込みの前の値で計算した結果です。" if stale else None)

    def _take_conflict(self):
        conflicts = self.manager.conflicts()
        if conflicts:
            problem = self.manager.take_into_sheet(conflicts[0])
            if problem:
                QMessageBox.information(self, WINDOW_TITLE,
                                        f"{problem}\n「シートの値を使う」か「連動を解除」を選んでください。")

    def _restore_conflict(self):
        conflicts = self.manager.conflicts()
        if conflicts:
            self.manager.restore_from_sheet(conflicts[0])

    def _cut_conflict(self):
        conflicts = self.manager.conflicts()
        if conflicts:
            self.manager.unlink(conflicts[0])

    # シートのタブ

    def _show_active_sheet(self):
        """今のシートを表に出す。シートを替えたときは、そのシートの選択と表示位置に戻す。"""
        sheet = self.book.active
        self.tabs.blockSignals(True)
        while self.tabs.count() > len(self.book.sheets):
            self.tabs.removeTab(self.tabs.count() - 1)
        for index, entry in enumerate(self.book.sheets):
            if index >= self.tabs.count():
                self.tabs.addTab("")
            self.tabs.setTabText(index, entry.name.replace("&", "&&"))
        self.tabs.setCurrentIndex(self.book.sheets.index(sheet))
        self.tabs.blockSignals(False)
        if self.model.sheet is not sheet:
            self._remember_view()
            self.model.set_sheet(sheet)
            self._show_filter()
            self._find_rects = None
            self.find_bar.set_scope("")
            self._apply_column_widths()
            active, rect, scroll = self._view_states.get(sheet.id, ((0, 0), None, (0, 0)))
            if rect is None:
                self.grid.set_active(*active)
            else:
                self.grid.select_range(*rect, active=active)
            self.grid.horizontalScrollBar().setValue(scroll[0])
            self.grid.verticalScrollBar().setValue(scroll[1])
        else:
            self.model.refresh()
            self._show_filter()
        if not self.grid.currentIndex().isValid():
            self.grid.set_active(0, 0)
        if self.find_bar.isVisible():
            self._find()
        self._update_history_actions()
        self._selection_changed()

    def _remember_view(self):
        rects = self.grid.rects()
        self._view_states[self.model.sheet.id] = (
            self.grid.active(), rects[0] if len(rects) == 1 else None,
            (self.grid.horizontalScrollBar().value(), self.grid.verticalScrollBar().value()))

    def _apply_column_widths(self):
        """幅は列の id で覚え、列を動かしても付いてくるようにする。"""
        header, widths = self.grid.horizontalHeader(), getattr(self.sheet, "column_widths", {})
        header.blockSignals(True)
        for col in range(self.model.columnCount()):
            column = self.sheet.columns[col] if col < self.sheet.column_count else None
            header.resizeSection(col, widths.get(column.id, DEFAULT_COLUMN_WIDTH) if column else DEFAULT_COLUMN_WIDTH)
        header.blockSignals(False)
        self.grid.updateGeometries()
        self._freeze_view()  # 固定できる数は列の幅で決まるので、幅の後に

    def _width_changed(self, col, _old, new):
        if col < self.sheet.column_count:
            if not hasattr(self.sheet, "column_widths"):
                self.sheet.column_widths = {}
            self.sheet.column_widths[self.sheet.columns[col].id] = new

    def _tab_selected(self, index):
        if 0 <= index < len(self.book.sheets):
            self.book.active_id = self.book.sheets[index].id
            self._show_active_sheet()

    def _tab_moved(self, start, to):
        sheet = self.book.sheets[start]
        QTimer.singleShot(0, lambda: self.run(MoveSheet(sheet.id, to)))

    def _tab_menu(self, position):
        index = self.tabs.tabAt(position)
        if index >= 0:
            self.tabs.setCurrentIndex(index)
        menu = QMenu(self)
        menu.addAction("シートを追加").triggered.connect(lambda: self.add_sheet())
        if index >= 0:
            menu.addAction("名前を変更...").triggered.connect(lambda: self.rename_sheet())
            menu.addAction("シートを削除").triggered.connect(lambda: self.remove_sheet())
        menu.exec(self.tabs.mapToGlobal(position))
        menu.deleteLater()

    def add_sheet(self):
        self.run(AddSheet(self.book.create_sheet(), self.book.sheets.index(self.sheet) + 1))

    def rename_sheet(self):
        name, accepted = QInputDialog.getText(self, "シート名の変更", "シートの名前", text=self.sheet.name)
        if accepted and name.strip() and name != self.sheet.name:
            self.run(RenameSheet(self.sheet.id, name))

    def remove_sheet(self):
        """元に戻せるので確認は出さない。最後の1枚は、空のシートと入れ替える。"""
        commands = [RemoveSheet(self.sheet.id)]
        if len(self.book.sheets) == 1:
            commands.insert(0, AddSheet(self.book.create_sheet()))
        self.run(Group(commands, "シートの削除"))
        self._notify("シートを削除しました(Ctrl+Z で戻せます)。")

    # 選択

    def _selection_changed(self, *_args):
        self.fill_button.hide()
        self._show_content()
        self._show_style()
        self._show_found_count()
        self._statistics_timer.start()

    def _update_history_actions(self):
        for name, text, label in (("undo", self.book.undo_text, "元に戻す"), ("redo", self.book.redo_text, "やり直す")):
            self.actions_by_name[name].setEnabled(text is not None)
            self.actions_by_name[name].setText(f"{label}: {text}" if text else label)

    def _update_statistics(self):
        sheet = self.sheet
        cells = {}
        for r0, c0, r1, c1 in self.grid.rects():
            for col in range(c0, min(c1 + 1, sheet.column_count)):
                cells.setdefault(col, set()).add((r0, min(r1 + 1, sheet.row_count)))
        values = []
        for col, spans in cells.items():
            for start, end in spans:
                column = sheet.columns[col].cells
                values.extend([column[r] for r in sheet.shown_rows(start, end - 1)] if sheet.hidden else column[start:end])
        filled, numbers, total, mean = ranges.statistics(values)
        self.address_label.setText(self._selection_text())
        parts = []
        if numbers and filled > 1:
            parts = [f"平均 {display_text(mean)}", f"合計 {display_text(total)}"]
        if filled > 1:
            parts.append(f"個数 {filled}" + (f"(数値 {numbers})" if numbers not in (0, filled) else ""))
        self.statistics_label.setText("    ".join(parts))

    def _selection_text(self):
        rects = self.grid.rects()
        texts = []
        for r0, c0, r1, c1 in rects[:4]:
            texts.append(range_label(r0, c0, None if self.grid.is_whole_columns() else r1, c1)
                         if (r0, c0) != (r1, c1) else cell_label(r0, c0))
        return ", ".join(texts) + (" …" if len(rects) > 4 else "")

    def _block_selection(self):
        """行のそろった選択 (r0, r1, 列の並び)。そろっていなければ知らせて None。"""
        merged = self.grid.merged_selection()
        if merged is None:
            QMessageBox.information(self, WINDOW_TITLE, "行の範囲がそろっていない選択には使えません。")
        return merged

    def _row_span(self):
        """選択の行 (最初の行, 見えている行の数, 最後の行)。列全体の選択なら、アクティブセルの1行。"""
        if self.grid.is_whole_columns():
            return self.grid.active()[0], 1, self.grid.active()[0]
        rects = self.grid.rects()
        first, last = min(r[0] for r in rects), max(r[2] for r in rects)
        return first, max(len(self.sheet.shown_rows(first, last)), 1), last

    def _column_groups(self):
        """選択の列を、ひと続きごとの (先頭, 数) にする。行全体の選択なら、アクティブセルの1列。"""
        if self.grid.is_whole_rows():
            return [(self.grid.active()[1], 1)]
        cols = sorted({c for _r0, c0, _r1, c1 in self.grid.rects() for c in range(c0, c1 + 1)})
        groups = [[cols[0], 1]]
        for col in cols[1:]:
            if col == groups[-1][0] + groups[-1][1]:
                groups[-1][1] += 1
            else:
                groups.append([col, 1])
        return [tuple(group) for group in groups]

    def select_all(self):
        """データのある範囲。もう選んでいれば表の全体(Excel と同じ2段階)。"""
        rows, cols = self.sheet.used_rows(), self.sheet.used_columns()
        whole = (0, 0, self.model.rowCount() - 1, self.model.columnCount() - 1)
        data = (0, 0, max(rows, 1) - 1, max(cols, 1) - 1)
        self.grid.select_range(*(whole if self.grid.rects() == [data] else data))

    # 編集

    def _edit_cell(self, row, col, text):
        try:
            value = self._content(text, row, col)
        except FormulaSyntaxError as e:  # 打っている途中で別の所を押したときなど
            value = text
            self._notify(f"数式として読めないので、文字として入れました。{e}")
        old = self.sheet.content(row, col)
        if value != old or type(value) is not type(old):
            self.run(SetCells(self.sheet.id, row, col, [[value]], "セルの入力"))

    def _content(self, text, row, col):
        """(row, col) に打った文字の中身(Formula か値)。"""
        return self.book.read_formula(text, row, col) or parse_text(text)

    def _formula_problem(self, text):
        try:
            self.book.read_formula(text, 0, 0)
        except FormulaSyntaxError as e:
            return str(e)
        return None

    def _formula_text(self, row, col):
        formula = self.sheet.formula(row, col)
        return None if formula is None else self.book.text_of(formula, row, col)

    def _show_content(self):
        self.formula_bar.show_text(self.model.content_text(*self.grid.active()))

    def _bar_committed(self, text, d_row, d_col):
        if d_row or d_col or text is None:
            self.grid.setFocus()
        if text is not None:
            self._edit_cell(*self.grid.active(), text)
        if d_row or d_col:
            self.grid.move_active(d_row, d_col)
        self._show_content()

    def clear_cells(self):
        sheet, commands = self.sheet, []
        for r0, c0, r1, c1 in self.grid.rects():
            r1, c1 = min(r1, sheet.row_count - 1), min(c1, sheet.column_count - 1)
            for start, count in ranges.runs(sheet.shown_rows(r0, r1)) if c1 >= c0 else ():
                if any(v is not None for c in sheet.columns[c0:c1 + 1] for v in c.cells[start:start + count]):
                    commands.append(SetCells(sheet.id, start, c0, [[None] * (c1 - c0 + 1) for _ in range(count)]))
        if commands:
            self.run(Group(commands, "クリア"))

    def copy(self, cut=False, names=False):
        selection = self._block_selection()
        if selection is None:
            return
        sheet = self.sheet
        r0, r1, cols = selection
        if self.grid.is_whole_columns():
            r1 = max(sheet.used_rows(cols), 1) - 1
        if self.grid.is_whole_rows():
            cols = list(range(max(sheet.used_columns(), 1)))
        rows = range(r0, r1 + 1) if cut else sheet.shown_rows(r0, r1)  # 切り取りは、隠れている行も一緒に動かす
        values = [[sheet.cell(r, c) for c in cols] for r in rows]
        contents = [[sheet.content(r, c) for c in cols] for r in rows]
        styles = sheet.style_block(rows, cols)
        if names:
            head = [sheet.column_name(c) or f"{column_letters(c)}列" for c in cols]
            values.insert(0, head)
            contents.insert(0, head)
            if styles is not None:
                styles.insert(0, [PLAIN] * len(cols))
        text = ranges.block_to_text(values)
        self._clip = {"text": text, "values": values, "contents": contents, "styles": styles,
                      "column_styles": [sheet.columns[c].style if c < sheet.column_count else PLAIN for c in cols]
                      if self.grid.is_whole_columns() else None,
                      "cut": (sheet.id, r0, r1, list(cols)) if cut else None, "revision": self.book.revision}
        QApplication.clipboard().setText(text)

    def paste(self, values_only=False):
        text = QApplication.clipboard().text()
        clip, own = self._clip, False
        if clip is not None and clip["text"].replace("\r\n", "\n") == text.replace("\r\n", "\n"):
            block, cut, own = clip["values" if values_only else "contents"], clip["cut"], True
            if clip["revision"] != self.book.revision:
                cut = None  # 切り取ったあとに編集していたら、元のセルは消さない(Excel と同じ)
        else:
            block, cut = ranges.text_to_block(text, parse_text if values_only else _keep_formula), None
        if block is None:
            return
        rects = self.grid.rects()
        r0, c0, r1, c1 = rects[0] if len(rects) == 1 else (*self.grid.active(), *self.grid.active())
        room = len(self.sheet.shown_rows(r0, r1))
        styles = clip["styles"] or [[PLAIN] * len(block[0])] * len(block) if own and not values_only else None
        whole = clip["column_styles"] if styles and r0 == 0 else None  # 列全体を、列の先頭に貼り付ける
        if cut is None and not self.grid.is_whole_columns() and not self.grid.is_whole_rows():
            block = ranges.tile(block, room, c1 - c0 + 1) if room else block
            styles = styles and room and ranges.tile(styles, room, c1 - c0 + 1)
        # フィルターで隠れている行には貼り付けない(見えないまま値が変わるのを防ぐ)
        rows = self.sheet.shown_from(r0, len(block)) if cut is None else range(r0, r0 + len(block))
        block = self._read_pasted(block, rows, c0)
        if cut is not None and self.book.sheet(cut[0]) is not None:
            self._clip["cut"] = None  # 切り取りを貼り付けるのは1回だけ
            command = MoveCells(cut, (self.sheet.id, r0, c0))
            if not values_only:
                source, first, last, cols = cut
                cleared = []
                if self.book.sheet(source).has_styles(cols):
                    cleared = [ChangeStyles(source, [(0, c, None, c)], PLAIN._asdict()) for c in cols] \
                        if clip["column_styles"] else \
                        [PutStyles(source, first, c, [[PLAIN]] * (last - first + 1)) for c in cols]
                command = Group([command, *cleared, *self._style_commands(r0, c0, styles, whole)], command.text)
            if values_only:
                command = Group([command, SetCells(self.sheet.id, r0, c0, block)], command.text)
            self.run(command)
        else:
            self.run(Group([*self._put(rows, c0, block), *self._style_commands(r0, c0, styles, whole, rows)], "貼り付け"))
        self.grid.select_range(r0, c0, rows[-1], c0 + len(block[0]) - 1)

    def _put(self, rows, c0, block):
        """block の各行を rows の行に入れるコマンド。続いている行ごとに1つ。"""
        commands, done = [], 0
        for start, count in ranges.runs(rows):
            commands.append(SetCells(self.sheet.id, start, c0, block[done:done + count]))
            done += count
        return commands

    def _read_pasted(self, block, rows, c0):
        """ほかから貼り付けた「=…」を、貼り付け先のセルの数式として読む。読めないものは文字のまま入れる。"""
        read = {}

        def content(value, row, col):
            if type(value) is not _FormulaText:
                return value
            try:
                return self.book.read_formula(value, row, col)
            except FormulaSyntaxError:
                read.setdefault("bad", str(value))
                return str(value)

        made = [[content(v, rows[i], c0 + j) for j, v in enumerate(row)] for i, row in enumerate(block)]
        if read:
            self._notify(f"数式として読めない所は、文字として入れました: {read['bad']}")
        return made

    def fill(self, down):
        """選んだ範囲の先頭の行(列)を残りにコピーする。1行(列)だけなら、1つ上(左)からコピーする。"""
        selection = self._block_selection()
        if selection is None:
            return
        r0, r1, cols = selection
        if self.grid.is_whole_columns():
            r1 = max(self.sheet.used_rows() - 1, r0)
        rows = list(self.sheet.shown_rows(r0, r1))
        if not rows:
            return
        if down:
            source = rows.pop(0) if len(rows) > 1 else self.grid.step_row(rows[0], -1)
            if source >= rows[0]:
                return
            commands = [entry for c in cols for entry in self._put(rows, c, [[self.sheet.content(source, c)]] * len(rows))]
            for c in cols:
                commands += self._style_commands(rows[0], c, [[self.sheet.style(source, c)]] * len(rows), rows=rows)
        else:
            source = cols[0] if len(cols) > 1 else cols[0] - 1
            if source < 0:
                return
            values = [[self.sheet.content(r, source)] for r in rows]
            styles = [[self.sheet.style(r, source)] for r in rows]
            commands = [entry for c in (cols[1:] or cols) for entry in self._put(rows, c, values)]
            for c in cols[1:] or cols:
                commands += self._style_commands(r0, c, styles, rows=rows)
        self.run(Group(commands, "下方向へコピー" if down else "右方向へコピー"))

    def _style_commands(self, r0, c0, block, columns=None, rows=None):
        """書式を置くコマンド。block が None か、元も先も標準のままなら要らない。columns は列全体の書式。

        rows は block を置く行(既定は r0 から続けて)。
        """
        if not block or not block[0]:
            return []
        if columns and (any(style != PLAIN for style in columns)
                        or self.sheet.has_styles(range(c0, c0 + len(columns)))):
            return [ChangeStyles(self.sheet.id, [(0, c0 + i, None, c0 + i)], style._asdict())
                    for i, style in enumerate(columns)] + [PutStyles(self.sheet.id, r0, c0, block)]
        if all(style == PLAIN for line in block for style in line) and \
                not self.sheet.has_styles(range(c0, c0 + len(block[0]))):
            return []
        commands, done = [], 0
        for start, count in ranges.runs(rows or range(r0, r0 + len(block))):
            commands.append(PutStyles(self.sheet.id, start, c0, block[done:done + count]))
            done += count
        return commands

    def _extended_styles(self, source, target):
        """ドラッグで埋める範囲の書式。元の範囲を繰り返す。"""
        r0, c0, r1, c1 = source
        sources, rows = self.sheet.shown_rows(r0, r1), self.sheet.shown_rows(target[0], target[2])
        width = c1 - c0 + 1
        if not self.sheet.has_styles(range(c0, c1 + 1)):
            return [[PLAIN] * (target[3] - target[1] + 1)] * len(rows)
        shift = len(rows) if target[0] < r0 else 0  # 上へ延ばすときは、元の範囲の最後の行からさかのぼる
        return [[self.sheet.style(sources[(i - shift) % len(sources)], c0 + (c - c0) % width)
                 for c in range(target[1], target[3] + 1)] for i in range(len(rows))]

    def _extended(self, source, target, as_series):
        """ドラッグの元の範囲から作った、埋める範囲の見えている行の値。as_series が None なら、列(行)ごとに自動で決める。"""
        r0, c0, r1, c1 = source
        t0, d0, t1, d1 = target
        sheet, vertical = self.sheet, (c0, c1) == (d0, d1)
        backward = t0 < r0 or d0 < c0
        rows = sheet.shown_rows(r0, r1)
        lines = [[sheet.content(r, c) for r in rows] for c in range(c0, c1 + 1)] if vertical else \
            [[sheet.content(r, c) for c in range(c0, c1 + 1)] for r in rows]
        count = len(sheet.shown_rows(t0, t1)) if vertical else d1 - d0 + 1
        made = []
        for values in lines:
            values = values[::-1] if backward else values
            new = ranges.extend(values, count, ranges.continues(values) if as_series is None else as_series, backward)
            made.append(new[::-1] if backward else new)
        return [list(row) for row in zip(*made)] if vertical else made

    def _drag_mode(self, source, ctrl):
        """ドラッグの既定(None = 自動)。Ctrl を押していれば、自動で選ばれる方の逆。"""
        return not self._fill_is_series(source) if ctrl else None

    def _fill_is_series(self, source):
        r0, c0, r1, c1 = source
        rows = self.sheet.shown_rows(r0, r1)
        return any(ranges.continues([self.sheet.content(r, c) for r in rows]) for c in range(c0, c1 + 1))

    def _fill_preview(self, source, target, ctrl):
        """ドラッグ中に出す、端のセルに入る値。"""
        r0, c0, _r1, _c1 = source
        block = self._extended(source, target, self._drag_mode(source, ctrl))
        first, rows = target[0] < r0 or target[1] < c0, self.sheet.shown_rows(target[0], target[2])
        if not rows:
            return ""
        value = block[0][0] if first else block[-1][-1]
        if type(value) is Formula:
            return self.book.text_of(value, *((rows[0], target[1]) if first else (rows[-1], target[3])))
        return display_text(value)

    def fill_drag(self, source, target, ctrl=False):
        self._run_fill(source, target, self._drag_mode(source, ctrl))

    def _run_fill(self, source, target, as_series):
        rows = self.sheet.shown_rows(target[0], target[2])
        if self.locked or not rows:
            return
        block = self._extended(source, target, as_series)
        series = self._fill_is_series(source) if as_series is None else as_series
        self.run(Group([*self._put(rows, target[1], block),
                        *self._style_commands(*target[:2], self._extended_styles(source, target), rows=rows)],
                       "連続データ" if series else "コピー"))
        union = (min(source[0], target[0]), min(source[1], target[1]), max(source[2], target[2]),
                 max(source[3], target[3]))
        self.grid.select_range(*union, active=source[:2])
        self._offer_other_fill(source, target, series)

    def _offer_other_fill(self, source, target, series):
        """逆の埋め方(コピー ⇔ 連続データ)で違う値になるなら、選択の右下に切り替えのボタンを出す。"""
        if self._extended(source, target, True) == self._extended(source, target, False):
            return
        point = self.grid.handle_point()
        if point is None:
            return
        self._last_fill = (source, target, series, self.sheet, self.book.revision)
        self.fill_button.set_face(*(("コピーに変える", "copy") if series else ("連続データに変える", "list-numbers")))
        self.fill_button.adjustSize()
        area = self.grid.viewport().rect()
        self.fill_button.move(min(point.x() + 8, area.right() - self.fill_button.width()),
                              min(point.y() + 8, area.bottom() - self.fill_button.height()))
        self.fill_button.show()
        self.fill_button.raise_()

    def switch_fill(self):
        source, target, series, sheet, revision = self._last_fill
        self.fill_button.hide()
        if self.book.revision == revision and self.sheet is sheet:  # 間に別の操作が入っていたら、それを取り消さない
            self.book.undo()
            self._run_fill(source, target, not series)

    def fill_to_neighbor(self):
        """つまみのダブルクリック: 隣の列のデータが続く行まで、下へ埋める(Excel と同じ)。"""
        r0, c0, r1, c1 = self.grid.rects()[0]
        sheet = self.sheet
        for col in (c0 - 1, c1 + 1):
            if col < 0 or sheet.cell(r1 + 1, col) is None:
                continue
            last = r1 + 1
            while sheet.cell(last + 1, col) is not None:
                last += 1
            self.fill_drag((r0, c0, r1, c1), (r1 + 1, c0, last, c1))
            return
        self._notify("隣の列に続くデータが無いので、つまみを下へドラッグしてください。")

    def make_series(self):
        """開始値と増加値を決めて、連続データを作る。"""
        selection = self._block_selection()
        if selection is None:
            return
        r0, r1, cols = selection
        whole = self.grid.is_whole_columns()
        row, col = (0, cols[0]) if whole else (r0, cols[0])
        horizontal = not whole and r0 == r1 and len(cols) > 1
        count = len(cols) if horizontal else r1 - r0 + 1
        if whole or count == 1:
            # 範囲を選んでいなければ、ほかの列のデータの最後の行まで
            others = [c for c in range(self.sheet.column_count) if c != col]
            count = max(self.sheet.used_rows(others) - row, 1) if others else 1
            count = count if count > 1 else 10
        first = self.sheet.cell(row, col)
        second = self.sheet.cell(row, col + 1) if horizontal else self.sheet.cell(row + 1, col)
        dialog = SeriesDialog(self.sheet, row, col, first, second, count, horizontal, self)
        if dialog.exec() != SeriesDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        block = [values] if dialog.is_horizontal() else [[v] for v in values]
        rows = [row] if dialog.is_horizontal() else self.sheet.shown_from(row, len(block))
        self.run(Group(self._put(rows, col, block), "連続データ"))
        self.grid.select_range(row, col, rows[-1], col + len(block[0]) - 1)

    # 行と列

    def insert_rows(self, below):
        first, count, last = self._row_span()
        at = last + 1 if below else first
        self.run(InsertRows(self.sheet.id, at, count))
        self.grid.select_range(at, 0, at + count - 1, self.model.columnCount() - 1)

    def insert_columns(self, right):
        groups = self._column_groups()
        first, count = groups[0]
        if right:
            first, count = groups[-1][0] + groups[-1][1], sum(n for _c, n in groups)
        else:
            count = sum(n for _c, n in groups)
        self.run(InsertColumns(self.sheet.id, first, count))
        self.grid.select_columns(first, count)

    def insert_selected(self):
        self._for_whole_selection(lambda: self.insert_columns(right=False), lambda: self.insert_rows(below=False))

    def delete_selected(self):
        self._for_whole_selection(self.delete_columns, self.delete_rows)

    def _for_whole_selection(self, columns, rows):
        if self.grid.is_whole_columns():
            columns()
        elif self.grid.is_whole_rows():
            rows()
        else:
            self._notify("列の記号か行の番号を押して、列か行の全体を選んでください。")

    def delete_rows(self):
        rects = [(0, 0)] if self.grid.is_whole_columns() else []
        if rects:
            self._notify("行を削除するには、行の番号を押して選んでください。")
            return
        rows = sorted({r for r0, _c0, r1, _c1 in self.grid.rects()
                       for r in self.sheet.shown_rows(r0, min(r1, self.sheet.row_count - 1))})
        if rows:
            self.run(DeleteRows(self.sheet.id, runs=ranges.runs(rows)))

    def delete_columns(self):
        if self.grid.is_whole_rows():
            self._notify("列を削除するには、列の記号を押して選んでください。")
            return
        commands = [DeleteColumns(self.sheet.id, first, min(count, self.sheet.column_count - first))
                    for first, count in reversed(self._column_groups()) if first < self.sheet.column_count]
        if commands and self.sheet.filter is not None:
            left = filters.without_columns(self.sheet, [c for entry in commands for c in range(entry.at, entry.at + entry.count)])
            if left is not self.sheet.filter:
                commands.insert(0, filters.set_filter(self.sheet, left))
        if commands:
            self.run(Group(commands, "列の削除"))

    def move_columns(self, first, count, target):
        self.run(MoveColumns(self.sheet.id, first, count, target))
        self.grid.select_columns(target - count if target > first else target, count)

    def shift_columns(self, step):
        first, count = self._column_groups()[0]
        target = first - 1 if step < 0 else first + count + 1
        if target >= 0:
            self.move_columns(first, count, target)

    def rename_column(self):
        self.grid.horizontalHeader().edit_name(self._column_groups()[0][0])

    def row_to_names(self):
        row = self.grid.active()[0]
        names = {c: display_text(self.sheet.cell(row, c)) for c in range(self.sheet.column_count)
                 if self.sheet.cell(row, c) is not None}
        if not names:
            self._notify(f"{row + 1} 行目は空です。")
            return
        self.run(Group([SetNames(self.sheet.id, names), DeleteRows(self.sheet.id, row, 1)], "列名に設定"))
        self._notify(f"{row + 1} 行目を列名にしました。")

    # 書式

    def _active_style(self):
        return self.sheet.style(*self.grid.active())

    def _show_style(self):
        """選んでいるセルの書式を、ボタンに出す。"""
        style = self._active_style()
        name = format_name(style.format)
        if self.format_button.text() != name:
            self.format_button.setText(name)
        self.bold_button.set_on(style.bold)

    def _change_styles(self, text, **changes):
        whole_columns, whole_rows = self.grid.is_whole_columns(), self.grid.is_whole_rows()
        last = max(self.sheet.used_columns(), 1) - 1
        rects = [(start, c0, None if whole_columns else start + count - 1, min(c1, last) if whole_rows else c1)
                 for r0, c0, r1, c1 in self.grid.rects()
                 for start, count in ([(r0, 1)] if whole_columns else ranges.runs(self.sheet.shown_rows(r0, r1)))]
        self.run(ChangeStyles(self.sheet.id, rects, changes, text))

    def toggle_bold(self):
        self._change_styles("太字", bold=not self._active_style().bold)

    def clear_styles(self):
        self._change_styles("書式のクリア", **PLAIN._asdict())

    def change_decimals(self, step):
        code = self._active_style().format
        changed = with_decimals(code, self.sheet.cell(*self.grid.active()), step)
        if changed != code:
            self._change_styles("小数点以下の桁数", format=changed)

    def _open_under(self, button, menu):
        bar = self.header_bar  # 幅が狭くてボタンを隠しているときは、帯の左端から出す
        menu.exec(button.mapToGlobal(QPoint(0, button.height() + 2)) if button.isVisible()
                  else bar.mapToGlobal(QPoint(10, bar.height())))
        menu.deleteLater()

    def choose_format(self):
        self._open_under(self.format_button, format_menu(
            self, self._active_style().format, self.sheet.cell(*self.grid.active()),
            lambda code: self._change_styles("表示形式", format=code)))

    def choose_color(self, filling):
        style = self._active_style()
        name, text = ("fill", "塗りつぶしの色") if filling else ("color", "文字の色")
        self._open_under(self.fill_color_button if filling else self.color_button, color_menu(
            self, filling, getattr(style, name), lambda color: self._change_styles(text, **{name: color})))

    # 並べ替え

    def _table_target(self, verb):
        """(範囲, アクティブセルの列, 先頭が見出しか)。1つのセルか1列だけの選択なら、続いている表の全体に広げる。"""
        rects, sheet = self.grid.rects(), self.sheet
        if len(rects) != 1:
            self._notify(f"離れた範囲は{verb}ません。続いた範囲を1つ選んでください。")
            return None
        r0, c0, r1, c1 = rects[0]
        row, col = self.grid.active()
        r1, c1 = min(r1, sheet.used_rows() - 1), min(c1, sheet.used_columns() - 1)
        if self.grid.is_whole_columns():
            row = next((r for r in range(sheet.row_count) if sheet.cell(r, col) is not None), 0)
        if c0 == c1 or r1 < r0 or c1 < c0:
            around = arrange.region_around(sheet, row, col)
            single = r1 <= r0 or self.grid.is_whole_columns()
            rect = around if single else (r0, around[1], r1, around[3])
        else:
            if self.grid.is_whole_columns():  # 表の上の空の行は動かさない
                r0 = next((r for r in range(r1) if any(sheet.cell(r, c) is not None for c in range(c0, c1 + 1))), r0)
            rect = (r0, c0, r1, c1)
        r0, c0, r1, c1 = rect
        if not any(sheet.cell(r, c) is not None for r in (r0, r1) for c in range(c0, c1 + 1)):
            self._notify("データの中のセルを選んでください。")
            return None
        heading = arrange.has_heading(sheet, rect) or any(
            link.sheet_id == sheet.id and link.header_row == r0 for link in self.book.links)
        return rect, min(max(col, c0), c1), heading

    def sort(self, descending):
        target = self._table_target("並べ替えられ")
        if target is not None:
            rect, col, heading = target
            self._run_sort(rect, [(col, descending)], heading)

    def sort_with_options(self):
        target = self._table_target("並べ替えられ")
        if target is None:
            return
        rect, col, heading = target
        dialog = SortDialog(self.sheet, rect, col, heading, self)
        if dialog.exec() == SortDialog.DialogCode.Accepted:
            self._run_sort(rect, dialog.keys(), dialog.heading_check.isChecked())

    def _run_sort(self, rect, keys, heading):
        rect = (rect[0] + bool(heading and rect[2] > rect[0]), *rect[1:])
        command = self._busy(arrange.sort_command, self.sheet, rect, keys)
        if command is None:
            self._notify(f"{range_label(*rect)} は、もうこの順に並んでいます。")
            return
        self._busy(self.run, command)
        if not self.locked:
            self._notify(f"{range_label(*rect)} を並べ替えました。")

    # フィルター

    def _show_filter(self):
        """隠す行、見出しのボタン、行の数の表示を、今のシートに合わせる。"""
        sheet, chosen = self.sheet, self.sheet.filter
        hidden, cols = sheet.hidden_rows(), () if chosen is None else chosen.columns(sheet)
        rows = chosen.rows(sheet) if hidden and chosen is not None else range(0)
        self.grid.set_hidden(hidden)
        self.grid.horizontalHeader().set_filters({c: sheet.columns[c].id in chosen.conditions for c in cols})
        self.filter_button.set_on(chosen is not None)
        self.actions_by_name["filter"].setChecked(chosen is not None)
        for name in ("filter_clear", "filter_again"):
            self.actions_by_name[name].setEnabled(chosen is not None and bool(chosen.conditions))
        self.filter_label.setText(f"{len(rows):,} 行中 {len(rows) - len(hidden):,} 行を表示" if hidden else "")
        self.grid.leave_hidden_row()

    def _run_filter(self, chosen, text="フィルター"):
        self._busy(self.run, filters.set_filter(self.sheet, chosen, text))

    def toggle_filter(self):
        """表の見出しにボタンを出す。もう出ていれば、全部の行を見せてボタンを消す。"""
        if self.sheet.filter is not None:
            self._run_filter(None, "フィルターの解除")
            return
        target = self._table_target("フィルターを使え")
        if target is not None:
            rect, _col, heading = target
            r0, c0, _r1, c1 = rect
            named = any(self.sheet.column_name(c) for c in range(c0, c1 + 1))
            top = [self.sheet.cell(r0, c) for c in range(c0, c1 + 1)]
            words = all(isinstance(value, str) for value in top if value is not None)
            self._run_filter(filters.filter_for(self.sheet, rect, heading or words and not named))
        self.actions_by_name["filter"].setChecked(self.sheet.filter is not None)

    def clear_filter(self):
        if self.sheet.filter is not None:
            self._run_filter(replace(self.sheet.filter, conditions={}), "フィルターのクリア")

    def reapply_filter(self):
        if self.sheet.filter is not None:
            self._run_filter(self.sheet.filter, "フィルターの再適用")

    def open_filter(self, col):
        """見出しのボタンを押したとき。同じ列の小窓が開いていたら、閉じるだけにする。"""
        sheet, chosen, last = self.sheet, self.sheet.filter, self._filter_popup
        if chosen is None or col not in chosen.columns(sheet) or self.locked:
            return
        if last is not None and last[1] == col and time.monotonic() - last[2]() < _REOPEN_SECONDS:
            return
        column = sheet.columns[col]
        above = sheet.cell(chosen.first_row - 1, col) if chosen.first_row else None
        name = column.name or display_text(above) or f"{column_letters(col)}列"
        texts = self._busy(filters.listed_values, sheet, chosen, col, arrange.sort_key)
        popup = FilterPopup(name, texts, chosen.conditions.get(column.id), self)
        popup.applied.connect(lambda condition: self._run_filter(sheet.filter.with_condition(column.id, condition)))
        popup.sortRequested.connect(lambda descending: self._sort_filtered(col, descending))
        state = {"closed": 0.0}
        popup.closed.connect(lambda: state.update(closed=time.monotonic()))
        self._filter_popup = (popup, col, lambda: state["closed"])
        header = self.grid.horizontalHeader()
        self.grid.scrollTo(self.model.index(max(self.grid.rowAt(0), 0), col))
        popup.open_under(header.button_rect(col), header)

    def _sort_filtered(self, col, descending):
        rows, cols = self.sheet.filter.rows(self.sheet), self.sheet.filter.columns(self.sheet)
        if rows:
            self._run_sort((rows.start, cols.start, rows.stop - 1, cols.stop - 1), [(col, descending)], False)

    # 検索と置換

    def open_find(self, replacing=False):
        rects, text, scope = self.grid.rects(), "", ""
        if self.find_bar.isVisible():
            scope = self.find_bar.scope_check.text().removesuffix(" だけ") if self._find_rects else ""
        elif len(rects) == 1 and rects[0][:2] == rects[0][2:]:
            self._find_rects, active = None, self.grid.active()
            value = self.sheet.cell(*active)
            if self.sheet.formula(*active) is None:
                text = value if isinstance(value, str) else self.model.content_text(*active)
        else:
            self._find_rects, scope = rects, self._selection_text()
        self.find_bar.open_bar(replacing, text, scope)
        self._find()

    def _find_closed(self):
        self._find_timer.stop()
        self._found, self.model.found = [], frozenset()
        self.grid.viewport().update()
        self.grid.setFocus()

    def _find(self, go=False):
        """探し直す。go なら、今のセルか、その後ろで最初に見つかったセルへ移る。"""
        self._find_timer.stop()
        start = time.perf_counter()
        self._found = arrange.find_all(self.sheet, self.model.content_text, *self.find_bar.conditions())
        taken = round((time.perf_counter() - start) * 1000)
        # 大きな表では、打つたびに止まらないよう、探すのにかかる時間だけ長く待つ
        self.find_bar.set_extra_delay(min(taken, _MAX_FIND_WAIT_MS))
        self._find_timer.setInterval(_FIND_DELAY_MS + min(taken, _MAX_FIND_WAIT_MS))
        if self.sheet.hidden:
            shown = set(self.sheet.shown_rows(0, self.sheet.row_count - 1))
            self._found = [cell for cell in self._found if cell[0] in shown]
        if self._find_rects and self.find_bar.scope_check.isChecked():
            self._found = [(r, c) for r, c in self._found
                           if any(r0 <= r <= r1 and c0 <= c <= c1 for r0, c0, r1, c1 in self._find_rects)]
        self.model.found = frozenset(self._found)
        self.grid.viewport().update()
        if go and self._found:
            at = bisect_left(self._found, self.grid.active())
            self.grid.set_active(*self._found[at % len(self._found)])
        self._show_found_count()

    def _show_found_count(self):
        if self.find_bar.isVisible():
            active = self.grid.active()
            number = bisect_left(self._found, active) + 1 if active in self.model.found else 0
            self.find_bar.show_count(number, len(self._found))

    def find_step(self, step):
        if self._find_timer.isActive():
            self._find()
        if self._found:
            active = self.grid.active()
            at = bisect_right(self._found, active) if step > 0 else bisect_left(self._found, active) - 1
            self.grid.set_active(*self._found[at % len(self._found)])

    def replace(self, everything):
        """見つかったセルの、編集するときの文字を置き換えて打ち直したことにする(Excel と同じ)。"""
        if self.find_bar.finish_typing() and not everything:
            return  # まず見つかったセルを見せ、次に押したときに置き換える
        if self._find_timer.isActive():
            self._find()
        text, case, whole = self.find_bar.conditions()
        _test, change = arrange.matcher(text, case, whole, self.find_bar.new_edit.text())
        active = self.grid.active()
        if not everything and active not in self.model.found:
            self.find_step(1)
            return
        made, skipped = {}, 0
        for row, col in self._found if everything else [active]:
            new = arrange.replaced(self.sheet.cell(row, col), self.model.content_text(row, col), change)
            try:
                if new is None:
                    skipped += 1  # 見えている文字だけが合うもの(桁を丸めた表示など)
                else:
                    made.setdefault(col, {})[row] = self._content(new, row, col)
            except FormulaSyntaxError:
                skipped += 1
        commands = []
        for col, cells in made.items():
            first, last = min(cells), max(cells)
            commands.append(SetCells(self.sheet.id, first, col, [
                [cells[r] if r in cells else self.sheet.content(r, col)] for r in range(first, last + 1)]))
        if commands:
            self._busy(self.run, Group(commands, "置換"))
        if self.locked:
            return
        self._find()
        if everything:
            self._notify(f"{sum(len(cells) for cells in made.values())} 個のセルを置き換えました。" + (
                f"{skipped} 個は、見えている文字だけが合うか、数式として読めなくなるので、そのままにしました。" if skipped else ""))
        else:
            if skipped:
                self._notify("見えている文字だけが合うか、数式として読めなくなるので、そのままにしました。")
            self.find_step(1)

    # 固定

    def _freeze_view(self):
        rows, cols = self.sheet.frozen
        self.grid.set_frozen(rows, cols)

    def freeze(self, rows, cols):
        if self.locked:
            self._notify("このプロジェクトのシートは編集できません。")
            return
        if not rows and not cols and not any(self.sheet.frozen):
            self._notify("固定したい行の下、列の右のセルを選んでください。")
            return
        self.sheet.frozen = (rows, cols)
        self.book.revision += 1  # 元に戻すの対象にはしないが、プロジェクトには保存する
        self._freeze_view()
        for axis, wanted, header in (("行", rows, self.grid.verticalHeader()), ("列", cols, self.grid.horizontalHeader())):
            if header.frozen < wanted:
                self._notify(f"ウィンドウに入りきらないので、今は先頭の {header.frozen} {axis}だけを固定しています。")

    # グラフ

    def plot_selection(self):
        selection = self._block_selection()
        if selection is None:
            return
        r0, r1, cols = selection
        whole = self.grid.is_whole_columns()
        if self.grid.is_whole_rows():
            cols = range(self.sheet.used_columns())
        if not whole and r0 == r1 and len(cols) == 1:
            # 1つのセルだけなら、その表の全体を使う(Excel のグラフと同じ)
            r0, whole, cols = 0, True, range(self.sheet.used_columns())
        cols = [c for c in cols if c < self.sheet.column_count and self.sheet.used_rows([c])]
        if not cols:
            QMessageBox.information(self, WINDOW_TITLE, "選んだ範囲に値がありません。")
            return
        dialog = PlotDialog(self.sheet, cols, r0, None if whole else r1, self)
        if dialog.exec() != PlotDialog.DialogCode.Accepted:
            return
        self._plot(dialog.make_links(), dialog.link_check.isChecked())

    def _plot(self, new_links, linked):
        colors = self.ctx.active_color_cycle()
        offset = len(self.ctx.datasets()) % len(colors) if colors else 0
        made = self.manager.plot(new_links, colors[offset:] + colors[:offset], linked)
        if not made:
            QMessageBox.information(self, WINDOW_TITLE, "描ける値がありません。X と Y の列を確かめてください。")
            return
        skipped = len(new_links) - len(made)
        self._notify(f"{len(made)} 個のデータセットをグラフに追加しました。"
                    + (f"値の無い {skipped} 個は飛ばしました。" if skipped else ""))

    def show_links(self):
        LinksDialog(self.manager, self.show_link_range, self).exec()

    def show_link_range(self, link):
        sheet = self.book.sheet(link.sheet_id)
        cols = sorted(c for c in (sheet.column_index(column.column_id) for column in link.columns) if c is not None)
        if not cols:
            return
        self.book.active_id = sheet.id
        self._show_active_sheet()
        start, end = frames.row_range(sheet, link)
        self.grid.select_range(start, cols[0], max(end - 1, start), cols[-1])

    # ファイル

    def open_files(self, paths=None):
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(self, "表のファイルを開く", self._folder(), _READ_FILTER)
        tables, notes = [], []
        for path in paths or []:
            self._last_folder = os.path.dirname(path)
            try:
                read = self._busy(fileio.read_file, path)
            except fileio.FileError as e:
                QMessageBox.warning(self, WINDOW_TITLE, f"{os.path.basename(path)}\n{e}")
                continue
            tables.extend(read)
        self._add_tables(tables, notes)
        if notes:
            QMessageBox.information(self, WINDOW_TITLE, "\n".join(notes))

    def open_text_with_options(self):
        path, _ = QFileDialog.getOpenFileName(self, "txt / csv を開く", self._folder(),
                                              "文字のファイル (*.csv *.txt *.tsv *.dat);;すべてのファイル (*)")
        if not path:
            return
        self._last_folder = os.path.dirname(path)
        try:
            details = fileio.read_file(path)[0].details
        except fileio.FileError as e:
            QMessageBox.warning(self, WINDOW_TITLE, str(e))
            return
        if not details:
            QMessageBox.information(self, WINDOW_TITLE, "Excel のファイルには使いません。「開く」で開いてください。")
            return
        dialog = TextOptionsDialog(path, details, self)
        if dialog.exec() == TextOptionsDialog.DialogCode.Accepted:
            self._add_tables([dialog.table_data])

    def _add_tables(self, tables, notes=None):
        """1つの表を1枚のシートにして足す。まだ何も書いていない最初のシートは置き換える。

        数式について利用者に知らせることは notes に足す。
        """
        if not tables:
            return []
        blank = self.sheet if self.book.is_blank() else None
        sheets = []
        for table in tables:
            sheet = self.book.create_sheet(table.name, table.rows, replacing=blank)
            taken = {s.name.lower() for s in sheets}
            base, number = sheet.name, 2
            while sheet.name.lower() in taken:
                sheet.name, number = f"{base[:26]} ({number})", number + 1
            sheets.append(sheet)
        attached, kept = exchange.attach_formulas(self.book, tables, sheets)
        commands = [AddSheet(sheet) for sheet in sheets]
        if blank is not None:
            commands.append(RemoveSheet(blank.id))
        self._busy(self.run, Group(commands, "ファイルを開く"))
        different = exchange.different_results(attached) if notes is not None else []
        if kept:
            notes.append(f"数式 {kept} 個は、ここでは計算できない書き方や関数なので、計算結果の値で読み込みました。")
        if different:
            sheet, row, col = different[0]
            notes.append(f"数式 {len(different)} 個は、ファイルに入っていた計算結果と値が違います"
                         f"(最初は {sheet.name} の {cell_label(row, col)})。")
        self.book.active_id = sheets[0].id
        self._show_active_sheet()
        return sheets

    def open_datasets(self):
        datasets = [ds for ds in self.ctx.datasets() if ds.data_kind == "1d"]
        if not datasets:
            QMessageBox.information(self, WINDOW_TITLE, "開けるデータセットがありません(2D マップは開けません)。")
            return
        dialog = DatasetsDialog(datasets, self.ctx.selected_datasets(), self)
        if dialog.exec() == DatasetsDialog.DialogCode.Accepted:
            chosen = set(dialog.selected_ids())
            self._open_datasets([ds for ds in datasets if ds.dataset_id in chosen], dialog.link_check.isChecked())

    def _open_datasets(self, datasets, linked):
        not_linked = []
        for ds in datasets:
            existing = self.book.link_for(ds.dataset_id)
            if existing is not None and self.book.sheet(existing.sheet_id) is not None:
                self.show_link_range(existing)  # もうつながっているシートを見せる
                continue
            can_link = self.manager.can_link_dataset(ds)
            blank = self.sheet if self.book.is_blank() else None
            columns = [[from_foreign(v) for v in ds.df.iloc[:, i]] for i in range(len(ds.df.columns))]
            sheet = self.book.create_sheet(ds.name, [list(row) for row in zip(*columns)], [str(c) for c in ds.df.columns],
                                           [int(i) for i in ds.df.index] if can_link else None, replacing=blank)
            commands = [AddSheet(sheet)] + ([RemoveSheet(blank.id)] if blank is not None else [])
            self.run(Group(commands, "データセットを開く"))
            if linked and not (existing is None and can_link and self.manager.link_opened_dataset(ds, sheet)):
                not_linked.append(ds.name)
        if not_linked:
            QMessageBox.information(self, WINDOW_TITLE,
                                    f"{'、'.join(not_linked)} は、表の形が対応していないため連動なしで開きました。"
                                    "シートで編集してもグラフには反映されません。")

    def export(self):
        sheet = self.sheet
        merged = self.grid.merged_selection()
        selection = None
        if merged is not None and not (merged[0] == merged[1] and len(merged[2]) == 1):
            r0, r1, cols = merged
            r1 = min(r1, sheet.used_rows(cols) - 1)
            cols = [c for c in cols if c < max(sheet.used_columns(), 1)]
            if r1 >= r0 and cols:
                selection = (r0, r1, cols)
        dialog = ExportDialog(sheet.name, self._selection_text() if selection else None, len(self.book.sheets),
                              any(c.name for s in self.book.sheets for c in s.columns),
                              any(s.has_formulas() for s in self.book.sheets), self,
                              has_hidden=any(s.hidden for s in self.book.sheets))
        if dialog.exec() != ExportDialog.DialogCode.Accepted:
            return
        scope = dialog.scope()
        filters = "Excel ブック (*.xlsx)" if scope == ExportDialog.ALL else \
            "CSV (*.csv);;Excel ブック (*.xlsx);;タブ区切り (*.txt)"
        path, chosen = QFileDialog.getSaveFileName(
            self, "エクスポート", os.path.join(self._folder(), sheet.name), filters,
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        extension = os.path.splitext(path)[1].lower()
        allowed = (".xlsx",) if scope == ExportDialog.ALL else (".csv", ".xlsx", ".txt", ".tsv")
        if extension not in allowed:
            path += chosen[chosen.rindex("*") + 1:-1]
        with_formulas = dialog.formulas_check.isChecked() and path.lower().endswith(".xlsx")
        if os.path.exists(path) and not self._confirm_overwrite(path, with_formulas):
            return
        self._last_folder = os.path.dirname(path)
        try:
            self._busy(self._write, path, scope, selection, dialog.names_check.isChecked(), with_formulas,
                       dialog.hidden_check.isChecked())
        except fileio.FileError as e:
            QMessageBox.warning(self, WINDOW_TITLE, str(e))
            return
        self._notify(f"{os.path.basename(path)} をエクスポートしました。")

    def _confirm_overwrite(self, path, with_formulas=False):
        text = f"{os.path.basename(path)} はもうあります。置き換えますか?"
        if path.lower().endswith(".xlsx"):
            text += "\n元のファイルにあるグラフ・図形と、罫線や列の幅などの書式は失われます。" if with_formulas else \
                "\n元のファイルにある数式・グラフ・図形と、罫線や列の幅などの書式は失われます。"
        return QMessageBox.question(self, WINDOW_TITLE, text) == QMessageBox.StandardButton.Yes

    def _write(self, path, scope, selection, with_names, with_formulas=False, with_hidden=True):
        def whole(sheet):
            return sheet, (0, sheet.used_rows() - 1), list(range(sheet.used_columns()))

        if scope == ExportDialog.ALL:
            parts = [whole(sheet) for sheet in self.book.sheets]
        elif scope == ExportDialog.SELECTION:
            parts = [(self.sheet, selection[:2], selection[2])]
        else:
            parts = [whole(self.sheet)]
        tables = exchange.tables_to_write(self.book, parts, with_names, with_formulas, with_hidden)
        if path.lower().endswith(".xlsx"):
            fileio.write_xlsx(path, tables)
        else:
            fileio.write_text(path, tables[0][1], tables[0][2])

    def _folder(self):
        return self._last_folder or os.path.expanduser("~/Documents")

    @staticmethod
    def _busy(function, *args):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return function(*args)
        finally:
            QApplication.restoreOverrideCursor()

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.open_files(paths))

    def _notify(self, text):
        ui.show_toast(self, text)


def open_window(ctx):
    """そのタブのウィンドウを開く。もうあれば前に出す。"""
    parent = ctx.parent_widget
    window = parent.findChild(SheetWindow, options=Qt.FindChildOption.FindDirectChildrenOnly) if parent else None
    if window is None:
        window = SheetWindow(ctx)
        show_in_taskbar(window)
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    window.show()
    window.raise_()
    window.activateWindow()
    window.grid.setFocus()
    return window
