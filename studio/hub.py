from __future__ import annotations

import asyncio


class Hub:
    """按讨论室分发实时事件给 WebSocket 订阅者。

    订阅者的队列满了（客户端太慢）时，清空它积压的事件并放入一条 {"type": "resync"}：
    客户端收到后应重新拉取消息列表（GET /api/rooms/{id}/messages）和 AI 状态，之后照常接收新事件。
    """

    def __init__(self) -> None:
        self._subs: dict[int, set[asyncio.Queue]] = {}

    def subscribe(self, room_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self._subs.setdefault(room_id, set()).add(q)
        return q

    def unsubscribe(self, room_id: int, q: asyncio.Queue) -> None:
        self._subs.get(room_id, set()).discard(q)

    def publish(self, room_id: int, event: dict) -> None:
        for q in list(self._subs.get(room_id, ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                while not q.empty():  # 积压的事件已无意义，客户端会整体重拉
                    q.get_nowait()
                q.put_nowait({"type": "resync"})
                q.put_nowait(event)
