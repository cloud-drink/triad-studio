"""第二期协作写代码测试：适配器可写权限、git worktree 隔离/合并/冲突回滚、串行审查流、并行确认合并流与 API。"""
from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import coding, worktree
from studio.adapters.antigravity import AntigravityAdapter, permission_answer
from studio.adapters.claude import ClaudeAdapter
from studio.adapters.codex import CodexAdapter
from studio.procman import ProcessManager
from studio.room import Studio
from studio.server import create_app
from tests.fakes import FakeAdapter

TEST_HOSTS = ["testserver", "127.0.0.1", "localhost"]
HDR = {"X-Studio": "1"}


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
    )
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Tester")
    _git(path, "config", "user.email", "tester@example.com")
    (path / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "init")
    return path


def _wait(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timeout waiting for condition")


# 1. 适配器可写权限
def test_adapter_writable_flags(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    c_ro = ClaudeAdapter(pm, tmp_path, writable=False)
    cmd_ro = c_ro.build_cmd()
    assert "dontAsk" in cmd_ro and "--disallowedTools" in cmd_ro

    c_rw = ClaudeAdapter(pm, tmp_path, writable=True)
    cmd_rw = c_rw.build_cmd()
    assert "acceptEdits" in cmd_rw and "--disallowedTools" not in cmd_rw
    tools = cmd_rw[cmd_rw.index("--allowedTools") + 1]
    assert "Edit" in tools and "Write" in tools and "Bash" in tools

    opts = [{"optionId": "rej", "kind": "reject_once"}, {"optionId": "ok", "kind": "allow_once"}]
    assert permission_answer(opts, writable=False) == {"outcome": {"outcome": "selected", "optionId": "rej"}}
    assert permission_answer(opts, writable=True) == {"outcome": {"outcome": "selected", "optionId": "ok"}}

    cx_rw = CodexAdapter(pm, tmp_path, writable=True)
    assert asyncio.run(cx_rw._on_request("item/commandExecution/requestApproval", {})) == {"decision": "accept"}
    cx_ro = CodexAdapter(pm, tmp_path, writable=False)
    assert asyncio.run(cx_ro._on_request("item/commandExecution/requestApproval", {})) == {"decision": "decline"}


# 2. 命令、审查表态与领导模式 @ 派活解析
def test_parse_coding_command_and_verdict():
    assert coding.parse_coding_command("/写代码 修复登录 @claude @codex 轮数=3") == (
        "serial", "修复登录", ["claude", "codex"], 3
    )
    assert coding.parse_coding_command("/领导写代码 重构认证 @codex 轮数=4") == (
        "leader", "重构认证", ["codex"], 4
    )
    assert coding.parse_coding_command("/并行写代码 重构缓存 @agy @codex") == (
        "parallel", "重构缓存", ["antigravity", "codex"], 2
    )
    assert coding.parse_coding_command("普通消息") is None
    assert coding.parse_review_verdict("看起来不错\n[APPROVE]") == ("approve", "")
    assert coding.parse_review_verdict("边界条件漏了\n[CHANGES_REQUESTED: 缺少空值判断]") == (
        "changes_requested", "缺少空值判断"
    )
    assert coding.parse_leader_verdict("全部验收通过。\n[DONE]") == "done"
    assert coding.parse_leader_verdict("请再补下测试。\n[CONTINUE]") == "continue"

    dispatch_text = (
        "先看一段示例代码：\n```python\n# @agy 这里只是注释不应触发\n```\n"
        "@codex 请实现 core.py\n"
        "@agy 请补写 test_core.py"
    )
    parsed = coding.extract_leader_dispatches(dispatch_text, ["codex", "antigravity"])
    assert [a for a, _ in parsed] == ["codex", "antigravity"]
    assert "core.py" in parsed[0][1] and "test_core.py" not in parsed[0][1]
    assert "test_core.py" in parsed[1][1]
    assert [a for a, _ in coding.extract_leader_dispatches("@全部 一起处理", ["codex", "antigravity"])] == [
        "codex", "antigravity"
    ]


# 3. Git worktree 隔离、合并、脏区保护与冲突自动回滚
async def test_worktree_lifecycle_and_conflict_rollback(tmp_path):
    non_git = tmp_path / "plain"
    non_git.mkdir()
    info = await worktree.git_info(non_git)
    assert info["is_git"] is False and info["error"]

    repo = _init_repo(tmp_path / "repo")
    wt_root = repo / ".studio" / "worktrees"
    info = await worktree.git_info(repo)
    assert info["is_git"] is True and info["branch"] == "main" and not info["dirty"]

    await worktree.ensure_studio_excluded(repo)
    (repo / ".studio").mkdir(exist_ok=True)
    (repo / ".studio" / "studio.db").write_text("x", encoding="utf-8")
    assert not (await worktree.git_info(repo))["dirty"]

    # 创建两个隔离 worktree 修改同一文件以触发冲突
    wt_a = await worktree.create_worktree(repo, wt_root, "t1", "claude", info["head"])
    wt_b = await worktree.create_worktree(repo, wt_root, "t1", "codex", info["head"])
    (Path(wt_a["path"]) / "app.py").write_text("def greet():\n    return 'hello from claude'\n", encoding="utf-8")
    (Path(wt_a["path"]) / "extra.txt").write_text("new file\n", encoding="utf-8")
    (Path(wt_b["path"]) / "app.py").write_text("def greet():\n    return 'hello from codex'\n", encoding="utf-8")

    assert await worktree.commit_worktree_changes(Path(wt_a["path"]), "claude", "修改问候")
    assert await worktree.commit_worktree_changes(Path(wt_b["path"]), "codex", "修改问候")
    # 主工作区仍未被触碰
    assert "return 'hello'" in (repo / "app.py").read_text(encoding="utf-8")

    diff_a = await worktree.collect_diff(Path(wt_a["path"]), info["head"], wt_a["branch"])
    assert diff_a["has_changes"] is True
    assert {f["path"] for f in diff_a["files"]} == {"app.py", "extra.txt"}

    # 主工作区脏时拒绝合并
    (repo / "dirty.txt").write_text("uncommitted", encoding="utf-8")
    with pytest.raises(worktree.GitError) as exc_dirty:
        await worktree.merge_branch(repo, wt_a["branch"])
    assert exc_dirty.value.dirty is True
    (repo / "dirty.txt").unlink()

    # 合并 claude 分支成功
    merged = await worktree.merge_branch(repo, wt_a["branch"])
    assert merged["merged"] is True and merged["commit"]
    assert "hello from claude" in (repo / "app.py").read_text(encoding="utf-8")
    assert (repo / "extra.txt").exists()

    # 再合并冲突的 codex 分支：应抛错带冲突文件列表，且自动 abort 保持主工作区干净
    with pytest.raises(worktree.GitError) as exc_conflict:
        await worktree.merge_branch(repo, wt_b["branch"])
    assert "app.py" in exc_conflict.value.conflicts
    assert not (await worktree.git_info(repo))["dirty"]
    assert "hello from claude" in (repo / "app.py").read_text(encoding="utf-8")

    # 清理 worktree 与临时分支
    await worktree.remove_worktree(repo, Path(wt_a["path"]), wt_a["branch"], wt_root)
    await worktree.remove_worktree(repo, Path(wt_b["path"]), wt_b["branch"], wt_root)
    assert not Path(wt_a["path"]).exists() and not Path(wt_b["path"]).exists()
    branches = _git(repo, "branch")
    assert "studio/code-" not in branches


# 4. 串行写代码端到端（编写 → 审查退回 → 修改 → 审查通过）
def test_serial_coding_write_review_loop(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    calls: list[tuple[str, bool, Path]] = []

    class WorkspaceWritingAdapter(FakeAdapter):
        async def send(self, text: str):
            calls.append((self.name, self.writable, self.workspace))
            if self.name == "claude" and self.writable:
                if "第 1 轮" in text:
                    (self.workspace / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
                else:
                    (self.workspace / "app.py").write_text("def greet(name='world'):\n    return f'hi {name}'\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if agent == "claude":
            return "已完成实现。"
        if agent == "codex":
            if "第 1 轮" in text:
                assert "hi" in text  # 审查者收到了真实 Diff
                return "建议支持自定义名字。\n[CHANGES_REQUESTED: 缺少 name 参数]"
            return "修改很干净。\n[APPROVE]"
        return "[APPROVE]"

    def factory(agent, procman, workspace, **kw):
        return WorkspaceWritingAdapter(agent, script, procman, workspace, **kw)

    st = Studio(repo, adapter_factory=factory)
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "开发"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "增强 greet 函数",
            "agents": ["claude", "codex"],
            "rounds": 2,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        task_id = resp.json()["id"]

        done = _wait(lambda: (t := client.get(f"/api/coding/tasks/{task_id}").json()) if
                     client.get(f"/api/coding/tasks/{task_id}").json()["status"] == "completed" else None)
        assert "审查通过" in done["summary"]
        assert "name='world'" in (repo / "app.py").read_text(encoding="utf-8")
        # claude 以可写模式运行了 2 次，codex 以只读审查运行了 2 次
        assert [(a, w) for a, w, _ in calls] == [
            ("claude", True), ("codex", False), ("claude", True), ("codex", False)
        ]
        claude_cand = next(c for c in done["candidates"] if c["agent"] == "claude")
        assert claude_cand["files"][0]["path"] == "app.py"
        assert "name='world'" in claude_cand["diff_text"]


# 5. 并行写代码端到端（每 AI 独立 git worktree → 用户检查 Diff → 确认合并 & 放弃另一个）
def test_parallel_coding_worktree_merge_and_discard(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    seen_dirs: dict[str, Path] = {}

    class ParallelWritingAdapter(FakeAdapter):
        async def send(self, text: str):
            seen_dirs[self.name] = self.workspace
            assert self.writable is True
            assert self.workspace != repo  # 必须在隔离 worktree 内，不得直接改主工作区
            if self.name == "claude":
                (self.workspace / "claude_impl.py").write_text("VALUE = 'claude'\n", encoding="utf-8")
            elif self.name == "codex":
                (self.workspace / "codex_impl.py").write_text("VALUE = 'codex'\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def factory(agent, procman, workspace, **kw):
        return ParallelWritingAdapter(agent, lambda a, t: f"{a} 在独立分支完成了实现", procman, workspace, **kw)

    st = Studio(repo, adapter_factory=factory)
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        git = client.get("/api/coding/git").json()
        assert git["is_git"] is True and git["branch"] == "main"

        room = client.post("/api/rooms", json={"name": "并行开发"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "parallel",
            "prompt": "新增各自模块",
            "agents": ["claude", "codex"],
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        task_id = resp.json()["id"]

        ready = _wait(lambda: (t := client.get(f"/api/coding/tasks/{task_id}").json()) if
                      client.get(f"/api/coding/tasks/{task_id}").json()["status"] == "awaiting_review" else None)

        # 两个 AI 在完全不同的 worktree 目录里执行，主工作区尚未被改动
        assert seen_dirs["claude"] != seen_dirs["codex"]
        assert not (repo / "claude_impl.py").exists() and not (repo / "codex_impl.py").exists()

        c_map = {c["agent"]: c for c in ready["candidates"]}
        assert c_map["claude"]["status"] == "ready" and "VALUE = 'claude'" in c_map["claude"]["diff_text"]
        assert c_map["codex"]["status"] == "ready" and "VALUE = 'codex'" in c_map["codex"]["diff_text"]

        # 用户确认合并 claude 的 worktree
        m = client.post(f"/api/coding/tasks/{task_id}/candidates/claude/merge?workspace={repo}")
        assert m.status_code == 200 and m.json()["merged"] is True
        assert (repo / "claude_impl.py").read_text(encoding="utf-8") == "VALUE = 'claude'\n"
        assert not Path(c_map["claude"]["worktree_path"]).exists()

        # 放弃并清理 codex 的 worktree
        d = client.post(f"/api/coding/tasks/{task_id}/candidates/codex/discard?workspace={repo}")
        assert d.status_code == 200
        assert not (repo / "codex_impl.py").exists()
        assert not Path(c_map["codex"]["worktree_path"]).exists()
        final = client.get(f"/api/coding/tasks/{task_id}").json()
        assert final["status"] == "completed"
        assert "studio/code-" not in _git(repo, "branch")


def test_parallel_rejected_in_non_git_workspace(tmp_path):
    st = Studio(tmp_path, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    with TestClient(create_app(tmp_path, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "非Git"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "parallel",
            "prompt": "写点代码",
            "workspace": str(tmp_path),
        })
        assert resp.status_code == 409
        # 校验失败不应往聊天流里写幽灵消息
        assert client.get(f"/api/rooms/{room['id']}/messages").json() == []


def test_coding_slash_command_and_room_delete_cleans_worktrees(tmp_path):
    repo = _init_repo(tmp_path / "repo")

    class ParallelAdapter(FakeAdapter):
        async def send(self, text: str):
            if self.writable and self.workspace != repo:
                (self.workspace / f"{self.name}.txt").write_text("ok\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: ParallelAdapter(a, lambda *_: "done", pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "命令测试"}).json()
        r = client.post(f"/api/rooms/{room['id']}/messages", json={"text": "/并行写代码 建文件 @claude"})
        assert r.status_code == 202
        tasks = _wait(lambda: [t for t in client.get(f"/api/coding/tasks?room_id={room['id']}").json()
                               if t["status"] == "awaiting_review"])
        wt_path = Path(tasks[0]["candidates"][0]["worktree_path"])
        assert wt_path.exists()

        # 删除讨论室时应一并清理残留 worktree 与临时分支
        del_r = client.delete(
            f"/api/rooms/{room['id']}",
            params={"name": room["name"], "created": room["created"], "workspace": str(repo), "permanent": "true"},
        )
        assert del_r.status_code == 200 and del_r.json()["deleted"] is True
        assert not wt_path.exists()
        assert "studio/code-" not in _git(repo, "branch")


# 6. 对话模式三级权限（只读 / 修改 / 完全）与动态切换
def test_chat_permission_modes_and_adapter_sync(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    c_full = ClaudeAdapter(pm, tmp_path, permission="full")
    assert "bypassPermissions" in c_full.build_cmd()
    assert "--disallowedTools" not in c_full.build_cmd()

    opts = [
        {"optionId": "r", "kind": "reject_once"},
        {"optionId": "o", "kind": "allow_once"},
        {"optionId": "a", "kind": "allow_always"},
    ]
    assert permission_answer(opts, permission="read-only")["outcome"]["optionId"] == "r"
    assert permission_answer(opts, permission="edit")["outcome"]["optionId"] == "o"
    assert permission_answer(opts, permission="full")["outcome"]["optionId"] == "a"

    reg = {}
    st = Studio(tmp_path, adapter_factory=lambda a, pm, ws, **kw: reg.setdefault(a, FakeAdapter(a, lambda *_: "收到", pm, ws, **kw)))
    with TestClient(create_app(tmp_path, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        assert client.get("/api/settings").json()["permission_mode"] == "read-only"
        assert client.put("/api/settings", json={"permission_mode": "invalid"}).status_code == 422

        room = client.post("/api/rooms", json={"name": "自由权限"}).json()
        client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude 你好"})
        _wait(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                       if m["author"] == "claude" and m["status"] == "done"])
        assert reg["claude"].permission == "read-only" and reg["claude"].starts == 1

        # 切换到修改模式，下一次对话自动按新权限重启并保留会话 ID
        assert client.put("/api/settings", json={"permission_mode": "edit"}).json()["permission_mode"] == "edit"
        sid = reg["claude"].session_id
        client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude 改下文件"})
        _wait(lambda: len([m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                           if m["author"] == "claude" and m["status"] == "done"]) == 2)
        assert reg["claude"].permission == "edit" and reg["claude"].starts == 2
        assert reg["claude"].session_id == sid

        # 切换到完全权限
        assert client.put("/api/settings", json={"permission_mode": "full"}).json()["permission_mode"] == "full"
        client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude 全权处理"})
        _wait(lambda: len([m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                           if m["author"] == "claude" and m["status"] == "done"]) == 3)
        assert reg["claude"].permission == "full" and reg["claude"].starts == 3


# 7. 多角色串行协作（规划 → 编写 → 测试 + 额外提示需求 + 单 AI 权限覆盖）
def test_serial_multi_role_planner_coder_tester(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    trace: list[tuple[str, str]] = []

    class RoleAdapter(FakeAdapter):
        async def send(self, text: str):
            trace.append((self.name, self.permission))
            if self.name == "claude":
                assert "PLANNER_EXTRA_RULE" in text
            if self.name == "codex" and self.writable:
                assert "BLUEPRINT_TOKEN" in text  # 编写者收到规划蓝图
                assert "CODER_EXTRA_RULE" in text  # 编写者收到额外提示需求
                (self.workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            if self.name == "antigravity" and self.writable:
                assert "calc.py" in text  # 测试者收到真实 Diff
                assert "TESTER_EXTRA_RULE" in text
                (self.workspace / "test_calc.py").write_text("from calc import add\nassert add(1, 2) == 3\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if agent == "claude":
            return "BLUEPRINT_TOKEN：新增 calc.py 并提供 add 函数。"
        if agent == "codex":
            return "已实现 calc.py。"
        return "已补充 test_calc.py，测试通过。\n[APPROVE]"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: RoleAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "多角色串行"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "实现加法模块并验证",
            "roles": {"claude": "planner", "codex": "coder", "antigravity": "tester"},
            "agent_prompts": {
                "claude": "PLANNER_EXTRA_RULE：输出简洁步骤",
                "codex": "CODER_EXTRA_RULE：保持纯函数实现",
                "antigravity": "TESTER_EXTRA_RULE：覆盖负数与零",
            },
            "permissions": {"codex": "full"},
            "rounds": 2,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        done = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                     client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)
        assert trace == [("claude", "read-only"), ("codex", "full"), ("antigravity", "edit")]
        assert done["roles"] == {"claude": "planner", "codex": "coder", "antigravity": "tester"}
        assert done["agent_prompts"]["codex"] == "CODER_EXTRA_RULE：保持纯函数实现"
        assert done["permissions"] == {"codex": "full"}
        assert (repo / "calc.py").exists() and (repo / "test_calc.py").exists()
        c_map = {c["agent"]: c for c in done["candidates"]}
        assert c_map["claude"]["role"] == "planner"
        assert c_map["codex"]["role"] == "coder" and len(c_map["codex"]["files"]) == 2
        assert c_map["antigravity"]["role"] == "tester"


# 8. 并行独立任务协作（无需角色，按模型直接分配专属任务，隔离 Worktree 并逐个合并）
def test_parallel_per_agent_tasks_and_multi_merge(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    trace: list[tuple[str, str, bool]] = []

    class ParallelTaskAdapter(FakeAdapter):
        async def send(self, text: str):
            trace.append((self.name, self.permission, self.workspace != repo))
            if self.name == "claude":
                assert "TASK_FOR_CLAUDE_API" in text
                (self.workspace / "api_export.py").write_text("EXPORT = True\n", encoding="utf-8")
            elif self.name == "codex":
                assert "TASK_FOR_CODEX_UI" in text
                (self.workspace / "ui_export.js").write_text("export const btn = true;\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: ParallelTaskAdapter(a, lambda ag, _: f"{ag} 完成专属任务", pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "并行分工"}).json()
        # 公共 prompt 留空，完全靠各 AI 的独立任务启动
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "parallel",
            "prompt": "",
            "agents": ["claude", "codex"],
            "agent_prompts": {
                "claude": "TASK_FOR_CLAUDE_API：实现后端导出模块",
                "codex": "TASK_FOR_CODEX_UI：实现前端导出按钮",
            },
            "permissions": {"codex": "full"},
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        ready = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                      client.get(f"/api/coding/tasks/{tid}").json()["status"] == "awaiting_review" else None)
        assert sorted(trace) == sorted([
            ("claude", "edit", True),
            ("codex", "full", True),
        ])
        assert ready["prompt"].startswith("并行分工")
        c_map = {c["agent"]: c for c in ready["candidates"]}
        assert c_map["claude"]["agent_prompt"].startswith("TASK_FOR_CLAUDE_API")
        assert c_map["codex"]["agent_prompt"].startswith("TASK_FOR_CODEX_UI")

        # 两个互不冲突的独立任务分支依次合并到主分支
        m1 = client.post(f"/api/coding/tasks/{tid}/candidates/claude/merge?workspace={repo}")
        assert m1.status_code == 200 and m1.json()["task"]["status"] == "awaiting_review"
        m2 = client.post(f"/api/coding/tasks/{tid}/candidates/codex/merge?workspace={repo}")
        assert m2.status_code == 200 and m2.json()["task"]["status"] == "completed"
        assert (repo / "api_export.py").read_text(encoding="utf-8") == "EXPORT = True\n"
        assert (repo / "ui_export.js").read_text(encoding="utf-8") == "export const btn = true;\n"


# 9. 串行领导模式（总负责人 @ 派活 → 成员执行并 @老大 汇报 → 老大定向追派 → 最终向用户总汇报）
def test_leader_mode_at_dispatch_report_and_final_summary(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    trace: list[tuple[str, str]] = []
    leader_calls = {"n": 0}
    codex_calls = {"n": 0}
    slash_phase = {"on": False}

    class LeaderTeamAdapter(FakeAdapter):
        async def send(self, text: str):
            if slash_phase["on"]:
                async for ev in super().send(text):
                    yield ev
                return
            trace.append((self.name, self.permission))
            if self.name == "claude":
                leader_calls["n"] += 1
                if leader_calls["n"] == 1:
                    assert "SPECIALTY_BACKEND" in text and "SPECIALTY_TESTS" in text
            elif self.name == "codex":
                codex_calls["n"] += 1
                if codex_calls["n"] == 1:
                    assert "实现 core.py" in text
                    (self.workspace / "core.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
                else:
                    assert "支持负数校验" in text
                    (self.workspace / "core.py").write_text(
                        "def double(x):\n    if x < 0:\n        raise ValueError('neg')\n    return x * 2\n",
                        encoding="utf-8",
                    )
            elif self.name == "antigravity":
                assert "编写 test_core.py" in text
                (self.workspace / "test_core.py").write_text("from core import double\nassert double(3) == 6\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if slash_phase["on"]:
            return "巡检完成。\n[DONE]"
        if agent == "claude":
            if leader_calls["n"] == 1:
                return "整体方案已明确：\n@codex 请实现 core.py 的 double 函数。\n@agy 请编写 test_core.py 覆盖基础用例。"
            if leader_calls["n"] == 2:
                assert "core.py" in text and "test_core.py" in text
                return "@codex 收到汇报，请补充支持负数校验逻辑。\n[CONTINUE]"
            return "最终汇报：Codex 已实现并完善 core.py，Antigravity 已补充 test_core.py，全部验收通过。\n[DONE]"
        if agent == "codex":
            return "@claude 已完成 core.py 改动。" if codex_calls["n"] == 1 else "@claude 已补充负数校验。"
        return "@claude 已完成 test_core.py 编写。"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: LeaderTeamAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "领导模式"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "leader",
            "prompt": "实现 double 模块与单测",
            "roles": {"claude": "leader", "codex": "worker", "antigravity": "worker"},
            "agent_prompts": {
                "claude": "严格把关边界条件",
                "codex": "SPECIALTY_BACKEND：负责核心逻辑",
                "antigravity": "SPECIALTY_TESTS：负责测试用例",
            },
            "rounds": 3,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        done = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                     client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)

        # 第 1 轮：老大派活 → Codex & Antigravity 依次执行汇报 → 老大验收并仅 @codex 追派
        # 第 2 轮：仅 Codex 修改汇报 → 老大验收并输出 [DONE] 最终汇报
        assert trace == [
            ("claude", "read-only"),
            ("codex", "edit"),
            ("antigravity", "edit"),
            ("claude", "read-only"),
            ("codex", "edit"),
            ("claude", "read-only"),
        ]
        c_map = {c["agent"]: c for c in done["candidates"]}
        assert c_map["claude"]["role"] == "leader"
        assert "最终汇报" in c_map["claude"]["summary"]
        assert {f["path"] for f in c_map["claude"]["files"]} == {"core.py", "test_core.py"}
        assert "raise ValueError('neg')" in c_map["claude"]["diff_text"]
        assert c_map["codex"]["role"] == "worker" and "@claude" in c_map["codex"]["summary"]
        assert c_map["antigravity"]["role"] == "worker" and "@claude" in c_map["antigravity"]["summary"]

        # 确认聊天消息流中保留了真实的相互 @ 协作记录
        msgs = client.get(f"/api/rooms/{room['id']}/messages").json()
        chat_texts = [m["content"] for m in msgs if m["kind"] == "chat"]
        assert any("@codex" in t and "@agy" in t for t in chat_texts)
        assert any(t.startswith("@claude") for t in chat_texts)

        # 顺带验证 /领导写代码 斜杠命令只点名 1 位时自动以该 AI 为老大、其余两位为成员
        slash_phase["on"] = True
        slash_r = client.post(f"/api/rooms/{room['id']}/messages", json={"text": "/领导写代码 巡检仓库 @codex 轮数=1"})
        assert slash_r.status_code == 202
        tasks = _wait(lambda: [t for t in client.get(f"/api/coding/tasks?room_id={room['id']}").json()
                               if t["id"] != tid and t["status"] == "completed"])
        assert tasks[0]["mode"] == "leader"
        assert tasks[0]["roles"] == {"codex": "leader", "claude": "worker", "antigravity": "worker"}


# 10. 领导模式纯 triad_bus 消息传递协作（零 @ 点名）+ 协作中途用户插话提建议
def test_leader_mode_triad_bus_messaging_and_mid_task_user_notes(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    bus_holder: dict = {}
    room_holder: dict = {}
    turn_counts = {"claude": 0, "codex": 0}
    seen_codex_prompts: list[str] = []
    seen_leader_prompts: list[str] = []
    injected_note = {"done": False}
    dispatch_fids: list[str] = []

    class BusLeaderAdapter(FakeAdapter):
        async def send(self, text: str):
            assert self.bus_config is not None
            bus = bus_holder["bus"]
            rid = room_holder["id"]
            ws_str = str(repo.resolve())
            if self.name == "claude":
                turn_counts["claude"] += 1
                seen_leader_prompts.append(text)
                if turn_counts["claude"] == 1:
                    # 总负责人完全不使用 @，直接调用 triad_bus.send_message 派活并带 refs
                    r = await bus.handle_rpc({
                        "action": "send_message", "scope": "studio",
                        "room_id": rid, "agent": "claude", "workspace": ws_str,
                        "to": "codex",
                        "summary": "请新增 math_util.py 实现 safe_div(a, b)",
                        "refs": ["app.py"],
                    })
                    assert r["ok"]
                    dispatch_fids.append(r["flight"]["id"])
                elif turn_counts["claude"] == 2:
                    # 验收阶段收到成员通过总线回传的精简汇报，也收到用户中途补充的建议
                    assert "已完成 safe_div" in text and "math_util.py" in text
                    assert "除以零返回 None 而不是抛异常" in text
                    r = await bus.handle_rpc({
                        "action": "send_message", "scope": "studio",
                        "room_id": rid, "agent": "claude", "workspace": ws_str,
                        "to": "codex",
                        "summary": "按用户建议改为除零返回 None",
                        "refs": ["math_util.py"],
                    })
                    assert r["ok"]
                    dispatch_fids.append(r["flight"]["id"])
            elif self.name == "codex":
                turn_counts["codex"] += 1
                seen_codex_prompts.append(text)
                if turn_counts["codex"] == 1:
                    assert "实现 safe_div(a, b)" in text and "`app.py`" in text
                    (self.workspace / "math_util.py").write_text("def safe_div(a, b):\n    return a / b\n", encoding="utf-8")
                    # 模拟用户在第 1 轮成员执行期间中途插话提建议
                    if not injected_note["done"]:
                        injected_note["done"] = True
                        await st.room(rid).handle_user("补充建议：除以零返回 None 而不是抛异常")
                    r = await bus.handle_rpc({
                        "action": "send_message", "scope": "studio",
                        "room_id": rid, "agent": "codex", "workspace": ws_str,
                        "to": "claude",
                        "summary": "已完成 safe_div 基础实现",
                        "refs": ["math_util.py"],
                        "reply_to": dispatch_fids[-1],
                    })
                    assert r["ok"]
                else:
                    assert "改为除零返回 None" in text
                    (self.workspace / "math_util.py").write_text(
                        "def safe_div(a, b):\n    return None if b == 0 else a / b\n", encoding="utf-8"
                    )
                    r = await bus.handle_rpc({
                        "action": "send_message", "scope": "studio",
                        "room_id": rid, "agent": "codex", "workspace": ws_str,
                        "to": "claude",
                        "summary": "已按用户建议改为除零返回 None",
                        "refs": ["math_util.py"],
                        "reply_to": dispatch_fids[-1],
                    })
                    assert r["ok"]
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if agent == "claude":
            if turn_counts["claude"] == 1:
                return "已拆解任务并通过消息总线派发给 Codex。"
            if turn_counts["claude"] == 2:
                return "已采纳用户建议，继续通过消息总线通知 Codex 修改。\n[CONTINUE]"
            return "全部达标，已按用户建议完成 safe_div（除零返回 None）。\n[DONE]"
        return "已落地并通过消息总线回报总负责人。"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: BusLeaderAdapter(a, script, pm, ws, **kw))
    app = create_app(repo, st, allowed_hosts=TEST_HOSTS)
    bus_holder["bus"] = app.state.bus
    with TestClient(app, headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "消息总线领导模式"}).json()
        room_holder["id"] = room["id"]
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "leader",
            "prompt": "新增安全除法工具模块",
            "roles": {"claude": "leader", "codex": "worker", "antigravity": "skip"},
            "rounds": 3,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        done = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                     client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)

        assert turn_counts == {"claude": 3, "codex": 2}
        assert "return None if b == 0" in (repo / "math_util.py").read_text(encoding="utf-8")

        msgs = client.get(f"/api/rooms/{room['id']}/messages").json()
        bus_msgs = [m for m in msgs if m["kind"] == "bus"]
        # 至少有 4 条真实总线飞递卡片（两轮派活 + 两轮回报），且均已送达
        assert len(bus_msgs) == 4
        assert all(m["meta"]["flight"]["status"] in ("delivered", "replied") for m in bus_msgs)
        # 用户中途插话已被立刻确认并入协作，而不是任务结束后触发普通聊天回复
        assert any("已收到你的中途建议" in m["content"] for m in msgs if m["kind"] == "system")
        assert len([m for m in msgs if m["author"] == "claude" and m["kind"] == "chat"]) == 3


# 11. 串行流水线中途插话提建议自动带入下一阶段
def test_serial_mode_mid_task_user_suggestion(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    room_holder: dict = {}
    reviewer_prompts: list[str] = []
    injected = {"done": False}

    class SerialNoteAdapter(FakeAdapter):
        async def send(self, text: str):
            if self.name == "claude":
                (self.workspace / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
                if not injected["done"]:
                    injected["done"] = True
                    await st.room(room_holder["id"]).handle_user("请顺便检查类型注解是否完整")
            elif self.name == "codex":
                reviewer_prompts.append(text)
            async for ev in super().send(text):
                yield ev

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: SerialNoteAdapter(
        a, lambda ag, _t: "已修改。" if ag == "claude" else "已按用户建议核查类型注解。\n[APPROVE]",
        pm, ws, **kw,
    ))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "串行插话"}).json()
        room_holder["id"] = room["id"]
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "更新 VALUE",
            "agents": ["claude", "codex"],
            "rounds": 2,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        _wait(lambda: t if (t := client.get(f"/api/coding/tasks/{tid}").json())["status"] == "completed" else None)
        assert reviewer_prompts and "请顺便检查类型注解是否完整" in reviewer_prompts[0]
