from __future__ import annotations

import asyncio
import json
import os
import re
import tomllib
from pathlib import Path

from ..config import CLI_PATHS
from ..mcp_install import codex_bus_flags
from ..types import AgentEvent, ModelInfo, ToolActivity
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError


TOOL_ITEMS = {
    "commandExecution": "运行命令", "webSearch": "搜索网页", "mcpToolCall": "调用工具",
    "dynamicToolCall": "调用工具", "fileChange": "修改文件", "imageView": "查看图片",
    "imageGeneration": "生成图片", "collabAgentToolCall": "协作任务",
}
TOOL_STATES = {"inProgress": "running", "completed": "done", "failed": "failed",
               "declined": "declined", "interrupted": "interrupted"}
# codex -c 的点分路径不支持带引号的键，只能写裸名（插件键形如 name@market）
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9_@-]+$")


def load_codex_config() -> dict:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise RuntimeError(f"无法读取 Codex 配置 config.toml：{e}（只读模式拒绝启动）") from e


def mcp_off_flags(enabled_names: list[str], config: dict) -> list[str]:
    """为每个仍启用的 MCP 服务器生成关闭用的 -c 参数。
    用户自己配的走 mcp_servers.<名>；其余视为插件带的，对每个插件键都写一遍
    plugins.<插件>.mcp_servers.<名>（对不提供它的插件无害）。"""
    user = set((config.get("mcp_servers") or {}).keys())
    plugins = list((config.get("plugins") or {}).keys())
    flags: list[str] = []
    bad: list[str] = []
    for name in enabled_names:
        if not MCP_NAME_RE.match(name):
            bad.append(name)
        elif name in user:
            flags += ["-c", f"mcp_servers.{name}.enabled=false"]
        else:
            if any(not MCP_NAME_RE.match(k) for k in plugins):
                bad.append(name)
                continue
            flags += [a for k in plugins for a in ("-c", f"plugins.{k}.mcp_servers.{name}.enabled=false")]
    if bad:
        raise RuntimeError(f"Codex 的 MCP 服务器无法安全关闭：{bad}（名称或插件键含特殊字符，只读模式拒绝启动）")
    return flags


def parse_models(data: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["id"], m.get("displayName") or m["id"],
                      [e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or []],
                      context_window=m.get("contextWindow") or m.get("context_window"))
            for m in data if not m.get("hidden")]


def tool_event(item: dict, completed: bool) -> AgentEvent:
    kind = item["type"]
    title, detail = "", ""
    state = TOOL_STATES.get(item.get("status"), "done" if completed else "running")
    if kind == "commandExecution":
        title = item.get("command") or ""
        if (code := item.get("exitCode")) is not None:
            detail = f"退出码 {code}"
            if code != 0 and state == "done":
                state = "failed"
    elif kind == "fileChange":
        changes = item.get("changes") or []
        titles = {"add": "新增", "update": "编辑", "delete": "删除"}
        lines = []
        for change in changes[:30]:
            operation = change.get("kind") or {}
            path = change.get("path") or ""
            if moved := operation.get("move_path"):
                path += f" → {moved}"
            lines.append(f"{titles.get(operation.get('type'), '修改')} {path}")
        if len(changes) > 30:
            lines.append(f"另有 {len(changes) - 30} 个文件")
        title, _, detail = "\n".join(lines).partition("\n")
    elif kind == "webSearch":
        title = item.get("query") or ""
    elif kind in ("imageView", "imageGeneration"):
        title = item.get("path") or item.get("savedPath") or ""
        if item.get("failure"):
            state = "failed"
    else:
        title = "/".join(filter(None, (item.get("server") or item.get("namespace"), item.get("tool"))))
    action = TOOL_ITEMS[kind]
    return AgentEvent("tool", title or action, ToolActivity(item.get("id") or "", action, state, detail))


def translate(note: dict, commentary: set[str] | None = None) -> AgentEvent | None:
    method = note.get("method")
    p = note.get("params") or {}
    if method == "thread/tokenUsage/updated":
        tu = p.get("tokenUsage") or {}
        last = tu.get("last") if isinstance(tu.get("last"), dict) else {}
        total = tu.get("total") if isinstance(tu.get("total"), dict) else {}
        cw = tu.get("modelContextWindow") or p.get("modelContextWindow")
        inp = int(last.get("inputTokens") or 0)
        cached = int(last.get("cachedInputTokens") or 0)
        cache_write = int(last.get("cacheWriteInputTokens") or 0)
        raw_out = int(last.get("outputTokens") or 0)
        reasoning = int(last.get("reasoningOutputTokens") or 0)
        raw_total = int(last.get("totalTokens") or 0)
        # Codex 的 outputTokens 通常已包含 reasoningOutputTokens（即 inp + raw_out == raw_total），不能重复相加
        if raw_total and raw_total == inp + raw_out + reasoning:
            out = raw_out + reasoning
        else:
            out = raw_out
        used = raw_total or (inp + out)
        tot = int(total.get("totalTokens") or 0) or used
        non_cached_inp = max(0, inp - cached - cache_write)
        if used or cw:
            return AgentEvent("usage", usage={
                "used": used,
                "input_tokens": non_cached_inp,
                "cache_read_tokens": cached,
                "cache_creation_tokens": cache_write,
                "output_tokens": out,
                "total_tokens": tot,
                "context_window": int(cw) if isinstance(cw, int) and cw > 0 else None,
            })
        return None
    if method == "item/agentMessage/delta":
        return AgentEvent("commentary" if commentary and p.get("itemId") in commentary else "delta",
                          p.get("delta", ""))
    if method == "item/reasoning/summaryTextDelta":
        return AgentEvent("summary", p.get("delta", ""))
    if method == "item/reasoning/summaryPartAdded" and p.get("summaryIndex"):
        return AgentEvent("summary", "\n\n")
    if method in ("item/started", "item/completed"):
        item = p.get("item") or {}
        if method == "item/started" and item.get("type") == "reasoning":
            return AgentEvent("status", "正在分析")
        if commentary is not None and item.get("type") == "agentMessage":
            if method == "item/started" and item.get("phase") == "commentary" and item.get("id"):
                commentary.add(item["id"])
            elif method == "item/completed":
                commentary.discard(item.get("id"))
        if item.get("type") in TOOL_ITEMS:
            return tool_event(item, method == "item/completed")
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


def belongs(note: dict, thread_id: str | None, turn_id: str | None) -> bool:
    """通知是否属于当前回合。带了别的 threadId/turnId 的（如被放弃的上一轮迟到的通知）丢掉。"""
    p = note.get("params") or {}
    th = p.get("threadId")
    if th and thread_id and th != thread_id:
        return False
    tid = p.get("turnId") or (p.get("turn") or {}).get("id")
    return not (tid and turn_id and tid != turn_id)


class CodexAdapter(AgentAdapter):
    name = "codex"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mcp_flags: list[str] = []
        self._turn_id: str | None = None
        self._in_turn = False
        self._interrupt_pending = False

    def build_cmd(self) -> list[str]:
        cmd = [CLI_PATHS["codex"], "app-server",
               "-c", "features.memories=false",
               "-c", f'web_search="{"live" if self.web else "disabled"}"']
        # MCP 服务器不受只读沙箱约束，先逐个关掉用户/插件 MCP，再仅挂载工作室内 triad_bus
        cmd += self._mcp_flags
        if isinstance(self.bus_config, dict) and self.bus_config.get("sock") and self.bus_config.get("room_id") is not None:
            cmd += codex_bus_flags(
                sock_path=Path(self.bus_config["sock"]),
                room_id=int(self.bus_config["room_id"]),
                agent="codex",
                workspace=self.bus_config.get("workspace") or self.workspace,
            )
        return cmd

    async def _list_mcp(self, flags: list[str] = ()) -> list[dict]:
        """用 `codex mcp list --json` 列出 MCP 服务器（含插件带的）。列不出来就拒绝启动。"""
        proc = await self.procman.spawn([CLI_PATHS["codex"], "mcp", "list", "--json", *flags],
                                        self.workspace, None, label="codex-mcp")
        try:
            proc.stdin.close()
            out = await asyncio.wait_for(proc.stdout.read(), 60)
        finally:
            await self.procman.terminate(proc)
        # 看门脚本的退出码恒为 -9，只能靠输出判断：必须是 JSON 列表（空输出也算失败）
        try:
            data = json.loads(out)
            if not isinstance(data, list):
                raise TypeError("不是列表")
            return [s for s in data if isinstance(s, dict) and s.get("name")]
        except (ValueError, TypeError) as e:
            raise RuntimeError(f"无法读取 Codex 的 MCP 配置：{e}") from e

    async def _disable_mcp(self) -> list[str]:
        """生成关闭全部已启用 MCP 服务器的 -c 参数，并用 mcp list 复核确实都关了。"""
        enabled = [str(s["name"]) for s in await self._list_mcp() if s.get("enabled")]
        flags = mcp_off_flags(enabled, load_codex_config())
        if flags:
            still = [str(s["name"]) for s in await self._list_mcp(flags) if s.get("enabled")]
            if still:
                raise RuntimeError(f"Codex 的 MCP 服务器未能关闭：{still}（只读模式拒绝启动）")
        return flags

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if "pproval" in method:  # 各类 *Approval 请求：只读模式一律拒绝，可写模式允许工作区内操作
            return {"decision": "accept" if self.writable else "decline"}
        return None

    async def start(self) -> None:
        self._mcp_flags = [] if self.permission == "full" else await self._disable_mcp()
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="codex")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._turn_id = None
        await self.rpc.request("initialize", {"clientInfo": {"name": "ai-studio", "version": "0.1"}})
        await self.rpc.notify("initialized")
        sandbox = {"read-only": "read-only", "edit": "workspace-write", "full": "danger-full-access"}[self.permission]
        params = {"cwd": str(self.workspace), "sandbox": sandbox, "approvalPolicy": "never"}
        if self.model:
            params["model"] = self.model
        res = None
        if self.session_id:
            try:
                res = await self.rpc.request("thread/resume", {**params, "threadId": self.session_id})
            except JsonRpcError:
                res = None
                self.context_reset = True
        if res is None:
            res = await self.rpc.request("thread/start", params)
        self.session_id = res["thread"]["id"]
        lst = await self.rpc.request("model/list", {})
        self._models = parse_models((lst or {}).get("data") or [])

    async def thread_op(self, op: str, thread_id: str) -> None:
        """用一个临时的 app-server（同样关掉 MCP、关联网）对某个会话执行 thread/archive、
        thread/unarchive 或 thread/delete，不发任何提示词；结束后进程随即关闭。失败抛异常。"""
        if op not in ("archive", "unarchive", "delete"):
            raise ValueError(f"不支持的操作：{op}")
        self.web = False
        try:
            self._mcp_flags = await self._disable_mcp()
            self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None,
                                                 label="codex-thread")
            self.rpc = JsonRpcConnection(self.proc, self._on_request)
            await self.rpc.request("initialize", {"clientInfo": {"name": "ai-studio", "version": "0.1"}})
            await self.rpc.notify("initialized")
            await self.rpc.request(f"thread/{op}", {"threadId": thread_id})
        finally:
            await self.close()

    def set_model(self, model: str | None, effort: str | None) -> None:
        # Codex 每个回合都能指定模型与强度，不用重启
        self.model, self.effort = model, effort

    async def send(self, text: str):
        await self.ensure_started()
        self.rpc.drain()
        params = {"threadId": self.session_id, "input": [{"type": "text", "text": text}], "summary": "auto"}
        if self.model:
            params["model"] = self.model
        if self.effort:
            params["effort"] = self.effort
        self._in_turn = True
        self._interrupt_pending = False
        commentary: set[str] = set()
        try:
            res = await self.rpc.request("turn/start", params)
            self._turn_id = ((res or {}).get("turn") or {}).get("id")
            if self._interrupt_pending:  # 回合 ID 还没拿到时用户就点了中断
                await self._send_interrupt()
            while True:
                note = await self.rpc.notifications.get()
                if not belongs(note, self.session_id, self._turn_id):
                    continue
                ev = translate(note, commentary)
                if ev:
                    yield ev
                    if ev.kind in ("done", "error"):
                        return
        finally:
            self._in_turn = False
            self._turn_id = None
            self._interrupt_pending = False

    async def _send_interrupt(self) -> None:
        try:
            await self.rpc.request("turn/interrupt",
                                   {"threadId": self.session_id, "turnId": self._turn_id}, timeout=10)
        except Exception:
            pass

    async def interrupt(self) -> None:
        if not self.running:
            return
        if self._turn_id:
            await self._send_interrupt()
        elif self._in_turn:
            self._interrupt_pending = True
