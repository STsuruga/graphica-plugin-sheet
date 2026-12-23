import datetime as dt
import json
import random

import pytest

from data_sheet import storage
from data_sheet.workbook import (
    AddSheet, DeleteColumns, DeleteRows, Group, InsertColumns, InsertRows, Link, LinkColumn, MoveColumns, MoveSheet,
    RemoveSheet, RenameSheet, SetCells, SetNames, Workbook,
)


def make_book(rows=((1, 10), (2, 20), (3, 30)), names=()):
    book = Workbook()
    sheet = book.create_sheet("data", rows, names)
    book.sheets = [sheet]
    book.active_id = sheet.id
    return book, sheet


def values(sheet):
    return [[c.cells[r] for c in sheet.columns] for r in range(sheet.used_rows())]


def test_set_cells_grows_and_undoes():
    book, sheet = make_book()
    book.run(SetCells(sheet.id, 3, 2, [["x"]]))
    assert values(sheet)[3] == [None, None, "x"]
    book.undo()
    assert values(sheet) == [[1, 10], [2, 20], [3, 30]] or values(sheet) == [[1, 10, None], [2, 20, None], [3, 30, None]]
    book.redo()
    assert sheet.cell(3, 2) == "x"


def test_row_ids_survive_insert_and_redo():
    book, sheet = make_book()
    book.run(InsertRows(sheet.id, 1, 2))
    assert sheet.row_ids == [0, 3, 4, 1, 2]
    book.undo()
    assert sheet.row_ids == [0, 1, 2]
    book.redo()
    assert sheet.row_ids == [0, 3, 4, 1, 2]
    assert [sheet.cell(r, 0) for r in range(5)] == [1, None, None, 2, 3]


def test_delete_rows_and_undo_after_columns_were_added():
    book, sheet = make_book()
    book.run(DeleteRows(sheet.id, 0, 2))
    assert sheet.row_ids == [2]
    book.run(SetCells(sheet.id, 0, 4, [[9]]))
    book.undo()
    book.undo()
    assert [sheet.cell(r, 1) for r in range(3)] == [10, 20, 30]
    assert all(len(c.cells) == 3 for c in sheet.columns)


def link(sheet, first=0, last=None, header=None):
    return Link("ds", sheet.id, [LinkColumn(0, "a"), LinkColumn(1, "b")], first, last, header)


@pytest.mark.parametrize("state,at,expected", [
    ((1, 5, 0), 0, (3, 7, 2)), ((1, 5, 0), 1, (3, 7, 0)), ((1, 5, 0), 3, (1, 7, 0)), ((1, 5, 0), 6, (1, 5, 0)),
    ((0, None, None), 0, (0, None, None)), ((1, None, 0), 0, (3, None, 2)), ((1, None, 0), 1, (1, None, 0)),
])
def test_link_range_follows_insert_and_undo(state, at, expected):
    book, sheet = make_book([[i, i] for i in range(10)])
    item = link(sheet, *state)
    book.add_link(item)
    book.run(InsertRows(sheet.id, at, 2))
    assert item.row_state() == expected
    book.undo()
    assert item.row_state() == state


@pytest.mark.parametrize("state,at,count,expected", [
    ((1, 5, 0), 0, 1, (0, 4, None)), ((1, 5, 0), 2, 2, (1, 3, 0)), ((1, 5, 0), 4, 5, (1, 3, 0)),
    ((3, 5, 2), 1, 3, (1, 2, None)), ((1, 5, 0), 1, 5, (1, 0, 0)), ((3, None, 0), 1, 1, (2, None, 0)),
])
def test_link_range_follows_delete_and_undo(state, at, count, expected):
    book, sheet = make_book([[i, i] for i in range(10)])
    item = link(sheet, *state)
    book.add_link(item)
    book.run(DeleteRows(sheet.id, at, count))
    assert item.row_state() == expected
    assert item.is_empty == (expected == (1, 0, 0))
    book.undo()
    assert item.row_state() == state


def test_columns_move_insert_delete():
    book, sheet = make_book([[1, 2, 3, 4]], ["a", "b", "c", "d"])

    def names():
        return "".join(c.name or "_" for c in sheet.columns)

    book.run(MoveColumns(sheet.id, 0, 2, 4))
    assert names() == "cdab" and sheet.column_index(0) == 2
    book.undo()
    assert names() == "abcd"
    book.run(MoveColumns(sheet.id, 2, 2, 1))
    assert names() == "acdb"
    book.undo()
    book.run(InsertColumns(sheet.id, 1, 2))
    assert names() == "a__bcd"
    book.run(DeleteColumns(sheet.id, 0, 4))
    assert names() == "cd"
    book.undo()
    book.undo()
    assert names() == "abcd" and values(sheet) == [[1, 2, 3, 4]]


def test_sheets():
    book, sheet = make_book()
    other = book.create_sheet("data")
    assert other.name == "data (2)"
    book.run(AddSheet(other))
    assert book.active is other
    book.run(RenameSheet(other.id, "a/b"))
    assert other.name == "a_b"
    book.run(MoveSheet(other.id, 0))
    assert book.sheets == [other, sheet]
    book.run(RemoveSheet(other.id))
    assert book.active is sheet
    for _ in range(4):
        book.undo()
    assert book.sheets == [sheet] and book.active is sheet


def test_random_operations_undo_to_the_start():
    rng = random.Random(1)
    book, sheet = make_book([[i, i * 2, i * 3] for i in range(12)], ["a", "b", "c"])
    item = link(sheet, 2, 8, 1)
    book.add_link(item)
    start = storage.to_data(book)["sheets"][0]["columns"], sheet.row_ids[:], item.row_state()
    for _ in range(150):
        r, c, n = rng.randrange(10), rng.randrange(3), rng.randrange(1, 4)
        book.run(rng.choice([
            lambda: SetCells(sheet.id, r, c, [[rng.random()] * n]), lambda: InsertRows(sheet.id, r, n),
            lambda: DeleteRows(sheet.id, r, n), lambda: InsertColumns(sheet.id, c, n), lambda: DeleteColumns(sheet.id, c, 1),
            lambda: MoveColumns(sheet.id, c, 1, rng.randrange(4)), lambda: SetNames(sheet.id, {c: "n"}),
            lambda: Group([InsertRows(sheet.id, r, 1), SetCells(sheet.id, r, c, [[5]])], "g"),
        ])())
        assert all(len(col.cells) == sheet.row_count for col in sheet.columns)
        assert len(set(sheet.row_ids)) == sheet.row_count
    done = storage.to_data(book)
    while book.undo():
        pass
    columns = [c for c in storage.to_data(book)["sheets"][0]["columns"] if c["cells"] or c["name"]]
    assert (columns, sheet.row_ids[:12], item.row_state()) == start
    while book.redo():
        pass
    assert storage.to_data(book) == done


def test_storage_round_trip():
    book, sheet = make_book([[1, "x"], [None, dt.datetime(2026, 1, 2, 3)], [2.5, True]], ["a", ""])
    book.add_link(link(sheet, 1, None, 0))
    book.run(InsertRows(sheet.id, 1, 1))
    data = json.loads(json.dumps(storage.to_data(book)))
    again = storage.from_data(data)
    assert storage.to_data(again) == storage.to_data(book)
    assert again.sheets[0].cell(2, 1) == dt.datetime(2026, 1, 2, 3)
    assert again.create_sheet().id != again.sheets[0].id


def test_blank_book_stores_nothing():
    assert storage.to_data(Workbook()) is None
    assert storage.from_data(None).is_blank()


@pytest.mark.parametrize("data", [{"format": 99}, {"format": 1}, [], {"format": 1, "sheets": [{}], "links": []}])
def test_unreadable_data_is_refused(data):
    with pytest.raises(storage.StorageError):
        storage.from_data(data)


def test_restored_columns_are_as_long_as_the_sheet():
    """列を消したあとに行が増えていても、元に戻した列の長さがそろう。"""
    book = Workbook()
    sheet = book.active
    book.run(SetCells(sheet.id, 0, 0, [[1, 2]]))
    book.run(DeleteColumns(sheet.id, 0, 1))
    grown = sheet.row_count + 5
    book.run(SetCells(sheet.id, grown - 1, 0, [[9]]))
    book.undo()
    book.undo()
    assert {len(column.cells) for column in sheet.columns} == {grown}


def test_deleting_scattered_rows_is_the_same_as_one_by_one():
    """まとめて消しても、1行ずつ下から消すのと同じ(値・参照・連動の範囲・フィルター)。元に戻すと全部戻る。"""
    import random

    from data_sheet import storage
    from data_sheet.filters import Filter
    from data_sheet.workbook import Link, LinkColumn
    rng = random.Random(3)

    def build(seed):
        r = random.Random(seed)
        book = Workbook()
        sheet = book.active
        book.run(SetCells(sheet.id, 0, 0, [[i, i * 10] for i in range(12)]))
        for row in range(12):
            a, b = r.randrange(12), r.randrange(12)
            text = r.choice([f"=A{a + 1}", f"=$A${a + 1}+1", f"=SUM(A{min(a, b) + 1}:A{max(a, b) + 1})", "=SUM(A:A)"])
            book.run(SetCells(sheet.id, row, 2, [[book.read_formula(text, row, 2)]]))
        a, b = sorted((r.randrange(12), r.randrange(12)))
        book.links.append(Link("d", sheet.id, [LinkColumn(0, "A")], a, r.choice([None, b]), r.choice([None, 0, a])))
        sheet.filter = Filter(a, r.choice([None, b]), (0, 1))
        return book, sheet

    def look(book, sheet):
        return [[sheet.cell(r, c) for c in range(3)] for r in range(sheet.row_count)], sheet.row_ids[:], sheet.filter, \
            [book.text_of(f, r, 2) if (f := sheet.formula(r, 2)) else None for r in range(sheet.row_count)], \
            book.links[0].row_state(), json_of(book)

    def json_of(book):
        data = storage.to_data(book)
        return {**data, "sheets": [{k: v for k, v in s.items() if k != "next_row"} for s in data["sheets"]]}

    for seed in range(150):
        rows = sorted(rng.sample(range(12), rng.randrange(1, 12)))
        runs = []
        for row in rows:
            runs = runs[:-1] + [(runs[-1][0], runs[-1][1] + 1)] if runs and sum(runs[-1]) == row else [*runs, (row, 1)]
        (one, sheet1), (many, sheet2) = build(seed), build(seed)
        before = look(many, sheet2)
        for row in reversed(rows):
            one.run(DeleteRows(sheet1.id, row, 1))
        many.run(DeleteRows(sheet2.id, runs=runs))
        assert look(many, sheet2) == look(one, sheet1), (seed, rows)
        many.undo()
        assert look(many, sheet2) == before, (seed, rows)
