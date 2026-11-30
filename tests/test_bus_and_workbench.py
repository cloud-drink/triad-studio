"""集成测试：跨端 MCP 消息总线（studio/desktop 域严格隔离）、固定默认主理 AI、方案 C 零自建记忆注入、文件直达与配额接口。"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from studio import mcp_bus, quotas
from studio.bus import MessageBus
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory


def test_bus_studio_and_desktop_domains_strictly_isolated(tmp_path: Path):
    async def run():
        sock = tmp_path / "bus.sock"
        replies = {
            "claude": "Claude 直接回复用户",
            "codex": "Codex 审完脚本，种子切分正常",
            "antigravity": "Agy 回复",
        }
        reg: dict = {}
        factory = fake_factory(lambda agent, _text: replies[agent], reg)
        st = Studio(tmp_path, adapter_factory=factory, lock=False)
        bus = MessageBus(sock, get_studio=lambda: st)
        st.bus = bus
        await bus.start()
        try:
            room = st.store.create_room("总线隔离测试")
            rid = room["id"]

            # 1. desktop 域：外部 Claude 与外部 Codex 互通，看不到 studio 讨论室
            d_peers_1 = await bus.handle_rpc({
                "action": "list_peers",
                "scope": "desktop",
                "caller": {"client": "claude", "peer_id": "claude:ext-1", "cwd": str(tmp_path)},
            })
            assert d_peers_1["ok"] and d_peers_1["peers"] == []

            await bus.handle_rpc({
                "action": "list_peers",
                "scope": "desktop",
                "caller": {"client": "codex", "peer_id": "codex:ext-2", "cwd": str(tmp_path)},
            })
            d_peers_2 = await bus.handle_rpc({
                "action": "list_peers",
                "scope": "desktop",
                "caller": {"client": "claude", "peer_id": "claude:ext-1", "cwd": str(tmp_path)},
            })
            assert len(d_peers_2["peers"]) == 1
            assert d_peers_2["peers"][0]["peer_id"] == "codex:ext-2"

            # 外部 Claude 发消息给外部 Codex
            sent = await bus.handle_rpc({
                "action": "send_message",
                "scope": "desktop",
                "caller": {"client": "claude", "peer_id": "claude:ext-1", "cwd": str(tmp_path)},
                "to": "codex",
                "summary": "请核对外部脚本输出",
                "refs": ["scripts/check.py"],
                "request_id": "req-ext-1",
            })
            assert sent["ok"] and sent["flight"]["scope"] == "desktop"
            # 幂等去重
            dup = await bus.handle_rpc({
                "action": "send_message",
                "scope": "desktop",
                "caller": {"client": "claude", "peer_id": "claude:ext-1", "cwd": str(tmp_path)},
                "to": "codex",
                "summary": "请核对外部脚本输出",
                "refs": ["scripts/check.py"],
                "request_id": "req-ext-1",
            })
            assert dup["ok"] and dup.get("duplicate") is True

            # 外部 Codex 拉取收件箱
            inbox = await bus.handle_rpc({
                "action": "read_message",
                "scope": "desktop",
                "caller": {"client": "codex", "peer_id": "codex:ext-2", "cwd": str(tmp_path)},
            })
            assert inbox["ok"] and len(inbox["inbox"]) == 1
            assert inbox["inbox"][0]["summary"] == "请核对外部脚本输出"

            # 2. studio 域：仅限讨论室内部三家互通，且不会看到 desktop 域会话
            s_peers = await bus.handle_rpc({
                "action": "list_peers",
                "scope": "studio",
                "room_id": rid,
                "agent": "claude",
            })
            assert s_peers["ok"]
            assert {p["agent"] for p in s_peers["peers"]} == {"codex", "antigravity"}

            # 讨论室内 Claude 通过 MCP 发精简消息给 Codex，自动落盘 kind="bus" 并唤醒 Codex
            s_sent = await bus.handle_rpc({
                "action": "send_message",
                "scope": "studio",
                "room_id": rid,
                "agent": "claude",
                "to": "codex",
                "summary": "请审 scripts/run.py 第 40-90 行",
                "refs": ["scripts/run.py:40-90"],
            })
            assert s_sent["ok"] and s_sent["flight"]["scope"] == "studio"
            await asyncio.gather(*list(st.tasks), return_exceptions=True)

            msgs = st.store.messages(rid)
            bus_msgs = [m for m in msgs if m["kind"] == "bus"]
            codex_msgs = [m for m in msgs if m["author"] == "codex" and m["kind"] == "chat"]
            assert len(bus_msgs) == 1
            assert bus_msgs[0]["meta"]["flight"]["status"] == "delivered"
            assert len(codex_msgs) == 1
            assert "种子切分正常" in codex_msgs[0]["content"]
            codex_ad = reg["codex"][0]
            codex_prompt = codex_ad.inputs[0]
            assert "跨端协作消息" in codex_prompt
            assert "scripts/run.py:40-90" in codex_prompt
            assert "<memory" not in codex_prompt
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_default_lead_claude_and_no_self_memory_or_at_chaining(tmp_path: Path):
    async def run():
        replies = {
            "claude": '收到。就算我提到 @codex 也不会强行触发，<memory type="project">别记这个</memory>',
            "codex": "Codex 收到用户指令",
        }
        reg: dict = {}
        factory = fake_factory(lambda agent, _text: replies[agent], reg)
        st = Studio(tmp_path, adapter_factory=factory, lock=False)
        try:
            room = st.room(st.store.create_room("精简模式")["id"])
            # 1. 不点名直接发言 -> 固定走默认主理 Claude
            await room.handle_user("你好，先帮我看一眼结构")
            assert list(reg.keys()) == ["claude"]
            first_prompt = reg["claude"][0].inputs[0]
            assert "<memory" not in first_prompt
            assert "triad_bus" in first_prompt
            assert st.memory.list("claude") == []

            # 2. 在设置中将默认主理切换为 codex -> 下一条不点名消息走 Codex，且不强塞 Claude 原文
            st.store.update_settings({"default_agent": "codex"})
            await room.handle_user("接下来交给你")
            codex_ad = reg["codex"][0]
            codex_prompt = codex_ad.inputs[0]
            assert "接下来交给你" in codex_prompt
            assert "就算我提到 @codex" not in codex_prompt
        finally:
            await st.shutdown()

    asyncio.run(run())


def test_mcp_bus_stdio_protocol_roundtrip(tmp_path: Path):
    """验证 studio.mcp_bus stdio JSON-RPC 在工作室未运行时也能优雅握手并返回提示而不崩溃。"""
    sock = tmp_path / "missing.sock"
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "studio.mcp_bus", "--scope", "desktop", "--agent", "claude", "--sock", str(sock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_peers", "arguments": {}}},
        ]
        for r in reqs:
            proc.stdin.write(json.dumps(r) + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        lines = [json.loads(ln) for ln in proc.stdout.read().splitlines() if ln.strip()]
        assert len(lines) == 3
        assert lines[0]["result"]["serverInfo"]["name"] == "triad_bus"
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        assert tool_names == {"list_peers", "send_message", "read_message"}
        assert lines[2]["result"]["isError"] is True
        assert "未运行" in lines[2]["result"]["content"][0]["text"]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_workspace_files_and_quotas_and_bus_endpoints(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("# 核心约定\n保持精简\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "progress.md").write_text("# 进度\n", encoding="utf-8")

    st = Studio(tmp_path, lock=False)
    app = create_app(tmp_path, studio=st, allowed_hosts={"testserver"}, recent_file=tmp_path / "recent.json")
    with TestClient(app) as client:
        # 1. 文件直达列表与读写
        r = client.get("/api/workspace/files")
        assert r.status_code == 200
        pinned_paths = [f["path"] for f in r.json()["pinned"]]
        assert "AGENTS.md" in pinned_paths
        assert "docs/progress.md" in pinned_paths

        rf = client.get("/api/workspace/file", params={"path": "AGENTS.md"})
        assert rf.status_code == 200
        assert "保持精简" in rf.json()["content"]

        wf = client.put(
            "/api/workspace/file",
            headers={"X-Studio": "1"},
            json={"path": "AGENTS.md", "content": "# 核心约定\n已在线更新\n", "workspace": str(tmp_path)},
        )
        assert wf.status_code == 200
        assert "已在线更新" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

        # 禁止越界读工作区外文件
        bad = client.get("/api/workspace/file", params={"path": "../etc/passwd"})
        assert bad.status_code in (400, 403)

        # 2. 配额接口
        quotas.record_claude_rate_limit({
            "type": "rate_limit_event",
            "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.42, "resetsAt": 1900000000},
        })
        rq = client.get("/api/quotas")
        assert rq.status_code == 200
        q_claude = rq.json()["agents"]["claude"]
        assert any(w["id"] == "5h" and w["used_pct"] == 42.0 for w in q_claude["windows"])

        # 3. 总线状态与 WebSocket
        rb = client.get("/api/bus")
        assert rb.status_code == 200
        assert rb.json()["online"] is True
        with client.websocket_connect("/ws/bus") as ws:
            init = ws.receive_json()
            assert init["type"] == "bus_init"
            assert "quotas" in init


def test_real_adapters_build_with_bus_config(tmp_path: Path):
    """回归：三家真实适配器传入 bus_config 时都能正确构造命令行 / MCP 配置（不缺 Path 等导入）。"""
    from studio.adapters.antigravity import AntigravityAdapter
    from studio.adapters.claude import ClaudeAdapter
    from studio.adapters.codex import CodexAdapter
    from studio.mcp_install import agy_bus_server

    bus_cfg = {"sock": tmp_path / "bus.sock", "room_id": 7, "config_dir": tmp_path / "ctx"}

    c = ClaudeAdapter(None, tmp_path, permission="read-only", bus_config=bus_cfg)
    c_cmd = c.build_cmd()
    assert "--mcp-config" in c_cmd
    assert any("mcp__triad_bus__send_message" in part for part in c_cmd)

    cx = CodexAdapter(None, tmp_path, permission="read-only", bus_config=bus_cfg)
    cx_cmd = cx.build_cmd()
    assert any("mcp_servers.triad_bus.command=" in part for part in cx_cmd)

    ag = AntigravityAdapter(None, tmp_path, permission="read-only", bus_config=bus_cfg)
    assert ag.build_cmd()[-1] == "acp"
    srv = agy_bus_server(sock_path=Path(bus_cfg["sock"]), room_id=7, agent="antigravity")
    assert srv["name"] == "triad_bus" and "--room" in srv["args"]


def test_desktop_file_mailbox_without_daemon(tmp_path: Path):
    """验证工作室关闭时，桌面端通过无常驻文件信箱照常互通。"""
    from studio.bus import handle_desktop_file_rpc

    mailbox = tmp_path / "desktop_mailbox.json"
    hist = tmp_path / "bus_history.json"

    # 1. 桌面端 Claude & Codex 各自上线
    r1 = handle_desktop_file_rpc(
        {"action": "list_peers", "scope": "desktop", "caller": {"client": "claude", "peer_id": "claude:d1", "cwd": str(tmp_path)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert r1["ok"] and r1["peers"] == []
    r2 = handle_desktop_file_rpc(
        {"action": "list_peers", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:d2", "cwd": str(tmp_path)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert r2["ok"] and len(r2["peers"]) == 1

    # 2. 桌面端 Claude 发给桌面端 Codex
    sent = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:d1", "cwd": str(tmp_path)},
            "to": "codex", "summary": "工作室关闭状态下桌面端照常互通", "refs": ["AGENTS.md"],
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert sent["ok"] and sent["flight"]["scope"] == "desktop"

    # 3. 桌面端 Codex 拉取收件箱
    got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:d2", "cwd": str(tmp_path)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert got["ok"] and len(got["inbox"]) == 1
    assert got["inbox"][0]["summary"] == "工作室关闭状态下桌面端照常互通"


def test_desktop_project_scoped_pending_and_reply_pinning(tmp_path: Path):
    """验证桌面端两层规则：
    1. 泛指 to='codex' 投进同项目待收槽，同项目任意会话（即使不是最近在线的那个）都能直接领走，且跨项目不串台；
    2. 领取并带 reply_to 回复后，后续来回自动锁定进两两专属会话信箱，同项目其他会话拿不到。"""
    from studio.bus import handle_desktop_file_rpc

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    mailbox = tmp_path / "desktop_mailbox.json"
    hist = tmp_path / "bus_history.json"

    # 同项目下 Codex #1 先上线过；跨项目 Codex #3 在 proj_b 上线
    handle_desktop_file_rpc(
        {"action": "list_peers", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:a1", "cwd": str(proj_a)}},
        mailbox_path=mailbox, history_path=hist,
    )
    handle_desktop_file_rpc(
        {"action": "list_peers", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:b3", "cwd": str(proj_b)}},
        mailbox_path=mailbox, history_path=hist,
    )

    # proj_a 的 Claude 发泛指 to="codex"
    sent = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:a1", "cwd": str(proj_a)},
            "to": "codex", "summary": "请复核 proj_a 的路由逻辑",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert sent["ok"]
    fid1 = sent["flight"]["id"]

    # 1. proj_b 的 Codex #3 绝对领不到 proj_a 的消息
    b3_got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:b3", "cwd": str(proj_b)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert b3_got["ok"] and b3_got["inbox"] == []

    # 2. 用户切到 proj_a 的另一个新会话 Codex #2，照样直接领走（不会被猜错塞进 Codex #1）
    a2_got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:a2", "cwd": str(proj_a)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert a2_got["ok"] and len(a2_got["inbox"]) == 1
    assert a2_got["inbox"][0]["id"] == fid1

    # 3. Codex #2 带 reply_to 回传给 Claude #1（自动锁定回 claude:a1 专属信箱）
    rep = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "codex", "peer_id": "codex:a2", "cwd": str(proj_a)},
            "to": "claude", "reply_to": fid1, "summary": "已复核，有两处边界问题",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert rep["ok"] and rep["flight"]["to_peer"] == "claude:a1"
    fid2 = rep["flight"]["id"]

    # Claude #1 收到回信后再带 reply_to 回复 -> 自动锁定回 codex:a2 专属信箱
    follow = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:a1", "cwd": str(proj_a)},
            "to": "codex", "reply_to": fid2, "summary": "两处都修好了，请再看一眼",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert follow["ok"] and follow["flight"]["to_peer"] == "codex:a2"

    # 同项目 Codex #1 抢不到锁定给 Codex #2 的后续回复；只有 Codex #2 能收到
    a1_got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:a1", "cwd": str(proj_a)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert a1_got["ok"] and a1_got["inbox"] == []
    a2_got2 = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:a2", "cwd": str(proj_a)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert a2_got2["ok"] and len(a2_got2["inbox"]) == 1
    assert a2_got2["inbox"][0]["summary"] == "两处都修好了，请再看一眼"


def test_desktop_inbox_ttl_and_cap(tmp_path: Path):
    """验证未领消息超过 24 小时自动过期，且单箱最多保留最新 30 条。"""
    import time as _time
    from studio.bus import DESKTOP_INBOX_TTL, MAX_INBOX_PER_KEY, MessageBus

    bus = MessageBus(tmp_path / "bus.sock")
    key = f"codex:pending:{tmp_path.resolve()}"
    now = _time.time()
    # 放入 1 条超期消息 + 35 条有效消息
    bus._desktop_inbox[key] = [{"id": "old", "created": now - DESKTOP_INBOX_TTL - 10, "summary": "expired"}] + [
        {"id": f"m-{i}", "created": now - 10 + i * 0.01, "summary": f"msg {i}"} for i in range(35)
    ]
    bus._prune_desktop_peers()
    kept = bus._desktop_inbox[key]
    assert len(kept) == MAX_INBOX_PER_KEY
    assert all(m["id"] != "old" for m in kept)
    assert kept[0]["id"] == "m-5" and kept[-1]["id"] == "m-34"
