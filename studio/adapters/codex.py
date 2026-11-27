from __future__ import annotations

from ..types import AgentEvent, ModelInfo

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
