import pytest

from studio import workspaces
from studio.room import Studio
from tests.fakes import fake_factory


@pytest.fixture
def make_studio(tmp_path):
    def _make(script, registry=None, **attrs):
        return Studio(tmp_path, adapter_factory=fake_factory(script, registry, **attrs))
    return _make


@pytest.fixture(autouse=True)
def _isolated_recent(tmp_path_factory, monkeypatch):
    """所有测试一律不碰真实的 ~/.ai-studio/recent.json，也不弹真实的选择框。"""
    rf = tmp_path_factory.mktemp("cfg") / "recent.json"
    monkeypatch.setattr(workspaces, "RECENT_FILE", rf)

    async def no_dialog():
        raise AssertionError("测试里不应真的运行 osascript")
    monkeypatch.setattr(workspaces, "pick_folder", no_dialog)
    return rf
