"""按讨论室只读导入三家原生记忆（Claude / Codex / Antigravity）测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import memory as memory_mod, records
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory

HEADERS = {"X-Studio": "1", "Origin": "http://127.0.0.1:8765"}


def _seed_native_env(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    ws = tmp_path / "my-repo"
    home.mkdir()
    ws.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))

    # 项目自身规则文件（必须保持原样、不混入原生记忆发现）
    (ws / "AGENTS.md").write_text("# Project Agents Rules\n", encoding="utf-8")
    (ws / "CLAUDE.md").write_text("# Project Claude Rules\n", encoding="utf-8")

    # 1. Claude 本项目原生记忆
    c_dir = home / ".claude" / "projects" / records.encode_claude_project(ws) / "memory"
    c_dir.mkdir(parents=True)
    (c_dir / "MEMORY.md").write_text(
        "- [Deploy Notes](deploy-notes.md) — production checklist\n",
        encoding="utf-8",
    )
    c_note = c_dir / "deploy-notes.md"
    c_note.write_text(
        "---\nname: deploy-notes\ndescription: 生产发布检查单\ntype: project\n---\n\n发布前必须跑通全量单测并核对迁移脚本。\n",
        encoding="utf-8",
    )
    # 越界符号链接必须被拒绝
    outside = tmp_path / "secret.md"
    outside.write_text("TOP SECRET", encoding="utf-8")
    (c_dir / "escape.md").symlink_to(outside)

    # 2. Codex 全局 + 项目匹配原生记忆
    cx_dir = home / ".codex" / "memories"
    cx_dir.mkdir(parents=True)
    (cx_dir / "memory_summary.md").write_text(
        "v1\n\n## User preferences\n\n偏好简洁中文输出。\n",
        encoding="utf-8",
    )
    (cx_dir / "MEMORY.md").write_text(
        f"# Task Group: Repo Build\n\napplies_to: cwd={ws.resolve()}\n\n该项目使用 Python 3.13。\n\n"
        "# Task Group: Other Project\n\napplies_to: cwd=/tmp/other-project\n\n别的项目的记录。\n",
        encoding="utf-8",
    )

    # 3. Antigravity knowledge artifact
    agy_art = home / ".gemini" / "antigravity" / "knowledge" / "kb-demo" / "artifacts"
    agy_art.mkdir(parents=True)
    (agy_art.parent / "metadata.json").write_text(
        json.dumps({"title": "架构备忘", "summary": "跨项目设计约定"}),
        encoding="utf-8",
    )
    (agy_art / "overview.md").write_text("统一采用异步事件驱动架构。", encoding="utf-8")
    return home, ws, c_note


def test_discover_native_memories_readonly_and_safe(tmp_path, monkeypatch):
    _, ws, c_note = _seed_native_env(tmp_path, monkeypatch)
    items = memory_mod.discover_native_memories(ws)
    ids = [it["id"] for it in items]

    # 纯索引 MEMORY.md 被跳过，符号链接越界被挡掉，项目内 AGENTS.md/CLAUDE.md 不混入
    assert "claude:deploy-notes.md" in ids
    assert "claude:MEMORY.md" not in ids
    assert "claude:escape.md" not in ids
    assert not any("AGENTS" in it["title"] or "CLAUDE.md" in it["filename"] for it in items)

    # 项目匹配条目排在全局条目之前
    by_id = {it["id"]: it for it in items}
    assert by_id["claude:deploy-notes.md"]["matches_workspace"] is True
    assert by_id["claude:deploy-notes.md"]["read_only"] is True
    assert by_id["codex:MEMORY.md#1"]["matches_workspace"] is True
    assert by_id["codex:MEMORY.md#2"]["matches_workspace"] is False
    assert by_id["codex:memory_summary.md"]["matches_workspace"] is False
    assert by_id["antigravity:kb-demo/artifacts/overview.md"]["provider"] == "antigravity"
    assert items[0]["matches_workspace"] is True

    summary = memory_mod.summarize_native_memories(items)
    assert summary["project"] == 2
    assert summary["global"] == 3
    assert summary["total"] == 5

    # 原文件完全未被修改
    assert "发布前必须跑通全量单测" in c_note.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_per_room_native_memory_isolation_mid_session_and_reset(tmp_path, monkeypatch):
    _, ws, c_note = _seed_native_env(tmp_path, monkeypatch)
    orig_text = c_note.read_text(encoding="utf-8")
    orig_mtime = c_note.stat().st_mtime

    factory = fake_factory(lambda a, t: f"[{a}] 收到")
    st = Studio(ws, adapter_factory=factory)
    try:
        # 讨论室 A：创建时开启只读导入 Claude 项目记忆
        r_a = st.room(st.store.create_room(
            "导入原生记忆的房间",
            native_memory={"enabled": True, "item_ids": ["claude:deploy-notes.md"]},
        )["id"])
        # 讨论室 B：默认关闭
        r_b = st.room(st.store.create_room("干净房间")["id"])

        await r_a.handle_user("@claude 先看看背景")
        await r_b.handle_user("@claude 你好")

        # 找到分别属于房间 A 和房间 B 的适配器输入
        a_inputs = r_a.adapters["claude"].inputs
        b_inputs = r_b.adapters["claude"].inputs
        assert len(a_inputs) == 1 and "发布前必须跑通全量单测" in a_inputs[0]
        assert "严禁向任何 CLI 原生记忆目录写入" in a_inputs[0]
        assert len(b_inputs) == 1 and "发布前必须跑通全量单测" not in b_inputs[0]

        # 房间 A 第二轮不再重复塞原生记忆（保护 Prompt Cache）
        await r_a.handle_user("@claude 继续讨论")
        assert len(a_inputs) == 2 and "发布前必须跑通全量单测" not in a_inputs[1]

        # 房间 B 中途手动开启原生记忆：下一轮补发一次，之后不再重复
        r_b.set_native_memory(True, ["claude:deploy-notes.md"])
        await r_b.handle_user("@claude 补看一下项目背景")
        assert len(b_inputs) == 2 and "发布前必须跑通全量单测" in b_inputs[1]
        await r_b.handle_user("@claude 再聊一句")
        assert len(b_inputs) == 3 and "发布前必须跑通全量单测" not in b_inputs[2]

        # 房间 A 重置会话后，新会话首轮会重新带上已启用的只读原生记忆
        await r_a.reset_sessions(["claude"])
        await r_a.handle_user("@claude 重置后的第一句")
        assert "发布前必须跑通全量单测" in r_a.adapters["claude"].inputs[0]

        # 原生记忆文件绝对只读，未曾被修改
        assert c_note.read_text(encoding="utf-8") == orig_text
        assert c_note.stat().st_mtime == orig_mtime
    finally:
        await st.shutdown()


def test_native_memory_rest_api(tmp_path, monkeypatch):
    _, ws, _ = _seed_native_env(tmp_path, monkeypatch)
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "ok"))
    app = create_app(ws, studio=st, recent_file=tmp_path / "recent.json")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        disc = client.get("/api/native-memory")
        assert disc.status_code == 200
        body = disc.json()
        assert body["read_only"] is True
        assert body["counts"]["project"] == 2

        # 新建带原生记忆的讨论室
        r1 = client.post(
            "/api/rooms",
            json={"name": "带记忆房间", "native_memory": {"enabled": True, "item_ids": ["claude:deploy-notes.md", "invalid:id"]}},
            headers=HEADERS,
        ).json()
        st1 = client.get(f"/api/rooms/{r1['id']}/native-memory").json()
        assert st1["enabled"] is True
        assert st1["item_ids"] == ["claude:deploy-notes.md"]
        assert st1["active_count"] == 1

        # 另一个讨论室不受影响，且可通过 PUT 单独开关
        r2 = client.post("/api/rooms", json={"name": "独立房间"}, headers=HEADERS).json()
        st2 = client.get(f"/api/rooms/{r2['id']}/native-memory").json()
        assert st2["enabled"] is False and st2["active_count"] == 0

        upd = client.put(
            f"/api/rooms/{r2['id']}/native-memory",
            json={"enabled": True, "item_ids": ["codex:MEMORY.md#1"], "workspace": str(ws)},
            headers=HEADERS,
        )
        assert upd.status_code == 200
        assert upd.json()["active_count"] == 1
        assert upd.json()["item_ids"] == ["codex:MEMORY.md#1"]
