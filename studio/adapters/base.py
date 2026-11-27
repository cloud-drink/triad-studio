from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from pathlib import Path

from ..types import AgentEvent, ModelInfo


async def read_json_lines(stream) -> AsyncIterator[dict]:
    """逐行读取 JSON；非 JSON 行、超长行忽略。流结束时迭代结束。"""
    while True:
        try:
            line = await stream.readline()
        except ValueError:  # 超过 limit 的行：StreamReader 已丢弃该行，继续读下一行
            continue
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


async def write_json(proc, obj: dict) -> None:
    proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    await proc.stdin.drain()


class AgentAdapter(ABC):
    """三家 AI 的统一接口。一个实例 = 一个讨论室里的一个 AI 长连接。"""

    name: str = ""

    def __init__(self, procman, workspace: Path, *, session_id: str | None = None,
                 model: str | None = None, effort: str | None = None, web: bool = True):
        self.procman = procman
        self.workspace = workspace
        self.session_id = session_id
        self.model = model
        self.effort = effort
        self.web = web
        self.proc = None
        self._models: list[ModelInfo] = []
        self._restart = False

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def ensure_started(self) -> None:
        if self.proc is not None and not self.running:
            await self.close()  # 进程已退出：先回收记录再重启
        if self._restart and self.running:
            await self.close()
        self._restart = False
        if not self.running:
            await self.start()

    def set_model(self, model: str | None, effort: str | None) -> None:
        """默认做法：记下来，下一条消息前按会话 ID 重启进程。"""
        self.model, self.effort = model, effort
        self._restart = True

    async def list_models(self) -> list[ModelInfo]:
        await self.ensure_started()
        return self._models

    async def close(self) -> None:
        if self.proc is not None:
            await self.procman.terminate(self.proc)
            self.proc = None

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    def send(self, text: str) -> AsyncIterator[AgentEvent]: ...

    @abstractmethod
    async def interrupt(self) -> None: ...
