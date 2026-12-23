# CLAUDE.md

Graphica(https://github.com/STsuruga/Graphica)用プラグイン P-116 データシートのリポジトリ。

## 最初に読むもの
- 開発ハブ(Artifact): https://claude.ai/artifact/GZ3LTLJjbxj1LQsAhZFg2o (共通ルール・この項目の仕様と状態)
- 本体の CLAUDE.md「Plugin API」節と docs/plugin_development.md

## 作業の範囲とルール
- このリポジトリ専用。Graphica 本体とほかのプラグインは変更しない。足りない拡張点は、ユーザーの了承を得て本体の Issue とハブの note に書く。
- 本体から import するのは graphica.plugin / graphica.plugin.testing と、画面では graphica.plugin.ui だけ。操作は ctx を通す。
- 依存は本体同梱のパッケージのみ。プラグイン内は相対 import。数式の評価(v0.2)に eval / exec を使わない。
- ボタンは buttons.IconButton。ユーザーと決めた見た目: 文字だけにしない(押せる場所に見えない)、線で囲まない(やぼったい)。
  薄い面+灰色のアイコンで示し、濃い塗り(primary)は1つの画面に1つだけ(プロット)。
- 1つだけ選ぶ所は buttons.SegmentedChoice(丸いラジオボタンは使わない)。選ぶたびに変わる説明文は、下の欄が動かないよう高さか幅を確保する。
- アイコンは Tabler Icons(MIT)を icons/ に同梱する。本体の icon_utils は内部なので使わない。
- ウィンドウ(トップレベル)に `_toast` という名前を持たせない。本体の show_toast が同じ名前の属性を使う。
- 画面の言い方は本体と Excel にそろえる(エクスポート、列名、連動)。値が食い違ったときの選択肢は、
  操作の向き(反映・戻す)ではなく残る側で言う(グラフの値を使う / シートの値を使う)。

## 構成(data_sheet/)
- Qt にも本体にも依存しない: address / values / workbook(データと履歴)/ ranges / fileio / storage /
  styles(書式)/ arrange(並べ替え・検索・置換)/ filters(フィルター)
- 数式(どれも Qt 非依存): formula(読み取り・参照の付け替え)/ functions(演算子と関数)/ recalc(依存と再計算)/
  exchange(xlsx との受け渡し)。formula_edit は数式を打つ欄と数式バー(画面)。
- frames(シートの範囲 → DataFrame)、links(データセットとの連動。状態は ok / conflict / dormant / broken)
- 画面: grid(表)/ buttons / dialogs / find_bar / filter_popup / style_menus / window / taskbar(シートの窓をタスクバーに出す)

### 壊しやすい約束
- 数式は Column.formulas(行の id → Formula)、計算した値は Column.cells。値を読む側は数式を知らなくてよい。
  中身ごと写す側(コピー・元に戻す・グラフの値の取り込み)は content / content_block を使う。cell を使うと数式が値に変わる。
- Formula の参照は、式のセルからの差で持つ。下へコピーした式は同じ Formula(is で比べる)で、再計算は列ごとにまとめて行う。
- コマンドが参照を付け替えたら、undo では restore_formulas で戻す。計算し直しでは消えた参照が戻らない。
- 循環の判定(recalc._run_tangled)は、計算の順番で結果が変わらないようにセル単位の強連結成分で決める。
- xlsx に、引数の数の合わない式を書くと Excel がファイルごと開けない。入力の時点で断る(functions.argument_problem)。
  範囲のまま計算する式(SUM(A1:A3*2) など)は配列数式として書く。新しい関数には _xlfn. を付ける(fileio._NEWER)。
- 書式は Column.style(列全体)と Column.styles(行の id → 列と違うものだけ)。変更の種類は "styles" で、連動と再計算は無視する。
  書式と固定は保存データの追加の項目で、知らない版は読み飛ばす(FORMAT は上げない)。
- 並べ替えは、行を丸ごと動かせるときは行の id ごと動かす(SortRows。本体のマスクが同じ行に付いていく)。
  範囲の外に値があるときは中身だけを書き換え(SortCells)、Change.moved を見て links が本体のマスクを付け替える。
- フィルターは Sheet.filter(条件)と Sheet.hidden(隠した行の id)。条件をかけるのは set_filter のときだけで、値を直しても変わらない。
  グラフには見えている行だけを渡す(frames.build_frame。ユーザーの決定)。列の型は隠れた行も含めて決める。
  本体で足した列の、隠れた行の値は Link.aside によけておき、また見せたときに戻す。
- 行の範囲を書き換える操作は、sheet.shown_rows / shown_from で隠れた行を飛ばす(window._put)。離れた行を1つずつの
  コマンドにすると、5万行で数十秒かかる(DeleteRows は runs でまとめて渡す)。
- フィルターの小窓は Qt.Popup にしない(日本語の入力がうまく動かない)。
- 表示形式は styles.normalized を通したものだけを持つ。Excel は読めない形が1つでもあると、ファイルを丸ごと開けない
  (0.0 nm は 0.0 "nm" にする)。よくある形は styles._quick が作る。functions の TEXT と同じ結果になること(テストあり)。
- 日本語版 Excel は日付の形を番号だけで保存し、openpyxl は知らない(fileio._LOCAL_DATES で補う)。
- 編集中に表が描き直されると Qt が setEditorData を呼び直す。最初の1回しか入れない(打っている文字が消える)。
- 行と列の固定は、別の表を重ねず1つの GridView で描き分ける。位置は visualRect / indexAt / rowAt / columnAt と、
  見出しの sectionViewportPosition / logicalIndexAt の読み替えに任せる。描くときの _place だけは、読み替えない位置を使う。
- 保存の FORMAT は、数式があれば 2、無ければ 1(v0.1 でも開ける)。
- 数式を打っている間は表の focusPolicy を NoFocus にし、表を押しても欄から抜けないようにしている。
- 行は id で追う。id が df の index になるので、途中に行を入れても本体のマスク(index ラベル)がずれない。
- 編集は `ds.df = 新しい表; ctx.redraw()` で反映する。本体の Undo を増やさず、シートの Undo だけに入れる。
- redraw のたびに on_datasets_changed が来る。reconcile は前に渡した写し(snapshot)と比べ、本体側の編集だけを衝突とみなす。
- 1つにまとめたデータセットのつながりは、列が3つ以上で dataset_name が空(名前を Y の見出しに合わせて変えない)。
  本体のデータセットは Y を1列しか描けないので、描くのは1本だけ。
- 保存用の変換は大きな表で時間がかかるので、revision が変わったときだけ渡す。
- 読めない版のデータが入ったプロジェクトでは編集を止め、上書きしない。
- SheetModel.flags は選択のたびにセルの数だけ呼ばれる。見出しで initStyleOptionForIndex を使わない(5万行の全選択が 4 秒 → 0.03 秒)。
- taskbar は最初の表示より前に呼ぶ。widget.winId() を使うと、本体のタブまで OS の窓に変わる。
- GridView.paintEvent で QPainter を同時に2つ作らない(落ちる)。
- 選択の起点は currentIndex のまま、広げた先は GridView._extent。

## コマンド
- 画面のテストは tests/driver.py の Driver(フィクスチャ drive)で、マウスとキーから動かす。
- テスト: bash scripts/run_tests.sh(pytest を1つのプロセスで回してもよいが、ウィンドウが溜まって遅くなる)
- zip: python scripts/build_zip.py --all

## 版の範囲
- v0.1: ファイルを開く、複数シート、編集、プロットと連動、エクスポート(値)、プロジェクトへの保存
- v0.2: 数式と、式を含む xlsx。関数名は Excel の英語名、循環参照は #CIRC!。初めにセル数の目安を計測する
- v1.0: 並べ替え・フィルタ、検索・置換、表示形式、見出し行の固定、色・太字
- 入れない: グラフ、マクロ、ピボット、スピル配列数式、外部ブック参照、図形・画像。2D グリッドは v1.0 に入れない

## 現状
- `feat/filter`: フィルターを実装。ユーザーが試用版で確かめてから main に合流する。これで v1.0 の機能はそろう。
- `main` は書式、並べ替え、検索・置換、行と列の固定まで(2026-12-24 に合流、未リリース)。数式の無い v0.1 はタグ `before-formulas`。
  v0.1 だけを先に出すことになったら、このタグから枝を作る。
- v0.2 の関数は、本物の Excel 16 に 550 式を計算させて突き合わせた(違いは 16 桁目以降の丸めなど数件)。
- v0.1 を実装済み、未リリース。プラグイン API 2.3 は本体に入った(STsuruga/Graphica#170、2026-12-23 にマージ)。それを含む版のリリース待ち。
  数式(v0.2)を待たずに v0.1 だけ先に出してよい(ユーザー了承済み)。
- 出たら: CI と README の本体の入れ方を PyPI に替える → Releases の exe でも確認 → Release に zip → 本体の進捗表・plugin_index・Wiki・ハブ。
- 計測(5万行×10列): 開く 0.15 秒、全選択 0.03 秒、コピー 0.7 秒、保存用の変換 0.5 秒。
  1セルの編集は 3.4 秒で、ほとんどが本体の再描画(乱数5万点の線。本体だけで 3.2 秒)。
