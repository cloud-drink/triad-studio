from __future__ import annotations

import asyncio
from pathlib import Path

from ..config import CLI_PATHS
from ..mcp_install import STUDIO_MCP_TOOLS, write_claude_bus_config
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
    """从 Claude stream-json 的 stream_event / assistant / result 消息提取精确 token 用量与上下文上限。"""
    t = msg.get("type")
    if t == "stream_event":
        ev = msg.get("event") or {}
        et = ev.get("type")
        if et == "message_start":
            m = ev.get("message") or {}
            u = m.get("usage")
            if not isinstance(u, dict):
                return None
            inp = int(u.get("input_tokens") or 0)
            cr = int(u.get("cache_read_input_tokens") or 0)
            cc = int(u.get("cache_creation_input_tokens") or 0)
            out = int(u.get("output_tokens") or 0)
            if not (inp or cr or cc or out):
                return None
            return {
                "_stage": "message_start",
                "_msg_id": m.get("id") or "",
                "used": inp + cr + cc + out,
                "input_tokens": inp,
                "cache_read_tokens": cr,
                "cache_creation_tokens": cc,
                "output_tokens": out,
            }
        if et == "message_delta":
            u = ev.get("usage")
            if not isinstance(u, dict):
                return None
            inp = int(u.get("input_tokens") or 0)
            cr = int(u.get("cache_read_input_tokens") or 0)
            cc = int(u.get("cache_creation_input_tokens") or 0)
            out = int(u.get("output_tokens") or 0)
            if not (inp or cr or cc or out):
                return None
            return {
                "_stage": "message_delta",
                "used": inp + cr + cc + out,
                "input_tokens": inp,
                "cache_read_tokens": cr,
                "cache_creation_tokens": cc,
                "output_tokens": out,
            }
        return None
    if t == "assistant":
        m = msg.get("message") or {}
        u = m.get("usage")
        if not isinstance(u, dict):
            return None
        inp = int(u.get("input_tokens") or 0)
        cr = int(u.get("cache_read_input_tokens") or 0)
        cc = int(u.get("cache_creation_input_tokens") or 0)
        out = int(u.get("output_tokens") or 0)
        if not (inp or cr or cc or out):
            return None
        return {
            "_stage": "assistant",
            "_msg_id": m.get("id") or "",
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
            "_stage": "result",
            "used": inp + cr + cc + out,
            "input_tokens": inp,
            "cache_read_tokens": cr,
            "cache_creation_tokens": cc,
            "output_tokens": out,
            "context_window": cw or None,
        }
    return None


class _ClaudeUsageTracker:
    """聚合单回合多步流式事件，精准拿到最后一次 API 调用的上下文占用与最终 output_tokens。

    --include-partial-messages 下，assistant 事件的 output_tokens 常停在起手时的 1，
    真正的输出 token 数在 stream_event(message_delta) 中到达；而 result.usage 是回合内
    多次工具调用的累加值，不能直接替代单次请求的 cache_read。
    """

    def __init__(self) -> None:
        self.call_count = 0
        self.last_msg_id = ""
        self.last_call: dict | None = None
        self.final_usage: dict | None = None

    def feed(self, msg: dict) -> None:
        u = extract_usage(msg)
        if not u:
            return
        stage = u.get("_stage")
        if stage == "message_start":
            mid = u.get("_msg_id") or ""
            if not mid or mid != self.last_msg_id:
                self.call_count += 1
                self.last_msg_id = mid
            self.last_call = {
                "input_tokens": u["input_tokens"],
                "cache_read_tokens": u["cache_read_tokens"],
                "cache_creation_tokens": u["cache_creation_tokens"],
                "output_tokens": u["output_tokens"],
            }
            self.last_call["used"] = (
                self.last_call["input_tokens"]
                + self.last_call["cache_read_tokens"]
                + self.last_call["cache_creation_tokens"]
                + self.last_call["output_tokens"]
            )
            self.final_usage = dict(self.last_call)
            return
        if stage == "assistant":
            mid = u.get("_msg_id") or ""
            if self.last_call is None or (mid and mid != self.last_msg_id):
                if not mid or mid != self.last_msg_id:
                    self.call_count += 1
                    self.last_msg_id = mid
                self.last_call = {
                    "input_tokens": u["input_tokens"],
                    "cache_read_tokens": u["cache_read_tokens"],
                    "cache_creation_tokens": u["cache_creation_tokens"],
                    "output_tokens": u["output_tokens"],
                }
            else:
                self.last_call["input_tokens"] = u["input_tokens"]
                self.last_call["cache_read_tokens"] = u["cache_read_tokens"]
                self.last_call["cache_creation_tokens"] = u["cache_creation_tokens"]
                self.last_call["output_tokens"] = max(self.last_call["output_tokens"], u["output_tokens"])
            self.last_call["used"] = (
                self.last_call["input_tokens"]
                + self.last_call["cache_read_tokens"]
                + self.last_call["cache_creation_tokens"]
                + self.last_call["output_tokens"]
            )
            self.final_usage = dict(self.last_call)
            return
        if stage == "message_delta":
            if self.last_call is None:
                self.last_call = {
                    "input_tokens": u["input_tokens"],
                    "cache_read_tokens": u["cache_read_tokens"],
                    "cache_creation_tokens": u["cache_creation_tokens"],
                    "output_tokens": u["output_tokens"],
                }
            else:
                # 仅在 message_delta 显式带了非零输入/缓存值时更新；output_tokens 取最终较大值
                if u["input_tokens"]:
                    self.last_call["input_tokens"] = u["input_tokens"]
                if u["cache_read_tokens"]:
                    self.last_call["cache_read_tokens"] = u["cache_read_tokens"]
                if u["cache_creation_tokens"]:
                    self.last_call["cache_creation_tokens"] = u["cache_creation_tokens"]
                if u["output_tokens"]:
                    self.last_call["output_tokens"] = max(self.last_call["output_tokens"], u["output_tokens"])
            self.last_call["used"] = (
                self.last_call["input_tokens"]
                + self.last_call["cache_read_tokens"]
                + self.last_call["cache_creation_tokens"]
                + self.last_call["output_tokens"]
            )
            self.final_usage = dict(self.last_call)
            return
        if stage == "result":
            cw = u.get("context_window")
            if self.last_call:
                out_tok = self.last_call["output_tokens"]
                # 若未收到 message_delta 且仅经历单次调用，用 result 的最终 output_tokens 兜底纠正 1-token 占位值
                if out_tok <= 1 and u["output_tokens"] > out_tok and self.call_count <= 1:
                    out_tok = u["output_tokens"]
                inp = self.last_call["input_tokens"]
                cr = self.last_call["cache_read_tokens"]
                cc = self.last_call["cache_creation_tokens"]
                used = inp + cr + cc + out_tok
                self.final_usage = {
                    "used": used,
                    "input_tokens": inp,
                    "cache_read_tokens": cr,
                    "cache_creation_tokens": cc,
                    "output_tokens": out_tok,
                    "context_window": cw or None,
                }
            else:
                self.final_usage = {
                    "used": u["used"],
                    "input_tokens": u["input_tokens"],
                    "cache_read_tokens": u["cache_read_tokens"],
                    "cache_creation_tokens": u["cache_creation_tokens"],
                    "output_tokens": u["output_tokens"],
                    "context_window": cw or None,
                }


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
        bus_cfg_path = None
        if isinstance(self.bus_config, dict) and self.bus_config.get("sock") and self.bus_config.get("room_id") is not None:
            bus_cfg_path = write_claude_bus_config(
                Path(self.bus_config["config_dir"]),
                sock_path=Path(self.bus_config["sock"]),
                room_id=int(self.bus_config["room_id"]),
                agent="claude",
                workspace=self.bus_config.get("workspace") or self.workspace,
            )
        bus_tools = list(STUDIO_MCP_TOOLS) if bus_cfg_path else []
        cmd = [CLI_PATHS["claude"], "-p",
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages"]
        if perm == "full":
            cmd += ["--permission-mode", "bypassPermissions", "--setting-sources", "user,project,local"]
        elif perm == "edit":
            tools = ["Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "Bash"] + (
                ["WebSearch", "WebFetch"] if self.web else []
            ) + bus_tools
            cmd += ["--permission-mode", "acceptEdits",
                    "--allowedTools", ",".join(tools),
                    "--setting-sources", "user,project,local",
                    "--strict-mcp-config"]
        else:
            tools = ["Read", "Glob", "Grep"] + (["WebSearch", "WebFetch"] if self.web else []) + bus_tools
            cmd += ["--permission-mode", "dontAsk",
                    "--allowedTools", ",".join(tools),
                    "--disallowedTools", "Edit,Write,NotebookEdit,Bash",
                    # 加载用户全局/项目/本地配置（含全局 CLAUDE.md 与 Claude 原生项目记忆）
                    "--setting-sources", "user,project,local",
                    # 不加载用户/项目配置的 MCP 服务器：它们的工具不受上面的只读白名单约束（仅放行工作室内 triad_bus）
                    "--strict-mcp-config"]
        if bus_cfg_path:
            cmd += ["--mcp-config", str(bus_cfg_path)]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        if self.session_id:
            cmd += ["--resume", self.session_id]
        return cmd

    async def start(self) -> None:
        self.proc = await self.procman.spawn(
            self.build_cmd(), self.workspace, None, label="claude")
        await write_json(self.proc, {"type": "control_request", "request_id": "init",
                                     "request": {"subtype": "initialize"}})
        while True:
            msg = await asyncio.wait_for(self._next(), 90)
            # 握手阶段的 SessionStart hook 会提前带出 session_id，但此时尚未发过任何用户消息、
            # Claude 不会落盘 .jsonl；若在首轮前重启/换模型，绝不能用未落盘 ID 走 --resume。
            self._capture(msg, persist_session=False)
            if msg.get("type") == "control_response":
                resp = (msg.get("response") or {}).get("response") or {}
                self._models = parse_models(resp.get("models") or [])
                return

    async def _next(self) -> dict:
        msg = await read_json_line(self.proc.stdout)
        if msg is None:
            raise ConnectionError("Claude 进程已退出")
        return msg

    def _capture(self, msg: dict, *, persist_session: bool = True) -> None:
        if persist_session and msg.get("session_id"):
            self.session_id = msg["session_id"]
        if msg.get("type") == "rate_limit_event":
            from .. import quotas
            quotas.record_claude_rate_limit(msg)

    async def send(self, text: str):
        await self.ensure_started()
        self._interrupted = False
        self._in_turn = True
        try:
            await write_json(self.proc, {"type": "user",
                                         "message": {"role": "user", "content": text}})
            tracker = _ClaudeUsageTracker()
            while True:
                msg = await self._next()
                self._capture(msg)
                tracker.feed(msg)
                for update in tool_updates(msg):
                    yield update
                ev = translate(msg)
                if ev:
                    if ev.kind == "error" and self._interrupted:
                        ev = AgentEvent("error", "已中断")
                    if ev.kind == "done" and tracker.final_usage:
                        yield AgentEvent("usage", usage=tracker.final_usage)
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
