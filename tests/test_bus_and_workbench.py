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
    assert srv["name"] == "triad_room" and "--room" in srv["args"]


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


def test_desktop_recent_isolated_to_peer_and_deduplicated_from_inbox(tmp_path: Path):
    """验证桌面端 read_message(recent=N) 仅返回与当前会话相关的历史，不串其他会话/项目，且不与 inbox 重复。"""
    from studio.bus import handle_desktop_file_rpc

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    mailbox = tmp_path / "desktop_mailbox.json"
    hist = tmp_path / "bus_history.json"

    # 项目 A：Antigravity-A 和 Codex-A 互发一条（属于项目 A）
    m_other = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "antigravity", "peer_id": "antigravity:a1", "cwd": str(proj_a)},
            "to": "codex", "summary": "项目A的SVG协作消息",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert m_other["ok"]

    # 项目 B：Antigravity-B 发给 Claude-B，Claude-B 领取后连回两条
    m_b1 = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "antigravity", "peer_id": "antigravity:b1", "cwd": str(proj_b)},
            "to": "claude", "summary": "项目B的首条讨论",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert m_b1["ok"]
    fid_b1 = m_b1["flight"]["id"]
    handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "claude", "peer_id": "claude:b1", "cwd": str(proj_b)}},
        mailbox_path=mailbox, history_path=hist,
    )
    m_b2 = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:b1", "cwd": str(proj_b)},
            "to": "antigravity", "reply_to": fid_b1, "summary": "项目B的回复1",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert m_b2["ok"]

    # Antigravity-B 带 recent=10 拉取：
    # - inbox 拿到 m_b2
    # - recent 只包含它自己发出的 m_b1（不包含 m_b2 重复项，更绝不包含项目 A 的 m_other）
    got = handle_desktop_file_rpc(
        {
            "action": "read_message", "scope": "desktop",
            "caller": {"client": "antigravity", "peer_id": "antigravity:b1", "cwd": str(proj_b)},
            "recent": 10,
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert got["ok"]
    assert [m["id"] for m in got["inbox"]] == [m_b2["flight"]["id"]]
    assert [m["id"] for m in got["recent"]] == [fid_b1]
    assert all("项目A" not in m["summary"] for m in got["recent"])


def test_desktop_root_cwd_normalization_and_multi_project_pending(tmp_path: Path):
    """验证修复 1：
    - 根目录 '/' 规范化为未知工作区，不再卡死在 'claude:pending:/'；
    - Antigravity(cwd='/') 与项目内 Claude 双向首条消息均可正常领取；
    - 当两个不同项目同时发给 Antigravity 且 Antigravity 未传 cwd 时，不混领并返回 pending_projects 提示传 cwd。"""
    from studio.bus import handle_desktop_file_rpc

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    mailbox = tmp_path / "desktop_mailbox.json"
    hist = tmp_path / "bus_history.json"

    # 1. Antigravity 在 cwd="/" 下发给 claude -> 进 claude:pending（而非 claude:pending:/）
    s1 = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "antigravity", "peer_id": "antigravity:root1", "cwd": "/"},
            "to": "claude", "summary": "从根目录发出的首条消息",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert s1["ok"] and s1["flight"]["to_peer"] == "claude:pending"
    assert s1["flight"]["status"] == "queued"

    # 项目 A 里的 Claude 能顺利领走
    c_got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "claude", "peer_id": "claude:pa", "cwd": str(proj_a)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert c_got["ok"] and len(c_got["inbox"]) == 1
    assert c_got["inbox"][0]["id"] == s1["flight"]["id"]
    assert c_got["inbox"][0]["status"] == "delivered"

    # 2. 反向：项目 A 里的 Claude 发给 antigravity -> 进 antigravity:pending:<proj_a>
    s2 = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:pa", "cwd": str(proj_a)},
            "to": "antigravity", "summary": "项目A发给Agy的首条消息",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert s2["ok"] and s2["flight"]["to_peer"] == f"antigravity:pending:{proj_a.resolve()}"

    # 单项目等待时，cwd="/" 的 Antigravity 可直接自动领走
    a_got = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "antigravity", "peer_id": "antigravity:root1", "cwd": "/"}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert a_got["ok"] and len(a_got["inbox"]) == 1
    assert a_got["inbox"][0]["summary"] == "项目A发给Agy的首条消息"

    # 3. 两个不同项目同时发给 antigravity -> cwd="/" 的新 Agy 会话不会跨项目混领，而是拿到 pending_projects
    handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:pa", "cwd": str(proj_a)},
            "to": "antigravity", "summary": "来自项目A",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:pb", "cwd": str(proj_b)},
            "to": "antigravity", "summary": "来自项目B",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    ambig = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "antigravity", "peer_id": "antigravity:root2", "cwd": "/"}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert ambig["ok"] and ambig["inbox"] == []
    assert set(ambig.get("pending_projects") or []) == {str(proj_a.resolve()), str(proj_b.resolve())}

    # 传入显式 cwd=proj_b 后精准只领走项目 B
    exact = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "antigravity", "peer_id": "antigravity:root2", "cwd": str(proj_b)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert exact["ok"] and [m["summary"] for m in exact["inbox"]] == ["来自项目B"]


async def test_desktop_mailbox_continuity_idle_inbox_retention_and_reply_rules(tmp_path: Path):
    """验证修复 2 / 3 / 5：
    - 开关工作室（文件信箱 <-> 在线 MessageBus）无缝共享未读消息；
    - 会话空闲超 30 分钟被移出在线表时，不删除其 24 小时内的未读收件箱；
    - reply_to 不劫持显式指定的不同客户端 to；发送时状态为 queued、读取后才变 delivered。"""
    import time as _time
    from studio.bus import DESKTOP_PEER_TTL, handle_desktop_file_rpc

    mailbox = tmp_path / "desktop_mailbox.json"
    hist = tmp_path / "bus_history.json"

    # 1. 工作室关闭时用文件信箱发一条未读消息
    s1 = handle_desktop_file_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "claude", "peer_id": "claude:c1", "cwd": str(tmp_path)},
            "to": "codex", "summary": "工作室关闭时发出的未读消息",
        },
        mailbox_path=mailbox, history_path=hist,
    )
    assert s1["ok"] and s1["flight"]["status"] == "queued"

    # 2. 工作室打开，在线 MessageBus 加载同一个 mailbox_path -> 顺利领到刚才的未读消息
    online_bus = MessageBus(tmp_path / "desktop.sock", history_path=hist, mailbox_path=mailbox)
    got1 = await online_bus.handle_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "codex", "peer_id": "codex:x1", "cwd": str(tmp_path)}}
    )
    assert got1["ok"] and len(got1["inbox"]) == 1
    assert got1["inbox"][0]["summary"] == "工作室关闭时发出的未读消息"

    # 3. 修复 5：带 reply_to（来自 claude:c1）但显式写 to="antigravity"，绝不能被劫持回 claude:c1
    cross = await online_bus.handle_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "codex", "peer_id": "codex:x1", "cwd": str(tmp_path)},
            "to": "antigravity", "reply_to": s1["flight"]["id"], "summary": "转给 Agy 复核",
        }
    )
    assert cross["ok"]
    assert cross["flight"]["to_agent"] == "antigravity"
    assert cross["flight"]["to_peer"].startswith("antigravity:pending")
    assert cross["flight"]["status"] == "queued"

    # 不能给自己发消息
    self_err = await online_bus.handle_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "codex", "peer_id": "codex:x1", "cwd": str(tmp_path)},
            "to": "codex:x1", "summary": "自言自语",
        }
    )
    assert not self_err["ok"] and "不能给自己" in self_err["error"]

    # 4. 在线时发给 claude:c1 一条未读消息（初始 queued）
    s2 = await online_bus.handle_rpc(
        {
            "action": "send_message", "scope": "desktop",
            "caller": {"client": "codex", "peer_id": "codex:x1", "cwd": str(tmp_path)},
            "to": "claude:c1", "summary": "在线期间发出的未读消息",
        }
    )
    assert s2["ok"] and s2["flight"]["status"] == "queued"

    # 5. 修复 3：模拟 claude:c1 空闲超过 30 分钟被踢出活跃表，但其刚收到的未读消息必须保留
    online_bus._desktop_peers["claude:c1"]["last_seen"] = _time.time() - DESKTOP_PEER_TTL - 60
    online_bus._prune_desktop_peers()
    assert "claude:c1" not in online_bus._desktop_peers
    assert len(online_bus._desktop_inbox.get("claude:c1") or []) == 1
    online_bus._save_mailbox_state()

    # 6. 工作室关闭后切回文件信箱 -> claude:c1 依然完整领到在线期间发出的未读消息
    got2 = handle_desktop_file_rpc(
        {"action": "read_message", "scope": "desktop", "caller": {"client": "claude", "peer_id": "claude:c1", "cwd": str(tmp_path)}},
        mailbox_path=mailbox, history_path=hist,
    )
    assert got2["ok"] and [m["summary"] for m in got2["inbox"]] == ["在线期间发出的未读消息"]
    assert got2["inbox"][0]["status"] == "delivered"


async def test_studio_bus_routes_by_workspace_in_multi_project_pool(tmp_path: Path):
    """验证修复 4：多项目热池切换前台项目后，后台项目里的 AI 调 triad_bus 仍准确路由回原项目。"""
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()

    def make_fake(agent, procman, ws, **kw):
        return FakeAdapter(agent, lambda a, t: f"{ws.name}:{a}:ok", **kw)

    st_a = Studio(proj_a, adapter_factory=make_fake, lock=False)
    st_b = Studio(proj_b, adapter_factory=make_fake, lock=False)
    pool = {proj_a.resolve(): st_a, proj_b.resolve(): st_b}
    active = {"studio": st_b}  # 前台已经切到了 proj_b

    r_a = st_a.store.create_room("项目A讨论室")["id"]
    r_b = st_b.store.create_room("项目B讨论室")["id"]
    assert r_a == r_b == 1  # 同 room_id 碰撞场景

    bus = MessageBus(
        tmp_path / "studio.sock",
        get_studio=lambda: active["studio"],
        get_studio_for=lambda ws: pool.get(Path(ws).resolve()) if ws else active["studio"],
    )
    st_a.bus = bus
    st_b.bus = bus

    try:
        # 后台项目 A 的讨论室 1 调 list_peers 与 send_message（带 workspace=proj_a）
        lp = await bus.handle_rpc({
            "action": "list_peers", "scope": "studio",
            "room_id": r_a, "agent": "claude", "workspace": str(proj_a.resolve()),
        })
        assert lp["ok"] and lp["room_name"] == "项目A讨论室"

        sent = await bus.handle_rpc({
            "action": "send_message", "scope": "studio",
            "room_id": r_a, "agent": "claude", "workspace": str(proj_a.resolve()),
            "to": "codex", "summary": "仅属于项目A的内部协作",
        })
        assert sent["ok"] and sent["flight"]["workspace_path"] == str(proj_a.resolve())
        fid = sent["flight"]["id"]

        # 项目 B 的讨论室 1 不能读到项目 A 同 room_id 的 bus 消息
        leak = await bus.handle_rpc({
            "action": "read_message", "scope": "studio",
            "room_id": r_b, "agent": "claude", "workspace": str(proj_b.resolve()),
            "msg_id": fid,
        })
        assert not leak["ok"]
        assert not any(m["kind"] == "bus" for m in st_b.store.messages(r_b))
        assert any(m["kind"] == "bus" for m in st_a.store.messages(r_a))
    finally:
        await st_a.shutdown()
        await st_b.shutdown()
