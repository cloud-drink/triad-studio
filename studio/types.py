from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class ToolActivity:
    id: str = ""
    action: str = ""
    state: str = ""
    detail: str = ""


@dataclass
class AgentEvent:
    """适配器吐出的统一事件。kind: delta | tool | status | summary | commentary | usage | done | error"""

    kind: str
    text: str = ""
    tool: ToolActivity | None = None
    usage: dict | None = None


@dataclass
class ModelInfo:
    id: str
    name: str
    efforts: list[str] = field(default_factory=list)
    context_window: int | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        if d.get("context_window") is None:
            d.pop("context_window", None)
        return d
