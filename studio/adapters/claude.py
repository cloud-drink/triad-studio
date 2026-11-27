from __future__ import annotations

from ..types import AgentEvent, ModelInfo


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
