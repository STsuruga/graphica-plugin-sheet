# tests/conftest.py
"""テスト共通のフィクスチャ。

Graphica 本体(プラグイン API 2.3 以上の graphica-plot)が無い環境では、本体に依存しない
表とファイルのテストだけが走り、配線・読み込みのテストは skip される。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover - PySide6が無い環境
    QApplication = None

try:
    import graphica.plugin.testing  # noqa: F401
    GRAPHICA_AVAILABLE = True
except ImportError:
    GRAPHICA_AVAILABLE = False


requires_graphica = pytest.mark.skipif(
    not GRAPHICA_AVAILABLE,
    reason="Graphica 本体が未インストールです(プラグイン API 2.3 以上の graphica-plot)",
)


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """Graphica 本体と同じく、セッション全体で QApplication を1つだけ用意する。"""
    if QApplication is None:
        yield None
        return
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def drive(monkeypatch):
    """データシートのウィンドウを作る関数。知らせの文字は notes に入る。"""
    from driver import Driver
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
