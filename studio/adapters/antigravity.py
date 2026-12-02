from __future__ import annotations

import asyncio
import re
from contextlib import aclosing
from pathlib import Path

from ..config import CLI_PATHS
from ..mcp_install import AGY_STUDIO_SERVER_NAME, MCP_SERVER_NAME, STUDIO_MCP_TOOLS, agy_bus_server

STUDIO_TOOL_NAMES = tuple(t.rsplit("__", 1)[-1] for t in STUDIO_MCP_TOOLS)
from ..types import AgentEvent, ModelInfo, ToolActivity
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError

def _is_studio_bus_call(tc: dict, title: str) -> bool:
    """只放行讨论室总线 MCP 工具调用；执行/编辑类工具即使标题里恰好出现 send_message 等字样也不放行。"""
    if str(tc.get("kind") or "") in ("execute", "edit", "delete", "move"):
        return False
    return MCP_SERVER_NAME in title or AGY_STUDIO_SERVER_NAME in title or any(k in title for k in STUDIO_TOOL_NAMES)


TEXT_FALLBACK = (
    "请根据本轮的问题直接给出文字回答。不要调用工具、执行命令或申请权限。"
    "如果缺少必要信息，请说明限制，并给出能够判断的部分。"
)
DENIAL_ERROR = re.compile(
    r"(?:permission|command|tool|execution|access).{0,80}(?:denied|rejected|not allowed|not permitted)"
    r"|(?:denied|rejected).{0,80}(?:permission|command|tool|execution|access)|权限.{0,30}(?:拒绝|不足)",
    re.IGNORECASE,
)
TOOL_ACTIONS = {"read": "读取文件", "edit": "修改文件", "delete": "删除文件", "move": "移动文件",
                "search": "搜索", "execute": "运行命令", "fetch": "获取内容"}
TOOL_STATES = {"pending": "pending", "in_progress": "running", "completed": "done", "failed": "failed"}


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    # Antigravity 的推理强度编码在模型 ID 里（如 -high），因此 efforts 为空
    return [ModelInfo(m["modelId"], m.get("name") or m["modelId"], []) for m in raw if m.get("modelId")]


def parse_prompt_usage(ru: dict) -> dict | None:
    """解析 ACP session/prompt 返回的 usage。

    Antigravity ACP 中 inputTokens 是未命中缓存的纯新增输入（与 cachedReadTokens 互斥，
    totalTokens == inputTokens + cachedReadTokens + cachedWriteTokens + outputTokens）；
    而原始 Gemini API 的 promptTokenCount 则包含 cachedContentTokenCount（totalTokenCount == promptTokenCount + candidatesTokenCount）。
    此处按总和关系自动判定，避免误减导致 input_tokens 归零。
    """
    inp = int(ru.get("inputTokens") or ru.get("promptTokenCount") or 0)
    out = int(ru.get("outputTokens") or ru.get("candidatesTokenCount") or 0)
    cached = int(ru.get("cachedReadTokens") or ru.get("cachedContentTokenCount") or 0)
    cache_write = int(ru.get("cachedWriteTokens") or ru.get("cacheCreationTokens") or 0)
    raw_total = int(ru.get("totalTokens") or ru.get("totalTokenCount") or 0)
    cw = ru.get("contextWindow") or ru.get("size")
    if not (inp or out or cached or cache_write or raw_total or cw):
        return None
    if cached > 0 or cache_write > 0:
        # 若 inp 明显小于缓存，或 raw_total 与 (inp + cached + cache_write + out) 一致，说明 inp 本身不含缓存
        sep_sum = inp + cached + cache_write + out
        inc_sum = inp + out
        if inp < cached + cache_write or (raw_total and abs(raw_total - sep_sum) < abs(raw_total - inc_sum)):
            non_cached_inp = inp
            total = raw_total or sep_sum
        elif not raw_total and "inputTokens" in ru and "cachedReadTokens" in ru:
            non_cached_inp = inp
            total = sep_sum
        else:
            non_cached_inp = max(0, inp - cached - cache_write)
            total = raw_total or inc_sum
    else:
        non_cached_inp = inp
        total = raw_total or (inp + out)
    return {
        "used": total,
        "input_tokens": non_cached_inp,
        "cache_read_tokens": cached,
        "cache_creation_tokens": cache_write,
        "output_tokens": out,
        "total_tokens": total,
        "context_window": int(cw) if isinstance(cw, int) and cw > 0 else None,
    }


def translate(note: dict) -> AgentEvent | None:
    method = note.get("method")
    if method == "__closed__":
        return AgentEvent("error", "Antigravity 进程已退出")
    if method == "__permission_denied__":
        return AgentEvent("status", "工具权限已拒绝")
    if method != "session/update":
        return None
    u = (note.get("params") or {}).get("update") or {}
    kind = u.get("sessionUpdate")
    if kind == "agent_message_chunk":
        content = u.get("content") or {}
        if content.get("type") == "text":
            return AgentEvent("delta", content.get("text", ""))
    if kind in ("tool_call", "tool_call_update"):
        paths = dict.fromkeys(loc["path"] for loc in u.get("locations") or [] if loc.get("path"))
        args = u.get("rawInput")
        command = args.get("command") if isinstance(args, dict) else None
        if isinstance(command, str) and command:
            paths = {command: None, **paths}
        action = TOOL_ACTIONS.get(u.get("kind"), "调用工具" if kind == "tool_call" else "")
        state = TOOL_STATES.get(u.get("status"), "running" if kind == "tool_call" else "")
        return AgentEvent("tool", u.get("title") or "", ToolActivity(u.get("toolCallId") or "", action,
                          state, "\n".join(paths)))
    if kind == "agent_thought_chunk":
        return AgentEvent("status", "正在分析")
    if kind == "usage_update":
        used = int(u.get("used") or 0)
        size = int(u.get("size") or 0)
        if used or size:
            return AgentEvent("usage", usage={
                "used": used,
                "context_window": size or None,
                "input_tokens": used,
                "output_tokens": 0,
            })
    return None


def permission_answer(options: list[dict], writable: bool = False, permission: str | None = None) -> dict:
    """只读模式一律拒绝权限申请；修改模式优先 allow_once；完全模式优先 allow_always。"""
    mode = permission or ("edit" if writable else "read-only")
    if mode != "read-only":
        order = ("allow_always", "allow_once", "allow") if mode == "full" else ("allow_once", "allow")
        for preferred in order:
            for o in options:
                if str(o.get("kind", "")).startswith(preferred):
                    return {"outcome": {"outcome": "selected", "optionId": o["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}
    for o in options:
        if str(o.get("kind", "")).startswith("reject"):
            return {"outcome": {"outcome": "selected", "optionId": o["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


class AntigravityAdapter(AgentAdapter):
    name = "antigravity"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._model_dirty = False
        self._applied_model: str | None = None  # 最近一次成功生效的模型
        self._model_error: str | None = None  # 待报给用户的切换模型错误（只报一次）
        self._prompt_active = False
        self._interrupted = False
        self._permission_denied = False

    def build_cmd(self) -> list[str]:
        # 注：agy acp 没有关闭用户级 MCP 服务器的参数；session/new 里传 mcpServers=[] 只是不额外添加
        return [CLI_PATHS["antigravity"], "acp"]

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if method == "session/request_permission":
            if self._interrupted:
                return {"outcome": {"outcome": "cancelled"}}
            # 放行工作室内 triad_bus 消息传递与只读工具，不将其误判为越权写操作
            tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            title = str(tc.get("title") or tc.get("name") or "")
            if _is_studio_bus_call(tc, title):
                return permission_answer(params.get("options") or [], permission="edit")
            if not self.writable:
                if self._prompt_active and params.get("sessionId") == self.session_id and not self._permission_denied:
                    self._permission_denied = True
                    self.rpc.notifications.put_nowait({"method": "__permission_denied__"})
            return permission_answer(params.get("options") or [], permission=self.permission)
        return None

    async def _apply_model(self) -> None:
        """把 self.model 应用到会话；失败时退回上一个生效的模型，错误留给下一轮报一次。"""
        self._model_dirty = False
        try:
            await self.rpc.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
            self._applied_model = self.model
        except JsonRpcError as e:
            self._model_error = f"切换模型失败：{e}"
            self.model = self._applied_model

    async def start(self) -> None:
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="antigravity")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._model_dirty = False
        self._applied_model = None
        init = await self.rpc.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False}})
        can_load = bool(((init or {}).get("agentCapabilities") or {}).get("loadSession"))
        mcp_servers = []
        if isinstance(self.bus_config, dict) and self.bus_config.get("sock") and self.bus_config.get("room_id") is not None:
            mcp_servers = [agy_bus_server(
                sock_path=Path(self.bus_config["sock"]),
                room_id=int(self.bus_config["room_id"]),
                agent="antigravity",
                workspace=self.bus_config.get("workspace") or self.workspace,
            )]
        base = {"cwd": str(self.workspace), "mcpServers": mcp_servers}
        res, loaded = None, False
        if self.session_id and can_load:
            try:  # 成功的结果可以是 null，所以用 loaded 标记而不是看 res
                res = await self.rpc.request("session/load", {**base, "sessionId": self.session_id},
                                             timeout=180)
                loaded = True
            except JsonRpcError:
                pass
        if not loaded:
            if self.session_id:
                self.context_reset = True
            res = await self.rpc.request("session/new", base)
            self.session_id = res["sessionId"]
        models = parse_models(((res or {}).get("models") or {}).get("availableModels") or [])
        if models:  # 加载结果里没带模型：保留之前拿到的
            self._models = models
        self.rpc.drain()  # 丢掉 session/load 回放的历史
        # 对应 agy acp 真实模式：只读用 default（写/命令一律询问并由 _on_request 拒绝，避免 plan 每轮重复注入 ~800 token）；
        # 修改用 accept-edits，完全用 auto。兼容不认这些 modeId 的旧版 ACP。
        target_mode = {"read-only": "default", "edit": "accept-edits", "full": "auto"}.get(self.permission, "default")
        try:
            await self.rpc.request("session/set_mode", {"sessionId": self.session_id, "modeId": target_mode})
        except JsonRpcError:
            pass
        if self.model:
            await self._apply_model()

    def set_model(self, model: str | None, effort: str | None) -> None:
        self.model, self.effort = model, effort
        self._model_dirty = True

    def set_web(self, web: bool) -> None:
        self.web = web  # Antigravity 没有联网开关，记下即可，不必重启

    def _studio_bus_text(self, text: str) -> str:
        """挂载了讨论室总线时，提示本会话的讨论室总线名为 `triad_room`（避免与用户全局的桌面域同名总线混淆）。
        只追加说明，不改写提示正文：用户原话里提到的 `triad_bus` 保持原样。"""
        if isinstance(self.bus_config, dict) and self.bus_config.get("sock") and MCP_SERVER_NAME in text:
            return text + (
                f"\n\n（注：上文提到的讨论室协作总线 `{MCP_SERVER_NAME}` 的工具，在你这里挂载为 `{AGY_STUDIO_SERVER_NAME}`，"
                f"请调用 `{AGY_STUDIO_SERVER_NAME}` 的同名工具；若同时看到名为 `{MCP_SERVER_NAME}` 的服务器，"
                f"那是外部桌面域，请勿用它与讨论室同伴通信。）"
            )
        return text

    async def send(self, text: str):
        text = self._studio_bus_text(text)
        await self.ensure_started()
        if self._model_dirty and self.model:
            await self._apply_model()
        if self._model_error:
            err, self._model_error = self._model_error, None
            yield AgentEvent("error", err)
            return
        self._interrupted = False
        self._prompt_active = True
        try:
            for attempt, prompt in enumerate((text, TEXT_FALLBACK)):
                self._permission_denied = False
                has_text = False
                async with aclosing(self._prompt_events(prompt)) as events:
                    async for event in events:
                        if event.kind in ("done", "cancelled", "denied", "error"):
                            break
                        if event.kind == "delta" and event.text.strip():
                            has_text = True
                        yield event
                if self._interrupted:
                    yield AgentEvent("error", "已中断")
                    return
                if event.kind == "error":
                    yield event
                    return
                can_fallback = event.kind in ("cancelled", "denied") or event.text in ("", "end_turn")
                if not has_text and self._permission_denied and attempt == 0 and can_fallback:
                    yield AgentEvent("status", "工具不可用，正在改用文字回答")
                    if self._interrupted:
                        yield AgentEvent("error", "已中断")
                        return
                    continue
                if not has_text and (self._permission_denied or attempt):
                    yield AgentEvent("error", "工具权限已拒绝，Antigravity 未返回文字")
                elif event.kind == "cancelled" and not (has_text and self._permission_denied):
                    yield AgentEvent("error", "已中断")
                elif event.kind == "denied" and not (has_text and self._permission_denied):
                    yield AgentEvent("error", event.text)
                else:
                    yield AgentEvent("done")
                return
        finally:
            self._prompt_active = False
            self._permission_denied = False
            self._interrupted = False

    async def _prompt_events(self, text: str):
        self.rpc.drain()
        req = asyncio.create_task(self.rpc.request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=None))
        get = None
        try:
            while not req.done():
                get = asyncio.create_task(self.rpc.notifications.get())
                done, _ = await asyncio.wait({req, get}, return_when=asyncio.FIRST_COMPLETED)
                if get in done:
                    ev = self._translate_update(get.result())
                    if ev:
                        yield ev
                        if ev.kind == "error":
                            return
                else:
                    get.cancel()
            # ACP 在 prompt 响应前发完本轮通知，先消费队列，再决定是否结束或回退。
            while not self.rpc.notifications.empty():
                ev = self._translate_update(self.rpc.notifications.get_nowait())
                if ev and ev.kind != "error":
                    yield ev
            try:
                res = req.result()
            except JsonRpcError as e:
                permission_error = e.error.get("code") == -32800 or DENIAL_ERROR.search(str(e))
                yield AgentEvent("denied" if self._permission_denied and permission_error else "error", str(e))
                return
            except ConnectionError as e:
                yield AgentEvent("error", str(e))
                return
            if isinstance(res, dict) and isinstance(res.get("usage"), dict):
                ru = res["usage"]
                u = parse_prompt_usage(ru)
                if u:
                    yield AgentEvent("usage", usage=u)
            reason = (res or {}).get("stopReason", "")
            yield AgentEvent("cancelled" if reason == "cancelled" else "done", reason)
        finally:
            if get is not None:
                get.cancel()
            req.cancel()
            await asyncio.gather(req, *([get] if get is not None else []), return_exceptions=True)

    def _translate_update(self, note: dict) -> AgentEvent | None:
        session = (note.get("params") or {}).get("sessionId")
        if session and session != self.session_id:
            return None
        return translate(note)

    async def interrupt(self) -> None:
        if self._prompt_active:
            self._interrupted = True
        if self.running and self.session_id:
            try:
                await self.rpc.notify("session/cancel", {"sessionId": self.session_id})
            except Exception:
                pass
