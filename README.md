# graphica-plugin-sheet

[Graphica](https://github.com/STsuruga/Graphica) 用のプラグイン。
Excel のように使える**データシート**を開き、選んだ範囲からグラフを作ります。シートを編集するとグラフにも反映されます
(Graphica のプラグイン項目 P-116)。

> **開発中(v0.1)**。プラグイン API 2.3 を含む Graphica が必要で、その版はまだ公開されていません。

![データシート](docs/sheet.png)

## できること

- **ファイルを開く**: csv / txt / tsv / dat / xlsx / xlsm / xls。1行目を見出しと決めつけず、全部の行をそのままセルに入れます。
  文字コードと区切りは自動で見分け、違うときは「形式を指定して開く」で選べます。複数シートのブックは全シートを開きます。
- **編集**: 入力、コピー・切り取り・貼り付け(Excel と往復できます)、下方向・右方向へコピー、行と列の挿入・削除、
  列の並べ替え、複数のシート、元に戻す・やり直し。
- **ドラッグでコピー・連続データ**: 選択範囲の右下の四角をドラッグします。数値1つはコピー、2つ以上は差を保って続き、
  日付や「試料1」のような番号も続きます。Ctrl を押しながらドラッグするか、後に出るボタンで、コピーと連続データを切り替えられます。
  四角をダブルクリックすると、隣の列のデータが終わる行まで埋めます。
- **連続データを作成**: 編集メニューか右クリックから、開始値・増加値と、個数か終了値を決めて作ります。
- **列名**: 列の記号(A, B, …)の下が名前の欄です。ダブルクリックか F2 で編集し、「この行を列名にする」で表の行から移せます。
- **プロット**: 範囲を選んで「プロット」(Ctrl+Enter)。列ごとに X / Y / 使わない を選びます。
  Y は左にあるいちばん近い X と組むので、X, Y, X, Y … の並びにも使えます。離れた列は Ctrl を押しながら選びます。
- **連動**: シートの値や列名を変えると、グラフのデータセットも変わります。
  グラフ側(Graphica のデータエディタなど)で値を変えたときは連動を一時停止し、「グラフの値を使う」「シートの値を使う」「連動を解除」から選べます。
- **エクスポート**: シート全体か選択範囲を csv(BOM 付き UTF-8)・タブ区切り・xlsx に。
- シートはプロジェクトファイル(.gra)に一緒に保存されます。

![ドラッグでの連続データ](docs/fill.png)

![プロットの確認画面](docs/plot.png)

### キー操作

| キー | 動作 |
|---|---|
| Ctrl+Shift+D | (Graphica の画面で)データシートを開く / 手前に呼び出す |
| Ctrl+矢印 / Ctrl+Shift+矢印 | データの端へ移動 / 端まで選択 |
| Ctrl+Space / Shift+Space | 列全体 / 行全体を選択 |
| F2 | セルの編集(列全体を選んでいれば列名の編集) |
| Ctrl+D / Ctrl+R | 下方向 / 右方向へコピー |
| Ctrl++ / Ctrl+- | 選択した行・列の数だけ挿入 / 削除 |
| Ctrl+Enter | 選択範囲をプロット |

### 知っておくこと

- 数式はまだ使えません(v0.2 の予定)。xlsx の数式は計算結果の値で読みます。`=` で始まる入力は文字として入ります。
- 日付になるのは年月日がそろった文字だけです。`1-2` や `3/4` は文字のまま残ります。
- 数値の列に混ざった文字はシートに残り、グラフでは欠損になります。
- xlsx に上書きすると、元のファイルの数式・書式・グラフ・図形は失われます(確認が出ます)。
- 2D マップのデータセットは開けません。

## 開発環境

Python 3.11 以上。

```bash
python -m venv .venv
.venv\Scripts\activate                 # macOS / Linux は source .venv/bin/activate
pip install "graphica-plot @ git+https://github.com/STsuruga/Graphica@refs/pull/170/head#subdirectory=Graphica_project"
pip install -r requirements-dev.txt
bash scripts/run_tests.sh              # ファイルごとに別のプロセスで並列に走らせる
python scripts/build_zip.py --all      # dist/data_sheet-<version>.zip
```

API 2.3 を含む版が PyPI に出たら、`graphica-plot` は PyPI から入れます。

## ライセンス

MIT([LICENSE](LICENSE))。ボタンのアイコンは [Tabler Icons](https://tabler.io/icons)(MIT)です。
