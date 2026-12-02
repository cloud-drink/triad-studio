"""自由对话自动调度：主理 AI 通过 triad_bus 的 start_discussion / start_coding 自主切换协作模式。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from studio import mcp_bus, prompts
from studio.bus import MessageBus
from studio.mcp_install import STUDIO_MCP_TOOLS
from studio.room import Studio
from tests.fakes import fake_factory


def _setup(tmp_path: Path, script):
    reg: dict = {}
    st = Studio(tmp_path, adapter_factory=fake_factory(script, reg), lock=False)
    bus = MessageBus(tmp_path / "bus.sock", get_studio=lambda: st)
    st.bus = bus
    return st, bus, reg


async def _drain(st: Studio) -> None:
    for _ in range(20):
        pending = [t for t in list(st.tasks) if not t.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


def test_mode_tools_exposed_and_allowed():
    names = {t["name"] for t in mcp_bus._tools_for("studio")}
    assert {"start_discussion", "start_coding"} <= names
    assert "mcp__triad_bus__start_discussion" in STUDIO_MCP_TOOLS
    assert "mcp__triad_bus__start_coding" in STUDIO_MCP_TOOLS
    # 桌面域不允许切换讨论室模式
    assert "start_discussion" not in {t["name"] for t in mcp_bus._tools_for("desktop")}


def test_lead_preamble_mentions_dispatch():
    lead = prompts.preamble("claude", "r", lead=True)
    other = prompts.preamble("codex", "r", lead=False)
    assert "start_discussion" in lead and "主理" in lead
    assert "start_discussion" in other and "主理 AI 负责分派" in other


def test_lead_switches_free_chat_into_discussion(tmp_path: Path):
    async def run():
        holder: dict = {}

        def script(agent, text):
            if agent == "claude" and "[你]" in text and "结构化讨论" not in text and not holder.get("fired"):
                holder["fired"] = True
                holder["task"] = asyncio.get_running_loop().create_task(holder["bus"].handle_rpc({
                    "action": "start_discussion", "scope": "studio", "room_id": holder["rid"],
                    "agent": "claude", "question": "缓存层用 Redis 还是本地 LRU？",
                    "agents": ["claude", "codex"], "rounds": 1, "reason": "需要权衡",
                }))
                return "这个问题值得大家一起讨论，我已发起讨论。"
            return f"{agent} 的观点"

        st, bus, reg = _setup(tmp_path, script)
        holder["bus"] = bus
        rid = st.store.create_room("自动调度")["id"]
        holder["rid"] = rid
        room = st.room(rid)
        try:
            await room.handle_user("帮我想想缓存层怎么选")
            res = await holder["task"]
            assert res["ok"] and res["mode"] == "discussion"
            assert res["agents"] == ["claude", "codex"]
            # 讨论进行中再次切换会被拒绝
            again = await bus.handle_rpc({
                "action": "start_coding", "scope": "studio", "room_id": rid,
                "agent": "claude", "task": "x"})
            assert not again["ok"]
            await _drain(st)
            msgs = st.store.messages(rid)
            cards = [m for m in msgs if m["kind"] == "mode"]
            assert len(cards) == 1
            meta = cards[0]["meta"]["mode"]
            assert meta["kind"] == "discussion" and meta["origin"] == "claude"
            assert meta["status"] == "done" and meta["conclusion"]
            # 只有被选中的 AI 参与，Antigravity 没有被拉进来
            authors = {m["author"] for m in msgs if m["kind"] == "chat"}
            assert "antigravity" not in authors and {"claude", "codex"} <= authors
            assert room.discussion is None and room.status()["mode"] == "chat"
            # 被拉进讨论的 Codex 能看到用户原始诉求
            codex_inputs = "\n".join(reg["codex"][0].inputs)
            assert "帮我想想缓存层怎么选" in codex_inputs
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_start_discussion_validation(tmp_path: Path):
    async def run():
        st, bus, _ = _setup(tmp_path, lambda a, t: "ok")
        rid = st.store.create_room("校验")["id"]
        try:
            r1 = await bus.handle_rpc({"action": "start_discussion", "scope": "studio",
                                       "room_id": rid, "agent": "claude", "question": ""})
            assert not r1["ok"]
            r2 = await bus.handle_rpc({"action": "start_discussion", "scope": "studio",
                                       "room_id": rid, "agent": "claude", "question": "q",
                                       "agents": ["codex"]})
            assert not r2["ok"] and "2 位" in r2["error"]
            r3 = await bus.handle_rpc({"action": "start_coding", "scope": "studio",
                                       "room_id": rid, "agent": "claude", "task": "t", "mode": "weird"})
            assert not r3["ok"]
            # 非 Git 目录无法并行
            r4 = await bus.handle_rpc({"action": "start_coding", "scope": "studio",
                                       "room_id": rid, "agent": "claude", "task": "t", "mode": "parallel"})
            assert not r4["ok"] and "Git" in r4["error"]
            assert not [m for m in st.store.messages(rid) if m["kind"] == "mode"]
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_start_coding_posts_mode_card(tmp_path: Path):
    async def run():
        st, bus, _ = _setup(tmp_path, lambda a, t: "完成 [APPROVE]")
        rid = st.store.create_room("写代码")["id"]
        try:
            res = await bus.handle_rpc({"action": "start_coding", "scope": "studio", "room_id": rid,
                                        "agent": "claude", "task": "给 README 加一行说明",
                                        "mode": "serial", "agents": ["codex", "claude"], "rounds": 1})
            assert res["ok"] and res["coding_mode"] == "serial" and res["task_id"]
            card = [m for m in st.store.messages(rid) if m["kind"] == "mode"][0]
            assert card["meta"]["mode"]["task_id"] == res["task_id"]
            assert card["meta"]["mode"]["agents"][0] == "codex"
            await _drain(st)
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_coding_mode_card_tracks_task_status(tmp_path: Path):
    async def run():
        st, bus, _ = _setup(tmp_path, lambda a, t: "完成 [APPROVE]")
        rid = st.store.create_room("状态同步")["id"]
        try:
            res = await bus.handle_rpc({"action": "start_coding", "scope": "studio", "room_id": rid,
                                        "agent": "claude", "task": "改一行", "agents": ["claude", "codex"],
                                        "rounds": 1})
            await _drain(st)
            task = st.store.get_coding_task(res["task_id"], include_diff=False)
            card = [m for m in st.store.messages(rid) if m["kind"] == "mode"][0]
            assert card["meta"]["mode"]["status"] == task["status"]
            assert task["status"] != "queued"
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_cli_mounts_allow_studio_tools_without_touching_user_names(tmp_path: Path):
    """真实 CLI 验收发现的两处问题的回归：Codex 需免审批，Antigravity 需避开用户全局同名 triad_bus。"""
    from studio.adapters.antigravity import AntigravityAdapter
    from studio.mcp_install import AGY_STUDIO_SERVER_NAME, agy_bus_server, codex_bus_flags

    flags = codex_bus_flags(sock_path=tmp_path / "s.sock", room_id=1)
    assert 'mcp_servers.triad_bus.default_tools_approval_mode="approve"' in flags
    srv = agy_bus_server(sock_path=tmp_path / "s.sock", room_id=1)
    assert srv["name"] == AGY_STUDIO_SERVER_NAME != "triad_bus"

    ad = AntigravityAdapter.__new__(AntigravityAdapter)
    ad.bus_config = {"sock": str(tmp_path / "s.sock"), "room_id": 1}
    out = ad._studio_bus_text("请调用 `triad_bus.send_message`")
    assert out.startswith("请调用 `triad_bus.send_message`")  # 正文（含用户原话）不被改写
    assert "`triad_room`" in out and "外部桌面域" in out
    from studio.adapters.antigravity import _is_studio_bus_call
    assert _is_studio_bus_call({"kind": "other"}, "triad_room: send_message")
    assert not _is_studio_bus_call({"kind": "execute"}, "echo triad_room send_message")
    assert not _is_studio_bus_call({"kind": "edit"}, "write send_message.py")
    ad.bus_config = None
    assert ad._studio_bus_text("triad_bus") == "triad_bus"


def test_stale_mode_cards_settled_after_restart(tmp_path: Path):
    """工作室崩溃/退出后重启：讨论卡片标为已停止，写代码卡片对齐任务真实状态。"""
    st, bus, _ = _setup(tmp_path, lambda a, t: "ok")
    rid = st.store.create_room("重启")["id"]
    st.store.create_coding_task(task_id="t1", room_id=rid, mode="serial", prompt="p", agents=["claude"])
    st.store.update_coding_task("t1", status="running")
    st.store.add_message(rid, "claude", "mode", "讨论", meta={"mode": {"kind": "discussion", "status": "running"}})
    st.store.add_message(rid, "claude", "mode", "写", meta={"mode": {"kind": "coding", "task_id": "t1", "status": "running"}})
    st.store.close()
    st2 = Studio(tmp_path, adapter_factory=lambda *a, **k: None, lock=False)
    cards = [m["meta"]["mode"] for m in st2.store.messages(rid) if m["kind"] == "mode"]
    assert cards[0]["status"] == "stopped"
    assert cards[1]["status"] == st2.store.get_coding_task("t1", include_diff=False)["status"] == "cancelled"
    assert st2.store.find_mode_card(rid, "t1") is not None
    st2.store.close()


def test_concurrent_mode_requests_only_one_accepted(tmp_path: Path):
    """独立审查发现：写代码任务排队等锁期间 room.coding 仍为空，重复/并发的切换请求不能都被受理。"""
    async def run():
        st, bus, _ = _setup(tmp_path, lambda a, t: "完成 [APPROVE]")
        rid = st.store.create_room("并发")["id"]
        room = st.room(rid)
        try:
            async with room.lock:  # 模拟主理 AI 本轮仍持有讨论室锁
                reqs = [
                    {"action": "start_coding", "scope": "studio", "room_id": rid, "agent": "claude",
                     "task": "改一行", "agents": ["claude", "codex"], "rounds": 1},
                    {"action": "start_discussion", "scope": "studio", "room_id": rid, "agent": "claude",
                     "question": "q", "agents": ["claude", "codex"]},
                    {"action": "start_coding", "scope": "studio", "room_id": rid, "agent": "claude",
                     "task": "再改一行"},
                ]
                res = await asyncio.gather(*(bus.handle_rpc(r) for r in reqs))
                assert [r["ok"] for r in res] == [True, False, False]
                assert room.status()["mode"].startswith("coding")
            await _drain(st)
            assert room.pending_mode is None and room.status()["mode"] == "chat"
            assert len([m for m in st.store.messages(rid) if m["kind"] == "mode"]) == 1
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())


def test_queued_coding_cancelled_while_waiting_for_lock(tmp_path: Path):
    async def run():
        st, bus, _ = _setup(tmp_path, lambda a, t: "完成 [APPROVE]")
        rid = st.store.create_room("排队取消")["id"]
        room = st.room(rid)
        try:
            await room.lock.acquire()
            res = await bus.handle_rpc({"action": "start_coding", "scope": "studio", "room_id": rid,
                                        "agent": "claude", "task": "改一行", "rounds": 1})
            await asyncio.sleep(0.05)
            for t in list(st.tasks):
                t.cancel()
            await asyncio.gather(*list(st.tasks), return_exceptions=True)
            room.lock.release()
            assert st.store.get_coding_task(res["task_id"], include_diff=False)["status"] == "cancelled"
            card = [m for m in st.store.messages(rid) if m["kind"] == "mode"][0]
            assert card["meta"]["mode"]["status"] == "cancelled"
            assert room.pending_mode is None
        finally:
            await bus.close()
            await st.shutdown()

    asyncio.run(run())
