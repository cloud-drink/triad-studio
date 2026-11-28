"""阶段 2（P1）优化测试：日志轮转、.studio/context 过期回收、写代码任务内进程复用与临时会话清理、长会话分页。"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import coding, context, procman, records
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory


def test_log_rotation(tmp_path):
    log = tmp_path / "claude.log"
    log.write_bytes(b"a" * 50)
    assert procman.rotate_log_file(log, max_bytes=100, backups=2) is False
    assert log.exists()

    log.write_bytes(b"1" * 120)
    assert procman.rotate_log_file(log, max_bytes=100, backups=2) is True
    assert not log.exists()
    assert (tmp_path / "claude.log.1").read_bytes() == b"1" * 120

    log.write_bytes(b"2" * 120)
    assert procman.rotate_log_file(log, max_bytes=100, backups=2) is True
    assert (tmp_path / "claude.log.1").read_bytes() == b"2" * 120
    assert (tmp_path / "claude.log.2").read_bytes() == b"1" * 120

    # 第 3 次轮转后最老的备份被挤掉（只保留 backups=2 份）
    log.write_bytes(b"3" * 120)
    assert procman.rotate_log_file(log, max_bytes=100, backups=2) is True
    assert (tmp_path / "claude.log.1").read_bytes() == b"3" * 120
    assert (tmp_path / "claude.log.2").read_bytes() == b"2" * 120
    assert not (tmp_path / "claude.log.3").exists()


def test_context_prune_expired_and_active_protection(tmp_path):
    root = tmp_path / "context"
    old_room = root / "room-1" / "msg-1.md"
    fresh_room = root / "room-2" / "msg-2.md"
    active_task = root / "coding" / "task-active" / "round-1.patch"
    done_task = root / "coding" / "task-done" / "round-1.patch"

    for p in (old_room, fresh_room, active_task, done_task):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x" * 200, encoding="utf-8")

    now = time.time()
    old_ts = now - 20 * 86400
    os.utime(old_room, (old_ts, old_ts))
    os.utime(active_task, (old_ts, old_ts))
    os.utime(done_task, (old_ts, old_ts))

    res = context.prune_expired(root, max_age_days=14, active_task_ids={"task-active"}, now=now)
    assert res["deleted_files"] == 2
    assert not old_room.exists()
    assert not done_task.exists()
    assert not (root / "room-1").exists()  # 空子目录已裁剪
    assert active_task.exists()  # 活跃任务目录受保护
    assert fresh_room.exists()  # 未过期文件保留


@pytest.mark.asyncio
async def test_coding_process_reuse_and_temp_session_cleanup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))

    ws = tmp_path / "repo"
    ws.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=ws, check=True, capture_output=True)
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

    reg: dict = {}
    review_calls = 0

    def script(agent, text):
        nonlocal review_calls
        if agent == "claude":
            (ws / "a.py").write_text(f"x = {review_calls + 2}\n", encoding="utf-8")
            return "已修改 a.py"
        review_calls += 1
        if review_calls == 1:
            return "请再改一次\n[CHANGES_REQUESTED: 需要二次调整]"
        return "验收通过\n[APPROVE]"

    st = Studio(ws, adapter_factory=fake_factory(script, reg))
    room_row = st.store.create_room("复用测试")
    room = st.room(room_row["id"])
    try:
        # 2 轮串行：claude 写 2 次 + codex 审 2 次，同一任务内均应只启动 1 个适配器实例并复用，任务结束后全部关闭
        task = await coding.start_coding_task(
            room, "serial", "改一下 a.py",
            agents=["claude", "codex"],
            roles={"claude": "coder", "codex": "reviewer"},
            rounds=2, isolated=False,
        )
        await coding.wait_for_task(room, task["id"]) if hasattr(coding, "wait_for_task") else None
        # 等待后台任务完成
        for t in list(room.tasks):
            await t

        assert len(reg["claude"]) == 1, f"应复用同一个 claude 适配器，实际新建了 {len(reg['claude'])} 个"
        assert reg["claude"][0].starts == 1
        assert len(reg["claude"][0].inputs) == 2
        assert reg["claude"][0].closed >= 1  # 任务结束后必关闭

        assert len(reg["codex"]) == 1
        assert reg["codex"][0].starts == 1
        assert len(reg["codex"][0].inputs) == 2
        assert reg["codex"][0].closed >= 1

        # 写代码产生的临时会话 ID 已记入数据库
        cs_list = st.store.list_coding_sessions(room.id)
        claude_sids = [c["session_id"] for c in cs_list if c["agent"] == "claude"]
        assert claude_sids

        # 在伪造的 Claude 目录放置对应的临时会话记录文件，删除讨论室后应一并清理
        proj_dir = home / ".claude" / "projects" / records.encode_claude_project(ws)
        proj_dir.mkdir(parents=True, exist_ok=True)
        temp_jsonl = proj_dir / f"{claude_sids[0]}.jsonl"
        temp_jsonl.write_text('{"temp": true}\n', encoding="utf-8")

        await st.delete_room(room.id, permanent=True)
        assert not temp_jsonl.exists()
        assert st.store.list_coding_sessions(room.id) == []
    finally:
        await st.shutdown()


def test_messages_pagination_api(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "ok"))
    app = create_app(ws, studio=st)
    rid = st.store.create_room("长会话")["id"]
    ids = [st.store.add_message(rid, "user", "chat", f"msg-{i}")["id"] for i in range(1, 26)]

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 首屏只取最新 10 条（按 id 升序）
        r1 = client.get(f"/api/rooms/{rid}/messages?limit=10")
        assert r1.status_code == 200
        page1 = r1.json()
        assert [m["id"] for m in page1] == ids[-10:]

        # 上滑按 before 拉取更早 10 条
        r2 = client.get(f"/api/rooms/{rid}/messages?before={page1[0]['id']}&limit=10")
        assert r2.status_code == 200
        page2 = r2.json()
        assert [m["id"] for m in page2] == ids[-20:-10]

        # 增量补拉 after 仍保持完全兼容
        r3 = client.get(f"/api/rooms/{rid}/messages?after={ids[-3]}")
        assert r3.status_code == 200
        assert [m["id"] for m in r3.json()] == ids[-2:]
