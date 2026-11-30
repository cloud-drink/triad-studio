from __future__ import annotations

import copy
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

AGENTS: tuple[str, ...] = ("claude", "codex", "antigravity")
DISPLAY = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}
ALIASES = {
    "claude": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "gemini": "antigravity",
}
ALL_WORDS = ("全部", "all")
PERMISSION_MODES: tuple[str, ...] = ("read-only", "edit", "full")

# 启动 AI 进程前要清掉的环境变量，确保走用户本人订阅而不是 API 计费
STRIP_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "CODEX_API_KEY",
    # 改走别的服务端/计费渠道的
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    # 工作室自己若在 Claude Code 里启动，别让子 Claude 以为自己是嵌套会话
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
)


def _find(name: str, fallbacks: list[str]) -> str:
    found = shutil.which(name)
    if found:
        return found
    for f in fallbacks:
        p = os.path.expanduser(f)
        if os.path.exists(p):
            return p
    return name


CLI_PATHS = {
    "claude": _find("claude", ["/opt/homebrew/bin/claude"]),
    "codex": _find("codex", ["/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"]),
    "antigravity": _find("agy", ["~/.local/bin/agy"]),
}

DEFAULT_SETTINGS: dict = {
    "default_agent": "claude",  # 日常不点名时默认由哪位 AI 主理（可在设置里修改）
    "summarizer": "claude",
    "discussion_rounds": 3,
    "max_ai_hops": 4,
    "random_mode": "multi",  # 兼容旧配置键
    "web_search": True,
    "permission_mode": "read-only",  # read-only（只读）| edit（修改）| full（完全）
    "auto_split_rules": True,  # 规则文件（AGENTS.md / CLAUDE.md）超 20KB 时自动无损拆分并留备份
    "turn_timeout_sec": 300,
    "idle_close_min": 15,
    "max_resident_procs": 3,  # 全局常驻 AI 进程上限（超出时按 LRU 回收最久未用的空闲进程，绝不中断回复中的会话）
    "prewarm_lead": True,     # 打开讨论室时自动预热默认主理 AI
    "default_models": {"claude": None, "codex": None, "antigravity": None},
    "default_efforts": {"claude": None, "codex": None, "antigravity": None},
}


def default_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS)


@dataclass
class Paths:
    workspace: Path

    @property
    def root(self) -> Path:
        return self.workspace / ".studio"

    @property
    def db(self) -> Path:
        return self.root / "studio.db"

    @property
    def memory(self) -> Path:
        return self.root / "memory"

    @property
    def conclusions(self) -> Path:
        return self.root / "conclusions"

    @property
    def pids(self) -> Path:
        return self.root / "pids.json"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def models_cache(self) -> Path:
        return self.root / "models.json"

    @property
    def worktrees(self) -> Path:
        return self.root / "worktrees"

    @property
    def context(self) -> Path:
        return self.root / "context"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def instance_lock(self) -> Path:
        return self.root / ".instance.lock"

    def ensure(self) -> None:
        for p in (self.root, self.memory, self.conclusions, self.logs):
            p.mkdir(parents=True, exist_ok=True)
