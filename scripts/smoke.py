"""真实连通测试：python scripts/smoke.py [claude codex antigravity]

每家：启动 → 打印模型列表前 5 个 → 发一条短消息 → 打印回复 → 再发一条验证记得上文 → 关闭。
最后确认没有残留进程。
"""
import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.adapters import make_adapter  # noqa: E402
from studio.procman import ProcessManager  # noqa: E402


async def run_turn(adapter, text: str) -> tuple[str, dict | None]:
    out = []
    usage_info = None
    async for ev in adapter.send(text):
        if ev.kind == "delta":
            out.append(ev.text)
        elif ev.kind == "usage" and ev.usage:
            usage_info = ev.usage
        elif ev.kind == "tool":
            print(f"    [工具] {ev.text}")
        elif ev.kind == "error":
            return f"<错误> {ev.text}", usage_info
        elif ev.kind == "done" and not out:
            out.append(ev.text)
    return "".join(out).strip(), usage_info


async def check(agent: str, work: Path, pm: ProcessManager) -> None:
    print(f"== {agent}")
    a = make_adapter(agent, pm, work, web=False)
    models = await asyncio.wait_for(a.list_models(), 120)
    print("  模型:", [m.id for m in models[:5]])
    r1, u1 = await asyncio.wait_for(run_turn(a, "请只回复两个字：收到。并记住数字 42。"), 300)
    print("  回复1:", r1[:200], "| usage:", u1)
    r2, u2 = await asyncio.wait_for(run_turn(a, "我刚才让你记住的数字是多少？只回复数字。"), 300)
    print("  回复2:", r2[:200], "| 会话:", a.session_id, "| 上下文重置:", a.context_reset, "| usage:", u2)
    await a.close()


async def main() -> None:
    agents = sys.argv[1:] or ["claude", "codex", "antigravity"]
    work = Path(tempfile.mkdtemp(prefix="studio-smoke-"))
    pm = ProcessManager(work / "pids.json", work / "logs")
    try:
        for agent in agents:
            try:
                await check(agent, work, pm)
            except Exception as e:
                print(f"  失败: {type(e).__name__}: {e}  （日志：{work / 'logs' / (agent + '.log')}）")
    finally:
        await pm.shutdown_all()
        running = pm.running()
        shutil.rmtree(work, ignore_errors=True)
    print("残留进程:", running or "无")


asyncio.run(main())
