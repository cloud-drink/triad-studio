from __future__ import annotations

import asyncio

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter, read_json_line, write_json


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["value"], m.get("displayName") or m["value"],
                      list(m.get("supportedEffortLevels") or []))
            for m in raw if m.get("value")]


def translate(msg: dict) -> AgentEvent | None:
    t = msg.get("type")
    if t == "stream_event":
        ev = msg.get("event") or {}
        if ev.get("type") == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta":
                return AgentEvent("delta", delta.get("text", ""))
        if ev.get("type") == "content_block_start":
            block = ev.get("content_block") or {}
            if block.get("type") in ("tool_use", "server_tool_use"):
                return AgentEvent("tool", block.get("name", ""))
        return None
    if t == "result":
        if msg.get("is_error") or msg.get("subtype") != "success":
            return AgentEvent("error", str(msg.get("result") or msg.get("subtype") or "未知错误"))
        return AgentEvent("done", msg.get("result") or "")
    return None


class ClaudeAdapter(AgentAdapter):
    name = "claude"
    retry_fresh_session = True  # --resume 的会话不存在时进程直接退出

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._in_turn = False
        self._interrupted = False

    def build_cmd(self) -> list[str]:
        tools = ["Read", "Glob", "Grep"] + (["WebSearch", "WebFetch"] if self.web else [])
        cmd = [CLI_PATHS["claude"], "-p",
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages",
               "--permission-mode", "plan",
               "--allowedTools", ",".join(tools),
               "--disallowedTools", "Edit,Write,NotebookEdit,Bash",
               # 不加载用户级插件和钩子，减少上下文消耗；项目规则（CLAUDE.md）照常生效
               "--setting-sources", "project,local",
               # 不加载用户/项目配置的 MCP 服务器：它们的工具不受上面的只读白名单约束
               "--strict-mcp-config"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        if self.session_id:
            cmd += ["--resume", self.session_id]
        return cmd

    async def start(self) -> None:
        self.proc = await self.procman.spawn(
            self.build_cmd(), self.workspace, {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}, label="claude")
        await write_json(self.proc, {"type": "control_request", "request_id": "init",
                                     "request": {"subtype": "initialize"}})
        while True:
            msg = await asyncio.wait_for(self._next(), 90)
            self._capture(msg)
            if msg.get("type") == "control_response":
                resp = (msg.get("response") or {}).get("response") or {}
                self._models = parse_models(resp.get("models") or [])
                return

    async def _next(self) -> dict:
        msg = await read_json_line(self.proc.stdout)
        if msg is None:
            raise ConnectionError("Claude 进程已退出")
        return msg

    def _capture(self, msg: dict) -> None:
        if msg.get("session_id"):
            self.session_id = msg["session_id"]

    async def send(self, text: str):
        await self.ensure_started()
        self._interrupted = False
        self._in_turn = True
        try:
            await write_json(self.proc, {"type": "user",
                                         "message": {"role": "user", "content": text}})
            while True:
                msg = await self._next()
                self._capture(msg)
                ev = translate(msg)
                if ev:
                    if ev.kind == "error" and self._interrupted:
                        ev = AgentEvent("error", "已中断")
                    yield ev
                    if ev.kind in ("done", "error"):
                        return
        finally:
            self._in_turn = False

    async def interrupt(self) -> None:
        if self.running and self._in_turn:
            self._interrupted = True
            await write_json(self.proc, {"type": "control_request", "request_id": "interrupt",
                                         "request": {"subtype": "interrupt"}})
