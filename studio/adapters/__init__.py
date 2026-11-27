from __future__ import annotations

from pathlib import Path

from .antigravity import AntigravityAdapter
from .base import AgentAdapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter

ADAPTERS: dict[str, type[AgentAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "antigravity": AntigravityAdapter,
}


def make_adapter(agent: str, procman, workspace: Path, **kwargs) -> AgentAdapter:
    return ADAPTERS[agent](procman, workspace, **kwargs)
