"""登録、本体と同じ読み込み方、配布 zip のインストール。"""
import json
import os
import sys

import pytest

from conftest import requires_graphica

pytestmark = requires_graphica
testing = pytest.importorskip("graphica.plugin.testing")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def test_loads_like_graphica_and_opens_the_window(tmp_path):
    """相対 import の誤りや api_version の不一致は、この経路でしか見つからない。"""
    api, record = testing.load_plugin_like_graphica(os.path.join(ROOT, "data_sheet"), work_dir=str(tmp_path))
    assert record["error"] is None and not api.registration_errors
    action, = api.menu_actions
    assert action.text == "データシートを開く..."
    ctx = testing.FakePluginContext()
    action.callback(ctx)
    ctx.save_project()


def test_zip_installs(tmp_path):
    import build_zip
    path = build_zip.build_plugin_zip("data_sheet", out_dir=str(tmp_path))
    target = tmp_path / "installed"
    target.mkdir()
    assert testing.install_zip_like_graphica(path, str(target)) == "data_sheet"
    with open(os.path.join(ROOT, "data_sheet", "plugin.json"), encoding="utf-8") as f:
        assert json.load(f)["version"] in os.path.basename(path)
    assert (target / "data_sheet" / "window.py").exists()
    assert (target / "data_sheet" / "icons" / "link.svg").exists()
