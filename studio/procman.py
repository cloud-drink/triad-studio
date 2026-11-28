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
WATCHDOG_GRACE = 3.0  # 与 watchdog.GRACE 一致
LOG_MAX_BYTES = 5 * 1024 * 1024  # 单个日志超过 5MB 时自动轮转
LOG_MAX_BACKUPS = 3


def rotate_log_file(path: Path, max_bytes: int = LOG_MAX_BYTES, backups: int = LOG_MAX_BACKUPS) -> bool:
    """按大小轮转日志文件（agent.log → agent.log.1 → ... → agent.log.N），避免长期使用无限膨胀。"""
    try:
        if not path.is_file() or path.stat().st_size < max_bytes:
            return False
    except OSError:
        return False
    for idx in range(backups, 0, -1):
        src = path if idx == 1 else path.with_name(f"{path.name}.{idx - 1}")
        dst = path.with_name(f"{path.name}.{idx}")
        try:
            if src.exists():
                os.replace(src, dst)
        except OSError:
            pass
    return True


class ProcessManager:
    """唯一启动 AI 进程的地方。每个进程 = 看门脚本领头的独立进程组。"""

    def __init__(self, pids_file: Path, logs_dir: Path):
        self.pids_file = pids_file
        self.logs_dir = logs_dir
        # pid → (进程, 标签, 启动时间, 命令 cmd[0])
        self.procs: dict[int, tuple[asyncio.subprocess.Process, str, float, str]] = {}
        self._reapers: set[asyncio.Task] = set()
        self.closed = False  # 工作室已关闭：不再启动任何进程（“全部停止”不会置它）
        logs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def clean_env(extra: dict | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
        env.update(extra or {})
        return env

    async def spawn(self, cmd: list[str], cwd: Path, env_extra: dict | None = None,
                    label: str = "agent") -> asyncio.subprocess.Process:
        if self.closed:
            raise RuntimeError("工作室已关闭，不再启动 AI 进程")
        log_path = self.logs_dir / f"{label}.log"
        rotate_log_file(log_path)
        log = open(log_path, "ab")
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(WATCHDOG), str(os.getpid()), *cmd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
                cwd=str(cwd), env=self.clean_env(env_extra), start_new_session=True,
                limit=32 * 1024 * 1024,
            )
        finally:
            log.close()
        self.procs[proc.pid] = (proc, label, time.time(), cmd[0])
        self._save()
        task = asyncio.create_task(self._reap(proc))
        self._reapers.add(task)
        task.add_done_callback(self._reapers.discard)
        if self.closed:  # 启动期间工作室关闭了（shutdown_all 可能已经跑过）：立即结束它
            await self.terminate(proc)
            raise RuntimeError("工作室已关闭，不再启动 AI 进程")
        return proc

    async def _reap(self, proc: asyncio.subprocess.Process) -> None:
        """进程退出后移出记录，免得以后对着一个被复用的进程组号发信号。"""
        await proc.wait()
        # 看门脚本被强杀时组里可能还有残留：组非空时组号不会被复用，可以放心 KILL。
        # 组已空时组号可能被复用，所以先探测、探测到才发。残留窗口：从看门脚本被回收到
        # 这里探测之间（事件循环一次调度），恰好有新进程拿到同一 PID 并 setsid 成为组长——
        # 概率极低，且无法在 await wait() 的同时原子地完成。
        if self._group_exists(proc.pid):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        entry = self.procs.get(proc.pid)
        if entry is not None and entry[0] is proc:
            del self.procs[proc.pid]
            self._save()

    @staticmethod
    def _group_exists(pgid: int) -> bool:
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    async def terminate(self, proc: asyncio.subprocess.Process) -> None:
        """TERM 整组（看门脚本会先 TERM、3 秒后 KILL 全部后代），超时再 KILL。
        进程已退出时不发任何信号：回收任务已经清过组，组号可能已被无关进程复用。"""
        pgid = proc.pid
        if proc.returncode is None:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), WATCHDOG_GRACE + 2)
            except asyncio.TimeoutError:
                pass
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if proc.returncode is None:
                await proc.wait()
        entry = self.procs.get(pgid)
        if entry is not None and entry[0] is proc:
            del self.procs[pgid]
        self._save()

    async def shutdown_all(self) -> None:
        await asyncio.gather(*(self.terminate(e[0]) for e in list(self.procs.values())))

    def running(self) -> list[dict]:
        return [
            {"pid": pid, "label": label, "started": started}
            for pid, (proc, label, started, _) in self.procs.items()
            if proc.returncode is None
        ]

    def _save(self) -> None:
        data = {str(pid): {"label": label, "started": started, "cmd": cmd0}
                for pid, (_, label, started, cmd0) in self.procs.items()}
        self._write(data)

    def _write(self, data: dict) -> None:
        self.pids_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.pids_file.with_name(self.pids_file.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False))
        os.replace(tmp, self.pids_file)

    @staticmethod
    def _ps(*args: str) -> str:
        try:
            # 固定 UTF-8 区域设置，含中文的路径才能和 WATCHDOG 路径对上
            env = {**os.environ, "LC_ALL": "en_US.UTF-8"}
            return subprocess.run(["ps", *args], capture_output=True, text=True, timeout=5,
                                  env=env, encoding="utf-8", errors="replace").stdout
        except Exception:
            return ""

    @classmethod
    def _stale_watchdog(cls, pid: int) -> bool | None:
        """None：不是本项目的看门脚本；True：它的工作室已不在；False：工作室还活着（别的实例）。"""
        line = cls._ps("-p", str(pid), "-o", "ppid=,command=").strip()
        if not line:
            return None
        ppid_s, _, command = line.partition(" ")
        marker = f" {WATCHDOG} "
        if marker not in command:
            return None
        try:
            studio = int(command.split(marker, 1)[1].split(None, 1)[0])
            ppid = int(ppid_s)
        except (ValueError, IndexError):
            return None
        return ppid != studio  # 父进程不再是启动它的工作室（含被过继给 launchd）

    @classmethod
    def _orphan_group_matches(cls, pgid: int, cmd0: str | None) -> bool:
        """组长已不在：组内有成员的命令行包含当初记录的命令才算我们的。"""
        if not cmd0:
            return False
        for line in cls._ps("-A", "-o", "pgid=,command=").splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0] == str(pgid) and cmd0 in parts[1]:
                return True
        return False

    def cleanup_stale(self) -> int:
        """启动时清理上次残留。只杀：工作室已不在的本项目看门脚本所领的组，
        或组长已不在、但组内成员命令与记录一致的组。"""
        if not self.pids_file.exists():
            return 0
        try:
            data = json.loads(self.pids_file.read_text() or "{}")
        except (json.JSONDecodeError, OSError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        killed = 0
        for pid_s, info in data.items():
            try:
                pid = int(pid_s)
            except (TypeError, ValueError):
                continue
            if pid <= 1:
                continue
            cmd0 = info.get("cmd") if isinstance(info, dict) else None
            stale = self._stale_watchdog(pid)
            if stale is False:
                continue
            if stale is None:
                try:
                    os.kill(pid, 0)
                    continue  # PID 已被无关进程占用
                except ProcessLookupError:
                    pass
                except PermissionError:
                    continue
                if not self._orphan_group_matches(pid, cmd0):
                    continue
            try:
                os.killpg(pid, signal.SIGKILL)
                killed += 1
            except (ProcessLookupError, PermissionError):
                pass
        self._write({})
        return killed
