from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from .base import read_json_lines, write_json

RequestHandler = Callable[[str, dict], Awaitable[dict | None]]


class JsonRpcError(Exception):
    def __init__(self, error):
        if not isinstance(error, dict):
            error = {"message": str(error)}
        self.error = error
        super().__init__(str(error.get("message", error)))


class JsonRpcConnection:
    """JSON-RPC 2.0 over stdio（每行一条）。

    - request()：发请求等结果
    - notifications：服务端通知队列；进程退出时放入 {"method": "__closed__"}
    - on_request：处理服务端发来的请求（如权限申请），返回 None 表示不支持
    """

    def __init__(self, proc, on_request: RequestHandler | None = None):
        self.proc = proc
        self.notifications: asyncio.Queue = asyncio.Queue()
        self._on_request = on_request
        self._pending: dict = {}
        self._next = 0
        self._closed = False
        self._answer_tasks: set[asyncio.Task] = set()
        self._task = asyncio.create_task(self._reader())

    async def _reader(self) -> None:
        try:
            async for msg in read_json_lines(self.proc.stdout):
                try:
                    self._dispatch(msg)
                except Exception:  # 单条消息格式不对不能让读取循环死掉
                    continue
        finally:
            self._closed = True
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("AI 进程已退出"))
            self._pending.clear()
            self.notifications.put_nowait({"method": "__closed__", "params": {}})

    def _dispatch(self, msg: dict) -> None:
        if "method" in msg and "id" in msg:
            task = asyncio.create_task(self._answer(msg))
            self._answer_tasks.add(task)
            task.add_done_callback(self._answer_tasks.discard)
        elif "method" in msg:
            self.notifications.put_nowait(msg)
        elif "id" in msg:
            fut = self._pending.pop(msg["id"], None)
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(JsonRpcError(msg["error"] or {}))
                else:
                    fut.set_result(msg.get("result"))

    async def _answer(self, msg: dict) -> None:
        mid = msg["id"]
        try:
            result = None
            if self._on_request:
                result = await self._on_request(msg["method"], msg.get("params") or {})
            if result is None:
                await self._send({"jsonrpc": "2.0", "id": mid,
                                  "error": {"code": -32601, "message": "method not supported"}})
            else:
                await self._send({"jsonrpc": "2.0", "id": mid, "result": result})
        except ConnectionError:
            pass
        except Exception as e:  # 处理器出错、结果无法序列化：也要回复，避免对方一直等
            try:
                await self._send({"jsonrpc": "2.0", "id": mid,
                                  "error": {"code": -32603, "message": str(e)}})
            except Exception:
                pass

    async def _send(self, obj: dict) -> None:
        if self._closed:
            raise ConnectionError("AI 进程已退出")
        try:
            await write_json(self.proc, obj)
        except (BrokenPipeError, ConnectionResetError) as e:
            raise ConnectionError("AI 进程已退出") from e

    async def request(self, method: str, params: dict | None = None,
                      timeout: float | None = 60) -> dict:
        self._next += 1
        mid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(mid, None)

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def drain(self) -> None:
        """丢弃队列里旧的通知（新一轮开始前调用）。"""
        while not self.notifications.empty():
            msg = self.notifications.get_nowait()
            if msg.get("method") == "__closed__":
                self.notifications.put_nowait(msg)
                return
