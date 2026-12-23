"""データシートのウィンドウ。本体のタブごとに1つで、閉じるボタンでは隠すだけ(次に開くと続きから)。"""
import logging
import os

from graphica.plugin import ui
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu, QMenuBar, QMessageBox,
    QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from . import exchange, fileio, frames, links, ranges, storage
from .address import cell_label, column_letters, range_label
from .buttons import IconButton, mix
from .dialogs import DatasetsDialog, ExportDialog, LinksDialog, PlotDialog, SeriesDialog, TextOptionsDialog
from .formula import Formula, FormulaSyntaxError, looks_like_formula
from .formula_edit import FormulaBar
from .grid import DEFAULT_COLUMN_WIDTH, GridView, SheetModel
from .taskbar import show_in_taskbar
from .values import display_text, from_foreign, parse_text
from .workbook import (
    AddSheet, DeleteColumns, DeleteRows, Group, InsertColumns, InsertRows, MoveCells, MoveColumns, MoveSheet,
    RemoveSheet, RenameSheet, SetCells, SetNames,
)

logger = logging.getLogger(__name__)

WINDOW_TITLE = "データシート"
_READ_FILTER = "表のファイル (*.csv *.txt *.tsv *.dat *.xlsx *.xlsm *.xls);;すべてのファイル (*)"
_STATISTICS_DELAY_MS = 60


class _FormulaText(str):
    """貼り付けた文字のうち、数式として読むもの。"""


def _keep_formula(text):
    return _FormulaText(text.strip()) if looks_like_formula(text.strip()) else parse_text(text)


class HeaderBar(QWidget):
    """メニューの下の帯。左に操作、右に主ボタン。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(10, 7, 10, 8)
        self.row.setSpacing(6)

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
        self.address_label, self.statistics_label = QLabel(), QLabel()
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
        layout.addWidget(self.grid, 1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(4, 0, 10, 4)
        bottom.addWidget(self.tabs)
        bottom.addWidget(self.add_button)
        bottom.addStretch(1)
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
        self.actions_by_name["redo"].setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.actions_by_name["insert"].setShortcuts([QKeySequence("Ctrl++"), QKeySequence("Ctrl+Shift++"),
                                                     QKeySequence("Ctrl+Shift+;")])
        for text, icon, slot, tip in (
                ("開く", "folder", self.open_files, "csv / txt / xlsx などを開く(Ctrl+O)"),
                ("エクスポート", "file-export", self.export, "csv / xlsx に保存(Ctrl+S)"),
                ("連動", "link", self.show_links, "グラフのデータセットとの連動を管理")):
            self.header_bar.row.addWidget(IconButton(text, icon, slot, tool_tip=tip))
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
                     None, "row_to_names"), self.grid.viewport().mapToGlobal(position))

    def _column_menu(self, position):
        header = self.grid.horizontalHeader()
        section = header.logicalIndexAt(position)
        if section >= 0 and self.grid.whole_column_block(section) is None:
            self.grid.select_columns(section, 1)
        self._popup(("plot", None, "rename_column", None, "columns_left", "columns_right", "delete_columns", None,
                     "column_left", "column_right", None, "cut", "copy", "copy_names", "paste", "paste_values",
                     "clear"),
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
            + "は、編集前の値で計算した結果です。" if stale else None)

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
        if not self.grid.currentIndex().isValid():
            self.grid.set_active(0, 0)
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
                values.extend(sheet.columns[col].cells[start:end])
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
        """選択の行 (最初の行, 行の数)。列全体の選択なら、アクティブセルの1行。"""
        if self.grid.is_whole_columns():
            return self.grid.active()[0], 1
        rects = self.grid.rects()
        first, last = min(r[0] for r in rects), max(r[2] for r in rects)
        return first, last - first + 1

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
            if r1 >= r0 and c1 >= c0 and any(v is not None for c in sheet.columns[c0:c1 + 1] for v in c.cells[r0:r1 + 1]):
                commands.append(SetCells(sheet.id, r0, c0, [[None] * (c1 - c0 + 1) for _ in range(r1 - r0 + 1)]))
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
        values = [[sheet.cell(r, c) for c in cols] for r in range(r0, r1 + 1)]
        contents = [[sheet.content(r, c) for c in cols] for r in range(r0, r1 + 1)]
        if names:
            head = [sheet.column_name(c) or f"{column_letters(c)}列" for c in cols]
            values.insert(0, head)
            contents.insert(0, head)
        text = ranges.block_to_text(values)
        self._clip = {"text": text, "values": values, "contents": contents,
                      "cut": (sheet.id, r0, r1, list(cols)) if cut else None, "revision": self.book.revision}
        QApplication.clipboard().setText(text)

    def paste(self, values_only=False):
        text = QApplication.clipboard().text()
        clip = self._clip
        if clip is not None and clip["text"].replace("\r\n", "\n") == text.replace("\r\n", "\n"):
            block, cut = clip["values" if values_only else "contents"], clip["cut"]
            if clip["revision"] != self.book.revision:
                cut = None  # 切り取ったあとに編集していたら、元のセルは消さない(Excel と同じ)
        else:
            block, cut = ranges.text_to_block(text, parse_text if values_only else _keep_formula), None
        if block is None:
            return
        rects = self.grid.rects()
        r0, c0, r1, c1 = rects[0] if len(rects) == 1 else (*self.grid.active(), *self.grid.active())
        block = self._read_pasted(block, r0, c0)
        if cut is None and not self.grid.is_whole_columns() and not self.grid.is_whole_rows():
            block = ranges.tile(block, r1 - r0 + 1, c1 - c0 + 1)
        if cut is not None and self.book.sheet(cut[0]) is not None:
            self._clip["cut"] = None  # 切り取りを貼り付けるのは1回だけ
            command = MoveCells(cut, (self.sheet.id, r0, c0))
            if values_only:
                command = Group([command, SetCells(self.sheet.id, r0, c0, block)], command.text)
            self.run(command)
        else:
            self.run(SetCells(self.sheet.id, r0, c0, block, "貼り付け"))
        self.grid.select_range(r0, c0, r0 + len(block) - 1, c0 + len(block[0]) - 1)

    def _read_pasted(self, block, r0, c0):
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

        made = [[content(v, r0 + i, c0 + j) for j, v in enumerate(row)] for i, row in enumerate(block)]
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
        if down:
            source = r0 if r1 > r0 else r0 - 1
            if source < 0:
                return
            first = source + 1
            commands = [SetCells(self.sheet.id, first, c, [[self.sheet.content(source, c)]] * (r1 - first + 1)) for c in cols]
        else:
            source = cols[0] if len(cols) > 1 else cols[0] - 1
            if source < 0:
                return
            values = [[self.sheet.content(r, source)] for r in range(r0, r1 + 1)]
            commands = [SetCells(self.sheet.id, r0, c, values) for c in (cols[1:] or cols)]
        self.run(Group(commands, "下方向へコピー" if down else "右方向へコピー"))

    def _extended(self, source, target, as_series):
        """ドラッグの元の範囲から作った、埋める範囲の値。as_series が None なら、列(行)ごとに自動で決める。"""
        r0, c0, r1, c1 = source
        t0, d0, t1, d1 = target
        sheet, vertical = self.sheet, (c0, c1) == (d0, d1)
        backward = t0 < r0 or d0 < c0
        lines = [[sheet.content(r, c) for r in range(r0, r1 + 1)] for c in range(c0, c1 + 1)] if vertical else \
            [[sheet.content(r, c) for c in range(c0, c1 + 1)] for r in range(r0, r1 + 1)]
        count = t1 - t0 + 1 if vertical else d1 - d0 + 1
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
        return any(ranges.continues([self.sheet.content(r, c) for r in range(r0, r1 + 1)]) for c in range(c0, c1 + 1))

    def _fill_preview(self, source, target, ctrl):
        """ドラッグ中に出す、端のセルに入る値。"""
        r0, c0, _r1, _c1 = source
        block = self._extended(source, target, self._drag_mode(source, ctrl))
        first = target[0] < r0 or target[1] < c0
        value = block[0][0] if first else block[-1][-1]
        if type(value) is Formula:
            return self.book.text_of(value, *(target[:2] if first else target[2:]))
        return display_text(value)

    def fill_drag(self, source, target, ctrl=False):
        self._run_fill(source, target, self._drag_mode(source, ctrl))

    def _run_fill(self, source, target, as_series):
        if self.locked:
            return
        block = self._extended(source, target, as_series)
        series = self._fill_is_series(source) if as_series is None else as_series
        self.run(SetCells(self.sheet.id, target[0], target[1], block, "連続データ" if series else "コピー"))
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
        self.run(SetCells(self.sheet.id, row, col, block, "連続データ"))
        self.grid.select_range(row, col, row + len(block) - 1, col + len(block[0]) - 1)

    # 行と列

    def insert_rows(self, below):
        first, count = self._row_span()
        at = first + count if below else first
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
                       for r in range(r0, min(r1 + 1, self.sheet.row_count))}, reverse=True)
        commands = []
        for row in rows:  # 下から、ひと続きをまとめて消す
            if commands and commands[-1].at == row + 1:
                commands[-1].at, commands[-1].count = row, commands[-1].count + 1
            else:
                commands.append(DeleteRows(self.sheet.id, row, 1))
        if commands:
            self.run(Group(commands, "行の削除"))

    def delete_columns(self):
        if self.grid.is_whole_rows():
            self._notify("列を削除するには、列の記号を押して選んでください。")
            return
        commands = [DeleteColumns(self.sheet.id, first, min(count, self.sheet.column_count - first))
                    for first, count in reversed(self._column_groups()) if first < self.sheet.column_count]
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
            sheet = self.book.create_sheet(table.name, table.rows)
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
                                           [int(i) for i in ds.df.index] if can_link else None)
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
                              any(s.has_formulas() for s in self.book.sheets), self)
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
            self._busy(self._write, path, scope, selection, dialog.names_check.isChecked(), with_formulas)
        except fileio.FileError as e:
            QMessageBox.warning(self, WINDOW_TITLE, str(e))
            return
        self._notify(f"{os.path.basename(path)} をエクスポートしました。")

    def _confirm_overwrite(self, path, with_formulas=False):
        text = f"{os.path.basename(path)} はもうあります。置き換えますか?"
        if path.lower().endswith(".xlsx"):
            text += "\n元のファイルにある書式・グラフ・図形は失われます。" if with_formulas else \
                "\n元のファイルにある数式・書式・グラフ・図形は失われ、値だけになります。"
        return QMessageBox.question(self, WINDOW_TITLE, text) == QMessageBox.StandardButton.Yes

    def _write(self, path, scope, selection, with_names, with_formulas=False):
        def whole(sheet):
            return sheet, (0, sheet.used_rows() - 1), list(range(sheet.used_columns()))

        if scope == ExportDialog.ALL:
            parts = [whole(sheet) for sheet in self.book.sheets]
        elif scope == ExportDialog.SELECTION:
            parts = [(self.sheet, selection[:2], selection[2])]
        else:
            parts = [whole(self.sheet)]
        tables = exchange.tables_to_write(self.book, parts, with_names, with_formulas)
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
