import asyncio
import json

from studio import workspaces
from studio.workspaces import RECENT_LIMIT, add_recent, load_recent, pick_folder, remove_recent


def test_recent_roundtrip_dedupe_limit(tmp_path):
    rf = tmp_path / "cfg" / "recent.json"
    dirs = []
    for i in range(RECENT_LIMIT + 3):
        d = tmp_path / f"w{i}"
        d.mkdir()
        dirs.append(d)
        add_recent(d, rf)
    got = load_recent(rf)
    assert got == [str(d) for d in reversed(dirs)][:RECENT_LIMIT]
    out = add_recent(dirs[5], rf)  # 重复项提前，不重复出现
    assert out[0] == str(dirs[5]) and out.count(str(dirs[5])) == 1 and len(out) == RECENT_LIMIT
    assert load_recent(rf) == out
    after_rm = remove_recent(dirs[5], rf)
    assert str(dirs[5]) not in after_rm and len(after_rm) == RECENT_LIMIT - 1


def test_recent_ignores_missing_dirs_and_corrupt_file(tmp_path):
    rf = tmp_path / "recent.json"
    assert load_recent(rf) == []
    rf.write_text("{坏了", encoding="utf-8")
    assert load_recent(rf) == []
    rf.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    assert load_recent(rf) == []
    keep = tmp_path / "keep"
    keep.mkdir()
    rf.write_text(json.dumps([str(tmp_path / "gone"), 3, str(keep)]), encoding="utf-8")
    assert load_recent(rf) == [str(keep)]
    assert add_recent(keep, rf) == [str(keep)]  # 写回时也去掉失效项


class _Proc:
    def __init__(self, code, out):
        self.returncode = code
        self._out = out

    async def communicate(self):
        return self._out, b""


def _fake_exec(code, out, calls):
    async def fake(*args, **kw):
        calls.append(args)
        return _Proc(code, out)
    return fake


def test_pick_folder_cancel_returns_none(monkeypatch):
    calls = []
    monkeypatch.setattr(workspaces.asyncio, "create_subprocess_exec", _fake_exec(1, b"", calls))
    assert asyncio.run(pick_folder()) is None
    assert calls[0][0] == "osascript"


def test_pick_folder_strips_trailing_slash(monkeypatch):
    calls = []
    monkeypatch.setattr(workspaces.asyncio, "create_subprocess_exec",
                        _fake_exec(0, "/Users/me/项目/\n".encode(), calls))
    assert asyncio.run(pick_folder()) == "/Users/me/项目"
    monkeypatch.setattr(workspaces.asyncio, "create_subprocess_exec", _fake_exec(0, b"/\n", calls))
    assert asyncio.run(pick_folder()) == "/"
