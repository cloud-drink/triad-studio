from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from pathlib import Path

from ..types import AgentEvent, ModelInfo


async def read_json_line(stream) -> dict | None:
    """读下一条 JSON 对象；非 JSON 行、超长行忽略；流结束返回 None。
    可以安全地被取消（未读完的数据留在 StreamReader 缓冲里），不像异步生成器取消后就作废。"""
    while True:
        try:
            line = await stream.readline()
        except ValueError:  # 超过 limit 的行：StreamReader 已丢弃该行，继续读下一行
            continue
        if not line:
            return None
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj


async def read_json_lines(stream) -> AsyncIterator[dict]:
    """逐行读取 JSON；流结束时迭代结束。"""
    while (obj := await read_json_line(stream)) is not None:
        yield obj


async def write_json(proc, obj: dict) -> None:
    proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    await proc.stdin.drain()


class AgentAdapter(ABC):
    """三家 AI 的统一接口。一个实例 = 一个讨论室里的一个 AI 长连接。"""

    name: str = ""
    # 带会话 ID 启动时进程直接退出（如 --resume 的会话不存在）：换新会话重试一次
    retry_fresh_session: bool = False

    def __init__(self, procman, workspace: Path, *, session_id: str | None = None,
                 model: str | None = None, effort: str | None = None, web: bool = True,
                 writable: bool = False, permission: str | None = None,
                 bus_config: dict | None = None):
        self.procman = procman
        self.workspace = workspace
        self.session_id = session_id
        self.model = model
        self.effort = effort
        self.web = web
        self.permission = permission if permission in ("read-only", "edit", "full") else (
            "edit" if writable else "read-only"
        )
        self.bus_config = bus_config
        self.proc = None
        self._models: list[ModelInfo] = []
        self._restart = False
        self._start_lock = asyncio.Lock()
        # 原会话无法恢复、换了新会话时置 True；调用方提示用户“上下文已重置”后自行清掉
        self.context_reset = False

    @property
    def writable(self) -> bool:
        return self.permission != "read-only"

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def ensure_started(self) -> None:
        async with self._start_lock:
            if self._restart and self.running:
                await self.close()
            if not self.running:
                await self._launch()
            self._restart = False

    async def _launch(self) -> None:
        """在锁内调用。启动新进程；失败或被取消时不留半初始化的进程。"""
        if self.proc is not None:
            await self.close()  # 进程已退出：先回收记录再重启
        try:
            await self._start_clean()
        except ConnectionError:
            if not (self.retry_fresh_session and self.session_id):
                raise
            old, self.session_id = self.session_id, None
            try:
                await self._start_clean()
            except BaseException:
                self.session_id = old
                raise
            self.context_reset = True

    async def _start_clean(self) -> None:
        try:
            await self.start()
        except BaseException:
            await self.close()
            raise

    def set_model(self, model: str | None, effort: str | None) -> None:
        """默认做法：记下来，下一条消息前按会话 ID 重启进程。"""
        self.model, self.effort = model, effort
        self._restart = True

    def set_web(self, web: bool) -> None:
        """联网开关写在启动参数里：记下来，下一条消息前按会话 ID 重启进程。"""
        self.web = web
        self._restart = True

    def set_permission(self, permission: str) -> None:
        """权限级别（read-only / edit / full）写在启动参数里：记下来，下一条消息前按会话 ID 重启进程。"""
        if permission not in ("read-only", "edit", "full"):
            raise ValueError(f"不支持的权限级别：{permission}")
        self.permission = permission
        self._restart = True

    def set_writable(self, writable: bool) -> None:
        """兼容接口：布尔开关映射到 edit / read-only。"""
        self.set_permission("edit" if writable else "read-only")

    async def list_models(self) -> list[ModelInfo]:
        """已有模型列表就直接返回；否则仅在进程没在跑时启动（不理会待重启标记，免得打断正在进行的回合）。"""
        if self._models:
            return self._models
        async with self._start_lock:
            if not self._models and not self.running:
                await self._launch()
                self._restart = False  # 新进程已按当前设置启动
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
