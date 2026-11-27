"""模拟工作室崩溃：启动一个 AI 进程后用 SIGKILL 自杀。"""
import asyncio
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from studio.procman import ProcessManager  # noqa: E402

work = Path(sys.argv[2])


async def main() -> None:
    pm = ProcessManager(work / "pids.json", work / "logs")
    proc = await pm.spawn(["sleep", "60"], work, label="sleep")
    print(proc.pid, flush=True)
    await asyncio.sleep(0.5)
    os.kill(os.getpid(), signal.SIGKILL)


asyncio.run(main())
