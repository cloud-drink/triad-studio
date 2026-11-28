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
    """适配器吐出的统一事件。kind: delta | tool | status | summary | commentary | done | error"""

    kind: str
    text: str = ""
    tool: ToolActivity | None = None


@dataclass
class ModelInfo:
    id: str
    name: str
    efforts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
