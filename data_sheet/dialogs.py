"""プロットの確認、つながりの一覧、書き出しの範囲、区切りと文字コード、データセットの選択。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from . import fileio, frames, links
from .address import column_letters, range_label
from .values import display_text, full_text

STATE_TEXT = {
    links.OK: "連動中",
    links.CONFLICT: "一時停止中(Graphica 側で編集された)",
    links.DORMANT: "休止中(データセットかシートが無い)",
    links.BROKEN: "停止中(シートから列か行が消えた)",
}


def _buttons(dialog, ok_text):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


def _read_only_table(columns, parent):
    table = QTableWidget(0, len(columns), parent)
    table.setHorizontalHeaderLabels(columns)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


class PlotDialog(QDialog):
    """選んだ列の使い方を確かめる。last_row が None なら列の最後まで。"""

    def __init__(self, sheet, cols, first_row, last_row, parent=None):
        super().__init__(parent)
        self.setWindowTitle("選択範囲をプロット")
        self.resize(560, 420)
        self.sheet, self.cols = sheet, list(cols)
        self.first_row, self.last_row = first_row, last_row
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{sheet.name} の {self._range_text()}"))

        self.header_check = QCheckBox(f"選んだ範囲の1行目({first_row + 1} 行目)を列名に使う")
        end = sheet.row_count - 1 if last_row is None else last_row
        self.header_check.setChecked(frames.guess_header(sheet, self.cols, first_row, end))
        self.header_check.toggled.connect(self._refresh)
        layout.addWidget(self.header_check)

        self.table = _read_only_table(["列", "列名", "役割", "値の例"], self)
        self.table.setRowCount(len(self.cols))
        self.role_combos = []
        for row, (col, role) in enumerate(zip(self.cols, frames.default_roles(self.cols))):
            combo = QComboBox()
            for text, value in (("X", frames.X), ("Y", frames.Y), ("使わない", frames.UNUSED)):
                combo.addItem(text, value)
            combo.setCurrentIndex(combo.findData(role))
            combo.currentIndexChanged.connect(self._refresh)
            self.role_combos.append(combo)
            self.table.setItem(row, 0, QTableWidgetItem(column_letters(col)))
            self.table.setItem(row, 1, QTableWidgetItem())
            self.table.setCellWidget(row, 2, combo)
            self.table.setItem(row, 3, QTableWidgetItem())
        layout.addWidget(self.table, 1)
        hint = QLabel("Y の列ごとにデータセットを1つ作ります。Y は、左にあるいちばん近い X と組みます。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.link_check = QCheckBox("シートと連動する(シートの編集をグラフに反映)")
        self.link_check.setChecked(True)
        layout.addWidget(self.link_check)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.buttons = _buttons(self, "プロット")
        layout.addWidget(self.buttons)
        self._refresh()

    def _range_text(self):
        letters = range_label(self.first_row, self.cols[0], self.last_row, self.cols[-1])
        contiguous = self.cols[-1] - self.cols[0] + 1 == len(self.cols)
        return letters if contiguous else f"{', '.join(column_letters(c) for c in self.cols)} 列"

    def roles(self):
        return [combo.currentData() for combo in self.role_combos]

    def make_links(self):
        header = self.first_row if self.header_check.isChecked() else None
        first = self.first_row + (header is not None)
        return [frames.make_link(self.sheet, x, y, first, self.last_row, header)
                for x, y in frames.pair_columns(self.cols, self.roles())]

    def _refresh(self):
        first = self.first_row + self.header_check.isChecked()
        end = min(self.sheet.row_count, first + 200)
        if self.last_row is not None:
            end = min(end, self.last_row + 1)
        titles = {}
        for link in [frames.make_link(self.sheet, None, col, first, self.last_row,
                                      self.first_row if self.header_check.isChecked() else None) for col in self.cols]:
            titles[link.columns[1].column_id] = frames.title_of(self.sheet, link.columns[1], link.header_row)
        for row, col in enumerate(self.cols):
            self.table.item(row, 1).setText(titles[self.sheet.columns[col].id])
            sample = [display_text(v) for v in self.sheet.columns[col].cells[first:end] if v is not None][:4]
            self.table.item(row, 3).setText(", ".join(sample) or "(空)")
        made = self.make_links()
        lost = sum(frames.build_frame(self.sheet, link).lost for link in made)
        text = f"{len(made)} 個のデータセットを作ります。" if made else "Y の列を1つ以上選んでください。"
        if lost:
            text += f" 数値にできない文字が {lost} 個あり、欠損として描きます。"
        self.summary.setText(text)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(made))


class LinksDialog(QDialog):
    def __init__(self, manager, show_range, parent=None):
        super().__init__(parent)
        self.setWindowTitle("連動の管理")
        self.resize(640, 320)
        self.manager, self._show_range = manager, show_range
        layout = QVBoxLayout(self)
        self.table = _read_only_table(["データセット", "シートの範囲", "状態"], self)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.show_button = QPushButton("範囲を表示")
        self.show_button.clicked.connect(self._show)
        self.cut_button = QPushButton("連動を解除")
        self.cut_button.setToolTip("データセットはグラフに残ります。以後、シートの編集は反映されません")
        self.cut_button.clicked.connect(self._cut)
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        for widget in (self.show_button, self.cut_button):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
        self.refresh()

    def refresh(self):
        book = self.manager.book
        self.table.setRowCount(len(book.links))
        for row, link in enumerate(book.links):
            ds, sheet = self.manager.dataset(link), book.sheet(link.sheet_id)
            state = STATE_TEXT[self.manager.state(link)]
            lost = self.manager.lost_cells.get(link.dataset_id)
            if lost and self.manager.state(link) == links.OK:
                state += f"(文字の {lost} 個は欠損)"
            for col, text in enumerate((ds.name if ds else link.dataset_name or "(削除済み)",
                                        frames.link_label(sheet, link) if sheet else "(シートがありません)", state)):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self._update_buttons()

    def selected(self):
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [self.manager.book.links[row] for row in rows]

    def _update_buttons(self):
        chosen = self.selected()
        self.show_button.setEnabled(len(chosen) == 1 and self.manager.book.sheet(chosen[0].sheet_id) is not None)
        self.cut_button.setEnabled(bool(chosen))

    def _show(self):
        self._show_range(self.selected()[0])

    def _cut(self):
        for link in self.selected():
            self.manager.unlink(link)
        self.refresh()


class ExportDialog(QDialog):
    ALL, SHEET, SELECTION = "all", "sheet", "selection"

    def __init__(self, sheet_name, selection_text, sheet_count, has_names, parent=None):
        super().__init__(parent)
        self.setWindowTitle("エクスポート")
        layout = QVBoxLayout(self)
        self.scope_buttons = {
            self.SHEET: QRadioButton(f"今のシート({sheet_name})"),
            self.SELECTION: QRadioButton(f"選んだ範囲({selection_text or 'なし'})"),
            self.ALL: QRadioButton(f"全部のシート({sheet_count} 枚、xlsx だけ)"),
        }
        for button in self.scope_buttons.values():
            layout.addWidget(button)
        self.scope_buttons[self.SELECTION].setEnabled(selection_text is not None)
        self.scope_buttons[self.ALL].setEnabled(sheet_count > 1)
        self.scope_buttons[self.SHEET].setChecked(True)
        self.names_check = QCheckBox("列名を1行目に入れる")
        self.names_check.setChecked(has_names)
        layout.addWidget(self.names_check)
        layout.addWidget(_buttons(self, "保存先を選ぶ..."))

    def scope(self):
        return next(key for key, button in self.scope_buttons.items() if button.isChecked())


class TextOptionsDialog(QDialog):
    """文字コードと区切りを、結果を見ながら選ぶ。"""
    PREVIEW_ROWS, PREVIEW_COLUMNS = 30, 30

    def __init__(self, path, details, parent=None):
        super().__init__(parent)
        self.setWindowTitle("形式を指定して開く")
        self.resize(640, 460)
        self.path = path
        self.table_data = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.encoding_combo, self.delimiter_combo = QComboBox(), QComboBox()
        for combo, options, current in ((self.encoding_combo, fileio.ENCODINGS, details["encoding"]),
                                        (self.delimiter_combo, fileio.DELIMITERS, details["delimiter"])):
            for value, label in options:
                combo.addItem(label, value)
            combo.setCurrentIndex(max(combo.findData(current), 0))
            combo.currentIndexChanged.connect(self._refresh)
        form.addRow("文字コード", self.encoding_combo)
        form.addRow("区切り", self.delimiter_combo)
        layout.addLayout(form)
        self.preview = QTableWidget(self)
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.preview, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.buttons = _buttons(self, "開く")
        layout.addWidget(self.buttons)
        self._refresh()

    def _refresh(self):
        self.preview.clear()
        try:
            self.table_data = fileio.read_file(self.path, self.encoding_combo.currentData(),
                                               self.delimiter_combo.currentData())[0]
        except fileio.FileError as e:
            self.table_data = None
            self.message.setText(str(e))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(self.table_data is not None)
        if self.table_data is None:
            return
        rows = self.table_data.rows
        width = max((len(row) for row in rows), default=0)
        shown = rows[:self.PREVIEW_ROWS]
        self.preview.setRowCount(len(shown))
        self.preview.setColumnCount(min(width, self.PREVIEW_COLUMNS))
        self.preview.setHorizontalHeaderLabels([column_letters(c) for c in range(self.preview.columnCount())])
        for r, row in enumerate(shown):
            for c, value in enumerate(row[:self.PREVIEW_COLUMNS]):
                self.preview.setItem(r, c, QTableWidgetItem(full_text(value)))
        self.message.setText(f"{len(rows)} 行 × {width} 列")


class DatasetsDialog(QDialog):
    """シートで開くデータセットを選ぶ。"""

    def __init__(self, datasets, current=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle("データセットから開く")
        self.resize(420, 360)
        layout = QVBoxLayout(self)
        self.list = QListWidget(self)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        for ds in datasets:
            item = QListWidgetItem(f"{ds.name}({len(ds.df)} 行)")
            item.setData(Qt.ItemDataRole.UserRole, ds.dataset_id)
            self.list.addItem(item)
            item.setSelected(any(ds is chosen for chosen in current))
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self.list, 1)
        self.link_check = QCheckBox("データセットと連動する(シートの編集をグラフに反映)")
        self.link_check.setChecked(True)
        layout.addWidget(self.link_check)
        self.buttons = _buttons(self, "開く")
        layout.addWidget(self.buttons)
        self.list.itemSelectionChanged.connect(self._update_button)
        self._update_button()

    def _update_button(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.list.selectedItems()))

    def selected_ids(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.list.selectedItems()]
