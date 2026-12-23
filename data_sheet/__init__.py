"""データシート(P-116)。本体は graphica_plugin_data_sheet という名前で読み込むので、中は相対 import にする。

Qt の画面は使うときに import する(register を軽く保ち、計算モジュールのテストに Qt を要らなくする)。
"""

MENU_TEXT = "データシートを開く..."
SHORTCUT = "Ctrl+Shift+D"  # 開いているシートを手前に呼び出すのにも使う


def _open_sheet(ctx):
    from .window import open_window
    open_window(ctx)


def register(api):
    api.register_menu_action(MENU_TEXT, _open_sheet, shortcut=SHORTCUT)
