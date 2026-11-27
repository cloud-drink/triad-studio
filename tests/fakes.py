from __future__ import annotations

import asyncio
from collections.abc import Callable

from studio.adapters.base import AgentAdapter
from studio.types import AgentEvent, ModelInfo

Script = Callable[[str, str], str | Exception]


class FakeAdapter(AgentAdapter):
    """不启动进程；回复由 script(agent, 收到的文本) 决定，返回 Exception 则模拟出错。

    走基类真实的 ensure_started → _launch → _start_clean → start 流程，只是 start 不起进程：
    running 由 _up 表示，proc 始终为 None。
    - fail_resume=True：下次带会话 ID 启动时抛 ConnectionError，触发基类“换新会话重试”并置 context_reset。
    - reset_during_send=True：下次 send 中途模拟会话被换掉（置 context_reset）。
    - hold（asyncio.Event）：send 等它放行；期间 interrupt 会让本次回复以空内容结束。
    - hold_start（asyncio.Event）：start 等它放行（模拟启动很慢）。
    - hold_close（asyncio.Event）：close 等它放行（模拟关闭很慢）。
    """

    retry_fresh_session = True

    def __init__(self, agent: str, script: Script, procman, workspace, **kw):
        super().__init__(procman, workspace, **kw)
        self.name = agent
        self.script = script
        self.inputs: list[str] = []
        self._up = False
        self.starts = 0
        self.interrupted = 0
        self.closed = 0
        self.fail_resume = False
        self.reset_during_send = False
        self.hold: asyncio.Event | None = None
        self.hold_start: asyncio.Event | None = None
        self.hold_close: asyncio.Event | None = None
        self._interrupt_evt = asyncio.Event()
        self._models = [ModelInfo(f"{agent}-m1", f"{agent} 模型1", ["low", "high"])]

    @property
    def running(self) -> bool:
        return self._up

    async def start(self) -> None:
        if self.fail_resume and self.session_id:
            self.fail_resume = False
            raise ConnectionError("会话不存在")
        if self.hold_start is not None:
            await self.hold_start.wait()
        self.starts += 1
        self._up = True
        self.session_id = self.session_id or f"fake-{self.name}-{self.starts}"

    async def send(self, text: str):
        await self.ensure_started()
        self.inputs.append(text)
        if self.hold is not None and not self.hold.is_set():
            self._interrupt_evt.clear()
            waits = [asyncio.ensure_future(self.hold.wait()), asyncio.ensure_future(self._interrupt_evt.wait())]
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for w in waits:
                w.cancel()
            if not self.hold.is_set():
                yield AgentEvent("done", "")
                return
        if self.reset_during_send:
            self.reset_during_send = False
            self.session_id = f"fake-{self.name}-reset"
            self.context_reset = True
        reply = self.script(self.name, text)
        if isinstance(reply, Exception):
            yield AgentEvent("error", str(reply))
            return
        for i in range(0, len(reply), 5):
            yield AgentEvent("delta", reply[i:i + 5])
        yield AgentEvent("done", reply)

    async def interrupt(self) -> None:
        self.interrupted += 1
        self._interrupt_evt.set()

    async def close(self) -> None:
        if self.hold_close is not None:
            await self.hold_close.wait()
        self._up = False
        self.closed += 1


def fake_factory(script: Script, registry: dict | None = None, **attrs):
    """attrs 会设到每个新建的 FakeAdapter 上（如 hold=asyncio.Event()）。"""
    def factory(agent, procman, workspace, **kw):
        ad = FakeAdapter(agent, script, procman, workspace, **kw)
        for k, v in attrs.items():
            setattr(ad, k, v)
        if registry is not None:
            registry.setdefault(agent, []).append(ad)
        return ad
    return factory
