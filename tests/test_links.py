import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")
pytest.importorskip("graphica.plugin")

from graphica.plugin import Dataset
from graphica.plugin.testing import FakePluginContext

from data_sheet import frames, links, storage
from data_sheet.workbook import (
    AddSheet, DeleteColumns, DeleteRows, InsertColumns, InsertRows, MoveColumns, RemoveSheet, SetCells, SetNames, Workbook,
)


def setup(rows=((0, 10, 5), (1, 11, 6), (2, 12, 7)), names=("t", "a", "b"), ctx=None):
    ctx = ctx or FakePluginContext()
    book = Workbook()
    sheet = book.create_sheet("data", [list(r) for r in rows], list(names))
    book.sheets = [sheet]
    book.active_id = sheet.id
    manager = links.LinkManager(ctx, book)
    book.listeners.append(manager.sheet_changed)
    ctx.on_datasets_changed(manager.reconcile)
    return ctx, book, sheet, manager


def plot(manager, sheet, cols=(0, 1, 2), first=0, last=None, header=None, linked=True):
    pairs = frames.pair_columns(list(cols), frames.default_roles(cols))
    return manager.plot([frames.make_link(sheet, x, y, first, last, header) for x, y in pairs], ["#111111", "#222222"],
                        linked)


def test_plot_makes_one_dataset_per_y_in_one_undo_step():
    ctx, book, sheet, manager = setup()
    a, b = plot(manager, sheet)
    assert [d.name for d in ctx.datasets()] == ["a", "b"]
    assert (a.x_col_name, a.y_col_name, a.color, b.color) == ("t", "a", "#111111", "#222222")
    assert list(a.x_data) == [0, 1, 2] and list(b.y_data) == [5, 6, 7]
    assert ctx.undo_descriptions == ["シートの範囲からプロット"]
    assert all(manager.state(link) == links.OK for link in book.links)


def test_edits_follow_without_main_undo():
    ctx, book, sheet, manager = setup()
    a, b = plot(manager, sheet)
    before_b, undo, redraws = b.df, list(ctx.undo_descriptions), ctx.redraw_count
    book.run(SetCells(sheet.id, 1, 1, [[99]]))
    assert list(a.y_data) == [10, 99, 12]
    assert b.df is before_b                                      # 関係のない系列は触らない
    assert ctx.undo_descriptions == undo and ctx.redraw_count == redraws + 1
    book.undo()
    assert list(a.y_data) == [10, 11, 12]
    book.run(SetCells(sheet.id, 0, 0, [[5], [6], [7]]))         # X は両方に効く。描き直しは1回
    assert list(b.x_data) == [5, 6, 7] and ctx.redraw_count == redraws + 3


def test_append_extends_a_whole_column_link_only():
    ctx, book, sheet, manager = setup()
    whole, = plot(manager, sheet, (0, 1))
    part, = plot(manager, sheet, (0, 1), 0, 2)
    book.run(SetCells(sheet.id, 3, 0, [[3, 13]]))
    assert len(whole.df) == 4 and len(part.df) == 3


def test_inserted_row_keeps_masked_rows():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1))
    a.masked_row_indices = [1]
    book.run(InsertRows(sheet.id, 1, 1))
    book.run(SetCells(sheet.id, 1, 0, [[0.5, 50]]))
    assert list(a.x_data) == [0, 0.5, 2]


def test_text_in_a_number_column_becomes_a_gap():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1))
    book.run(SetCells(sheet.id, 1, 1, [["abc"]]))
    assert a.df["a"].dtype.kind == "f" and np.isnan(a.df["a"].iloc[1])
    assert manager.lost_cells[a.dataset_id] == 1
    book.run(SetCells(sheet.id, 1, 1, [["N/A"]]))
    assert manager.lost_cells[a.dataset_id] == 0


def test_header_change_renames_column_and_dataset():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1))
    book.run(SetNames(sheet.id, {1: "電流"}))
    assert (a.name, a.y_col_name, list(a.df.columns)) == ("電流", "電流", ["t", "電流"])
    a.name = "自分で付けた名前"
    book.run(SetNames(sheet.id, {1: "x"}))
    assert (a.name, a.y_col_name) == ("自分で付けた名前", "x")


def test_header_row_names_and_deleting_it():
    ctx, book, sheet, manager = setup([["t", "a"], [1, 2], [3, 4]], ())
    a, = plot(manager, sheet, (0, 1), 1, None, 0)
    assert a.name == "a" and list(a.y_data) == [2, 4]
    book.run(SetCells(sheet.id, 0, 1, [["電圧"]]))
    assert a.name == "電圧"
    book.run(DeleteRows(sheet.id, 0, 1))
    assert a.name == "電圧" and list(a.y_data) == [2, 4]


def test_moving_columns_keeps_links_and_deleting_stops_them():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1))
    book.run(MoveColumns(sheet.id, 0, 1, 3))
    book.run(InsertColumns(sheet.id, 0, 1))
    book.run(SetCells(sheet.id, 0, 1, [[77]]))
    assert a.df["a"].iloc[0] == 77
    book.run(DeleteColumns(sheet.id, 1, 1))
    assert manager.state(book.links[0]) == links.BROKEN and a.df["a"].iloc[0] == 77
    book.undo()
    assert manager.state(book.links[0]) == links.OK


def test_removed_dataset_resumes_after_main_undo():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1))
    ctx._datasets.remove(a)
    ctx.fire_datasets_changed()
    assert manager.state(book.links[0]) == links.DORMANT
    book.run(SetCells(sheet.id, 0, 1, [[1000]]))
    ctx._datasets.append(a)
    ctx.fire_datasets_changed()
    assert manager.state(book.links[0]) == links.OK and a.y_data[0] == 1000


def test_removed_sheet_resumes_after_undo():
    ctx, book, sheet, manager = setup()
    plot(manager, sheet, (0, 1))
    book.run(AddSheet(book.create_sheet()))
    book.run(RemoveSheet(sheet.id))
    assert manager.state(book.links[0]) == links.DORMANT
    book.undo()
    assert manager.state(book.links[0]) == links.OK


def conflict(rows=((0, 10, 5), (1, 11, 6), (2, 12, 7)), last=None):
    ctx, book, sheet, manager = setup(rows)
    a, = plot(manager, sheet, (0, 1), 0, last)
    return ctx, book, sheet, manager, a, book.links[0]


def test_edit_in_the_app_pauses_the_link():
    ctx, book, sheet, manager, a, link = conflict()
    a.df.loc[1, "a"] = 500.0                                     # 本体のデータエディタと同じ、その場の書き換え
    ctx.fire_datasets_changed()
    assert manager.conflicts() == [link]
    book.run(SetCells(sheet.id, 0, 1, [[1]]))
    assert a.df["a"].tolist() == [10, 500, 12]                   # 選んでもらうまで、どちらも消さない
    manager.restore_from_sheet(link)
    assert a.df["a"].tolist() == [1, 11, 12] and manager.state(link) == links.OK


def test_app_undo_resolves_the_conflict_and_pushes_pending_edits():
    ctx, book, sheet, manager, a, link = conflict()
    a.df.loc[1, "a"] = 500.0
    ctx.fire_datasets_changed()
    book.run(SetCells(sheet.id, 0, 1, [[1]]))
    a.df.loc[1, "a"] = 11.0
    ctx.fire_datasets_changed()
    assert manager.state(link) == links.OK and a.df["a"].tolist() == [1, 11, 12]


def test_take_changed_values_and_keep_text_cells():
    ctx, book, sheet, manager, a, link = conflict([(0, 10, 5), (1, "abc", 6), (2, 12, 7)])
    a.df.loc[2, "a"] = 500.0
    ctx.fire_datasets_changed()
    assert manager.take_into_sheet(link) is None
    assert [sheet.cell(r, 1) for r in range(3)] == [10, "abc", 500]
    assert manager.state(link) == links.OK
    book.undo()
    assert [sheet.cell(r, 1) for r in range(3)] == [10, "abc", 12] and a.df["a"].iloc[2] == 12


@pytest.mark.parametrize("last", [None, 2])
def test_take_added_and_removed_rows(last):
    ctx, book, sheet, manager, a, link = conflict([(0, 10, 5), (1, 11, None), (2, 12, 7)], last)
    a.df = pd.concat([a.df.drop([0, 1]), pd.DataFrame({"t": [3.0], "a": [13.0]}, index=[3])])
    ctx.fire_datasets_changed()
    assert manager.take_into_sheet(link) is None
    # 行0 はほかの列に値があるので空にするだけ、行1 は行ごと消える
    assert [[sheet.cell(r, c) for c in range(3)] for r in range(3)] == [[None, None, 5], [2, 12, 7], [3, 13, None]]
    assert manager.state(link) == links.OK and a.df["a"].dropna().tolist() == [12, 13]
    book.undo()
    assert [sheet.cell(r, 1) for r in range(3)] == [10, 11, 12] and manager.state(link) == links.OK
    assert a.df["a"].tolist() == [10, 11, 12]


def test_take_renamed_column():
    ctx, book, sheet, manager, a, link = conflict()
    a.rename_column("a", "電流")
    ctx.fire_datasets_changed()
    assert manager.state(link) == links.CONFLICT
    assert manager.take_into_sheet(link) is None
    assert sheet.columns[1].name == "電流" and a.y_col_name == "電流" and list(a.df.columns) == ["t", "電流"]


def test_columns_added_in_the_app_stay_with_their_rows():
    ctx, book, sheet, manager, a, link = conflict()
    a.df = a.df.assign(calc=[1.0, 2.0, 3.0])
    a.y_err_col_name = "calc"
    ctx.fire_datasets_changed()
    assert manager.state(link) == links.OK
    book.run(InsertRows(sheet.id, 1, 1))
    assert a.df["calc"].tolist()[0] == 1 and a.df["calc"].tolist()[2:] == [2, 3] and np.isnan(a.df["calc"].iloc[1])


def test_stale_results_are_reported():
    ctx, book, sheet, manager, a, link = conflict()
    fit = Dataset(name="fit", df=a.df.copy(), x_col_name="t", y_col_name="a",
                  provenance={"source_dataset_ids": [a.dataset_id]})
    ctx.add_dataset(fit)
    assert manager.stale_results() == []
    book.run(SetCells(sheet.id, 0, 1, [[1]]))
    assert manager.stale_results() == [(a, 1)]
    manager.dismiss_stale()
    assert manager.stale_results() == []


def test_unlinked_plot_and_unlink():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (0, 1), linked=False)
    assert book.links == []
    b, = plot(manager, sheet, (0, 1))
    manager.unlink(book.links[0])
    book.run(SetCells(sheet.id, 0, 1, [[1]]))
    assert a.y_data[0] == b.y_data[0] == 10


def test_one_column_uses_row_numbers():
    ctx, book, sheet, manager = setup()
    a, = plot(manager, sheet, (1,))
    assert a.x_col_name == frames.ROW_NUMBER_NAME and list(a.x_data) == [1, 2, 3]


def test_xyxy_pairs():
    assert frames.pair_columns([0, 1, 2, 3], ["x", "y", "x", "y"]) == [(0, 1), (2, 3)]
    assert frames.pair_columns([0, 1, 2], ["y", "x", "y"]) == [(1, 0), (1, 2)]
    assert frames.pair_columns([0, 1], ["y", "-"]) == [(None, 0)]


def test_duplicate_names_and_dates():
    ctx, book, sheet, manager = setup([[1, 2]], ("a", "a"))
    a, = plot(manager, sheet, (0, 1))
    assert (a.x_col_name, a.y_col_name) == ("a", "a (2)") and manager.state(book.links[0]) == links.OK
    import datetime as dt
    series, lost = frames.to_series([dt.datetime(2026, 1, 1), None, "x"])
    assert series.dtype.kind == "M" and lost == 1


def test_guess_header():
    _ctx, _book, sheet, _manager = setup([["t", "a"], [1, 2]], ())
    assert frames.guess_header(sheet, [0, 1], 0, 99)
    assert not frames.guess_header(sheet, [0, 1], 1, 99)


def open_dataset(ds, ctx):
    ctx, book, _sheet, manager = setup(ctx=ctx)
    sheet = book.create_sheet("ds", [[None if v != v else v for v in row] for row in ds.df.astype(object).values.tolist()],
                              list(ds.df.columns), ds.df.index.tolist())
    book.run(AddSheet(sheet))
    return book, sheet, manager


def test_open_a_dataset_linked():
    ds = Dataset(name="s", df=pd.DataFrame({"x": [1, 2, 3], "y": [1.0, np.nan, 3.0], "memo": ["p", 5, None]}, index=[0, 2, 5]),
                 x_col_name="x", y_col_name="y", masked_row_indices=[2], point_label_col_name="memo")
    book, sheet, manager = open_dataset(ds, FakePluginContext(datasets=[ds]))
    assert manager.can_link_dataset(ds) and manager.link_opened_dataset(ds, sheet)
    book.run(SetCells(sheet.id, 2, 1, [[30]]))
    assert ds.df["y"].iloc[2] == 30 and list(ds.x_data) == [1, 3] and ds.df["memo"].iloc[1] == 5
    assert ds.name == "s"
    book.run(SetNames(sheet.id, {1: "z"}))
    assert ds.y_col_name == "z" and ds.name == "s"


def test_reopened_project_detects_edits_made_without_the_sheet():
    ctx, book, sheet, manager, a, link = conflict()
    data = storage.to_data(book)
    assert links.LinkManager(ctx, storage.from_data(data)).conflicts() == []
    a.df.loc[1, "a"] = 500.0
    assert len(links.LinkManager(ctx, storage.from_data(data)).conflicts()) == 1


def plot_merged(manager, sheet, cols=(0, 1, 2), roles=("x", "y", "y")):
    return manager.plot([frames.make_merged_link(sheet, list(cols), list(roles), 0, None, None)], ["#111111"])


def test_merged_dataset_holds_every_column():
    ctx, book, sheet, manager = setup()
    ds, = plot_merged(manager, sheet)
    assert (ds.name, ds.x_col_name, ds.y_col_name) == ("data", "t", "a")
    assert list(ds.df.columns) == ["t", "a", "b"] and ctx.undo_descriptions == ["シートの範囲からプロット"]
    ctx.set_dataset_properties(ds, {"y_col_name": "b"})          # 本体で描く列を切り替えても、連動は続く
    assert manager.state(book.links[0]) == links.OK
    book.run(SetCells(sheet.id, 1, 1, [[99, 66]]))
    assert list(ds.y_data) == [5, 66, 7] and list(ds.df["a"]) == [10, 99, 12]
    book.run(SetNames(sheet.id, {2: "B"}))
    assert (ds.name, ds.y_col_name) == ("data", "B")              # データセットの名前は見出しに合わせて変えない
    reopened = storage.from_data(storage.to_data(book))
    again = links.LinkManager(ctx, reopened)
    assert again.state(reopened.links[0]) == links.OK


@pytest.mark.parametrize("cols,roles,expected", [
    ((0, 1, 2), ("y", "y", "y"), ["行番号", "t", "a", "b"]),
    ((0, 1, 2), ("x", "y", "x"), ["t", "a", "b"]),
    ((0, 1, 2), ("y", "x", "y"), ["a", "t", "b"]),
    ((0, 1, 2), ("x", "-", "y"), ["t", "b"]),
])
def test_merged_columns(cols, roles, expected):
    _ctx, _book, sheet, _manager = setup()
    assert [c.name for c in frames.make_merged_link(sheet, cols, roles, 0, None, None).columns] == expected
    assert frames.make_merged_link(sheet, cols, ("x", "-", "x"), 0, None, None) is None


def test_merged_dataset_draws_the_first_column_with_values():
    ctx, _book, sheet, manager = setup(rows=((0, "", 5), (1, None, 6)))
    sheet.columns[1].cells[0] = None
    ds, = plot_merged(manager, sheet)
    assert ds.y_col_name == "b"


@pytest.mark.parametrize("take", [True, False])
def test_merged_conflict_with_a_renamed_column(take):
    ctx, book, sheet, manager = setup()
    ds, = plot_merged(manager, sheet)
    ds.df = ds.df.rename(columns={"a": "改名"})
    ds.y_col_name = "改名"
    ds.df.iloc[0, 2] = 50
    ctx.fire_datasets_changed()
    link, = book.links
    assert manager.state(link) == links.CONFLICT
    if take:
        assert manager.take_into_sheet(link) is None
        assert sheet.cell(0, 2) == 50 and sheet.column_name(1) == "改名" and ds.y_col_name == "改名"
    else:
        manager.restore_from_sheet(link)
        assert list(ds.df.columns) == ["t", "a", "b"] and ds.y_col_name == "a" and list(ds.df["b"]) == [5, 6, 7]
    assert manager.state(link) == links.OK
