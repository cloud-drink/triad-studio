from __future__ import annotations

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError


TOOL_ITEMS = ("commandExecution", "webSearch", "mcpToolCall", "fileChange")


def parse_models(data: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["id"], m.get("displayName") or m["id"],
                      [e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or []])
            for m in data if not m.get("hidden")]


def translate(note: dict) -> AgentEvent | None:
    method = note.get("method")
    p = note.get("params") or {}
    if method == "item/agentMessage/delta":
        return AgentEvent("delta", p.get("delta", ""))
    if method == "item/started":
        item = p.get("item") or {}
        if item.get("type") in TOOL_ITEMS:
            return AgentEvent("tool", item.get("type"))
        return None
    if method == "turn/completed":
        turn = p.get("turn") or {}
        status = turn.get("status")
        if status == "failed":
            return AgentEvent("error", (turn.get("error") or {}).get("message") or "Codex 回合失败")
        if status == "interrupted":
            return AgentEvent("error", "已中断")
        return AgentEvent("done", "")
    if method == "error":
        if p.get("willRetry"):
            return None
        return AgentEvent("error", (p.get("error") or {}).get("message") or "Codex 出错")
    if method == "__closed__":
        return AgentEvent("error", "Codex 进程已退出")
    return None


class CodexAdapter(AgentAdapter):
    name = "codex"

    def build_cmd(self) -> list[str]:
        return [CLI_PATHS["codex"], "app-server",
                "-c", "features.memories=false",
                "-c", f'web_search="{"live" if self.web else "disabled"}"']

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if "pproval" in method:  # 各类 *Approval 请求：只读模式一律拒绝
            return {"decision": "decline"}
        return None

    async def start(self) -> None:
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="codex")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._turn_id: str | None = None
        await self.rpc.request("initialize", {"clientInfo": {"name": "ai-studio", "version": "0.1"}})
        await self.rpc.notify("initialized")
        params = {"cwd": str(self.workspace), "sandbox": "read-only", "approvalPolicy": "never"}
        if self.model:
            params["model"] = self.model
        res = None
        if self.session_id:
            try:
                res = await self.rpc.request("thread/resume", {**params, "threadId": self.session_id})
            except JsonRpcError:
                res = None
        if res is None:
            res = await self.rpc.request("thread/start", params)
        self.session_id = res["thread"]["id"]
        lst = await self.rpc.request("model/list", {})
        self._models = parse_models((lst or {}).get("data") or [])

    def set_model(self, model: str | None, effort: str | None) -> None:
        # Codex 每个回合都能指定模型与强度，不用重启
        self.model, self.effort = model, effort

    async def send(self, text: str):
        await self.ensure_started()
        self.rpc.drain()
        params = {"threadId": self.session_id, "input": [{"type": "text", "text": text}]}
        if self.model:
            params["model"] = self.model
        if self.effort:
            params["effort"] = self.effort
        res = await self.rpc.request("turn/start", params)
        self._turn_id = (res.get("turn") or {}).get("id")
        while True:
            ev = translate(await self.rpc.notifications.get())
            if ev:
                yield ev
                if ev.kind in ("done", "error"):
                    self._turn_id = None
                    return

    async def interrupt(self) -> None:
        if self.running and self._turn_id:
            try:
                await self.rpc.request("turn/interrupt",
                                       {"threadId": self.session_id, "turnId": self._turn_id}, timeout=10)
            except Exception:
                pass
