"""看门脚本：python -I watchdog.py <工作室PID> <命令...>

自己是进程组组长（由 ProcessManager 以 start_new_session 启动），
子进程继承本进程的 stdin/stdout/stderr 与进程组。
- 工作室退出/崩溃（父进程变了）→ 杀掉整组
- 收到 SIGTERM/SIGINT → 先 TERM 整组，3 秒后 KILL 整组
- 子进程自己退出 → 清理组内残留后退出
"""
import os
import signal
import subprocess
import sys
import time


def kill_group(child: subprocess.Popen, grace: float = 3.0) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        os.killpg(0, signal.SIGTERM)
    except ProcessLookupError:
        pass
    end = time.time() + grace
    while time.time() < end and child.poll() is None:
        time.sleep(0.1)
    try:
        os.killpg(0, signal.SIGKILL)  # 也会结束本脚本
    except ProcessLookupError:
        pass


def main() -> None:
    parent = int(sys.argv[1])
    child = subprocess.Popen(sys.argv[2:])

    def on_signal(signum, frame):
        kill_group(child)
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    while True:
        try:
            code = child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if os.getppid() != parent:
                kill_group(child)
                sys.exit(0)
            continue
        kill_group(child, grace=0.5)
        sys.exit(code)


if __name__ == "__main__":
    main()
