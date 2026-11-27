import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from studio.procman import WATCHDOG, ProcessManager

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_dead(pgid: int, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not group_alive(pgid):
            return True
        time.sleep(0.1)
    return False


async def test_spawn_and_terminate(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(["sleep", "60"], tmp_path, label="sleep")
    assert group_alive(proc.pid)
    assert str(proc.pid) in json.loads((tmp_path / "pids.json").read_text())
    assert len(pm.running()) == 1
    await pm.terminate(proc)
    assert wait_dead(proc.pid)
    assert pm.running() == []
    assert json.loads((tmp_path / "pids.json").read_text()) == {}


async def test_spawn_strips_api_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-leak")
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(
        [sys.executable, "-c", "import os;print(os.environ.get('ANTHROPIC_API_KEY','none'), os.environ.get('X_EXTRA'))"],
        tmp_path, {"X_EXTRA": "1"}, label="env",
    )
    out = (await proc.stdout.read()).decode().strip()
    assert out == "none 1"
    await pm.terminate(proc)


async def test_shutdown_all(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    p1 = await pm.spawn(["sleep", "60"], tmp_path, label="a")
    p2 = await pm.spawn(["sleep", "60"], tmp_path, label="b")
    await pm.shutdown_all()
    assert wait_dead(p1.pid) and wait_dead(p2.pid)


def test_parent_crash_kills_group(tmp_path):
    child = subprocess.Popen(
        [sys.executable, str(FIXTURES / "crash_parent.py"), str(ROOT), str(tmp_path)],
        stdout=subprocess.PIPE, text=True,
    )
    pgid = int(child.stdout.readline().strip())
    child.wait(timeout=10)
    assert wait_dead(pgid), "工作室崩溃后，看门脚本应在几秒内杀掉整组"


def proc_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_pid_dead(pid: int, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not proc_alive(pid):
            return True
        time.sleep(0.1)
    return False


def kill_if_ours(pid: int, needle: str) -> None:
    """测试兜底：只杀命令行确实是测试自己启动的进程。"""
    out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                         capture_output=True, text=True).stdout
    if needle in out:
        os.kill(pid, signal.SIGKILL)


def dead_pid() -> int:
    """一个刚退出并已回收的进程 PID（模拟已经不在的工作室）。"""
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def wait_group_member(pgid: int, needle: str, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        out = subprocess.run(["ps", "-A", "-o", "pgid=,command="], capture_output=True, text=True).stdout
        if any(l.split(None, 1)[0] == str(pgid) and needle in l for l in out.splitlines() if l.strip()):
            return True
        time.sleep(0.1)
    return False


async def _escaped_grandchild_killed(tmp_path, *args):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn([sys.executable, str(FIXTURES / "escape_child.py"), *args], tmp_path, label="esc")
    gpid = int((await asyncio.wait_for(proc.stdout.readline(), 10)).decode().strip())
    try:
        assert proc_alive(gpid)
        await asyncio.sleep(1.5)
        await pm.terminate(proc)
        assert wait_pid_dead(gpid), "调用 setsid 的孙进程也必须被结束"
    finally:
        kill_if_ours(gpid, "sleep 61")


async def test_setsid_grandchild_killed(tmp_path):
    await _escaped_grandchild_killed(tmp_path)


async def test_orphaned_setsid_grandchild_killed(tmp_path):
    await _escaped_grandchild_killed(tmp_path, "orphan")


def test_cleanup_stale(tmp_path):
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(dead_pid()), "sleep", "60"],
        start_new_session=True,
    )
    os.kill(wd.pid, signal.SIGSTOP)  # 模拟卡住的看门脚本：工作室已不在，它却没自我了结
    try:
        (tmp_path / "pids.json").write_text(json.dumps(
            {str(wd.pid): {"label": "old", "cmd": "sleep"}, str(os.getpid()): {"label": "not-ours"},
             "garbage": {"label": "bad"}}
        ))
        pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
        assert pm.cleanup_stale() == 1  # 只杀看门脚本，绝不误杀别的进程
        wd.wait(timeout=5)
        assert wait_dead(wd.pid)
        assert json.loads((tmp_path / "pids.json").read_text()) == {}
    finally:
        if wd.poll() is None:
            os.killpg(wd.pid, signal.SIGKILL)


def test_cleanup_stale_spares_live_instance(tmp_path):
    """同一工作区开第二个工作室：第一个工作室（这里是测试进程本身）的 AI 不能被杀。"""
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(os.getpid()), "sleep", "60"],
        start_new_session=True,
    )
    try:
        (tmp_path / "pids.json").write_text(json.dumps({str(wd.pid): {"label": "live", "cmd": "sleep"}}))
        pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
        assert pm.cleanup_stale() == 0
        time.sleep(0.3)
        assert wd.poll() is None and group_alive(wd.pid)
    finally:
        os.killpg(wd.pid, signal.SIGTERM)
        wd.wait(timeout=10)


def test_cleanup_stale_leaderless_group(tmp_path):
    """看门脚本被 SIGKILL：AI 进程留在没有组长的组里，下次启动也要清掉。"""
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(os.getpid()), "sleep", "60"],
        start_new_session=True,
    )
    try:
        assert wait_group_member(wd.pid, "sleep 60")
        os.kill(wd.pid, signal.SIGKILL)
        wd.wait(timeout=5)
        time.sleep(0.2)
        assert group_alive(wd.pid), "看门脚本被强杀后子进程仍在（复现前提）"
        (tmp_path / "pids.json").write_text(json.dumps({str(wd.pid): {"label": "old", "cmd": "sleep"}}))
        pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
        assert pm.cleanup_stale() == 1
        assert wait_dead(wd.pid)
    finally:
        if group_alive(wd.pid):
            os.killpg(wd.pid, signal.SIGKILL)


def test_cleanup_stale_leaderless_group_wrong_cmd(tmp_path):
    """无组长的组，但命令对不上：不杀。"""
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(os.getpid()), "sleep", "60"],
        start_new_session=True,
    )
    try:
        assert wait_group_member(wd.pid, "sleep 60")
        os.kill(wd.pid, signal.SIGKILL)
        wd.wait(timeout=5)
        (tmp_path / "pids.json").write_text(json.dumps({str(wd.pid): {"label": "old", "cmd": "/no/such/agent"}}))
        pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
        assert pm.cleanup_stale() == 0
        assert group_alive(wd.pid)
    finally:
        if group_alive(wd.pid):
            os.killpg(wd.pid, signal.SIGKILL)


async def test_dead_process_leaves_procs(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(["true"], tmp_path, label="short")
    await asyncio.wait_for(proc.wait(), 10)
    for _ in range(50):
        if not pm.procs:
            break
        await asyncio.sleep(0.05)
    assert pm.procs == {}
    assert json.loads((tmp_path / "pids.json").read_text()) == {}
    await pm.terminate(proc)  # 已退出且组已空：不应报错


async def test_spawn_records_cmd(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(["sleep", "60"], tmp_path, label="sleep")
    assert json.loads((tmp_path / "pids.json").read_text())[str(proc.pid)]["cmd"] == "sleep"
    await pm.terminate(proc)


async def test_adapter_restarts_after_process_died(tmp_path):
    from studio.adapters.base import AgentAdapter

    class Dummy(AgentAdapter):
        async def start(self):
            self.proc = await self.procman.spawn(["sleep", "60"], self.workspace, label="dummy")

        def send(self, text):
            raise NotImplementedError

        async def interrupt(self):
            pass

    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    a = Dummy(pm, tmp_path)
    await a.ensure_started()
    first = a.proc
    os.killpg(first.pid, signal.SIGKILL)
    await asyncio.wait_for(first.wait(), 5)
    await a.ensure_started()
    assert a.proc is not first and a.running
    assert list(pm.procs) == [a.proc.pid]
    await a.close()
