"""看门脚本：python -I watchdog.py <工作室PID> <命令...>

自己是进程组组长（由 ProcessManager 以 start_new_session 启动），
子进程继承本进程的 stdin/stdout/stderr 与进程组。
- 工作室退出/崩溃（父进程变了）→ 杀掉整组
- 收到 SIGTERM/SIGINT → 先 TERM 整组，3 秒后 KILL 整组
- 子进程自己退出 → 清理组内残留后退出
- 每秒记录一次子进程的全部后代（PID + 启动时间），
  调用 setsid 逃出进程组的后代也会被一并结束；启动时间对不上的（PID 被复用）不碰。
  子进程自己的启动时间在启动时记一次，子进程被回收、PID 被复用后不会把新进程的后代算进来。
- 本脚本最后用 killpg(0, SIGKILL) 连自己一起结束，所以退出码几乎总是 -9（SIGKILL），
  调用方不能用它判断子进程是否成功；只有 killpg 失败时才会走到 sys.exit。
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


def start_time(pid: int) -> str | None:
    info = snapshot().get(pid)
    return info[1] if info else None


def refresh(tracked: dict[int, str], root: int, root_start: str | None) -> dict[int, tuple[int, str]]:
    """更新 tracked（root 的全部后代，含已被过继给 launchd 的）。
    root 的启动时间与 root_start 对不上（已退出、PID 被复用）或未知时，只沿已记录的后代往下找。"""
    procs = snapshot()
    if not procs:
        return procs
    for pid, start in list(tracked.items()):
        if pid not in procs or procs[pid][1] != start:
            del tracked[pid]  # 已退出或 PID 被复用
    root_ok = root_start is not None and root in procs and procs[root][1] == root_start
    parents = {root, *tracked} if root_ok else set(tracked)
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


def kill_group(child: subprocess.Popen, tracked: dict[int, str], root_start: str | None,
               grace: float = GRACE) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    refresh(tracked, child.pid, root_start)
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
    # 子进程未被 wait 之前 PID 不会被复用，此时记下的启动时间可信
    root = {"start": start_time(child.pid)}

    def on_signal(signum, frame):
        kill_group(child, tracked, root["start"])
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    started_at = time.monotonic()
    while True:
        # 启动后前 3 秒高频扫描（0.15s），尽早捕获启动瞬间调用 setsid 脱离进程组的后代
        poll = 0.15 if (time.monotonic() - started_at) < 3.0 else 1.0
        try:
            code = child.wait(timeout=poll)
        except subprocess.TimeoutExpired:
            if os.getppid() != parent:
                kill_group(child, tracked, root["start"])
                sys.exit(0)
            if root["start"] is None:  # 启动时 ps 失败：子进程仍未被回收，补记仍可信
                root["start"] = start_time(child.pid)
            refresh(tracked, child.pid, root["start"])
            continue
        kill_group(child, tracked, root["start"], grace=0.5)
        sys.exit(code)  # 通常到不了：kill_group 已用 SIGKILL 结束本脚本


if __name__ == "__main__":
    main()
