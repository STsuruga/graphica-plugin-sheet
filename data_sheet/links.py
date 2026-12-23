"""シートの範囲と本体のデータセットの連動。

シートを直すと ds.df を差し替えて ctx.redraw() を呼ぶ(本体の Undo は増えない)。
最後に渡した値の写しを持っておき、本体側で値が変えられていたら連動を止めて、利用者に選んでもらう。
"""
import logging

import pandas as pd
from graphica.plugin import Dataset

from .frames import build_frame, different_rows, raw_series, title_of, to_series
from .values import from_foreign
from .workbook import DeleteRows, Group, InsertRows, Link, LinkColumn, SetCells, SetNames

logger = logging.getLogger(__name__)

OK = "ok"
CONFLICT = "conflict"      # 本体側で値が変えられた。選んでもらうまで止める
DORMANT = "dormant"        # データセットかシートが今は無い。戻れば再開する
BROKEN = "broken"          # X か Y の列か行がシートから消えた

_COLUMN_FIELDS = ("x_col_name", "y_col_name", "x_err_col_name", "y_err_col_name", "z_col_name",
                  "point_label_col_name")


class LinkManager:
    """
    Args:
        ctx: 本体の窓口。
        book: Workbook。
        on_state: 状態が変わったら呼ばれる(引数なし)。
        defer: 本体の通知の中で描き直さないよう、あとで実行するための関数。既定はその場で実行。
    """

    def __init__(self, ctx, book, on_state=None, defer=None):
        self.ctx = ctx
        self.book = book
        self.on_state = on_state or (lambda: None)
        self.defer = defer or (lambda function: function())
        self.states = {}
        self.lost_cells = {}       # dataset_id → 欠損として描いているセルの数
        self.stale = set()         # シートを直したあと、古い値から作った結果が残っているデータセットの id
        self._snapshots = {}
        self._busy = False
        self.start()

    # 状態

    def start(self):
        """プロジェクトを開いた直後: 今の値を、最後に渡した値とみなせるか確かめる。"""
        self.states, self._snapshots, self.lost_cells, self.stale = {}, {}, {}, set()
        for link in self.book.links:
            sheet = self.book.sheet(link.sheet_id)
            if sheet is not None:
                frame = build_frame(sheet, link)
                self._snapshots[link.dataset_id] = self._snapshot(link, frame)
                self.lost_cells[link.dataset_id] = frame.lost
        self.reconcile()

    def dataset(self, link):
        return next((ds for ds in self.ctx.datasets() if ds.dataset_id == link.dataset_id), None)

    def state(self, link):
        return self.states.get(link.dataset_id, DORMANT)

    def conflicts(self):
        return [link for link in self.book.links if self.state(link) == CONFLICT]

    def reconcile(self):
        """本体の変化(追加・削除・変更・描き直し)のあとに呼ぶ。描き直しのたびに来るので、比べるだけにする。"""
        if self._busy or not self.book.links:
            return
        datasets = {ds.dataset_id: ds for ds in self.ctx.datasets()}
        before = dict(self.states)
        revived = []
        for link in self.book.links:
            ds = datasets.get(link.dataset_id)
            state = self._current_state(link, ds)
            if state == OK and before.get(link.dataset_id) in (DORMANT, CONFLICT):
                revived.append(link)
            self.states[link.dataset_id] = state
        if revived:
            # 止まっている間に直した値を反映する
            self.defer(lambda: self.push(revived))
        if self.states != before:
            self.on_state()

    def _current_state(self, link, ds):
        sheet = self.book.sheet(link.sheet_id)
        if ds is None or sheet is None:
            return DORMANT
        if not self._matches_snapshot(link, ds):
            return CONFLICT
        gone = [c for c in link.columns
                if c.column_id is not None and c.name in (ds.x_col_name, ds.y_col_name)
                and sheet.column_index(c.column_id) is None]
        return BROKEN if gone or link.is_empty else OK

    def _snapshot(self, link, frame):
        """{df の列名: 値の写し} と index。シートから消えた列は比べない。"""
        columns = {c.name: frame.df[name].copy() for c, name in zip(link.columns, frame.names) if name in frame.df}
        return frame.df.index, columns

    def _matches_snapshot(self, link, ds):
        snapshot = self._snapshots.get(link.dataset_id)
        if snapshot is None:
            return True
        index, columns = snapshot
        if len(ds.df) != len(index) or not (ds.df.index.to_numpy() == index.to_numpy()).all():
            return False
        return all(name in ds.df.columns and not different_rows(ds.df[name], values).any()
                   for name, values in columns.items())

    # シート → 本体

    def sheet_changed(self, changes):
        """シートの変更をグラフに反映する。関係するつながりだけを作り直し、描き直しは1回にまとめる。"""
        changes = [change for change in changes if change.kind != "styles"]  # 書式はグラフに関係しない
        affected = [link for link in self.book.links if any(self._touches(link, change) for change in changes)]
        if not affected:
            return
        for change in changes:
            if change.moved:
                self._move_masks(affected, change)
        for link in affected:
            if self.state(link) != CONFLICT:
                self.states[link.dataset_id] = self._current_state(link, self.dataset(link))
        self.push([link for link in affected if self.state(link) == OK])
        self.on_state()

    def _move_masks(self, links, change):
        """並べ替えで中身だけが動いたとき、本体で除外した点が同じデータに付いていくようにする。"""
        for link in links:
            ds, sheet = self.dataset(link), self.book.sheet(link.sheet_id)
            if ds is None or change.sheet_id != link.sheet_id or not ds.masked_row_indices or self.state(link) != OK:
                continue
            cols = [sheet.column_index(c.column_id) for c in link.columns if c.column_id is not None]
            if all(col is not None and change.cols[0] <= col <= change.cols[1] for col in cols):
                ds.masked_row_indices = [change.moved.get(label, label) for label in ds.masked_row_indices]

    def _touches(self, link, change):
        if change.sheet_id != link.sheet_id:
            return False
        if change.kind in ("sheets", "rows", "columns", "filter"):
            return True
        sheet = self.book.sheet(link.sheet_id)
        if sheet is None:
            return True
        cols = {sheet.column_index(c.column_id) for c in link.columns if c.column_id is not None}
        if not any(change.cols[0] <= col <= change.cols[1] for col in cols if col is not None):
            return False
        if change.kind == "names":
            return True
        first, last = change.rows
        if link.header_row is not None and first <= link.header_row <= last:
            return True
        return last >= link.first_row and (link.last_row is None or first <= link.last_row)

    def push(self, links):
        """シートの値を ds.df に入れて、1回だけ描き直す。"""
        changed, renamed = [], []
        for link in links:
            ds, sheet = self.dataset(link), self.book.sheet(link.sheet_id)
            if ds is None or sheet is None:
                continue
            frame = build_frame(sheet, link)
            if self._apply(link, ds, frame):
                changed.append(ds)
            name = self._dataset_title(sheet, link, ds)
            if name != link.dataset_name:
                if ds.name == link.dataset_name:
                    renamed.append((ds, name))
                link.dataset_name = name
                self.book.revision += 1
        if not changed and not renamed:
            return
        self._busy = True
        try:
            # 名前は本体の一覧とプロパティ欄にも出るので、本体の窓口で変える(本体の Undo に入る)
            for ds, name in renamed:
                self.ctx.set_dataset_properties(ds, {"name": name}, "シートの見出しの変更")
            if {id(ds) for ds in changed} - {id(ds) for ds, _name in renamed}:
                self.ctx.redraw()
        finally:
            self._busy = False
        self.stale |= {ds.dataset_id for ds in changed if self.derived_from(ds)}

    def _dataset_title(self, sheet, link, ds):
        """名前を合わせる相手は Y の列。こちらで名付けていないもの(本体のデータセットを開いた)は変えない。"""
        if not link.dataset_name:
            return ""
        column = next((c for c in link.columns if c.name == ds.y_col_name), None)
        return link.dataset_name if column is None else title_of(sheet, column, link.header_row)

    def _apply(self, link, ds, frame):
        """ds.df を差し替える。値も列名も変わらなければ何もしない(False)。"""
        self.lost_cells[link.dataset_id] = frame.lost
        if self._equals_snapshot(link, frame):
            return False
        old_df = ds.df
        linked = {c.name: name for c, name in zip(link.columns, frame.names) if name in frame.df}
        # シートに無い列(本体で足した計算列や、シートから消した列)は、行の id で合わせて残す
        carried = {}
        taken = set(frame.df.columns)
        for column in old_df.columns:
            if column not in linked:
                name, number = column, 2
                while name in taken:
                    name, number = f"{column} ({number})", number + 1
                taken.add(name)
                carried[column] = name
        new_df = frame.df.copy()
        aside, link.aside = link.aside, {}
        away = [i for i in self.book.sheet(link.sheet_id).row_ids if i in self.book.sheet(link.sheet_id).hidden]
        for column, name in carried.items():
            source = old_df[column]
            if source.index.is_unique:
                source = _joined(source, aside.get(str(column)))
                new_df[name] = source.reindex(new_df.index)
                kept = source.reindex([i for i in away if i in source.index]).dropna()
                if len(kept):
                    link.aside[str(name)] = {int(i): from_foreign(v) for i, v in kept.items()}
            else:
                new_df[name] = None
        renames = {**linked, **carried}
        order = [renames[c] for c in old_df.columns if c in renames]
        new_df = new_df[order + [c for c in new_df.columns if c not in order]]

        ds.df = new_df
        self.book.revision += 1  # つながりが覚えている列名が変わることがある
        for field in _COLUMN_FIELDS:
            old = getattr(ds, field)
            if old in renames and renames[old] != old:
                setattr(ds, field, renames[old])
        for column, name in zip(link.columns, frame.names):
            if name in frame.df:
                column.name = name
        self._remember_titles(link)
        self._snapshots[link.dataset_id] = self._snapshot(link, frame)
        self.states[link.dataset_id] = OK
        return True

    def _equals_snapshot(self, link, frame):
        if link.dataset_id not in self._snapshots:
            return False
        index, columns = self._snapshots[link.dataset_id]
        present = [(c.name, name) for c, name in zip(link.columns, frame.names) if name in frame.df]
        if any(old != new for old, new in present) or {new for _old, new in present} != set(columns):
            return False
        if len(index) != len(frame.df) or not (index.to_numpy() == frame.df.index.to_numpy()).all():
            return False
        return not any(different_rows(values, frame.df[name]).any() for name, values in columns.items())

    def _remember_titles(self, link):
        """見出しの行が消えても名前が変わらないよう、分かっているうちに控える。"""
        sheet = self.book.sheet(link.sheet_id)
        for column in link.columns:
            if column.column_id is None or link.header_row is None:
                continue
            index = sheet.column_index(column.column_id)
            text = sheet.cell(link.header_row, index) if index is not None else None
            if text is not None:
                column.title = str(text).strip()

    def derived_from(self, ds):
        """ds の値から作った、本体のデータセット(フィットの曲線・加工の結果など)。"""
        return [other for other in self.ctx.datasets()
                if ds.dataset_id in ((other.provenance or {}).get("source_dataset_ids") or [])]

    def stale_results(self):
        """[(元のデータセット, 古い値から作った結果の数)]。"""
        result = []
        for ds in self.ctx.datasets():
            if ds.dataset_id in self.stale:
                count = len(self.derived_from(ds))
                if count:
                    result.append((ds, count))
        return result

    def dismiss_stale(self):
        self.stale.clear()
        self.on_state()

    # つながりを作る・切る

    def plot(self, links, colors, linked=True, description="シートの範囲からプロット"):
        """つながりごとに1つ、データセットを本体に足す。描ける値が無いものは飛ばす。足したデータセットを返す。

        つながりの1列目が X、2列目から後で値のある最初の列が Y。3列以上(まとめたもの)はシートの名前を付け、
        dataset_name は空のままにする(Y の見出しに合わせて名前を変えない)。
        """
        prepared = []
        for number, link in enumerate(links):
            sheet = self.book.sheet(link.sheet_id)
            frame = build_frame(sheet, link)
            x_name, merged = frame.names[0], len(link.columns) > 2
            y_name = next((name for name in frame.names[1:] if not frame.df[name].isna().all()), None)
            if y_name is None or frame.df[x_name].isna().all():
                continue
            ds = Dataset(name=sheet.name if merged else title_of(sheet, link.columns[1], link.header_row),
                         df=frame.df.copy(),
                         x_col_name=x_name, y_col_name=y_name)
            if colors:
                ds.color = colors[number % len(colors)]
            prepared.append((link, ds, frame))
        if not prepared:
            return []
        self._busy = True
        try:
            with self.ctx.undo_group(description):
                for link, ds, frame in prepared:
                    if linked:
                        link.dataset_id = ds.dataset_id
                        link.dataset_name = "" if len(link.columns) > 2 else ds.name
                        self._register(link, frame)
                    self.ctx.add_dataset(ds)
        finally:
            self._busy = False
        self.on_state()
        return [ds for _link, ds, _frame in prepared]

    def _register(self, link, frame):
        for column, name in zip(link.columns, frame.names):
            column.name = name
        self.book.add_link(link)
        self._snapshots[link.dataset_id] = self._snapshot(link, frame)
        self.lost_cells[link.dataset_id] = frame.lost
        self.states[link.dataset_id] = OK

    @staticmethod
    def can_link_dataset(ds):
        """行を id で、列を名前で指せる表だけつなげる。"""
        index = ds.df.index
        return (ds.data_kind == "1d" and len(ds.df.columns) > 0 and ds.df.columns.is_unique
                and index.is_unique and index.dtype.kind in "iu" and (len(index) == 0 or index.min() >= 0))

    def link_opened_dataset(self, ds, sheet):
        """本体のデータセットをそのまま写したシート(列の並びは ds.df と同じ)をつなぐ。

        写した値が元と食い違うとき(型の都合など)は、つながずに False を返す。
        """
        plotted = {getattr(ds, field) for field in _COLUMN_FIELDS if field != "point_label_col_name"}
        columns = [LinkColumn(c.id, name, raw=name not in plotted) for c, name in zip(sheet.columns, ds.df.columns)]
        link = Link(ds.dataset_id, sheet.id, columns)
        if sheet.used_rows() != len(ds.df):
            link.last_row = len(ds.df) - 1  # 末尾の欠損の行も範囲に含める
        self._register(link, build_frame(sheet, link))
        if self._current_state(link, ds) != OK:
            self.unlink(link)
            return False
        self.on_state()
        return True

    def unlink(self, link):
        self.book.remove_link(link)
        for table in (self._snapshots, self.states, self.lost_cells):
            table.pop(link.dataset_id, None)
        self.stale.discard(link.dataset_id)
        self.on_state()

    # 本体側で変えられたとき

    def restore_from_sheet(self, link):
        """シートの値に戻す。"""
        ds, sheet = self.dataset(link), self.book.sheet(link.sheet_id)
        if ds is None or sheet is None:
            return
        self._snapshots.pop(link.dataset_id, None)
        # 本体で列名が変えられていたら、列名と描いている列を戻す
        names = [c.name for c in link.columns]
        sources = self._source_columns(link, ds.df)
        if sources is not None and sources != names:
            back = dict(zip(sources, names))
            ds.df = ds.df.rename(columns=back)
            for field in _COLUMN_FIELDS:
                if getattr(ds, field) in back:
                    setattr(ds, field, back[getattr(ds, field)])
        for field, column in zip(_COLUMN_FIELDS, link.columns):
            if len(link.columns) == 2 and getattr(ds, field) not in names:
                setattr(ds, field, column.name)
        self.states[link.dataset_id] = OK
        self.push([link])
        self.reconcile()
        self.on_state()

    def take_into_sheet(self, link):
        """本体で変えられた値を、シートの1回の操作として取り込む。できない形なら理由の文を返す。"""
        ds, sheet = self.dataset(link), self.book.sheet(link.sheet_id)
        if ds is None or sheet is None:
            return "データセットかシートがありません。"
        df = ds.df
        if not df.index.is_unique or df.index.dtype.kind not in "iu":
            return "グラフ側の表の行の番号が変わっているため、グラフの値は使えません。"
        sources = self._source_columns(link, df)
        if sources is None:
            return "グラフ側の表の列の構成が変わっているため、グラフの値は使えません。"
        commands = self._take_commands(link, sheet, df, sources, *self._snapshots[link.dataset_id])
        for column, source in zip(link.columns, sources):
            column.name = source
        # 取り込んだ値を、最後に渡した値とみなす(このあとの push が、行の id と型をシートに合わせる)
        self.states[link.dataset_id] = OK
        self._snapshots.pop(link.dataset_id, None)
        if commands:
            self.book.run(Group(commands, "グラフの値を使う"))
        self.push([link])
        self.reconcile()
        self.on_state()
        return None

    @staticmethod
    def _source_columns(link, df):
        """link.columns に対応する df の列名。名前が変わっていて列の数が同じなら、位置で対応させる。"""
        names = [c.name for c in link.columns]
        if all(name in df.columns for name in names):
            return names
        if len(df.columns) == len(names):
            return list(df.columns)
        return None

    @staticmethod
    def _take_commands(link, sheet, df, sources, index, snapshot):
        """本体で変えられた所だけを書き換える。数値の列に残っている文字(グラフでは欠損)は消さない。"""
        position = {row_id: i for i, row_id in enumerate(sheet.row_ids)}
        known, present = set(index), set(df.index)
        kept = [label for label in index if label in present and label in position]
        removed = {position[label] for label in index if label not in present and label in position}
        added = [label for label in df.index if label not in known]
        columns = []   # (列の番号, 元の列名, 本体での列名, つながりの列)
        for column, source in zip(link.columns, sources):
            col = sheet.column_index(column.column_id) if column.column_id is not None else None
            if col is not None:
                columns.append((col, column.name, source, column))
        linked = {col for col, *_rest in columns}
        # ほかの列に値がある行は、行ごと消さずにつながりの列だけを空にする
        blanked = {row for row in removed
                   if any(c.cells[row] is not None for i, c in enumerate(sheet.columns) if i not in linked)}
        commands = []
        renames = {col: source for col, name, source, _column in columns if name != source}
        if renames:
            commands.append(SetNames(sheet.id, renames))
        for col, name, source, column in columns:
            edits = {row: None for row in blanked}
            if name in snapshot and kept:
                values = [from_foreign(v) for v in df[source].loc[kept]]
                plain = raw_series(values) if column.raw else to_series(values)[0]
                changed = different_rows(snapshot[name].loc[kept], plain)
                edits.update({position[label]: v for label, v, differs in zip(kept, values, changed) if differs})
            if edits:
                first, last = min(edits), max(edits)
                commands.append(SetCells(sheet.id, first, col,
                                         [[edits[row] if row in edits else sheet.content(row, col)] for row in range(first, last + 1)]))
        if added:
            end = max((position[label] for label in index if label in position), default=link.first_row - 1) + 1
            below = [sheet.cell(row, col) for col in linked for row in range(end, end + len(added))]
            if any(value is not None for value in below):
                commands.append(InsertRows(sheet.id, end, len(added)))
            if link.last_row is not None:
                commands.append(_ExtendLink(link, len(added)))
            for col, _name, source, _column in columns:
                commands.append(SetCells(sheet.id, end, col, [[from_foreign(v)] for v in df[source].loc[added]]))
        # 後ろから消すと、残りの番号がずれない
        for row in sorted(removed - blanked, reverse=True):
            commands.append(DeleteRows(sheet.id, row, 1))
        return commands


def _joined(source, values):
    """source に、よけておいた行の値 {行の id: 値} を足した列。"""
    values = {i: v for i, v in (values or {}).items() if i not in source.index}
    if not values:
        return source
    extra = pd.Series(list(values.values()), index=list(values))
    if source.dtype.kind in "fiub":
        try:
            extra = extra.astype(source.dtype)  # 無限大は文字で控えているので、ここで数値に戻る
        except ValueError:
            pass
    return pd.concat([source, extra]) if len(source) else extra


class _ExtendLink:
    """範囲のすぐ下に足した行を、つながりに含める。"""
    text = ""

    def __init__(self, link, count):
        self.link, self.count = link, count

    def do(self, book):
        self.link.last_row += self.count
        return []

    def undo(self, book):
        self.link.last_row -= self.count
        return []
