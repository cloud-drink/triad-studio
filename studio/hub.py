from __future__ import annotations

import asyncio


class Hub:
    """按讨论室分发实时事件给 WebSocket 订阅者。"""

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
                pass
