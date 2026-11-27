"""模拟会逃出进程组的 AI：启动一个 start_new_session 的孙进程（sleep 61），打印其 PID 后常驻。

参数 orphan：孙进程由一个中间进程启动，中间进程 2.5 秒后退出，孙进程被过继给 launchd。
"""
import subprocess
import sys
import time

if len(sys.argv) > 1 and sys.argv[1] == "orphan":
    code = ("import subprocess,time;"
            "p=subprocess.Popen(['sleep','61'],start_new_session=True,stdout=subprocess.DEVNULL);"
            "print(p.pid,flush=True);time.sleep(2.5)")
    mid = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    pid = mid.stdout.readline().strip()
    mid.wait()
else:
    pid = subprocess.Popen(["sleep", "61"], start_new_session=True, stdout=subprocess.DEVNULL).pid
print(pid, flush=True)
time.sleep(60)
