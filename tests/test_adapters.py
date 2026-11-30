"""适配器生命周期测试：用 tests/fixtures 里的假 CLI 代替真实 AI（不消耗额度）。"""
import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest

from studio import config
from studio.adapters import codex, make_adapter
from studio.procman import ProcessManager

FIXTURES = Path(__file__).parent / "fixtures"
SCRIPTS = {"claude": "fake_claude.py", "codex": "fake_codex.py", "antigravity": "fake_acp.py"}


@pytest.fixture
async def pm(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    yield pm
    await pm.shutdown_all()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """把某家 CLI 换成假脚本；返回日志读取函数。"""
    log = tmp_path / "fake.log"
    monkeypatch.setenv("FAKE_LOG", str(log))

    def use(agent: str, mode: str = "", **env):
        wrapper = tmp_path / f"fake-{agent}"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURES / SCRIPTS[agent]}" "$@"\n')
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setitem(config.CLI_PATHS, agent, str(wrapper))
        monkeypatch.setenv("FAKE_MODE", mode)
        for k, v in env.items():
            monkeypatch.setenv(k, v)

        def records() -> list[dict]:
            if not log.exists():
                return []
            return [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
        return records
    return use


async def collect(gen, timeout=10) -> list:
    async def run():
        return [ev async for ev in gen]
    return await asyncio.wait_for(run(), timeout)


# B1：启动失败/被取消不能留下半初始化的进程
async def test_claude_cancelled_start_leaves_no_process(pm, fake, tmp_path):
    fake("claude", "hang_init")
    a = make_adapter("claude", pm, tmp_path)
    task = asyncio.create_task(a.ensure_started())
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert a.proc is None and pm.procs == {}


async def test_claude_restarts_cleanly_after_cancelled_start(pm, fake, tmp_path):
    fake("claude", "hang_init")
    a = make_adapter("claude", pm, tmp_path)
    task = asyncio.create_task(a.ensure_started())
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake("claude")
    evs = await collect(a.send("你好"))
    assert [e.kind for e in evs] == ["delta", "done"]
    await a.close()


async def test_acp_failed_start_leaves_no_process(pm, fake, tmp_path):
    fake("antigravity", "init_fail")
    a = make_adapter("antigravity", pm, tmp_path)
    with pytest.raises(Exception, match="init boom"):
        await a.ensure_started()
    assert a.proc is None and pm.procs == {}


@pytest.mark.parametrize("mode", ["denied_empty", "denied_cancelled", "denied_error"])
async def test_acp_permission_denial_falls_back_once_in_same_session(pm, fake, tmp_path, mode):
    rec = fake("antigravity", mode)
    adapter = make_adapter("antigravity", pm, tmp_path)
    events = await collect(adapter.send("回答我的问题"))
    assert [(e.kind, e.text) for e in events] == [
        ("status", "正在分析"), ("tool", "模拟命令"), ("status", "工具权限已拒绝"),
        ("status", "工具不可用，正在改用文字回答"), ("delta", "补充的文字回答"), ("done", ""),
    ]
    prompts = [r["params"] for r in rec() if r.get("method") == "session/prompt"]
    assert len(prompts) == 2 and prompts[0]["sessionId"] == prompts[1]["sessionId"]
    assert "不要调用工具" in prompts[1]["prompt"][0]["text"]
    answer = next(r["permission_answer"] for r in rec() if "permission_answer" in r)
    assert answer == ({"outcome": "cancelled"} if mode == "denied_cancelled"
                      else {"outcome": "selected", "optionId": "reject"})


@pytest.mark.parametrize(("mode", "sent", "last_kind"), [
    ("denied_recovers", 1, "done"), ("denied_twice", 2, "error"),
])
async def test_acp_permission_does_not_repeat_an_answer_or_retry_indefinitely(pm, fake, tmp_path, mode, sent, last_kind):
    rec = fake("antigravity", mode)
    adapter = make_adapter("antigravity", pm, tmp_path)
    events = await collect(adapter.send("问题"))
    assert events[-1].kind == last_kind
    if last_kind == "done":
        assert [e.text for e in events if e.kind == "delta"] == ["原回合已回退到文字"]
    assert sum(r.get("method") == "session/prompt" for r in rec()) == sent


async def test_acp_explicit_stop_after_permission_denial_never_retries(pm, fake, tmp_path):
    rec = fake("antigravity", "denied_wait_cancel")
    adapter = make_adapter("antigravity", pm, tmp_path)
    async with asyncio.timeout(8):
        async for event in adapter.send("问题"):
            if event.text == "工具权限已拒绝":
                await adapter.interrupt()
    assert (event.kind, event.text) == ("error", "已中断")
    assert sum(r.get("method") == "session/prompt" for r in rec()) == 1


# B2：恢复会话失败 → 换新会话并标记 context_reset
async def test_claude_unknown_resume_falls_back(pm, fake, tmp_path):
    rec = fake("claude")
    a = make_adapter("claude", pm, tmp_path, session_id="missing")
    await asyncio.wait_for(a.ensure_started(), 15)
    assert a.running and a.context_reset
    assert "--resume" not in rec()[-1]["argv"]
    evs = await collect(a.send("hi"))
    assert evs[-1].kind == "done" and a.session_id == "sess-new"
    assert len(pm.procs) == 1
    await a.close()


async def test_claude_resume_ok_no_reset(pm, fake, tmp_path):
    fake("claude")
    a = make_adapter("claude", pm, tmp_path, session_id="s1")
    await a.ensure_started()
    assert not a.context_reset
    await a.close()


async def test_claude_prewarm_restart_does_not_resume_unpersisted_session(pm, fake, tmp_path):
    """预热握手阶段 hook 带出的 session_id 尚未落盘，切模型重启后不得带 --resume 或误报 context_reset。"""
    rec = fake("claude", "init_hook_session")
    a = make_adapter("claude", pm, tmp_path)
    await a.ensure_started()
    assert a.session_id is None
    assert not a.context_reset
    # 首轮前切换模型触发重启
    a.set_model("opus", "high")
    evs = await collect(a.send("你好"))
    assert evs[-1].kind == "done"
    assert not a.context_reset
    assert a.session_id == "sess-new"
    spawns = [r["argv"] for r in rec() if "argv" in r]
    assert len(spawns) == 2
    assert all("--resume" not in argv for argv in spawns)
    await a.close()


async def test_codex_resume_fail_sets_context_reset(pm, fake, tmp_path):
    fake("codex", "resume_fail")
    a = make_adapter("codex", pm, tmp_path, session_id="old")
    await a.ensure_started()
    assert a.session_id == "t-new" and a.context_reset
    await a.close()


async def test_acp_load_fail_sets_context_reset(pm, fake, tmp_path):
    fake("antigravity", "load_fail")
    a = make_adapter("antigravity", pm, tmp_path, session_id="old")
    await a.ensure_started()
    assert a.session_id == "s-new" and a.context_reset
    await a.close()


async def test_acp_null_load_result_is_success(pm, fake, tmp_path):
    rec = fake("antigravity", "load_null")
    a = make_adapter("antigravity", pm, tmp_path, session_id="old")
    a._models = ["keep"]
    await a.ensure_started()
    assert a.session_id == "old" and not a.context_reset
    assert a._models == ["keep"]  # 加载结果里没有模型：保留之前的
    assert "session/new" not in [r["method"] for r in rec()]
    await a.close()


# B3：list_models 不能打断正在跑的进程、不能并发重复启动
async def test_list_models_does_not_restart(pm, fake, tmp_path):
    fake("claude")
    a = make_adapter("claude", pm, tmp_path)
    await a.ensure_started()
    first = a.proc
    a.set_model("sonnet", None)
    models = await a.list_models()
    assert a.proc is first and [m.id for m in models] == ["opus"]
    await a.close()


async def test_concurrent_start_spawns_once(pm, fake, tmp_path):
    rec = fake("claude")
    a = make_adapter("claude", pm, tmp_path)
    await asyncio.gather(a.list_models(), a.ensure_started(), a.list_models())
    assert len([r for r in rec() if "argv" in r]) == 1
    assert len(pm.procs) == 1
    await a.close()


# B4：Codex 只认当前回合的通知
def test_codex_belongs():
    b = codex.belongs
    assert b({"method": "item/agentMessage/delta", "params": {"turnId": "t2"}}, "th", "t2")
    assert not b({"method": "item/agentMessage/delta", "params": {"turnId": "t1"}}, "th", "t2")
    assert not b({"method": "turn/completed", "params": {"turn": {"id": "t1"}}}, "th", "t2")
    assert not b({"method": "error", "params": {"threadId": "other"}}, "th", "t2")
    assert b({"method": "__closed__", "params": {}}, "th", "t2")
    assert b({"method": "item/agentMessage/delta", "params": {"turnId": "t1"}}, "th", None)


async def test_codex_ignores_late_notifications(pm, fake, tmp_path):
    fake("codex", "late")
    a = make_adapter("codex", pm, tmp_path)
    await asyncio.wait_for(a.ensure_started(), 30)  # 先启动好，下面的 1 秒只用来模拟回合超时
    gen = a.send("第一轮")
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(gen.__anext__(), 1.0)  # 模拟调用方超时放弃
    await gen.aclose()
    assert a._turn_id is None
    evs = await collect(a.send("第二轮"))
    assert [(e.kind, e.text) for e in evs] == [("delta", "新"), ("done", "")]
    await a.close()


async def test_codex_requests_and_streams_readable_summary(pm, fake, tmp_path):
    fake("codex", "summary")
    adapter = make_adapter("codex", pm, tmp_path)
    events = await collect(adapter.send("请比较方案"))
    assert [(e.kind, e.text) for e in events] == [("summary", "可读摘要"), ("delta", "新"), ("done", "")]


async def test_codex_interrupt_before_turn_id(pm, fake, tmp_path):
    rec = fake("codex", "slow_start")
    a = make_adapter("codex", pm, tmp_path)
    await a.ensure_started()
    task = asyncio.create_task(collect(a.send("hi")))
    await asyncio.sleep(0.2)
    assert a._turn_id is None
    await a.interrupt()
    evs = await task
    assert [(e.kind, e.text) for e in evs] == [("error", "已中断")]
    assert "turn/interrupt" in [r.get("method") for r in rec()]
    await a.close()


# B5：Codex 关闭全部 MCP 服务器（用户配置的与插件带的）
@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[mcp_servers.drawio]\ncommand = "x"\n[mcp_servers.zotero]\ncommand = "x"\n'
        '[plugins."pa@market"]\nenabled = true\n[plugins."pb@market"]\nenabled = true\n')
    monkeypatch.setenv("CODEX_HOME", str(home))


def _app_argv(rec):
    return next(r["argv"] for r in rec() if r.get("argv", [None])[0] == "app-server")


async def test_codex_disables_user_mcp_servers(pm, fake, tmp_path, codex_home):
    rec = fake("codex", FAKE_MCP="drawio,zotero")
    a = make_adapter("codex", pm, tmp_path)
    await a.ensure_started()
    argv = _app_argv(rec)
    assert "mcp_servers.drawio.enabled=false" in argv and "mcp_servers.zotero.enabled=false" in argv
    assert not any(x.startswith("plugins.") for x in argv)
    assert len(pm.procs) == 1  # mcp list 进程已结束
    await a.close()


async def test_codex_disables_plugin_mcp_servers(pm, fake, tmp_path, codex_home):
    rec = fake("codex", FAKE_MCP="drawio", FAKE_MCP_PLUGIN="cua_repl")
    a = make_adapter("codex", pm, tmp_path)
    await a.ensure_started()
    argv = _app_argv(rec)
    assert "mcp_servers.drawio.enabled=false" in argv
    assert "plugins.pa@market.mcp_servers.cua_repl.enabled=false" in argv
    assert "plugins.pb@market.mcp_servers.cua_repl.enabled=false" in argv
    assert "mcp_servers.cua_repl.enabled=false" not in argv
    await a.close()


async def test_codex_skips_already_disabled_servers(pm, fake, tmp_path, codex_home):
    rec = fake("codex", FAKE_MCP="drawio", FAKE_MCP_OFF="codex_app")
    a = make_adapter("codex", pm, tmp_path)
    await a.ensure_started()
    argv = _app_argv(rec)
    assert not any("codex_app" in x for x in argv)
    await a.close()


async def test_codex_refuses_when_verification_fails(pm, fake, tmp_path, codex_home):
    rec = fake("codex", FAKE_MCP="drawio,zotero", FAKE_MCP_STUBBORN="zotero")
    a = make_adapter("codex", pm, tmp_path)
    with pytest.raises(RuntimeError, match="zotero"):
        await a.ensure_started()
    assert not any(r.get("argv", [None])[0] == "app-server" for r in rec())
    assert a.proc is None and pm.procs == {}


async def test_codex_refuses_unsafe_mcp_name(pm, fake, tmp_path, codex_home):
    fake("codex", FAKE_MCP="a.b")
    a = make_adapter("codex", pm, tmp_path)
    with pytest.raises(RuntimeError, match="MCP"):
        await a.ensure_started()
    assert a.proc is None and pm.procs == {}


# 小问题：Antigravity 切模型失败只报一次，不粘住
async def test_acp_failed_set_model_reported_once(pm, fake, tmp_path):
    rec = fake("antigravity")
    a = make_adapter("antigravity", pm, tmp_path)
    await a.ensure_started()
    a.set_model("bad", None)
    evs = await collect(a.send("1"))
    assert [e.kind for e in evs] == ["error"] and "unknown model" in evs[0].text
    evs = await collect(a.send("2"))
    assert [e.kind for e in evs] == ["delta", "done"]
    assert [r["params"].get("modelId") for r in rec() if r["method"] == "session/set_model"] == ["bad"]
    assert a.model is None
    await a.close()


async def test_acp_bad_model_at_start_does_not_break_start(pm, fake, tmp_path):
    fake("antigravity")
    a = make_adapter("antigravity", pm, tmp_path, model="bad")
    await a.ensure_started()
    evs = await collect(a.send("1"))
    assert [e.kind for e in evs] == ["error"]
    evs = await collect(a.send("2"))
    assert evs[-1].kind == "done"
    await a.close()


# 小问题：Claude 中断后统一显示“已中断”
async def test_claude_interrupt_maps_to_text(pm, fake, tmp_path):
    fake("claude", "interrupt")
    a = make_adapter("claude", pm, tmp_path)
    task = asyncio.create_task(collect(a.send("hi")))
    for _ in range(100):
        if a._in_turn:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    await a.interrupt()
    evs = await task
    assert evs[-1].kind == "error" and evs[-1].text == "已中断"
    await a.close()


# 删除 / 恢复讨论室：临时 app-server 只做 thread/archive|unarchive|delete，不开新会话、不发提示词，结束后进程关闭
@pytest.mark.parametrize("op", ["archive", "unarchive", "delete"])
async def test_codex_thread_op(pm, fake, tmp_path, codex_home, op):
    rec = fake("codex", FAKE_MCP="drawio")
    a = make_adapter("codex", pm, tmp_path, web=True)
    await a.thread_op(op, "t-123")
    methods = [r["method"] for r in rec() if "method" in r]
    assert methods == ["initialize", "initialized", f"thread/{op}"]
    assert next(r["params"] for r in rec() if r.get("method") == f"thread/{op}") == {"threadId": "t-123"}
    argv = _app_argv(rec)
    assert "mcp_servers.drawio.enabled=false" in argv and 'web_search="disabled"' in argv
    assert not a.running and pm.running() == []


async def test_codex_thread_op_error_closes_process(pm, fake, tmp_path, codex_home):
    fake("codex")
    a = make_adapter("codex", pm, tmp_path)
    with pytest.raises(Exception, match="not found"):
        await a.thread_op("archive", "gone")
    assert not a.running and pm.running() == []
