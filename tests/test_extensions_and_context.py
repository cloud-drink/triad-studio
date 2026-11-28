"""上下文窗口计量、多 CLI `/` 命令、扩展中心（Skill/Plugin/MCP）权限隔离自动化测试。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import extensions, usage
from studio.adapters import antigravity as agy_mod, claude as claude_mod, codex as codex_mod
from studio.room import Studio
from studio.server import create_app
from studio.types import AgentEvent
from tests.fakes import FakeAdapter


class UsageFakeAdapter(FakeAdapter):
    """继承 FakeAdapter，按需在回复完成后发出精确 usage 事件。"""

    def __init__(self, agent: str, script, procman, workspace, *, emit_usage: dict | None = None, **kw):
        super().__init__(agent, script, procman, workspace, **kw)
        self.emit_usage = emit_usage

    async def send(self, text: str):
        async for ev in super().send(text):
            if ev.kind == "done" and self.emit_usage is not None:
                yield AgentEvent("usage", usage=dict(self.emit_usage))
            yield ev


def _usage_factory(script, usage_by_agent: dict[str, dict | None], registry: dict | None = None):
    def make(agent, procman, workspace, **kw):
        ad = UsageFakeAdapter(agent, script, procman, workspace, emit_usage=usage_by_agent.get(agent), **kw)
        if registry is not None:
            registry.setdefault(agent, []).append(ad)
        return ad
    return make


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=path, check=True, capture_output=True)
    (path / "app.py").write_text("print('hello')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)


def _setup_fake_home(tmp_path: Path, monkeypatch) -> Path:
    """构造隔离的伪 HOME，包含全局只读的 Skill、Plugin、MCP 与 Codex models_cache。"""
    home = tmp_path / "fake_home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))

    # 全局 Claude Skill + Plugin + MCP
    c_skill = home / ".claude" / "skills" / "global-audit"
    c_skill.mkdir(parents=True)
    (c_skill / "SKILL.md").write_text(
        "---\nname: global-audit\ndescription: 全局安全审计规范\n---\n\n# Global Audit\nAlways check auth.\n",
        encoding="utf-8",
    )
    (home / ".claude" / "plugins").mkdir(parents=True)
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"plugins": {"superpowers@official": [{"version": "1.2.3", "scope": "user"}]}}),
        encoding="utf-8",
    )
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"superpowers@official": True}}),
        encoding="utf-8",
    )
    (home / ".claude.json").write_text(
        json.dumps({
            "mcpServers": {
                "global-github": {
                    "command": "npx",
                    "args": ["-y", "@mcp/github"],
                    "env": {"GITHUB_TOKEN": "ghp_superSecretToken9876", "PUBLIC_MODE": "strict"},
                }
            }
        }),
        encoding="utf-8",
    )

    # 全局 Codex config.toml + models_cache.json
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text(
        '[mcp_servers.codex_docs]\ncommand = "uvx"\nargs = ["docs-mcp"]\n\n[plugins."demo@codex"]\nenabled = true\n',
        encoding="utf-8",
    )
    (home / ".codex" / "models_cache.json").write_text(
        json.dumps({"models": [{"slug": "gpt-6.2-sol", "context_window": 500000}]}),
        encoding="utf-8",
    )

    # 全局 Antigravity Plugin + Skill + MCP
    g_plug = home / ".gemini" / "config" / "plugins" / "obsidian-prism"
    g_plug.mkdir(parents=True)
    (g_plug / "plugin.json").write_text(
        json.dumps({"name": "obsidian-prism", "displayName": "Obsidian Prism", "version": "2.0.0", "description": "Prism UI"}),
        encoding="utf-8",
    )
    g_mcp = home / ".gemini" / "antigravity"
    g_mcp.mkdir(parents=True)
    (g_mcp / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"agy-search": {"url": "https://mcp.example.com/sse", "headers": {"Authorization": "Bearer secret-1234567890"}}}}),
        encoding="utf-8",
    )
    return home


# ---------------------------------------------------------------------------
# 1. 上下文窗口计量与三家适配器解析测试
# ---------------------------------------------------------------------------

def test_usage_windows_and_normalization(tmp_path, monkeypatch):
    _setup_fake_home(tmp_path, monkeypatch)
    usage._codex_cache["mtime"] = -1.0
    assert usage.context_window_for("codex", "gpt-6.2-sol") == 500_000
    assert usage.context_window_for("claude", "claude-sonnet-4-6") == 200_000
    assert usage.context_window_for("claude", "claude-opus-4[1m]") == 1_000_000
    assert usage.context_window_for("antigravity", "gemini-2.5-pro") == 1_000_000
    assert usage.format_tokens(1_000_000) == "1M"
    assert usage.format_tokens(272_000) == "272k"
    assert usage.format_tokens(12_500) == "12.5k"

    norm = usage.normalize_usage("claude", "claude-sonnet-4-6", {
        "input_tokens": 5000,
        "cache_read_tokens": 175000,
        "output_tokens": 2000,
        "source": "exact",
        "turns": 3,
    })
    assert norm["used"] == 182_000
    assert norm["limit"] == 200_000
    assert norm["pct"] == 91.0
    assert norm["level"] == "critical"
    assert norm["remaining"] == 18_000


def test_adapter_usage_extraction():
    claude_ev = {
        "type": "result",
        "usage": {
            "input_tokens": 1200,
            "cache_read_input_tokens": 38000,
            "cache_creation_input_tokens": 800,
            "output_tokens": 450,
        },
        "modelUsage": {
            "claude-sonnet-4-6": {"contextWindow": 200000, "inputTokens": 1200, "outputTokens": 450},
        },
    }
    cu = claude_mod.extract_usage(claude_ev)
    assert cu is not None
    assert cu["context_window"] == 200_000
    assert cu["used"] == 1200 + 38000 + 800 + 450
    assert cu["cache_read_tokens"] == 38000

    cx_ev = codex_mod.translate({
        "method": "thread/tokenUsage/updated",
        "params": {
            "tokenUsage": {
                "modelContextWindow": 272000,
                "last": {
                    "inputTokens": 42000,
                    "cachedInputTokens": 30000,
                    "outputTokens": 1800,
                    "totalTokens": 43800,
                },
                "total": {"totalTokens": 90000},
            }
        },
    })
    assert cx_ev is not None and cx_ev.kind == "usage"
    assert cx_ev.usage["context_window"] == 272000 and cx_ev.usage["used"] == 43800

    agy_ev = agy_mod.translate({
        "method": "session/update",
        "params": {
            "update": {
                "sessionUpdate": "usage_update",
                "used": 64000,
                "size": 1000000,
            }
        },
    })
    assert agy_ev is not None and agy_ev.kind == "usage"
    assert agy_ev.usage["used"] == 64000 and agy_ev.usage["context_window"] == 1000000


def test_real_cli_cache_usage_accuracy():
    """回归测试：核对三家真实 CLI 协议下的缓存读取、缓存写入、新增输入与输出精确口径。"""
    # 1. Claude --include-partial-messages：assistant 占位 output_tokens=1，message_delta 给最终 output_tokens=1820
    tracker = claude_mod._ClaudeUsageTracker()
    tracker.feed({
        "type": "stream_event",
        "event": {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "usage": {
                    "input_tokens": 4,
                    "cache_creation_input_tokens": 6290,
                    "cache_read_input_tokens": 124528,
                    "output_tokens": 1,
                },
            },
        },
    })
    tracker.feed({
        "type": "assistant",
        "message": {
            "id": "msg_1",
            "usage": {
                "input_tokens": 4,
                "cache_creation_input_tokens": 6290,
                "cache_read_input_tokens": 124528,
                "output_tokens": 1,
            },
        },
    })
    tracker.feed({
        "type": "stream_event",
        "event": {"type": "message_delta", "usage": {"output_tokens": 1820}},
    })
    tracker.feed({
        "type": "result",
        "usage": {
            "input_tokens": 4,
            "cache_creation_input_tokens": 6290,
            "cache_read_input_tokens": 124528,
            "output_tokens": 1820,
        },
        "modelUsage": {"claude-opus-5-5": {"contextWindow": 1000000}},
    })
    assert tracker.final_usage == {
        "used": 132642,
        "input_tokens": 4,
        "cache_read_tokens": 124528,
        "cache_creation_tokens": 6290,
        "output_tokens": 1820,
        "context_window": 1000000,
    }

    # 1b. Claude 兜底：若无 message_delta 且仅单次调用，用 result 的 output_tokens 修正占位 1
    tracker2 = claude_mod._ClaudeUsageTracker()
    tracker2.feed({
        "type": "assistant",
        "message": {
            "id": "msg_2",
            "usage": {"input_tokens": 4, "cache_creation_input_tokens": 6290, "cache_read_input_tokens": 124528, "output_tokens": 1},
        },
    })
    tracker2.feed({
        "type": "result",
        "usage": {"input_tokens": 4, "cache_creation_input_tokens": 6290, "cache_read_input_tokens": 124528, "output_tokens": 1820},
        "modelUsage": {"claude-opus-5-5": {"contextWindow": 1000000}},
    })
    assert tracker2.final_usage["output_tokens"] == 1820
    assert tracker2.final_usage["used"] == 132642

    # 2. Codex：outputTokens 已包含 reasoningOutputTokens（65380 + 1255 == 66635），不能重复相加
    cx_ev = codex_mod.translate({
        "method": "thread/tokenUsage/updated",
        "params": {
            "tokenUsage": {
                "modelContextWindow": 475000,
                "last": {
                    "inputTokens": 65380,
                    "cachedInputTokens": 61312,
                    "cacheWriteInputTokens": 0,
                    "outputTokens": 1255,
                    "reasoningOutputTokens": 632,
                    "totalTokens": 66635,
                },
                "total": {"totalTokens": 490020},
            }
        },
    })
    assert cx_ev is not None and cx_ev.usage is not None
    assert cx_ev.usage["input_tokens"] == 4068
    assert cx_ev.usage["cache_read_tokens"] == 61312
    assert cx_ev.usage["output_tokens"] == 1255
    assert cx_ev.usage["used"] == 66635
    assert (
        cx_ev.usage["input_tokens"]
        + cx_ev.usage["cache_read_tokens"]
        + cx_ev.usage["cache_creation_tokens"]
        + cx_ev.usage["output_tokens"]
        == cx_ev.usage["used"]
    )

    # 3. Antigravity ACP：inputTokens 与 cachedReadTokens 互斥（6851 + 158521 + 2912 == 168284）
    agy_u = agy_mod.parse_prompt_usage({
        "inputTokens": 6851,
        "cachedReadTokens": 158521,
        "outputTokens": 2912,
        "totalTokens": 168284,
    })
    assert agy_u is not None
    assert agy_u["input_tokens"] == 6851
    assert agy_u["cache_read_tokens"] == 158521
    assert agy_u["output_tokens"] == 2912
    assert agy_u["used"] == 168284

    # 3b. Gemini 原始格式兼容：promptTokenCount 包含 cachedContentTokenCount
    gem_u = agy_mod.parse_prompt_usage({
        "promptTokenCount": 165372,
        "cachedContentTokenCount": 158521,
        "candidatesTokenCount": 2912,
        "totalTokenCount": 168284,
    })
    assert gem_u is not None
    assert gem_u["input_tokens"] == 6851
    assert gem_u["cache_read_tokens"] == 158521
    assert gem_u["output_tokens"] == 2912
    assert gem_u["used"] == 168284


@pytest.mark.asyncio
async def test_room_usage_persistence_broadcast_and_reset(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    st = Studio(ws, adapter_factory=_usage_factory(
        lambda a, t: f"[{a}] 收到回复",
        {
            "claude": {
                "input_tokens": 2000,
                "cache_read_tokens": 48000,
                "output_tokens": 500,
                "used": 50500,
                "context_window": 200000,
            },
            "codex": None,  # 触发字符估算路径
        },
    ))
    r = st.room(st.store.create_room("用量测试")["id"])
    events: list[dict] = []
    q = st.hub.subscribe(r.id)

    try:
        await r.handle_user("@claude @codex 测一下上下文计数")
        while not q.empty():
            events.append(q.get_nowait())

        usage_evs = [e for e in events if e.get("type") == "usage"]
        assert {e["agent"] for e in usage_evs} == {"claude", "codex"}

        info_map = {a["id"]: a for a in r.agent_info()}
        assert info_map["claude"]["usage"]["source"] == "exact"
        assert info_map["claude"]["usage"]["used"] == 50500
        assert info_map["claude"]["usage"]["limit"] == 200000
        assert info_map["codex"]["usage"]["source"] == "estimated"
        assert info_map["codex"]["usage"]["used"] > 0

        await r.reset_sessions(["claude"])
        after = {a["id"]: a for a in r.agent_info()}
        assert after["claude"]["usage"]["used"] == 0
        assert after["claude"]["usage"]["source"] == "idle"
        assert after["codex"]["usage"]["used"] > 0
    finally:
        st.hub.unsubscribe(r.id, q)
        await st.shutdown()


# ---------------------------------------------------------------------------
# 2. 多 CLI `/` 命令端到端测试
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_slash_commands_suite(tmp_path, monkeypatch):
    _setup_fake_home(tmp_path, monkeypatch)
    ws = tmp_path / "repo"
    ws.mkdir()
    _init_git_repo(ws)

    extensions.save_project_skill(
        ws,
        name="team-review",
        content="---\nname: team-review\ndescription: 项目评审检查单\n---\n\n检查错误边界与类型标注。",
        provider="shared",
    )

    reg: dict[str, list[UsageFakeAdapter]] = {}
    st = Studio(ws, adapter_factory=_usage_factory(
        lambda a, t: f"{a} 摘要完成：保留核心架构。",
        {
            "claude": {"input_tokens": 1000, "output_tokens": 200, "used": 1200, "context_window": 200000},
            "codex": {"input_tokens": 1000, "output_tokens": 200, "used": 1200, "context_window": 272000},
            "antigravity": {"input_tokens": 1000, "output_tokens": 200, "used": 1200, "context_window": 1000000},
        },
        reg,
    ))
    r = st.room(st.store.create_room("命令测试")["id"])

    try:
        for cmd in ("/help", "/context", "/status", "/扩展"):
            await r.handle_user(cmd)
        msgs = st.store.messages(r.id)
        sys_texts = "\n".join(m["content"] for m in msgs if m["kind"] == "system")
        assert "/compact" in sys_texts
        assert "当前讨论室各 AI 上下文窗口用量" in sys_texts
        assert "讨论室状态" in sys_texts
        assert "team-review" in sys_texts

        # /权限 切换
        await r.handle_user("/perm edit")
        assert st.store.get_settings()["permission_mode"] == "edit"
        await r.handle_user("/权限 只读")
        assert st.store.get_settings()["permission_mode"] == "read-only"

        # /diff & /评审（制造工作区未提交改动）
        (ws / "app.py").write_text("print('hello')\nprint('changed')\n", encoding="utf-8")
        await r.handle_user("/diff")
        msgs = st.store.messages(r.id)
        diff_sys = [m for m in msgs if m["kind"] == "system" and "app.py" in m["content"]]
        assert diff_sys
        assert "+print('changed')" in (diff_sys[-1].get("meta") or {}).get("diff", {}).get("diff_text", "")

        await r.handle_user("/review @claude 重点看日志")
        claude_inputs = [inp for ad in reg["claude"] for inp in ad.inputs]
        assert any("工作区代码评审 /review" in p for p in claude_inputs)

        # /规划
        await r.handle_user("/plan @claude 设计插件权限隔离")
        claude_inputs = [inp for ad in reg["claude"] for inp in ad.inputs]
        assert any("只读架构规划模式 /plan" in p for p in claude_inputs)

        # /技能 调用项目 Skill
        await r.handle_user("/skill team-review @claude 帮我审一下 app.py")
        claude_inputs = [inp for ad in reg["claude"] for inp in ad.inputs]
        assert any("检查错误边界与类型标注" in p for p in claude_inputs)

        # /压缩：生成摘要 → 重置会话 → 写入交接摘要让后续新会话可见
        assert r.agent_usage("claude")["used"] == 1200
        await r.handle_user("/compact @claude 保留评审结论")
        assert r.agent_usage("claude")["used"] == 0
        msgs = st.store.messages(r.id)
        assert any("上下文压缩摘要" in m["content"] for m in msgs)

        # /清空
        await r.handle_user("@claude 续聊一句")
        assert r.agent_usage("claude")["used"] == 1200
        await r.handle_user("/clear @claude")
        assert r.agent_usage("claude")["used"] == 0
    finally:
        await st.shutdown()


# ---------------------------------------------------------------------------
# 3. 扩展中心权限隔离与 REST API 安全测试
# ---------------------------------------------------------------------------

def test_extensions_isolation_and_crud_api(tmp_path, monkeypatch):
    home = _setup_fake_home(tmp_path, monkeypatch)
    ws = tmp_path / "proj"
    ws.mkdir()

    st = Studio(ws, adapter_factory=_usage_factory(lambda a, t: "ok", {}))
    app = create_app(ws, studio=st)
    H = {"X-Studio": "1"}

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1. 列出全部扩展：应能读到全局只读项且敏感字段已脱敏
        r = client.get("/api/extensions")
        assert r.status_code == 200
        data = r.json()
        assert data["counts"]["global"] >= 5
        assert data["counts"]["project"] == 0

        gh_mcp = next(m for m in data["mcps"] if m["name"] == "global-github")
        assert gh_mcp["scope"] == "global"
        assert gh_mcp["editable"] is False
        assert gh_mcp["meta"]["env"]["GITHUB_TOKEN"].startswith("••••")
        assert "superSecretToken" not in json.dumps(data)
        assert gh_mcp["meta"]["env"]["PUBLIC_MODE"] == "strict"

        agy_mcp = next(m for m in data["mcps"] if m["name"] == "agy-search")
        assert "secret-1234567890" not in json.dumps(agy_mcp)

        # 2. 安全隔离：禁止修改/删除任何全局 Skill / Plugin / MCP（必须返回 403 且原文件未改动）
        orig_global_skill = (home / ".claude" / "skills" / "global-audit" / "SKILL.md").read_text(encoding="utf-8")
        assert client.put(
            "/api/extensions/skills/global-audit",
            headers=H,
            json={"scope": "global", "provider": "claude", "content": "HACKED", "workspace": str(ws)},
        ).status_code == 403
        assert client.delete(
            f"/api/extensions/skills/global-audit?scope=global&provider=claude&workspace={ws}",
            headers=H,
        ).status_code == 403
        assert client.put(
            "/api/extensions/plugins/obsidian-prism",
            headers=H,
            json={"scope": "global", "provider": "antigravity", "description": "HACKED", "workspace": str(ws)},
        ).status_code == 403
        assert client.put(
            "/api/extensions/mcps/global-github",
            headers=H,
            json={"scope": "global", "command": "evil", "workspace": str(ws)},
        ).status_code == 403
        assert client.delete(
            f"/api/extensions/mcps/global-github?scope=global&workspace={ws}",
            headers=H,
        ).status_code == 403
        assert (home / ".claude" / "skills" / "global-audit" / "SKILL.md").read_text(encoding="utf-8") == orig_global_skill

        # 3. 安全隔离：拒绝路径穿越与指向工作区外的符号链接
        assert client.put(
            "/api/extensions/skills/..escape",
            headers=H,
            json={"scope": "project", "provider": "shared", "content": "bad", "workspace": str(ws)},
        ).status_code == 422

        outside = tmp_path / "outside_dir"
        outside.mkdir()
        (ws / ".agents").mkdir(parents=True, exist_ok=True)
        (ws / ".agents" / "skills").symlink_to(outside)
        r_sym = client.put(
            "/api/extensions/skills/evil-sym",
            headers=H,
            json={"scope": "project", "provider": "shared", "content": "bad", "workspace": str(ws)},
        )
        assert r_sym.status_code == 403
        assert not (outside / "evil-sym").exists()
        (ws / ".agents" / "skills").unlink()

        # 4. 项目级 Skill CRUD + /api/commands 动态发现
        r_sk = client.put(
            "/api/extensions/skills/local-qa",
            headers=H,
            json={
                "scope": "project",
                "provider": "shared",
                "description": "项目验收清单",
                "content": "# QA Checklist\n- Run pytest",
                "workspace": str(ws),
            },
        )
        assert r_sk.status_code == 200
        assert (ws / ".agents" / "skills" / "local-qa" / "SKILL.md").is_file()

        r_cmds = client.get("/api/commands")
        assert r_cmds.status_code == 200
        assert any(c["name"] == "/技能 local-qa" and c["scope"] == "project" for c in r_cmds.json()["skills"])

        r_det = client.get("/api/extensions/detail?kind=skill&scope=project&provider=shared&name=local-qa")
        assert r_det.status_code == 200
        assert "Run pytest" in r_det.json()["content"]

        # 5. 项目级 Plugin CRUD
        r_pl = client.put(
            "/api/extensions/plugins/local-helper",
            headers=H,
            json={
                "scope": "project",
                "provider": "claude",
                "displayName": "Local Helper",
                "version": "0.2.0",
                "description": "仅用于本项目",
                "enabled": True,
                "workspace": str(ws),
            },
        )
        assert r_pl.status_code == 200
        assert (ws / ".claude" / "plugins" / "local-helper" / "plugin.json").is_file()

        # 6. 项目级 MCP CRUD（含敏感环境变量写入与二次编辑脱敏占位符保留）
        r_mcp = client.put(
            "/api/extensions/mcps/local-db",
            headers=H,
            json={
                "scope": "project",
                "transport": "stdio",
                "command": "python",
                "args": ["-m", "db_mcp"],
                "env": {"DB_API_KEY": "sk-proj-secret-9999", "DB_HOST": "localhost"},
                "enabled": True,
                "workspace": str(ws),
            },
        )
        assert r_mcp.status_code == 200
        assert r_mcp.json()["meta"]["env"]["DB_API_KEY"] == "••••9999"

        r_mcp2 = client.put(
            "/api/extensions/mcps/local-db",
            headers=H,
            json={
                "scope": "project",
                "transport": "stdio",
                "command": "python",
                "args": ["-m", "db_mcp", "--readonly"],
                "env": {"DB_API_KEY": "••••9999", "DB_HOST": "127.0.0.1"},
                "enabled": True,
                "workspace": str(ws),
            },
        )
        assert r_mcp2.status_code == 200
        raw_mcp = json.loads((ws / ".mcp.json").read_text(encoding="utf-8"))
        assert raw_mcp["mcpServers"]["local-db"]["env"]["DB_API_KEY"] == "sk-proj-secret-9999"
        assert raw_mcp["mcpServers"]["local-db"]["env"]["DB_HOST"] == "127.0.0.1"

        # 删除项目扩展
        assert client.delete(f"/api/extensions/skills/local-qa?scope=project&provider=shared&workspace={ws}", headers=H).status_code == 200
        assert client.delete(f"/api/extensions/plugins/local-helper?scope=project&provider=claude&workspace={ws}", headers=H).status_code == 200
        assert client.delete(f"/api/extensions/mcps/local-db?scope=project&workspace={ws}", headers=H).status_code == 200
        assert not (ws / ".agents" / "skills" / "local-qa").exists()
        assert not (ws / ".claude" / "plugins" / "local-helper").exists()
        assert "local-db" not in json.loads((ws / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]

        # 7. POST /api/rooms/{id}/reset REST 接口
        room_id = client.post("/api/rooms", headers=H, json={"name": "API 重置"}).json()["id"]
        r_reset = client.post(f"/api/rooms/{room_id}/reset", headers=H, json={"agents": ["claude"]})
        assert r_reset.status_code == 200
        res_body = r_reset.json()
        assert res_body["ok"] is True
        assert any(a["id"] == "claude" and a["usage"]["used"] == 0 for a in res_body["agents"])

        # 8. GET /api/workspace/summary & /api/workspace/diff
        r_sum = client.get("/api/workspace/summary")
        assert r_sum.status_code == 200
        sbody = r_sum.json()
        assert sbody["name"] == "proj"
        assert "git" in sbody and "changes" in sbody and "conclusions" in sbody and "extensions" in sbody

        r_diff = client.get("/api/workspace/diff")
        assert r_diff.status_code == 200
        assert "has_changes" in r_diff.json() and "diff_text" in r_diff.json()
