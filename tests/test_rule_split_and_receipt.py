"""规则文件超 20KB 自动无损三层拆分、备份还原、去计划模式与记忆作者轻量回执测试。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import context
from studio.adapters.antigravity import AntigravityAdapter
from studio.adapters.claude import ClaudeAdapter
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory

HEADERS = {"X-Studio": "1", "Origin": "http://127.0.0.1:8765"}


def _big_agents_md() -> str:
    core = (
        "# AGENTS.md — 协作约定\n\n"
        "## 1. 核心规范与红线\n"
        "- 严禁越权写系统目录。\n"
        "- 改动前保留备份。\n\n"
        "## 2. 环境约定\n"
        "- Python 3.13。\n\n"
    )
    # 制造超过 24KB 的历史实验日志（含代码块内假 ## 标题）
    log_entries = []
    for i in range(1, 70):
        log_entries.append(
            f"### 2026-11-{i % 28 + 1:02d} 实验批次 {i}\n"
            f"- 指标 accuracy={0.80 + i * 0.001:.3f}, loss={0.45 - i * 0.002:.3f}\n"
            f"```python\n## not-a-heading-{i}\nprint('batch', {i})\n```\n"
            + ("详细过程记录与误差分析说明文本。" * 12)
            + "\n"
        )
    return core + "## 3. 历史实验记录\n\n" + "\n".join(log_entries)


def test_auto_split_lossless_idempotent_and_restore(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    backups = ws / ".studio" / "backups"
    agents_md = ws / "AGENTS.md"
    original = _big_agents_md()
    assert len(original.encode("utf-8")) > context.RULE_AUTO_SPLIT_BYTES
    agents_md.write_text(original, encoding="utf-8")

    # 1. 自动拆分
    splits = context.auto_split_oversized_rules(ws, backups)
    assert len(splits) == 1
    sp = splits[0]
    assert sp["rel_path"] == "AGENTS.md"
    assert sp["new_bytes"] < context.RULE_AUTO_SPLIT_BYTES
    assert sp["new_bytes"] < sp["orig_bytes"]

    # 主文件保留核心规范与拆分索引，未破坏代码块
    new_main = agents_md.read_text(encoding="utf-8")
    assert "严禁越权写系统目录" in new_main
    assert "docs/AGENTS-status.md" in new_main
    assert "docs/AGENTS-history.md" in new_main
    assert "<!-- studio:auto-split -->" in new_main

    # 历史归档无损保留全部实验批次（首尾都在）
    hist_txt = (ws / "docs" / "AGENTS-history.md").read_text(encoding="utf-8")
    assert "实验批次 1" in hist_txt
    assert "实验批次 69" in hist_txt
    assert "## not-a-heading-69" in hist_txt

    # 状态摘要包含最近批次
    status_txt = (ws / "docs" / "AGENTS-status.md").read_text(encoding="utf-8")
    assert "实验批次 69" in status_txt

    # 2. 幂等：再次调用不会重复拆分
    assert context.auto_split_oversized_rules(ws, backups) == []

    # 3. 一键无损还原：逐字节恢复原始 AGENTS.md
    res = context.restore_rule_backup(ws, backups, sp["id"])
    assert res["restored"] is True
    assert agents_md.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_memory_author_lightweight_receipt_and_mid_session_autosplit(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()

    def script(agent: str, text: str) -> str:
        if agent == "claude" and "记一下约定" in text:
            return '收到，记下来了。\n<memory type="project">必须保留原文件备份</memory>'
        return f"[{agent}] 收到"

    st = Studio(ws, adapter_factory=fake_factory(script))
    try:
        r = st.room(st.store.create_room("回执测试")["id"])
        # 第 1 轮：Claude 写入一条记忆
        await r.handle_user("@claude 请记一下约定")
        mems = st.memory.list("claude")
        assert len(mems) == 1
        mid = mems[0]["id"]

        # 第 2 轮：Claude 自己收到含 id 的轻量回执（但不回吐全文）；Codex 收到新记忆摘要
        await r.handle_user("@claude @codex 确认一下")
        claude_inputs = r.adapters["claude"].inputs
        codex_inputs = r.adapters["codex"].inputs
        assert len(claude_inputs) == 2
        assert "你的记忆操作已落盘" in claude_inputs[1]
        assert mid in claude_inputs[1]
        assert "必须保留原文件备份" not in claude_inputs[1]  # 轻量回执不重复塞全文
        assert mid in codex_inputs[0]

        # 第 3 轮：Claude 未再写新记忆，不再重复发送回执
        await r.handle_user("@claude 再问一句")
        assert "你的记忆操作已落盘" not in claude_inputs[2]

        # 中途 AGENTS.md 膨胀超 20KB：下轮发言前自动无损拆分并发系统提示
        (ws / "AGENTS.md").write_text(_big_agents_md(), encoding="utf-8")
        await r.handle_user("@claude 继续")
        assert (ws / "AGENTS.md").stat().st_size < context.RULE_AUTO_SPLIT_BYTES
        sys_msgs = [m["content"] for m in st.store.messages(r.id) if m["kind"] == "system"]
        assert any("已自动无损拆分" in c for c in sys_msgs)
    finally:
        await st.shutdown()


def test_rules_rest_api_and_claude_no_plan_mode(tmp_path: Path):
    # Claude 只读模式走 dontAsk，不走 plan
    ad = ClaudeAdapter(None, tmp_path, permission="read-only")
    cmd = ad.build_cmd()
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert "plan" not in cmd

    # 打开工作区时若 auto_split_rules=True，lifespan 自动拆分超 20KB 规则文件
    ws = tmp_path / "api-ws"
    ws.mkdir()
    orig = _big_agents_md()
    (ws / "AGENTS.md").write_text(orig, encoding="utf-8")
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "ok"))
    app = create_app(ws, studio=st, recent_file=tmp_path / "recent.json")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        info = client.get("/api/workspace/rules").json()
        assert info["auto_split_rules"] is True
        assert len(info["over_limit"]) == 0
        assert len(info["backups"]) == 1
        bid = info["backups"][0]["id"]

        # 还原接口逐字节恢复
        r = client.post("/api/workspace/rules/restore", json={"backup_id": bid, "workspace": str(ws)}, headers=HEADERS)
        assert r.status_code == 200
        assert (ws / "AGENTS.md").read_text(encoding="utf-8") == orig

        # 手动触发拆分接口
        sp = client.post("/api/workspace/rules/split", json={"rel_path": "AGENTS.md", "workspace": str(ws)}, headers=HEADERS)
        assert sp.status_code == 200
        assert len(sp.json()["splits"]) == 1
        assert (ws / "AGENTS.md").stat().st_size < context.RULE_AUTO_SPLIT_BYTES
