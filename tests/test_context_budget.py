"""超长上下文压力测试与优化验证：
1. 串行多轮超大规模改动：验证大代码块折叠、头尾结论保留、大 Diff 改走清单+归档指针、任务内会话续聊与轮次增量 Diff；
2. 领导模式多轮超长汇报：验证老大与成员复用会话、不重复推送上一轮大块源码、总字数大幅压缩；
3. 群聊超长消息：验证 18,000 字长消息含大段代码时尾部关键问题不被截断，原文归档可读且删房自动清理；
4. 会话恢复失败兜底：验证 CLI 返回 context_reset=True 时自动回退完整 fallback_prompt。
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient

from studio import context
from studio.room import Studio
from studio.server import create_app
from tests.fakes import FakeAdapter

TEST_HOSTS = ["testserver", "127.0.0.1", "localhost"]
HDR = {"X-Studio": "1"}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
    ).stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Tester")
    _git(path, "config", "user.email", "tester@example.com")
    (path / "hotfix.py").write_text("def check(n: int) -> bool:\n    return n > 0\n", encoding="utf-8")
    _git(path, "add", "hotfix.py")
    _git(path, "commit", "-m", "init")
    return path


def _wait(fn, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timeout waiting for condition")


def _big_py_module(idx: int, lines: int = 160) -> str:
    body = [f'"""Auto-generated large module {idx}."""\n']
    for i in range(lines):
        body.append(f"def compute_{idx}_{i}(x: int) -> int:\n    return (x + {i}) * {idx + 1}\n")
    return "\n".join(body)


def _verbose_report(title: str, tail_marker: str, code_lines: int = 120, prose_repeat: int = 90) -> str:
    code = "\n".join(f"def helper_{i}(v):\n    return v + {i}" for i in range(code_lines))
    prose = "\n".join(f"- 详细分析条目 {i}：检查依赖关系、错误恢复与边界吞吐量指标。" for i in range(prose_repeat))
    return f"{title}\n\n```python\n{code}\n```\n\n{prose}\n\n最终关键结论：{tail_marker}"


def test_ultra_long_serial_coding_context_budget(tmp_path):
    """压测：1.5 万字规划 + 3.5 万字 5 文件首轮改动 + 1.2 万字汇报 + 9 千字评审 → 第 2 轮仅改 3 行 hotfix.py。"""
    repo = _init_repo(tmp_path / "repo")
    turns: list[dict] = []
    counts = {"codex": 0, "antigravity": 0}

    huge_plan = _verbose_report("架构蓝图总览", "PLAN_TAIL_CRITICAL_NOTE", code_lines=220, prose_repeat=220)
    huge_coder_r1 = _verbose_report("第 1 轮实现说明", "CODER_R1_TAIL_KEY", code_lines=190, prose_repeat=180)
    huge_review_r1 = (
        _verbose_report("第 1 轮评审明细", "REVIEW_R1_TAIL_FIX_HOTFIX", code_lines=140, prose_repeat=140)
        + "\n[CHANGES_REQUESTED: 修复 hotfix.py 零值边界]"
    )
    assert len(huge_plan) > 12_000 and len(huge_coder_r1) > 10_000 and len(huge_review_r1) > 8_000

    class StressSerialAdapter(FakeAdapter):
        async def send(self, text: str):
            turns.append({
                "agent": self.name,
                "session_id": self.session_id,
                "prompt": text,
                "prompt_len": len(text),
            })
            if self.name == "codex":
                counts["codex"] += 1
                if counts["codex"] == 1:
                    # 第 1 轮一口气写入 5 个大文件（> 35,000 字）
                    for i in range(5):
                        (self.workspace / f"module_{i}.py").write_text(_big_py_module(i, lines=140), encoding="utf-8")
                else:
                    # 第 2 轮只微调 hotfix.py 的 1 行
                    (self.workspace / "hotfix.py").write_text(
                        "def check(n: int) -> bool:\n    return n >= 0  # fixed boundary\n",
                        encoding="utf-8",
                    )
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if agent == "claude":
            return huge_plan
        if agent == "codex":
            return huge_coder_r1 if counts["codex"] == 1 else "已修复 hotfix.py 零值判断，单测通过。"
        counts["antigravity"] += 1
        return huge_review_r1 if counts["antigravity"] == 1 else "增量改动验证通过。\n[APPROVE]"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: StressSerialAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "超长串行压测"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "重构计算引擎并修复边界",
            "roles": {"claude": "planner", "codex": "coder", "antigravity": "reviewer"},
            "rounds": 2,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        done = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                     client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)

    assert len(turns) == 5  # planner → coder r1 → reviewer r1 → coder r2 → reviewer r2
    plan_turn, coder_r1, rev_r1, coder_r2, rev_r2 = turns

    # 1. 同任务内复用 session_id（codex r1==r2, antigravity r1==r2）
    assert coder_r1["session_id"] and coder_r1["session_id"] == coder_r2["session_id"]
    assert rev_r1["session_id"] and rev_r1["session_id"] == rev_r2["session_id"]

    # 2. 第 1 轮编写者收到了压缩后的规划（头尾关键点都在 + 归档文件真实可读），远小于 1.5 万字原文
    assert "PLAN_TAIL_CRITICAL_NOTE" in coder_r1["prompt"]
    assert f".studio/context/coding/{tid}/plan-claude.md" in coder_r1["prompt"]
    assert (repo / ".studio" / "context" / "coding" / tid / "plan-claude.md").read_text(encoding="utf-8") == huge_plan.strip()
    assert coder_r1["prompt_len"] < 3000

    # 3. 第 1 轮评审者收到 5 个文件的清单 + .patch 归档路径，而非把 3.5 万字 Diff 全糊进 Prompt
    for i in range(5):
        assert f"module_{i}.py" in rev_r1["prompt"]
    patch_rel = f".studio/context/coding/{tid}/r1-review-antigravity.patch"
    assert patch_rel in rev_r1["prompt"]
    patch_file = repo / patch_rel
    assert patch_file.exists() and len(patch_file.read_text(encoding="utf-8")) > 30_000
    assert "compute_0_100" not in rev_r1["prompt"]  # 大块源码没被硬塞进 Prompt
    assert "CODER_R1_TAIL_KEY" in rev_r1["prompt"]
    assert rev_r1["prompt_len"] < 5500

    # 4. 第 2 轮编写者复用会话：只收本轮精简评审意见，不再重复喂规划全文
    assert "延续本任务会话" in coder_r2["prompt"]
    assert "REVIEW_R1_TAIL_FIX_HOTFIX" in coder_r2["prompt"]
    assert "PLAN_TAIL_CRITICAL_NOTE" not in coder_r2["prompt"]
    assert coder_r2["prompt_len"] < 2800

    # 5. 第 2 轮评审者复用会话 + 轮次增量 Diff：只看到 hotfix.py 的 1 行小改动（直接内联），不重复推送首轮 5 个大文件
    assert "延续本任务会话" in rev_r2["prompt"]
    assert "hotfix.py" in rev_r2["prompt"] and "fixed boundary" in rev_r2["prompt"]
    assert "module_0.py" not in rev_r2["prompt"]
    assert rev_r2["prompt_len"] < 1500

    # 6. 量化总上下文节省比例（对比朴素全量注入至少节省 > 75%）
    total_actual = sum(t["prompt_len"] for t in turns)
    raw_diff_len = len(patch_file.read_text(encoding="utf-8"))
    naive_estimate = (
        len(huge_plan)  # coder r1
        + (len(huge_plan) + len(huge_coder_r1) + raw_diff_len)  # rev r1
        + (len(huge_plan) + len(huge_review_r1))  # coder r2
        + (len(huge_plan) + len(huge_coder_r1) + raw_diff_len)  # rev r2
    )
    saved_ratio = 1.0 - (total_actual / naive_estimate)
    assert saved_ratio > 0.80, f"expected >80% reduction, got {saved_ratio:.1%} ({total_actual} vs {naive_estimate})"

    # 7. 仓库历史与暂存区未被快照污染
    assert _git(repo, "rev-list", "--count", "HEAD") == "1"
    assert _git(repo, "diff", "--cached") == ""
    assert done["status"] == "completed"


def test_ultra_long_leader_mode_context_budget(tmp_path):
    """压测：领导模式下超长派活/汇报与两轮大改动，验证老大与成员续聊、增量验收与高比例压缩。"""
    repo = _init_repo(tmp_path / "repo")
    turns: list[dict] = []
    calls = {"claude": 0, "codex": 0}

    long_dispatch = (
        _verbose_report("总负责人统筹方案", "LEADER_DISPATCH_TAIL", code_lines=90, prose_repeat=70)
        + "\n@codex 请实现 engine_big.py\n@agy 请实现 tests_big.py"
    )
    long_worker_codex = "@claude " + _verbose_report("Codex 详细汇报", "CODEX_REPORT_TAIL", code_lines=100, prose_repeat=70)
    long_worker_agy = "@claude " + _verbose_report("Antigravity 详细汇报", "AGY_REPORT_TAIL", code_lines=100, prose_repeat=70)

    class StressLeaderAdapter(FakeAdapter):
        async def send(self, text: str):
            turns.append({"agent": self.name, "session_id": self.session_id, "prompt": text, "len": len(text)})
            if self.name == "codex":
                calls["codex"] += 1
                if calls["codex"] == 1:
                    (self.workspace / "engine_big.py").write_text(_big_py_module(1, lines=180), encoding="utf-8")
                else:
                    (self.workspace / "hotfix.py").write_text("def check(n: int) -> bool:\n    return n >= 1\n", encoding="utf-8")
            elif self.name == "antigravity":
                (self.workspace / "tests_big.py").write_text(_big_py_module(2, lines=150), encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if agent == "claude":
            calls["claude"] += 1
            if calls["claude"] == 1:
                return long_dispatch
            if calls["claude"] == 2:
                return "@codex 请把 hotfix.py 阈值改为 n >= 1。\n[CONTINUE]"
            return "全部验收完成。\n[DONE]"
        if agent == "codex":
            return long_worker_codex if calls["codex"] == 1 else "@claude hotfix.py 已更新为 n >= 1。"
        return long_worker_agy

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: StressLeaderAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "超长领导压测"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "leader",
            "prompt": "搭建大规模计算引擎并验收",
            "roles": {"claude": "leader", "codex": "worker", "antigravity": "worker"},
            "rounds": 3,
            "isolated": False,
            "workspace": str(repo),
        })
        assert resp.status_code == 202
        tid = resp.json()["id"]
        _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
              client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)

    # 6 回合：leader dispatch → codex r1 → agy r1 → leader review r1 → codex r2 → leader review r2
    assert len(turns) == 6
    l_disp, w_cx1, w_ag1, l_rev1, w_cx2, l_rev2 = turns

    # 老大 3 次调用共用同一 session_id，Codex 2 次调用共用同一 session_id
    assert l_disp["session_id"] == l_rev1["session_id"] == l_rev2["session_id"]
    assert w_cx1["session_id"] == w_cx2["session_id"]

    # 老大第 1 轮验收：复用会话 + 精简汇报（尾部关键点完整保留）+ 文件清单/补丁指针（不内联 2 万字源码）
    assert "延续本任务会话" in l_rev1["prompt"]
    assert "CODEX_REPORT_TAIL" in l_rev1["prompt"] and "AGY_REPORT_TAIL" in l_rev1["prompt"]
    assert "engine_big.py" in l_rev1["prompt"] and "tests_big.py" in l_rev1["prompt"]
    assert f".studio/context/coding/{tid}/r1-leader-diff.patch" in l_rev1["prompt"]
    assert l_rev1["len"] < 5500

    # 老大第 2 轮验收：只看第 2 轮新增的 hotfix.py 小改动，彻底不重复 engine_big.py / tests_big.py
    assert "hotfix.py" in l_rev2["prompt"] and "n >= 1" in l_rev2["prompt"]
    assert "engine_big.py" not in l_rev2["prompt"] and "tests_big.py" not in l_rev2["prompt"]
    assert l_rev2["len"] < 1500


def test_ultra_long_chat_delta_compaction_and_cleanup(tmp_path):
    """压测：群聊单条 18,000 字超长消息（含 200 行大代码块）自动折叠归档、尾部问题不丢，删房后自动清理。"""
    seen: list[str] = []
    giant_reply = (
        _verbose_report("长篇方案与完整源码", "TAIL_QUESTION_FOR_CODEX @codex", code_lines=280, prose_repeat=240)
    )
    assert len(giant_reply) > 16_000

    def script(agent, text):
        if agent == "claude":
            return giant_reply
        seen.append(text)
        return "收到尾部问题，已按需查阅。"

    st = Studio(tmp_path, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(tmp_path, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "群聊超长测试"}).json()
        r = client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude 请给出详尽方案并转交"})
        assert r.status_code == 202
        _wait(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                       if m["author"] == "codex" and m["status"] == "done"])

        assert len(seen) == 1
        codex_input = seen[0]
        # 尾部关键提问完整保留，大代码块已被折叠，整体输入远小于 18,000 字原文
        assert "TAIL_QUESTION_FOR_CODEX" in codex_input
        assert "已折叠 python 代码块" in codex_input
        assert f".studio/context/room-{room['id']}/msg-" in codex_input
        assert len(codex_input) < 4200

        ctx_dir = tmp_path / ".studio" / "context" / f"room-{room['id']}"
        archived = list(ctx_dir.glob("msg-*.md"))
        assert len(archived) == 1
        assert archived[0].read_text(encoding="utf-8") == giant_reply.strip()

        # 删除讨论室时同步清理上下文归档目录
        del_r = client.delete(
            f"/api/rooms/{room['id']}",
            params={"name": room["name"], "created": room["created"], "workspace": str(tmp_path), "permanent": "true"},
        )
        assert del_r.status_code == 200
        assert not ctx_dir.exists()


def test_coding_session_reset_falls_back_to_full_prompt(tmp_path):
    """当 CLI 第 2 轮无法恢复 session_id（context_reset=True）时，自动回退发送完整 fallback_prompt。"""
    repo = _init_repo(tmp_path / "repo")
    codex_prompts: list[str] = []

    class ResettingAdapter(FakeAdapter):
        async def start(self):
            await super().start()
            if self.name == "codex" and self._requested_sid:
                self.context_reset = True

        def __init__(self, name, script, procman, workspace, **kw):
            self._requested_sid = kw.get("session_id")
            super().__init__(name, script, procman, workspace, **kw)

        async def send(self, text: str):
            if self.name == "codex":
                codex_prompts.append(text)
            try:
                async for ev in super().send(text):
                    yield ev
            finally:
                # 模拟第 1 轮后进程意外退出，第 2 轮需要用 session_id 重建进程并触发 context_reset
                if self.name == "codex" and not self._requested_sid:
                    self._up = False

    rev_calls = {"n": 0}

    def script(agent, text):
        if agent == "codex":
            return "已完成修改。"
        rev_calls["n"] += 1
        return "请再改一下。\n[CHANGES_REQUESTED: 需补充校验]" if rev_calls["n"] == 1 else "通过。\n[APPROVE]"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: ResettingAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "回退测试"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "UNIQUE_FULL_GOAL_TOKEN",
            "roles": {"codex": "coder", "claude": "reviewer"},
            "rounds": 2,
            "isolated": False,
            "workspace": str(repo),
        })
        tid = resp.json()["id"]
        _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
              client.get(f"/api/coding/tasks/{tid}").json()["status"] == "completed" else None)

    assert len(codex_prompts) == 2
    # 因为第 2 轮触发了 context_reset=True，应自动回退到带完整任务目标的 fallback_prompt
    assert "UNIQUE_FULL_GOAL_TOKEN" in codex_prompts[1]
    assert "延续本任务会话" not in codex_prompts[1]
