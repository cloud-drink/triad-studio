from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import STRIP_ENV

WATCHDOG = Path(__file__).with_name("watchdog.py")


class ProcessManager:
    """唯一启动 AI 进程的地方。每个进程 = 看门脚本领头的独立进程组。"""

    def __init__(self, pids_file: Path, logs_dir: Path):
        self.pids_file = pids_file
        self.logs_dir = logs_dir
        self.procs: dict[int, tuple[asyncio.subprocess.Process, str, float]] = {}
        logs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def clean_env(extra: dict | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
        env.update(extra or {})
        return env

    async def spawn(self, cmd: list[str], cwd: Path, env_extra: dict | None = None,
                    label: str = "agent") -> asyncio.subprocess.Process:
        log = open(self.logs_dir / f"{label}.log", "ab")
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(WATCHDOG), str(os.getpid()), *cmd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
                cwd=str(cwd), env=self.clean_env(env_extra), start_new_session=True,
                limit=32 * 1024 * 1024,
            )
        finally:
            log.close()
        self.procs[proc.pid] = (proc, label, time.time())
        self._save()
        return proc

    async def terminate(self, proc: asyncio.subprocess.Process, grace: float = 3.0) -> None:
        pgid = proc.pid
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), grace + 1)
        except asyncio.TimeoutError:
            pass
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if proc.returncode is None:
            await proc.wait()
        self.procs.pop(pgid, None)
        self._save()

    async def shutdown_all(self) -> None:
        await asyncio.gather(*(self.terminate(p) for p, _, _ in list(self.procs.values())))

    def running(self) -> list[dict]:
        return [
            {"pid": pid, "label": label, "started": started}
            for pid, (proc, label, started) in self.procs.items()
            if proc.returncode is None
        ]

    def _save(self) -> None:
        data = {str(pid): {"label": label, "started": started}
                for pid, (_, label, started) in self.procs.items()}
        self.pids_file.parent.mkdir(parents=True, exist_ok=True)
        self.pids_file.write_text(json.dumps(data, ensure_ascii=False))

    @staticmethod
    def _is_our_watchdog(pid: int) -> bool:
        try:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return False
        return str(WATCHDOG) in out

    def cleanup_stale(self) -> int:
        """启动时清理上次残留：只杀命令行里确实是本项目看门脚本的进程组。"""
        if not self.pids_file.exists():
            return 0
        try:
            data = json.loads(self.pids_file.read_text() or "{}")
        except json.JSONDecodeError:
            data = {}
        killed = 0
        for pid_s in data:
            pid = int(pid_s)
            if self._is_our_watchdog(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                    killed += 1
                except ProcessLookupError:
                    pass
        self.pids_file.write_text("{}")
        return killed
