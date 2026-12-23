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
- Qt にも本体にも依存しない: address / values / workbook(データと履歴)/ ranges / fileio / storage
- frames(シートの範囲 → DataFrame)、links(データセットとの連動。状態は ok / conflict / dormant / broken)
- 画面: grid(表)/ buttons / dialogs / window / taskbar(シートの窓をタスクバーに出す)

### 壊しやすい約束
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
- テスト: bash scripts/run_tests.sh(pytest を1つのプロセスで回してもよいが、ウィンドウが溜まって遅くなる)
- zip: python scripts/build_zip.py --all

## 版の範囲
- v0.1: ファイルを開く、複数シート、編集、プロットと連動、エクスポート(値)、プロジェクトへの保存
- v0.2: 数式と、式を含む xlsx。関数名は Excel の英語名、循環参照は #CIRC!。初めにセル数の目安を計測する
- v1.0: 並べ替え・フィルタ、検索・置換、表示形式、見出し行の固定、色・太字
- 入れない: グラフ、マクロ、ピボット、スピル配列数式、外部ブック参照、図形・画像。2D グリッドは v1.0 に入れない

## 現状
- v0.1 を実装済み、未リリース。プラグイン API 2.3 は本体に入った(STsuruga/Graphica#170、2026-12-23 にマージ)。それを含む版のリリース待ち。
  数式(v0.2)を待たずに v0.1 だけ先に出してよい(ユーザー了承済み)。
- 出たら: CI と README の本体の入れ方を PyPI に替える → Releases の exe でも確認 → Release に zip → 本体の進捗表・plugin_index・Wiki・ハブ。
- 計測(5万行×10列): 開く 0.15 秒、全選択 0.03 秒、コピー 0.7 秒、保存用の変換 0.5 秒。
  1セルの編集は 3.4 秒で、ほとんどが本体の再描画(乱数5万点の線。本体だけで 3.2 秒)。
