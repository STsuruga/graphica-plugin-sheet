"""プロットの確認、連動の一覧、エクスポートの範囲、区切りと文字コード、データセットの選択、連続データ。"""
import datetime as dt

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy, QSpinBox, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from . import fileio, frames, links, ranges
from .address import column_letters, range_label
from .buttons import IconButton, SegmentedChoice
from .values import display_text, edit_text, full_text, is_number, parse_text

_SUMMARY_LINES = 3  # 文の長さが変わっても上の欄が動かないよう、空けておく行数
_HINT_TITLE = 12    # 説明に出す列名の長さ
_MERGED_HINT = "「{}」を描きます。ほかの列は、プロパティの「Y軸の列」で切り替えます。"
STATE_TEXT = {
    links.OK: "連動中",
    links.CONFLICT: "一時停止中(シートとグラフで値が違う)",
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
        self.setMinimumWidth(520)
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
        choice = QHBoxLayout()
        choice.addWidget(QLabel("データセット"))
        choice.addSpacing(8)
        segments = SegmentedChoice(["列ごとに分ける", "1つにまとめる"])
        self.split_choice, self.merge_choice = segments.buttons
        choice.addWidget(segments)
        choice.addStretch(1)
        layout.addLayout(choice)
        self.merge_choice.toggled.connect(self._refresh)
        self.hint = QLabel()  # 選ぶたびに下がずれないよう、いつも1行に収まる幅をとる
        self.hint.setMinimumWidth(self.fontMetrics().horizontalAdvance(_MERGED_HINT.format("あ" * _HINT_TITLE)) + 8)
        layout.addWidget(self.hint)

        self.link_check = QCheckBox("シートと連動する(シートの編集をグラフに反映)")
        self.link_check.setChecked(True)
        layout.addWidget(self.link_check)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.summary.setMinimumHeight(self.fontMetrics().lineSpacing() * _SUMMARY_LINES)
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

    def is_merged(self):
        return self.merge_choice.isChecked() and self.roles().count(frames.Y) > 1

    def make_links(self):
        header = self.first_row if self.header_check.isChecked() else None
        first = self.first_row + (header is not None)
        if self.is_merged():
            return [frames.make_merged_link(self.sheet, self.cols, self.roles(), first, self.last_row, header)]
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
            sample = [display_text(v) for v in (self.sheet.cell(r, col) for r in self.sheet.shown_rows(first, end - 1)) if v is not None][:4]
            self.table.item(row, 3).setText(", ".join(sample) or "(空)")
        several = self.roles().count(frames.Y) > 1
        self.split_choice.setEnabled(several)
        self.merge_choice.setEnabled(several)
        made = self.make_links()
        if self.is_merged():
            title = frames.title_of(self.sheet, made[0].columns[1], made[0].header_row)
            title = title if len(title) <= _HINT_TITLE else title[:_HINT_TITLE - 1] + "…"
            self.hint.setText(_MERGED_HINT.format(title))
        else:
            self.hint.setText("Y の列ごとに1つ作ります。Y は、左にあるいちばん近い X と組みます。")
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
        self.show_button = IconButton("範囲を表示", "pointer", self._show, role="soft")
        self.cut_button = IconButton("連動を解除", "unlink", self._cut, role="soft")
        self.cut_button.setToolTip("データセットはグラフに残ります。以後、シートの編集は反映されません")
        close = IconButton("閉じる", "x", self.accept, role="soft")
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
            if sheet is not None and sheet.hidden:
                start, end = frames.row_range(sheet, link)
                away = end - start - len(sheet.shown_rows(start, end - 1))
                state += f"(フィルターで {away:,} 行を除外)" if away else ""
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

    def __init__(self, sheet_name, selection_text, sheet_count, has_names, has_formulas=False, parent=None, has_hidden=False):
        super().__init__(parent)
        self.setWindowTitle("エクスポート")
        layout = QVBoxLayout(self)
        segments = SegmentedChoice(["今のシート", "選んだ範囲", "全部のシート"])
        self.scope_buttons = dict(zip((self.SHEET, self.SELECTION, self.ALL), segments.buttons))
        layout.addWidget(segments)
        detail = QLabel()
        details = {self.SHEET: sheet_name, self.SELECTION: selection_text or "",
                   self.ALL: f"{sheet_count} 枚のシート(xlsx だけ)"}
        for key, button in self.scope_buttons.items():
            button.toggled.connect(lambda on, text=details[key]: on and detail.setText(text))
        detail.setText(details[self.SHEET])
        layout.addWidget(detail)
        layout.addSpacing(6)
        self.scope_buttons[self.SELECTION].setEnabled(selection_text is not None)
        self.scope_buttons[self.ALL].setEnabled(sheet_count > 1)
        self.names_check = QCheckBox("列名を1行目に入れる")
        self.names_check.setChecked(has_names)
        layout.addWidget(self.names_check)
        self.formulas_check = QCheckBox("xlsx には数式も入れる(csv と txt は値だけ)")
        self.formulas_check.setChecked(has_formulas)
        self.formulas_check.setVisible(has_formulas)
        layout.addWidget(self.formulas_check)
        self.hidden_check = QCheckBox("フィルターで隠れている行も入れる")
        self.hidden_check.setChecked(True)
        self.hidden_check.setVisible(has_hidden)
        layout.addWidget(self.hidden_check)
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


class SortDialog(QDialog):
    """並べ替えの基準を、優先する順に3つまで決める。"""
    LEVELS = ("最優先", "2番目", "3番目")

    def __init__(self, sheet, rect, col, heading, parent=None):
        super().__init__(parent)
        self.setWindowTitle("並べ替え")
        self.setMinimumWidth(400)
        self.sheet, self.rect = sheet, rect
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"範囲: {range_label(*rect)}"))
        self.heading_check = QCheckBox("先頭の行は見出しなので動かさない")
        self.heading_check.setChecked(heading)
        self.heading_check.setEnabled(rect[2] > rect[0])
        layout.addWidget(self.heading_check)
        form = QFormLayout()
        self.combos, self.descending = [], []
        for number, name in enumerate(self.LEVELS):
            combo = QComboBox()
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            order = SegmentedChoice(["昇順", "降順"])
            row = QHBoxLayout()
            row.addWidget(combo, 1)
            row.addWidget(order)
            form.addRow(name, row)
            self.combos.append(combo)
            self.descending.append(order.buttons[1])
            if number:
                combo.addItem("(なし)", None)
                order.setEnabled(False)
                combo.currentIndexChanged.connect(lambda index, o=order: o.setEnabled(index > 0))
            for c in range(rect[1], rect[3] + 1):
                combo.addItem("", c)
        self.combos[0].setCurrentIndex(col - rect[1])
        layout.addLayout(form)
        layout.addStretch(1)
        self.buttons = _buttons(self, "並べ替え")
        layout.addWidget(self.buttons)
        self.heading_check.toggled.connect(self._show_names)
        self._show_names()

    def _show_names(self):
        for combo in self.combos:
            for index in range(combo.count()):
                col = combo.itemData(index)
                if col is not None:
                    name = display_text(self.sheet.cell(self.rect[0], col)) if self.heading_check.isChecked() else ""
                    name = name or self.sheet.column_name(col)
                    combo.setItemText(index, f"{column_letters(col)}列" + (f"  {name[:30]}" if name else ""))

    def keys(self):
        """[(列, 降順か)]。同じ列は、先に選んだ方だけ。"""
        keys = {}
        for combo, descending in zip(self.combos, self.descending):
            if combo.currentData() is not None:
                keys.setdefault(combo.currentData(), descending.isChecked())
        return list(keys.items())


class SeriesDialog(QDialog):
    """開始値・増加値と、個数か終了値から連続データを作る。入る値と範囲を、決める前に見せる。"""
    MAX_COUNT = 1_000_000

    def __init__(self, sheet, row, col, first, second, count, horizontal, parent=None):
        super().__init__(parent)
        self.setWindowTitle("連続データを作成")
        self.setMinimumWidth(400)
        self.sheet, self.row, self.col = sheet, row, col
        self._values = []
        usable = is_number(first) or isinstance(first, dt.datetime)
        step = 1
        if is_number(first) and is_number(second) and second != first:
            step = float(f"{second - first:.12g}") if isinstance(second - first, float) else second - first
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.start_edit = QLineEdit(edit_text(first) if usable else "0")
        self.step_edit = QLineEdit(edit_text(step))
        self.step_edit.setToolTip("日付から始めるときは日数")
        form.addRow("開始値", self.start_edit)
        form.addRow("増加値", self.step_edit)
        ends = SegmentedChoice(["個数", "終了値"])
        self.count_choice, self.stop_choice = ends.buttons
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, self.MAX_COUNT)
        self.count_spin.setValue(count)
        self.stop_edit = QLineEdit()
        self.stop_edit.setPlaceholderText("この値を越えない所まで")
        fields = QStackedWidget()
        fields.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for field in (self.count_spin, self.stop_edit):
            fields.addWidget(field)
        self.stop_choice.toggled.connect(lambda on: fields.setCurrentIndex(int(on)))
        end_row = QHBoxLayout()
        end_row.addWidget(ends)
        end_row.addWidget(fields, 1)
        form.addRow("終わり方", end_row)
        directions = SegmentedChoice(["下へ", "右へ"])
        self.down_choice, self.right_choice = directions.buttons
        self.right_choice.setChecked(horizontal)
        form.addRow("向き", directions)
        layout.addLayout(form)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.summary.setMinimumHeight(self.fontMetrics().lineSpacing() * _SUMMARY_LINES)
        layout.addWidget(self.summary)
        layout.addStretch(1)
        self.buttons = _buttons(self, "作成")
        layout.addWidget(self.buttons)
        for signal in (self.start_edit.textChanged, self.step_edit.textChanged, self.stop_edit.textChanged,
                       self.count_spin.valueChanged, self.count_choice.toggled, self.down_choice.toggled):
            signal.connect(self._refresh)
        self.start_edit.selectAll()
        self._refresh()

    def values(self):
        return self._values

    def is_horizontal(self):
        return self.right_choice.isChecked()

    def _make(self):
        """(値の並び, 作れない理由)。"""
        first, step = parse_text(self.start_edit.text()), parse_text(self.step_edit.text())
        if not is_number(first) and not isinstance(first, dt.datetime):
            return [], "開始値に、数値か日付(2026/12/23 など)を入れてください。"
        if not is_number(step):
            return [], "増加値に数値を入れてください。"
        count = self.count_spin.value()
        if self.stop_choice.isChecked():
            last = parse_text(self.stop_edit.text())
            if not (is_number(last) and is_number(first)) and \
                    not (isinstance(last, dt.datetime) and isinstance(first, dt.datetime)):
                return [], "終了値に、開始値と同じ種類の値を入れてください。"
            count = ranges.count_until(first, step, last)
            if count == 0:
                return [], "この増加値では、終了値に届きません。"
            if count > self.MAX_COUNT:
                return [], f"{count:,} 個になります。{self.MAX_COUNT:,} 個までにしてください。"
        made = ranges.arithmetic(first, step, count)
        return (made, None) if made else ([], "日付の範囲を越えます。")

    def _refresh(self, *_args):
        self._values, problem = self._make()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(problem is None)
        if problem is not None:
            self.summary.setText(problem)
            return
        values, n = self._values, len(self._values)
        shown = [display_text(v) for v in values] if n <= 5 else \
            [display_text(v) for v in values[:3]] + ["…", display_text(values[-1])]
        down = not self.is_horizontal()
        rows = self.sheet.shown_from(self.row, n) if down else [self.row]  # フィルターで隠れている行は飛ばす
        where = range_label(self.row, self.col, rows[-1], self.col + (0 if down else n - 1))
        cells = (self.sheet.cell(rows[i if down else 0], self.col + (0 if down else i)) for i in range(n))
        used = sum(value is not None for value in cells)
        text = f"{', '.join(shown)}({n:,} 個)\n{where} に入れます。"
        if used:
            text += f"値のある {used:,} 個のセルは上書きします。"
        self.summary.setText(text)
