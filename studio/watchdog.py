"""看门脚本：python -I watchdog.py <工作室PID> <命令...>

自己是进程组组长（由 ProcessManager 以 start_new_session 启动），
子进程继承本进程的 stdin/stdout/stderr 与进程组。
- 工作室退出/崩溃（父进程变了）→ 杀掉整组
- 收到 SIGTERM/SIGINT → 先 TERM 整组，3 秒后 KILL 整组
- 子进程自己退出 → 清理组内残留后退出
- 每秒记录一次子进程的全部后代（PID + 启动时间），
  调用 setsid 逃出进程组的后代也会被一并结束；启动时间对不上的（PID 被复用）不碰。
"""
import os
import signal
import subprocess
import sys
import time

GRACE = 3.0


def snapshot() -> dict[int, tuple[int, str]]:
    """{pid: (ppid, 启动时间)}；失败返回空字典。"""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,lstart="],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return {}
    procs = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3:
            try:
                procs[int(parts[0])] = (int(parts[1]), parts[2].strip())
            except ValueError:
                pass
    return procs


def refresh(tracked: dict[int, str], root: int) -> dict[int, tuple[int, str]]:
    """更新 tracked（root 的全部后代，含已被过继给 launchd 的）。"""
    procs = snapshot()
    if not procs:
        return procs
    for pid, start in list(tracked.items()):
        if pid not in procs or procs[pid][1] != start:
            del tracked[pid]  # 已退出或 PID 被复用
    parents = {root, *tracked}
    changed = True
    while changed:
        changed = False
        for pid, (ppid, start) in procs.items():
            if ppid in parents and pid not in parents:
                tracked[pid] = start
                parents.add(pid)
                changed = True
    return procs


def live_tracked(tracked: dict[int, str]) -> list[int]:
    procs = snapshot()
    return [pid for pid, start in tracked.items() if pid in procs and procs[pid][1] == start]


def signal_tracked(tracked: dict[int, str], sig: int) -> None:
    for pid in live_tracked(tracked):  # 发信号前再核对一次启动时间
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def kill_group(child: subprocess.Popen, tracked: dict[int, str], grace: float = GRACE) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    refresh(tracked, child.pid)
    signal_tracked(tracked, signal.SIGTERM)
    try:
        os.killpg(0, signal.SIGTERM)
    except ProcessLookupError:
        pass
    end = time.time() + grace
    while time.time() < end:
        if child.poll() is not None and not live_tracked(tracked):
            break
        time.sleep(0.1)
    signal_tracked(tracked, signal.SIGKILL)
    try:
        os.killpg(0, signal.SIGKILL)  # 也会结束本脚本
    except ProcessLookupError:
        pass


def main() -> None:
    parent = int(sys.argv[1])
    child = subprocess.Popen(sys.argv[2:])
    tracked: dict[int, str] = {}

    def on_signal(signum, frame):
        kill_group(child, tracked)
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    while True:
        try:
            code = child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if os.getppid() != parent:
                kill_group(child, tracked)
                sys.exit(0)
            refresh(tracked, child.pid)
            continue
        kill_group(child, tracked, grace=0.5)
        sys.exit(code)


if __name__ == "__main__":
    main()
