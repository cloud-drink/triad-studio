from __future__ import annotations

import asyncio

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    # Antigravity 的推理强度编码在模型 ID 里（如 -high），因此 efforts 为空
    return [ModelInfo(m["modelId"], m.get("name") or m["modelId"], []) for m in raw if m.get("modelId")]


def translate(note: dict) -> AgentEvent | None:
    method = note.get("method")
    if method == "__closed__":
        return AgentEvent("error", "Antigravity 进程已退出")
    if method != "session/update":
        return None
    u = (note.get("params") or {}).get("update") or {}
    kind = u.get("sessionUpdate")
    if kind == "agent_message_chunk":
        content = u.get("content") or {}
        if content.get("type") == "text":
            return AgentEvent("delta", content.get("text", ""))
    if kind == "tool_call":
        return AgentEvent("tool", u.get("title", ""))
    return None


def permission_answer(options: list[dict]) -> dict:
    """只读模式：一律拒绝权限申请。"""
    for o in options:
        if str(o.get("kind", "")).startswith("reject"):
            return {"outcome": {"outcome": "selected", "optionId": o["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


class AntigravityAdapter(AgentAdapter):
    name = "antigravity"

    def build_cmd(self) -> list[str]:
        return [CLI_PATHS["antigravity"], "acp"]

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if method == "session/request_permission":
            return permission_answer(params.get("options") or [])
        return None

    async def start(self) -> None:
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="antigravity")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._model_dirty = False
        init = await self.rpc.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False}})
        can_load = bool((init.get("agentCapabilities") or {}).get("loadSession"))
        base = {"cwd": str(self.workspace), "mcpServers": []}
        res = None
        if self.session_id and can_load:
            try:
                res = await self.rpc.request("session/load", {**base, "sessionId": self.session_id},
                                             timeout=180)
            except JsonRpcError:
                res = None
        if res is None:
            res = await self.rpc.request("session/new", base)
            self.session_id = res["sessionId"]
        self._models = parse_models(((res or {}).get("models") or {}).get("availableModels") or [])
        self.rpc.drain()  # 丢掉 session/load 回放的历史
        await self.rpc.request("session/set_mode", {"sessionId": self.session_id, "modeId": "plan"})
        if self.model:
            await self.rpc.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})

    def set_model(self, model: str | None, effort: str | None) -> None:
        self.model, self.effort = model, effort
        self._model_dirty = True

    async def send(self, text: str):
        await self.ensure_started()
        if getattr(self, "_model_dirty", False) and self.model:
            await self.rpc.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
            self._model_dirty = False
        self.rpc.drain()
        req = asyncio.create_task(self.rpc.request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=None))
        get = None
        try:
            while True:
                get = asyncio.create_task(self.rpc.notifications.get())
                done, _ = await asyncio.wait({req, get}, return_when=asyncio.FIRST_COMPLETED)
                if get in done:
                    ev = translate(get.result())
                    if ev:
                        yield ev
                        if ev.kind == "error":
                            return
                else:
                    get.cancel()
                if req in done:
                    while not self.rpc.notifications.empty():
                        ev = translate(self.rpc.notifications.get_nowait())
                        if ev and ev.kind in ("delta", "tool"):
                            yield ev
                    try:
                        res = req.result()
                    except Exception as e:
                        yield AgentEvent("error", str(e))
                        return
                    if (res or {}).get("stopReason") == "cancelled":
                        yield AgentEvent("error", "已中断")
                    else:
                        yield AgentEvent("done", "")
                    return
        finally:
            if get is not None and not get.done():
                get.cancel()
            if not req.done():
                req.cancel()

    async def interrupt(self) -> None:
        if self.running and self.session_id:
            try:
                await self.rpc.notify("session/cancel", {"sessionId": self.session_id})
            except Exception:
                pass
