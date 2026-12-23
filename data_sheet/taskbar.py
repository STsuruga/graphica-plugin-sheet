"""シートの窓をタスクバーと Alt+Tab に出す(Windows だけ)。

本体を親に持つ窓は、本体より手前に保たれる代わりにタスクバーに出ない。最小化すると見つけられなくなるので、
手前に保ったまま、タスクバーにも出す。
"""
import ctypes
import sys

from PySide6.QtGui import QGuiApplication

_GWL_EXSTYLE = -20
_WS_EX_APPWINDOW = 0x00040000


def show_in_taskbar(widget):
    """初めて表示する前に呼ぶ(表示した後に変えても、タスクバーには出ない)。"""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return
    user32 = ctypes.WinDLL("user32")  # 共有の windll の型指定を変えないよう、自分用に読む
    get, put = user32.GetWindowLongPtrW, user32.SetWindowLongPtrW
    get.argtypes, get.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_ssize_t
    put.argtypes, put.restype = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
    # widget.winId() は親(本体のタブ)まで OS の窓に変えてしまうので、窓だけを作ってそこから取る
    widget.create()
    handle = int(widget.windowHandle().winId())
    put(handle, _GWL_EXSTYLE, get(handle, _GWL_EXSTYLE) | _WS_EX_APPWINDOW)
