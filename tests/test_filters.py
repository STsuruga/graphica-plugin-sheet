"""フィルターの中身(画面なし)と、グラフとの連動、保存、xlsx。"""
import datetime as dt
import json

import pytest

from conftest import requires_graphica
from data_sheet import arrange, exchange, fileio, filters, storage
from data_sheet.filters import Compare, Values
from data_sheet.workbook import DeleteRows, InsertRows, SetCells, Workbook

ROWS = [["x", "y", "種類"], [1, 10, "a"], [2, 20, "b"], [3, 30, "a"], [4, 40, None], [5, 50, "B"]]


def make(rows=ROWS, heading=True):
    book = Workbook()
    sheet = book.active
    book.run(SetCells(sheet.id, 0, 0, [list(r) for r in rows]))
    book.run(filters.set_filter(sheet, filters.filter_for(sheet, (0, 0, len(rows) - 1, len(rows[0]) - 1), heading)))
    return book, sheet


def narrow(book, sheet, col, condition):
    book.run(filters.set_filter(sheet, sheet.filter.with_condition(sheet.columns[col].id, condition)))


def shown(sheet, col=0):
    return [sheet.cell(r, col) for r in sheet.shown_rows(0, sheet.row_count - 1)]


def one(name, text):
    return Compare(((name, text),))


@pytest.mark.parametrize("col,condition,expected", [
    (0, one(">=", "3"), [3, 4, 5]), (0, one("<", "3"), [1, 2]), (0, one("=", "2"), [2]), (0, one("<>", "2"), [1, 3, 4, 5]),
    (0, Compare(((">=", "2"), ("<=", "4"))), [2, 3, 4]), (0, Compare((("<", "2"), (">", "4")), True), [1, 5]),
    (2, one("contains", "B"), [2, 5]), (2, one("lacks", "b"), [1, 3, 4]), (2, one("=", "a"), [1, 3]), (2, one(">", "a"), [2, 5]),
    (2, one("<>", "a"), [2, 4, 5]), (2, one(">=", "1"), []), (0, one("begins", "x"), []),
    (2, Values(frozenset(["a", ""])), [1, 3, 4]), (2, Values(frozenset(["b"])), [2]),
])
def test_conditions(col, condition, expected):
    book, sheet = make()
    narrow(book, sheet, col, condition)
    assert shown(sheet) == ["x", *expected]                     # 見出しはいつも見える
    book.undo()
    assert len(shown(sheet)) == 6


def test_dates_and_shown_texts():
    days = [dt.datetime(2026, 1, d) for d in (1, 15, 31)]
    book, sheet = make([[d, 0.1234 * i] for i, d in enumerate(days, 1)], heading=False)
    narrow(book, sheet, 0, one(">=", "2026/1/15"))
    assert shown(sheet) == days[1:]
    narrow(book, sheet, 0, one(">=", "3"))                        # 日付と数値は比べない
    assert shown(sheet) == []
    narrow(book, sheet, 0, Values(frozenset(["2026/01/31"])))
    assert shown(sheet) == days[2:]


def test_conditions_of_several_columns_and_the_list_of_values():
    book, sheet = make()
    narrow(book, sheet, 0, one(">=", "2"))
    narrow(book, sheet, 2, Values(frozenset(["a", "B"])))
    assert shown(sheet) == ["x", 3, 5]
    assert filters.listed_values(sheet, sheet.filter, 2, arrange.sort_key) == ["a", "b", "B", ""]   # 自分の条件は使わない
    assert filters.listed_values(sheet, sheet.filter, 0, arrange.sort_key) == ["1", "3", "5"]


def test_edits_change_the_rows_only_when_applied_again():
    book, sheet = make()
    narrow(book, sheet, 0, one(">=", "3"))
    book.run(SetCells(sheet.id, 3, 0, [[0]]))
    book.run(SetCells(sheet.id, 6, 0, [[9]]))                     # 表の下に足した行も、かけ直すと対象になる
    book.run(SetCells(sheet.id, 7, 0, [[-9]]))
    assert shown(sheet) == ["x", 0, 4, 5, 9, -9]
    book.run(filters.set_filter(sheet, sheet.filter))
    assert shown(sheet) == ["x", 4, 5, 9]


def test_rows_in_and_out():
    book, sheet = make()
    narrow(book, sheet, 0, one(">=", "4"))
    state = sheet.filter, sheet.hidden
    book.run(InsertRows(sheet.id, 0, 2))
    assert sheet.filter.first_row == 3 and shown(sheet)[2:] == ["x", 4, 5]
    book.run(DeleteRows(sheet.id, 0, 4))                          # 見出しと最初の行まで消す
    assert sheet.filter.first_row == 0
    book.undo()
    book.undo()
    assert (sheet.filter, sheet.hidden) == state


def test_sorting_moves_only_the_rows_in_sight():
    book, sheet = make()
    narrow(book, sheet, 0, Compare((("=", "1"), ("=", "3")), True))
    book.run(arrange.sort_command(sheet, (1, 0, 5, 2), [(0, True)]))
    assert [sheet.cell(r, 0) for r in range(6)] == ["x", 3, 2, 1, 4, 5] and shown(sheet) == ["x", 3, 1]


def test_storage():
    book, sheet = make()
    narrow(book, sheet, 0, Compare(((">=", "2"), ("<", "5"))))
    narrow(book, sheet, 2, Values(frozenset(["a", ""])))
    again = storage.from_data(json.loads(json.dumps(storage.to_data(book)))).active
    assert (again.filter, again.hidden) == (sheet.filter, sheet.hidden) and shown(again) == ["x", 3, 4]
    data = storage.to_data(book)
    data["sheets"][0]["filter"]["conditions"][0][1]["tests"][0][0] = "知らない"
    with pytest.raises(storage.StorageError):
        storage.from_data(data)


def test_xlsx_keeps_the_filter(tmp_path):
    from openpyxl import load_workbook
    book, sheet = make()
    narrow(book, sheet, 0, Compare(((">=", "2"), ("<", "5"))))
    narrow(book, sheet, 2, Values(frozenset(["a", ""])))
    path = str(tmp_path / "a.xlsx")
    parts = [(sheet, (0, 5), [0, 1, 2])]
    fileio.write_xlsx(path, exchange.tables_to_write(book, parts, False, True))
    ws = load_workbook(path).active
    assert ws.auto_filter.ref == "A1:C6" and [r for r in range(1, 7) if ws.row_dimensions[r].hidden] == [2, 3, 6]
    first, second = ws.auto_filter.filterColumn
    assert [(c.operator, c.val) for c in first.customFilters.customFilter] == [("greaterThanOrEqual", "2"), ("lessThan", "5")]
    assert second.filters.blank and second.filters.filter == ["a"]
    only = exchange.tables_to_write(book, parts, False, True, with_hidden=False)
    assert [row[0] for row in only[0][1]] == ["x", 3, 4] and only[0][4] is None


# グラフとの連動

@requires_graphica
class TestLinks:
    def linked(self):
        from graphica.plugin.testing import FakePluginContext

        from data_sheet import frames, links
        ctx = FakePluginContext()
        book, sheet = make()
        manager = links.LinkManager(ctx, book)
        book.listeners.append(manager.sheet_changed)
        ctx.on_datasets_changed(manager.reconcile)
        ds, = manager.plot([frames.make_link(sheet, 0, 1, 1, None, 0)], ["#111111"])
        return ctx, book, sheet, manager, ds

    def test_hidden_rows_leave_the_graph_and_come_back(self):
        from data_sheet import links
        ctx, book, sheet, manager, ds = self.linked()
        before, undo = ctx.redraw_count, list(ctx.undo_descriptions)
        narrow(book, sheet, 2, Values(frozenset(["a"])))
        assert list(ds.x_data) == [1, 3] and list(ds.df.index) == [1, 3] and ctx.redraw_count == before + 1
        assert manager.state(book.links[0]) == links.OK and ctx.undo_descriptions == undo
        book.run(SetCells(sheet.id, 3, 1, [[33]]))
        assert list(ds.y_data) == [10, 33]
        narrow(book, sheet, 2, None)
        assert list(ds.x_data) == [1, 2, 3, 4, 5]
        book.undo()
        assert list(ds.x_data) == [1, 3]

    def test_masked_points_and_added_columns_survive(self):
        ctx, book, sheet, manager, ds = self.linked()
        ds.df = ds.df.assign(計算=[1.5, float("inf"), 3.5, None, 5.5], 印=["p", "q", None, "s", "t"])
        ds.masked_row_indices = [2, 3]
        manager.reconcile()
        narrow(book, sheet, 0, one("<=", "1"))
        assert ds.df["計算"].tolist() == [1.5]
        data = json.loads(json.dumps(storage.to_data(book)))      # 絞り込んだまま保存して、開き直す
        from data_sheet import links
        book = storage.from_data(data)
        sheet, manager = book.active, links.LinkManager(ctx, book)
        book.listeners.append(manager.sheet_changed)
        assert manager.state(book.links[0]) == links.OK
        narrow(book, sheet, 0, one("<=", "3"))
        narrow(book, sheet, 0, None)
        assert ds.df["計算"].tolist()[:3] == [1.5, float("inf"), 3.5] and ds.df["計算"].isna().tolist() == [False] * 3 + [True, False]
        assert ds.df["印"].fillna("").tolist() == ["p", "q", "", "s", "t"] and list(ds.x_data) == [1, 4, 5]
        assert ds.df["計算"].dtype == float and not book.links[0].aside

    def test_all_hidden_and_types(self):
        ctx, book, sheet, manager, ds = self.linked()
        book.run(SetCells(sheet.id, 2, 1, [["壊れた"]]))
        narrow(book, sheet, 0, one("=", "2"))
        assert ds.df["y"].dtype == float and ds.df["y"].isna().all()   # 絞り込むだけで文字の列に変わらない
        assert manager.lost_cells[ds.dataset_id] == 1
        narrow(book, sheet, 0, one("=", "3"))
        assert manager.lost_cells[ds.dataset_id] == 0
        narrow(book, sheet, 0, one(">", "99"))
        assert len(ds.df) == 0 and ds.df["y"].dtype == float
        narrow(book, sheet, 0, None)
        assert len(ds.df) == 5

    def test_values_changed_in_the_graph_are_taken_to_the_right_rows(self):
        ctx, book, sheet, manager, ds = self.linked()
        narrow(book, sheet, 2, Values(frozenset(["a"])))
        df = ds.df.copy()
        df.loc[3, "y"] = 99
        ds.df = df
        manager.reconcile()
        assert manager.take_into_sheet(book.links[0]) is None
        assert [sheet.cell(r, 1) for r in range(1, 6)] == [10, 20, 99, 40, 50]
