import asyncio
import json
import os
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


def test_cleanup_stale(tmp_path):
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(os.getpid()), "sleep", "60"],
        start_new_session=True,
    )
    (tmp_path / "pids.json").write_text(json.dumps(
        {str(wd.pid): {"label": "old"}, str(os.getpid()): {"label": "not-ours"}}
    ))
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    assert pm.cleanup_stale() == 1  # 只杀看门脚本，绝不误杀别的进程
    wd.wait(timeout=5)
    assert wait_dead(wd.pid)
    assert json.loads((tmp_path / "pids.json").read_text()) == {}
