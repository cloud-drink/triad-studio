from __future__ import annotations

from ..types import AgentEvent, ModelInfo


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
