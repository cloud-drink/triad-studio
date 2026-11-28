"""阶段 1（P0 可靠性）故障回归测试：
1. 工作区 flock 实例锁（同进程/跨进程拒绝双开、切工作区遇锁返 409、关闭后释放）；
2. 启动核对清理（清无改动残留与未入库孤儿 worktree/分支，保留含未提交/已提交改动的崩溃 worktree）；
3. 串行/领导模式默认单任务 Worktree 隔离（审阅合并 + 一键放弃彻底撤销 + 脏区自动直写）；
4. 合并强版本校验、git merge-tree 只读冲突预检与 merging 崩溃恢复；
5. 看门脚本对快速 setsid 脱离进程组子进程在正常停止、崩溃强杀与子进程自退三种场景的彻底清理。
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import coding, worktree
from studio.procman import ProcessManager
from studio.room import Studio, WorkspaceLocked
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
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(path, "add", "app.py")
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


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# 1. 工作区实例锁（同进程、跨进程与切换工作区 409）
async def test_workspace_instance_lock_and_switch_conflict(tmp_path):
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()

    st1 = Studio(ws1, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    # 同进程二次打开同一工作区被拒绝，且不会破坏 st1 的流式状态
    rid = st1.store.create_room("r")["id"]
    st1.store.add_message(rid, "claude", "chat", "", status="streaming")
    with pytest.raises(WorkspaceLocked) as exc:
        Studio(ws1, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    assert exc.value.holder_pid == os.getpid()
    # 未被第二个实例误标为已中断
    assert st1.store.messages(rid)[0]["status"] == "streaming"

    # 跨进程子进程尝试打开同一工作区也被 flock 拦截
    probe = subprocess.run(
        [sys.executable, "-c",
         f"from pathlib import Path; from studio.room import Studio, WorkspaceLocked\n"
         f"try:\n    Studio(Path({str(ws1)!r}))\n    raise SystemExit(0)\n"
         f"except WorkspaceLocked:\n    raise SystemExit(42)\n"],
        capture_output=True, text=True, timeout=10,
    )
    assert probe.returncode == 42

    # 切工作区时目标工作区已被占：返回 409 且当前工作区丝毫不受影响
    st2 = Studio(ws2, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    with TestClient(create_app(ws2, st2, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        r = client.post("/api/workspace", json={"path": str(ws1)})
        assert r.status_code == 409
        assert "占用" in r.json()["detail"]
        assert client.get("/api/state").json()["workspace"] == str(ws2)

    # st1 正常关闭后锁立即释放，可以重新打开
    await st1.shutdown()
    st1_again = Studio(ws1, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    await st1_again.shutdown()


# 2. 启动核对清理：清无改动残留与未入库孤儿，保留含改动的崩溃 worktree
async def test_startup_reconcile_cleans_empty_and_preserves_dirty(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    info = await worktree.git_info(repo)
    await worktree.ensure_studio_excluded(repo)
    wt_root = repo / ".studio" / "worktrees"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    rid = st.store.create_room("崩溃恢复")["id"]

    # 场景 A：DB 里处于 running 但实际没有任何改动的崩溃 worktree（应清理）
    st.store.create_coding_task(
        task_id="t-empty", room_id=rid, mode="parallel", prompt="空任务",
        agents=["claude"], base_ref=info["head"], base_branch=info["branch"],
    )
    wt_empty = await worktree.create_worktree(repo, wt_root, "t-empty", "claude", info["head"])
    st.store.upsert_coding_candidate(
        "t-empty", "claude", branch=wt_empty["branch"], worktree_path=wt_empty["path"], status="running",
    )

    # 场景 B：DB 里处于 running 且磁盘上有未提交代码的崩溃 worktree（应自动提交并保留待审阅）
    st.store.create_coding_task(
        task_id="t-dirty", room_id=rid, mode="parallel", prompt="有改动任务",
        agents=["codex"], base_ref=info["head"], base_branch=info["branch"],
    )
    wt_dirty = await worktree.create_worktree(repo, wt_root, "t-dirty", "codex", info["head"])
    (Path(wt_dirty["path"]) / "saved.py").write_text("KEEP = True\n", encoding="utf-8")
    st.store.upsert_coding_candidate(
        "t-dirty", "codex", branch=wt_dirty["branch"], worktree_path=wt_dirty["path"], status="running",
    )

    # 场景 C：已建 worktree 但 DB 里完全没记录的孤儿（无改动 → 应清理）
    wt_orphan = await worktree.create_worktree(repo, wt_root, "t-orphan", "antigravity", info["head"])

    await st.shutdown()

    # 模拟重启：新实例拿锁 + finish_stale_streaming + reconcile_startup
    st2 = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    try:
        res = await coding.reconcile_startup(st2)
        assert res["cleaned_worktrees"] >= 2
        assert res["preserved"] == 1
        assert not Path(wt_empty["path"]).exists()
        assert not Path(wt_orphan["path"]).exists()
        assert wt_empty["branch"] not in await worktree.list_studio_branches(repo)
        assert wt_orphan["branch"] not in await worktree.list_studio_branches(repo)

        # 有改动的崩溃 worktree 完好保留，且已自动升级为 awaiting_review / ready 供用户审阅合并
        t_dirty = st2.store.get_coding_task("t-dirty", include_diff=True)
        assert t_dirty["status"] == "awaiting_review"
        cand = t_dirty["candidates"][0]
        assert cand["status"] == "ready" and cand["head_sha"]
        assert "KEEP = True" in cand["diff_text"]
    finally:
        await st2.shutdown()


# 3. 串行与领导模式默认单任务 Worktree 隔离（合并 + 一键放弃彻底撤销）
def test_serial_and_leader_default_task_worktree_isolation(tmp_path):
    repo = _init_repo(tmp_path / "repo")

    class TaskWtAdapter(FakeAdapter):
        async def send(self, text: str):
            if self.name == "claude" and self.writable:
                assert self.workspace != repo  # 必须在单任务隔离 worktree 中执行
                (self.workspace / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
            elif self.name == "codex" and self.writable:
                assert self.workspace != repo
                (self.workspace / "leader_out.py").write_text("OK = True\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    def script(agent, text):
        if "统筹派活" in text:
            return "@codex 请新增 leader_out.py"
        if "验收" in text:
            return "全部完成。\n[DONE]"
        if "代码评审" in text:
            return "通过。\n[APPROVE]"
        return "@claude 已完成"

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: TaskWtAdapter(a, script, pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "隔离串行"}).json()

        # 3a) 串行模式默认走单任务 worktree → 主工作区完好 → 一键放弃即可彻底撤销
        r1 = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "serial",
            "prompt": "把 VALUE 改为 42",
            "roles": {"claude": "coder", "codex": "reviewer"},
            "workspace": str(repo),
        })
        assert r1.status_code == 202
        tid1 = r1.json()["id"]
        t1 = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid1}").json()) if
                   client.get(f"/api/coding/tasks/{tid1}").json()["status"] == "awaiting_review" else None)
        assert t1["worktree_mode"] == "worktree"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"  # 主工作区丝毫未动
        c1 = next(c for c in t1["candidates"] if c["agent"] == "claude")
        assert c1["branch"] == f"studio/code-{tid1}-task"
        assert c1["merge_preview"]["can_merge"] is True

        # 一键放弃 → 彻底撤销且清理 worktree 与分支
        d1 = client.post(f"/api/coding/tasks/{tid1}/candidates/claude/discard?workspace={repo}")
        assert d1.status_code == 200 and d1.json()["task"]["status"] == "cancelled"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert f"studio/code-{tid1}-task" not in _git(repo, "branch")

        # 3b) 领导模式同样默认单任务 worktree → 审阅 Diff 后确认合并到主分支
        r2 = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "leader",
            "prompt": "新增 leader_out.py",
            "roles": {"claude": "leader", "codex": "worker"},
            "workspace": str(repo),
        })
        assert r2.status_code == 202
        tid2 = r2.json()["id"]
        t2 = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid2}").json()) if
                   client.get(f"/api/coding/tasks/{tid2}").json()["status"] == "awaiting_review" else None)
        assert not (repo / "leader_out.py").exists()
        lead_c = next(c for c in t2["candidates"] if c["agent"] == "claude")
        m2 = client.post(
            f"/api/coding/tasks/{tid2}/candidates/claude/merge?workspace={repo}",
            json={
                "expected_branch": t2["repo_branch"],
                "expected_base_head": t2["repo_head"],
                "expected_candidate_sha": lead_c["head_sha"],
            },
        )
        assert m2.status_code == 200 and m2.json()["task"]["status"] == "completed"
        assert (repo / "leader_out.py").read_text(encoding="utf-8") == "OK = True\n"


# 4. 合并强校验、merge-tree 冲突预检与 merging 状态崩溃恢复
async def test_merge_version_binding_preflight_and_crash_recovery(tmp_path):
    repo = _init_repo(tmp_path / "repo")

    class ConflictParallelAdapter(FakeAdapter):
        async def send(self, text: str):
            (self.workspace / "app.py").write_text(f"VALUE = '{self.name}'\n", encoding="utf-8")
            async for ev in super().send(text):
                yield ev

    st = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: ConflictParallelAdapter(a, lambda *_: "done", pm, ws, **kw))
    with TestClient(create_app(repo, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "合并强校验"}).json()
        resp = client.post("/api/coding/tasks", json={
            "room_id": room["id"],
            "mode": "parallel",
            "prompt": "并发改 app.py",
            "agents": ["claude", "codex"],
            "workspace": str(repo),
        })
        tid = resp.json()["id"]
        ready = _wait(lambda: (t := client.get(f"/api/coding/tasks/{tid}").json()) if
                      client.get(f"/api/coding/tasks/{tid}").json()["status"] == "awaiting_review" else None)
        c_claude = next(c for c in ready["candidates"] if c["agent"] == "claude")
        c_codex = next(c for c in ready["candidates"] if c["agent"] == "codex")
        assert c_claude["merge_preview"]["can_merge"] is True

        # 4a) 传入过期的 expected_base_head：拒绝合并（409）
        stale = client.post(
            f"/api/coding/tasks/{tid}/candidates/claude/merge?workspace={repo}",
            json={
                "expected_branch": ready["repo_branch"],
                "expected_base_head": "0000000000000000000000000000000000000000",
                "expected_candidate_sha": c_claude["head_sha"],
            },
        )
        assert stale.status_code == 409 and "HEAD 已更新" in stale.json()["detail"]

        # 4b) 用正确审阅版本合并 claude 成功
        ok = client.post(
            f"/api/coding/tasks/{tid}/candidates/claude/merge?workspace={repo}",
            json={
                "expected_branch": ready["repo_branch"],
                "expected_base_head": ready["repo_head"],
                "expected_candidate_sha": c_claude["head_sha"],
            },
        )
        assert ok.status_code == 200 and ok.json()["merged"] is True

        # 4c) 此时重新拉任务详情，codex 的 merge-tree 只读预检应直接报告 app.py 冲突
        after = client.get(f"/api/coding/tasks/{tid}").json()
        codex_after = next(c for c in after["candidates"] if c["agent"] == "codex")
        assert codex_after["merge_preview"]["can_merge"] is False
        assert "app.py" in codex_after["merge_preview"]["conflicts"]

        # 直接发起合并应被预检拦截（409）且主工作区保持干净
        conf = client.post(
            f"/api/coding/tasks/{tid}/candidates/codex/merge?workspace={repo}",
            json={
                "expected_branch": after["repo_branch"],
                "expected_base_head": after["repo_head"],
                "expected_candidate_sha": codex_after["head_sha"],
            },
        )
        assert conf.status_code == 409 and "app.py" in conf.json()["detail"]
        assert "VALUE = 'claude'" in (repo / "app.py").read_text(encoding="utf-8")

        # 4d) 模拟崩溃在 status='merging'：
        # Case 1：尚未真正合入 HEAD → 重启恢复为 ready
        st.store.upsert_coding_candidate(tid, "codex", status="merging", merge_base_head=after["repo_head"])

    st_rec1 = Studio(repo, adapter_factory=lambda a, pm, ws, **kw: FakeAdapter(a, lambda *_: "ok", pm, ws, **kw))
    try:
        r_rec1 = await coding.reconcile_startup(st_rec1)
        assert r_rec1["recovered_merges"] == 1
        t_rec1 = st_rec1.store.get_coding_task(tid, include_diff=False)
        assert next(c for c in t_rec1["candidates"] if c["agent"] == "codex")["status"] == "ready"

        # Case 2：模拟 git merge 已经落进 HEAD 但还没写回 DB 就崩溃 → 重启后自动补录 merged 并清理 worktree
        info2 = await worktree.git_info(repo)
        wt_ok = await worktree.create_worktree(repo, repo / ".studio" / "worktrees", "t-mrec", "claude", info2["head"])
        (Path(wt_ok["path"]) / "mrec.py").write_text("MERGED = 1\n", encoding="utf-8")
        await worktree.commit_worktree_changes(Path(wt_ok["path"]), "claude", "merge crash test")
        sha_ok = await worktree.head_sha(Path(wt_ok["path"]), wt_ok["branch"])
        await worktree.merge_branch(repo, wt_ok["branch"])
        rid2 = st_rec1.store.list_rooms()[0]["id"]
        st_rec1.store.create_coding_task(
            task_id="t-mrec", room_id=rid2, mode="parallel", prompt="已合并未写库",
            agents=["claude"], base_ref=info2["head"], base_branch=info2["branch"],
        )
        st_rec1.store.upsert_coding_candidate(
            "t-mrec", "claude", branch=wt_ok["branch"], worktree_path=wt_ok["path"],
            head_sha=sha_ok, status="merging", merge_base_head=info2["head"],
        )
        r_rec2 = await coding.reconcile_startup(st_rec1)
        assert r_rec2["recovered_merges"] == 1
        t_mrec = st_rec1.store.get_coding_task("t-mrec", include_diff=False)
        assert t_mrec["status"] == "completed"
        assert t_mrec["candidates"][0]["status"] == "merged"
        assert not Path(wt_ok["path"]).exists()
    finally:
        await st_rec1.shutdown()


# 5. 看门脚本清理快速 setsid 脱离进程组的后代（正常退出 / 子进程自退 / 父进程崩溃强杀）
DETACHED_CHILD_CODE = r"""
import os, subprocess, sys, time
pid_file, mode = sys.argv[1], sys.argv[2]
grand = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    start_new_session=True,
)
with open(pid_file, "w") as f:
    f.write(str(grand.pid))
    f.flush()
if mode == "self_exit":
    time.sleep(0.35)
    sys.exit(0)
time.sleep(60)
"""


async def test_watchdog_kills_fast_detached_grandchild_all_fault_modes(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")

    async def spawn_and_get_grandchild(tag: str, mode: str):
        pf = tmp_path / f"{tag}.pid"
        proc = await pm.spawn([sys.executable, "-c", DETACHED_CHILD_CODE, str(pf), mode], tmp_path, label=tag)
        _wait(lambda: pf.exists() and pf.read_text().strip().isdigit(), timeout=5.0)
        gpid = int(pf.read_text().strip())
        assert _pid_alive(gpid)
        # 等高频首扫（0.15s）捕获脱离进程组的孙进程
        await asyncio.sleep(0.35)
        return proc, gpid

    # 5a) 正常 terminate
    p1, g1 = await spawn_and_get_grandchild("normal", "hold")
    await pm.terminate(p1)
    _wait(lambda: not _pid_alive(g1), timeout=5.0)

    # 5b) 子进程自己退出时，脱离进程组的孙进程也必须被顺带清理
    p2, g2 = await spawn_and_get_grandchild("selfexit", "self_exit")
    await asyncio.wait_for(p2.wait(), 5.0)
    _wait(lambda: not _pid_alive(g2), timeout=5.0)

    # 5c) 模拟工作室父进程被 SIGKILL 强杀（独立子进程充当“短命工作室”拉起 watchdog 后自杀 SIGKILL）
    pf3 = tmp_path / "crash_grand.pid"
    watchdog_path = Path(__file__).resolve().parents[1] / "studio" / "watchdog.py"
    fake_studio = subprocess.Popen([
        sys.executable, "-c",
        (
            "import os, signal, subprocess, sys, time\n"
            f"wd = {str(watchdog_path)!r}\n"
            f"code = {DETACHED_CHILD_CODE!r}\n"
            f"pf = {str(pf3)!r}\n"
            "subprocess.Popen([sys.executable, '-I', wd, str(os.getpid()), sys.executable, '-c', code, pf, 'hold'], start_new_session=True)\n"
            "end = time.time() + 5\n"
            "while time.time() < end and not os.path.exists(pf):\n"
            "    time.sleep(0.05)\n"
            "time.sleep(0.4)\n"
            "os.kill(os.getpid(), signal.SIGKILL)\n"
        ),
    ])
    fake_studio.wait(timeout=8)
    assert pf3.exists() and pf3.read_text().strip().isdigit()
    g3 = int(pf3.read_text().strip())
    # 看门脚本检测到父进程已死后，应在数秒内杀光脱离进程组的孙进程
    _wait(lambda: not _pid_alive(g3), timeout=8.0)
