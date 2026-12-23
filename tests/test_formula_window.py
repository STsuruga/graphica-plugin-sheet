"""画面での数式: 打つ、番地を押して入れる、コピー、切り取り、ファイル、連動、保存。"""
import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pytest.importorskip("graphica.plugin")
pytest.importorskip("PySide6.QtCore")

from graphica.plugin.testing import FakePluginContext
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from data_sheet import fileio, storage
from data_sheet import window as window_module
from data_sheet.formula_edit import FormulaInput
from data_sheet.window import SheetWindow
from data_sheet.workbook import AddSheet, SetCells

K, M = Qt.Key, Qt.KeyboardModifier
LEFT = Qt.MouseButton.LeftButton
TABLE = [[1, 10], [2, 20], [3, 30]]


class Driver:
    def __init__(self, rows=TABLE, ctx=None):
        self.w = SheetWindow(ctx or FakePluginContext())
        if rows is not None:
            self.w._add_tables([fileio.TableData("data", [list(r) for r in rows])])
        self.w.show()
        self.w.activateWindow()
        self.w.grid.setFocus()
        QApplication.processEvents()

    def key(self, *keys, modifiers=M.NoModifier):
        for key in keys:
            QTest.keyClick(QApplication.focusWidget() or self.w.grid, key, modifiers)

    def type(self, text):
        for ch in text:
            QTest.keyClicks(QApplication.focusWidget() or self.w.grid, ch)

    def point(self, row, col):
        return self.w.grid.visualRect(self.w.model.index(row, col)).center()

    def click(self, row, col, modifiers=M.NoModifier):
        QTest.mouseClick(self.w.grid.viewport(), LEFT, modifiers, self.point(row, col))

    def drag(self, start, end):
        view = self.w.grid.viewport()
        QTest.mousePress(view, LEFT, M.NoModifier, self.point(*start))
        position = QPoint(self.point(*end))
        event = QMouseEvent(QMouseEvent.Type.MouseMove, position.toPointF(), view.mapToGlobal(position).toPointF(),
                            Qt.MouseButton.NoButton, LEFT, M.NoModifier)
        QApplication.sendEvent(view, event)
        QTest.mouseRelease(view, LEFT, M.NoModifier, position)

    def at(self, row, col):
        self.w.grid.set_active(row, col)

    def show(self, sheet):
        self.w.book.active_id = sheet.id
        self.w._show_active_sheet()

    def text(self, row, col):
        return self.w._formula_text(row, col)

    def value(self, row, col):
        return self.w.sheet.cell(row, col)

    @property
    def bar(self):
        return self.w.formula_bar.input


@pytest.fixture
def drive(monkeypatch):
    made = []

    def build(*args, **kwargs):
        made.append(Driver(*args, **kwargs))
        made[-1].notes = []
        monkeypatch.setattr(made[-1].w, "_notify", made[-1].notes.append)
        return made[-1]

    yield build
    for d in made:
        d.w.hide()
        d.w.deleteLater()
    QApplication.processEvents()


@pytest.fixture
def boxes(monkeypatch):
    shown = []
    for kind in ("information", "warning"):
        monkeypatch.setattr(window_module.QMessageBox, kind, lambda _p, _t, text, *a: shown.append(text))
    return shown


def test_typing_a_formula_and_seeing_it_in_the_bar(drive):
    d = drive()
    d.at(0, 2)
    d.type("=a1*b1")
    assert d.bar.text() == "=a1*b1"
    d.key(K.Key_Return)
    assert d.value(0, 2) == 10 and d.w.grid.active() == (1, 2) and d.bar.text() == ""
    d.key(K.Key_Up)
    assert d.bar.text() == "=A1*B1" and d.w.model.index(0, 2).data() == "10"
    d.key(K.Key_F2)
    assert QApplication.focusWidget().text() == "=A1*B1"
    d.key(K.Key_Escape)
    d.w.undo()
    assert d.value(0, 2) is None


def test_pointing_with_the_mouse_and_the_arrow_keys(drive):
    d = drive()
    d.at(0, 3)
    d.type("=")
    d.click(1, 0)
    d.click(2, 0)                       # 続けて押すと入れ替わる
    d.type("+SUM(")
    d.drag((0, 1), (2, 1))
    editor = QApplication.focusWidget()
    assert isinstance(editor, FormulaInput) and editor.text() == "=A3+SUM(B1:B3"
    assert len(editor.references()) == 2
    d.key(K.Key_Return)
    assert d.text(0, 3) == "=A3+SUM(B1:B3)" and d.value(0, 3) == 63
    d.at(3, 1)
    d.type("=")
    d.key(K.Key_Up)
    d.key(K.Key_Up)
    d.key(K.Key_Up, modifiers=M.ShiftModifier)
    assert QApplication.focusWidget().text() == "=B1:B2"
    d.type("*2")
    d.key(K.Key_Escape)
    assert d.value(3, 1) is None and d.w.grid.active() == (3, 1)
    d.click(0, 0)                       # 打ち終わったあとは、押すと普通に選ぶ
    assert d.w.grid.active() == (0, 0) and d.w.grid.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_references_in_the_text_have_the_colors_of_their_frames(drive):
    from data_sheet.formula_edit import REFERENCE_COLORS
    d = drive()
    d.at(0, 2)
    d.type("=A1+B1*$A$1+data!A2&\"B1\"")
    editor = QApplication.focusWidget()
    found = [(editor.text()[start:end], color) for start, end, _r, _c, color in editor.references()]
    assert found == [("A1", REFERENCE_COLORS[0]), ("B1", REFERENCE_COLORS[1]), ("$A$1", REFERENCE_COLORS[0])]
    assert editor.cursorPosition() == len(editor.text()) and not editor.hasSelectedText()
    d.key(K.Key_Return, K.Key_Up)
    d.key(K.Key_F2)                     # 入力済みの数式も、編集を始めた時点で色と枠が付く
    assert d.w.grid.is_typing_formula() and len(QApplication.focusWidget().references()) == 3
    d.key(K.Key_Z, modifiers=M.ControlModifier)     # 色付けが、欄の中の「元に戻す」を壊さない
    d.key(K.Key_Escape)
    assert not d.w.grid.is_typing_formula() and d.text(0, 2).startswith("=A1+B1")


def test_clicking_elsewhere_after_a_complete_formula_enters_it(drive):
    d = drive()
    d.at(0, 2)
    d.type("=A1+1")
    d.click(2, 1)
    assert d.text(0, 2) == "=A1+1" and d.w.grid.active() == (2, 1)


def test_function_hints(drive):
    d = drive()
    d.at(0, 2)
    d.type("=stdev")
    editor = QApplication.focusWidget()
    lines = [editor._hints.item(i).text().split("(")[0] for i in range(editor._hints.count())]
    assert lines == ["STDEV", "STDEV.P", "STDEV.S", "STDEVP"]
    d.key(K.Key_Down, K.Key_Down, K.Key_Tab)
    assert editor.text() == "=STDEV.S(" and editor._hints.item(0).text().startswith("STDEV.S(") and not editor._choosing
    d.drag((0, 0), (2, 0))
    d.key(K.Key_F4)
    assert editor.text() == "=STDEV.S($A$1:$A$3"
    d.key(K.Key_Return)
    assert d.value(0, 2) == 1


def test_unreadable_formula_keeps_the_editor_open(drive):
    d = drive()
    d.at(0, 2)
    d.type("=A1+")
    d.key(K.Key_Return)
    editor = QApplication.focusWidget()
    assert isinstance(editor, FormulaInput) and editor._hints.isVisible() and d.value(0, 2) is None
    d.w.grid.setFocus()                 # 欄から離れたら、打った文字を失わないよう文字として残す
    assert d.value(0, 2) == "=A1+" and d.w.sheet.formula(0, 2) is None and "文字として" in d.notes[-1]


def test_text_that_looks_like_a_formula_stays_text(drive):
    d = drive()
    d.at(0, 2)
    d.type("'=A1")
    d.key(K.Key_Return, K.Key_Up)
    assert d.value(0, 2) == "=A1" and d.bar.text() == "'=A1"


def test_editing_in_the_formula_bar(drive):
    d = drive()
    d.at(0, 2)
    d.bar.setFocus()
    d.type("=SUM(")
    d.drag((0, 0), (2, 0))
    d.key(K.Key_Return)
    assert d.value(0, 2) == 6 and d.w.grid.active() == (1, 2) and d.w.grid.hasFocus() and d.bar.text() == ""
    d.at(0, 2)
    d.bar.setFocus()
    d.type("+1")
    d.key(K.Key_Escape)
    assert d.bar.text() == "=SUM(A1:A3)" and d.value(0, 2) == 6
    d.bar.setFocus()
    d.bar.selectAll()
    d.type("9")
    d.click(1, 1)                       # 別のセルを押しても、打っていたセルに入る
    assert d.value(0, 2) == 9 and d.value(1, 1) == 20


def test_copy_paste_fill_and_drag_shift_the_references(drive):
    d = drive()
    d.w.book.run(SetCells(d.w.sheet.id, 0, 2, [[d.w.book.read_formula("=A1+B$1", 0, 2)]]))
    d.at(0, 2)
    d.w.copy()
    assert QApplication.clipboard().text().strip() == "11"
    d.at(1, 3)
    d.w.paste()
    assert d.text(1, 3) == "=B2+C$1" and d.value(1, 3) == 31
    d.w.paste(values_only=True)
    assert d.text(1, 3) is None and d.value(1, 3) == 11
    d.w.undo()
    d.w.undo()
    d.w.grid.select_range(0, 2, 2, 2)
    d.w.fill(down=True)
    assert [d.text(r, 2) for r in range(3)] == ["=A1+B$1", "=A2+B$1", "=A3+B$1"] and d.value(2, 2) == 13
    d.w.undo()
    assert d.w._fill_preview((0, 2, 0, 2), (1, 2, 2, 2), False) == "=A3+B$1"
    d.w.fill_drag((0, 2, 0, 2), (1, 2, 2, 2))
    assert d.text(2, 2) == "=A3+B$1" and d.w.fill_button.isHidden()


def test_cut_and_paste_keeps_pointing_at_the_same_cells(drive):
    d = drive()
    read = d.w.book.read_formula
    d.w.book.run(SetCells(d.w.sheet.id, 0, 2, [[read("=A1+B1", 0, 2), read("=SUM(A1:A3)+C1", 0, 3)]]))
    before = [d.text(0, 2), d.text(0, 3)]
    d.at(0, 2)
    d.w.copy(cut=True)
    d.at(4, 4)
    d.w.paste()
    assert (d.text(4, 4), d.value(4, 4), d.value(0, 2)) == ("=A1+B1", 11, None)
    assert d.text(0, 3) == "=SUM(A1:A3)+E5" and d.value(0, 3) == 17
    d.w.undo()
    assert [d.text(0, 2), d.text(0, 3), d.value(0, 3), d.value(4, 4)] == [*before, 17, None]
    d.w.redo()
    assert d.text(0, 3) == "=SUM(A1:A3)+E5"
    d.w.undo()
    d.w.grid.select_range(0, 0, 2, 0)   # 範囲を丸ごと、重なる場所へ
    d.w.copy(cut=True)
    d.at(1, 0)
    d.w.paste()
    assert d.text(0, 3) == "=SUM(A2:A4)+C1" and d.text(0, 2) == "=A2+B1" and d.value(0, 3) == 17
    d.w.undo()
    assert [d.text(0, 2), d.text(0, 3), d.value(0, 0)] == [*before, 1]


def test_cut_to_another_sheet(drive):
    d = drive()
    first, book = d.w.sheet, d.w.book
    book.run(SetCells(first.id, 0, 2, [[book.read_formula("=A1*2", 0, 2)]]))
    book.run(AddSheet(book.create_sheet("二枚目")))
    second = book.sheets[1]
    d.show(first)
    d.at(0, 2)
    d.w.copy(cut=True)
    d.show(second)
    d.at(0, 0)
    d.w.paste()
    assert d.text(0, 0) == "=data!A1*2" and second.cell(0, 0) == 2 and first.cell(0, 2) is None


def test_pasting_formulas_written_as_text(drive):
    d = drive()
    QApplication.clipboard().setText("=A1*2\t'=A1\n=A2*\t5\n")
    d.at(0, 2)
    d.w.paste()
    assert d.text(0, 2) == "=A1*2" and d.value(0, 2) == 2
    assert [d.value(0, 3), d.value(1, 2), d.value(1, 3)] == ["=A1", "=A2*", 5] and "=A2*" in d.notes[-1]


def test_xlsx_round_trip_with_formulas(drive, tmp_path, boxes):
    d = drive([["x", "y"], [1, 10], [2, 20], [3, 30]])
    book, first = d.w.book, d.w.sheet
    book.run(AddSheet(book.create_sheet("まとめ 1")))
    d.show(first)
    d.at(0, 0)
    d.w.row_to_names()
    fill = book.read_formula("=STDEV.S(B$1:B$3)+A1", 0, 2)
    book.run(SetCells(first.id, 0, 2, [[fill]] * 3))
    book.run(SetCells(book.sheets[1].id, 0, 0, [[book.read_formula("=SUM(data!A1:A3)", 0, 0)]]))
    path = str(tmp_path / "out.xlsx")
    d.w._write(path, "all", None, True, True)
    other = drive(None)
    other.w.open_files([path])
    assert boxes == [] and [s.name for s in other.w.book.sheets] == ["data", "まとめ 1"]
    assert other.text(1, 2) == "=STDEV.S(B$2:B$4)+A2" and other.value(3, 2) == 13   # 列名の行の分だけ下がる
    assert other.w.book.sheets[1].cell(0, 0) == 6
    d.w._write(path, "selection", (0, 1, [1, 2]), False, True)     # 書き出さないセルを指す式は値になる
    assert fileio.read_file(path)[0].formulas == {} and fileio.read_file(path)[0].rows == [[10, 11.0], [20, 12.0]]
    d.w._write(path, "sheet", None, False, False)
    assert fileio.read_file(path)[0].formulas == {}


def test_calculations_over_arrays_are_written_as_array_formulas(drive, tmp_path):
    import openpyxl
    d = drive()
    book, sheet = d.w.book, d.w.sheet
    texts = ["=SUM(A1:A3*2)", "=SUM(A1:A3)*2", "=SUMPRODUCT(A1:A3,B1:B3)"]
    book.run(SetCells(sheet.id, 0, 2, [[book.read_formula(text, r, 2)] for r, text in enumerate(texts)]))
    path = str(tmp_path / "a.xlsx")
    d.w._write(path, "sheet", None, False, True)
    cells = openpyxl.load_workbook(path)["data"]
    assert (cells["C1"].value.text, cells["C1"].value.ref) == (texts[0], "C1")
    assert [cells["C2"].value, cells["C3"].value] == texts[1:]
    table = fileio.read_file(path)[0]
    assert [row[2] for row in table.rows] == [12, 12, 140] and list(table.formulas.values()) == texts


def test_opening_xlsx_reports_what_could_not_be_calculated(drive, tmp_path, boxes):
    path = str(tmp_path / "in.xlsx")
    formula = fileio.FormulaCell
    fileio.write_xlsx(path, [("s", [[1, formula("=A1+1", 2), formula("=NOSUCH(A1)", 5), formula("=A1*3", 99)]], None)])
    d = drive(None)
    d.w.open_files([path])
    assert [d.value(0, c) for c in range(4)] == [1, 2, 5, 3] and d.text(0, 2) is None
    assert "数式 1 個は、ここでは計算できない" in boxes[0] and "s の D1" in boxes[0]


def test_linked_datasets_follow_formula_results(drive):
    ctx = FakePluginContext()
    d = drive(ctx=ctx)
    book, sheet = d.w.book, d.w.sheet
    book.run(SetCells(sheet.id, 0, 2, [[book.read_formula("=B1/A1", 0, 2)]] * 3))
    dialog = window_module.PlotDialog(sheet, [0, 2], 0, None, d.w)
    d.w._plot(dialog.make_links(), True)
    ds = ctx.datasets()[0]
    assert list(ds.df.iloc[:, 1]) == [10, 10, 10]
    d.w._edit_cell(1, 1, "50")
    assert list(ds.df.iloc[:, 1]) == [10, 25, 10]
    d.w._edit_cell(0, 0, "0")
    assert ds.df.iloc[:, 1].isna().tolist() == [True, False, False]   # #DIV/0! は欠損
    ds.df.iloc[2, 1] = 7.0
    ctx.redraw()
    d.w._datasets_changed()
    d.w._take_conflict()                # グラフの値を使う: 変えた所だけが値になり、ほかの数式は残る
    assert d.text(1, 2) == "=B2/A2" and d.text(2, 2) is None and d.value(2, 2) == 7


def test_project_with_formulas(drive):
    d = drive()
    book, sheet = d.w.book, d.w.sheet
    assert storage.to_data(book)["format"] == 1          # 数式が無ければ v0.1 でも開ける
    rows = [[book.read_formula("=A2-A1", 0, 2)], [book.read_formula("=A2-A1", 0, 2)], ["=text"]]
    book.run(SetCells(sheet.id, 0, 2, rows))
    book.run(SetCells(sheet.id, 0, 3, [[book.read_formula("=A1/0", 0, 3)]]))
    d.w.store()
    data = d.w.ctx.project_data()
    assert data["format"] == 2 and data["sheets"][0]["columns"][2]["formulas"] == [["=A2-A1", 0, [0, 2]]]
    d.w.load()
    assert d.w.book is not book and d.text(1, 2) == "=A3-A2" and d.value(2, 2) == "=text" and d.text(2, 2) is None
    d.w._edit_cell(1, 0, "5")
    assert [d.value(0, 2), d.value(1, 2)] == [4, -2]
    assert d.w.book.active.cell(0, 3) == "#DIV/0!" and d.w.model.index(0, 3).data() == "#DIV/0!"
