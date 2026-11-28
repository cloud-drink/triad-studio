from __future__ import annotations

import asyncio

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo, ToolActivity
from .base import AgentAdapter, read_json_line, write_json

TOOL_ACTIONS = {"Read": "读取文件", "Glob": "查找文件", "Grep": "搜索内容",
                "WebSearch": "搜索网页", "WebFetch": "读取网页", "Bash": "运行命令",
                "Edit": "修改文件", "Write": "写入文件", "NotebookEdit": "修改文件"}


def tool_event(block: dict) -> AgentEvent:
    name = block.get("name") or "调用工具"
    args = block.get("input") or {}
    subject = (args.get("file_path") or args.get("notebook_path") or args.get("command") or
               args.get("query") or args.get("pattern") or args.get("url"))
    detail = args.get("path") if subject else ""
    return AgentEvent("tool", subject or name, ToolActivity(block.get("id") or "",
                      TOOL_ACTIONS.get(name, "调用工具"), "running", detail or ""))


def tool_updates(msg: dict):
    kind = msg.get("type")
    if kind not in ("assistant", "user"):
        return
    content = (msg.get("message") or {}).get("content")
    if not isinstance(content, list):
        return
    for block in content:
        if kind == "assistant" and block.get("type") in ("tool_use", "server_tool_use"):
            yield tool_event(block)
        elif kind == "user" and block.get("type") == "tool_result" and block.get("tool_use_id"):
            state = "failed" if block.get("is_error") else "done"
            yield AgentEvent("tool", tool=ToolActivity(block["tool_use_id"], state=state))
        elif kind == "assistant" and block.get("type") in ("web_search_tool_result", "web_fetch_tool_result"):
            result = block.get("content")
            failed = isinstance(result, dict) and str(result.get("type", "")).endswith("_error")
            yield AgentEvent("tool", tool=ToolActivity(block.get("tool_use_id") or "",
                                                      state="failed" if failed else "done"))


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["value"], m.get("displayName") or m["value"],
                      list(m.get("supportedEffortLevels") or []))
            for m in raw if m.get("value")]


def extract_usage(msg: dict) -> dict | None:
    """从 Claude stream-json 的 assistant / result 消息提取精确 token 用量与上下文上限。"""
    t = msg.get("type")
    if t == "assistant":
        u = (msg.get("message") or {}).get("usage")
        if not isinstance(u, dict):
            return None
        inp = int(u.get("input_tokens") or 0)
        cr = int(u.get("cache_read_input_tokens") or 0)
        cc = int(u.get("cache_creation_input_tokens") or 0)
        out = int(u.get("output_tokens") or 0)
        if not (inp or cr or cc or out):
            return None
        return {
            "used": inp + cr + cc + out,
            "input_tokens": inp,
            "cache_read_tokens": cr,
            "cache_creation_tokens": cc,
            "output_tokens": out,
        }
    if t == "result":
        u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        mu = msg.get("modelUsage") if isinstance(msg.get("modelUsage"), dict) else {}
        cw = 0
        for entry in mu.values():
            if isinstance(entry, dict) and isinstance(entry.get("contextWindow"), int):
                cw = max(cw, entry["contextWindow"])
        inp = int(u.get("input_tokens") or 0)
        cr = int(u.get("cache_read_input_tokens") or 0)
        cc = int(u.get("cache_creation_input_tokens") or 0)
        out = int(u.get("output_tokens") or 0)
        if not (inp or cr or cc or out or cw):
            return None
        return {
            "used": inp + cr + cc + out,
            "input_tokens": inp,
            "cache_read_tokens": cr,
            "cache_creation_tokens": cc,
            "output_tokens": out,
            "context_window": cw or None,
        }
    return None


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
                return tool_event(block)
            if block.get("type") in ("thinking", "redacted_thinking"):
                return AgentEvent("status", "正在分析")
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
        perm = self.permission
        cmd = [CLI_PATHS["claude"], "-p",
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages"]
        if perm == "full":
            cmd += ["--permission-mode", "bypassPermissions", "--setting-sources", "project,local"]
        elif perm == "edit":
            tools = ["Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "Bash"] + (
                ["WebSearch", "WebFetch"] if self.web else []
            )
            cmd += ["--permission-mode", "acceptEdits",
                    "--allowedTools", ",".join(tools),
                    "--setting-sources", "project,local",
                    "--strict-mcp-config"]
        else:
            tools = ["Read", "Glob", "Grep"] + (["WebSearch", "WebFetch"] if self.web else [])
            cmd += ["--permission-mode", "plan",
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
            last_usage: dict | None = None
            while True:
                msg = await self._next()
                self._capture(msg)
                u = extract_usage(msg)
                if u:
                    # 优先保留 assistant 精确的上下文占用，同时合并 result 里带来的 context_window
                    if msg.get("type") == "result" and last_usage:
                        merged = {**u}
                        if last_usage.get("used"):
                            merged["used"] = last_usage["used"]
                            merged["input_tokens"] = last_usage["input_tokens"]
                            merged["cache_read_tokens"] = last_usage["cache_read_tokens"]
                            merged["cache_creation_tokens"] = last_usage["cache_creation_tokens"]
                            merged["output_tokens"] = last_usage["output_tokens"]
                        last_usage = merged
                    else:
                        last_usage = u
                for update in tool_updates(msg):
                    yield update
                ev = translate(msg)
                if ev:
                    if ev.kind == "error" and self._interrupted:
                        ev = AgentEvent("error", "已中断")
                    if ev.kind == "done" and last_usage:
                        yield AgentEvent("usage", usage=last_usage)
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
