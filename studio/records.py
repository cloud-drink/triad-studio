"""三家 AI 自己保存的聊天记录：按会话 ID 定位，删除讨论室时移入回收站（可手动恢复）。

- Claude：<CLAUDE_CONFIG_DIR 或 ~/.claude>/projects/<编码后的工作区路径>/<会话ID>.jsonl（及同名文件夹）
- Codex：<CODEX_HOME 或 ~/.codex>/sessions/**/rollout-*-<会话ID>.jsonl；删除时调 thread/archive 归档（Codex 内可恢复）
- Antigravity：~/.gemini/antigravity-cli/<conversations|brain|annotations|implicit>/<会话ID>[.扩展名]

只处理文件名与会话 ID 完全一致的条目；会话 ID 先校验，路径解析后必须仍在对应根目录下。
回收站里的恢复 / 彻底删除见 trash.py（同样只认解析后仍在预期根目录下的路径）。
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
AGY_DIRS = ("conversations", "brain", "annotations", "implicit")


def default_trash_root() -> Path:
    return Path.home() / ".ai-studio" / "trash"


def valid_session_id(sid) -> bool:
    return isinstance(sid, str) and bool(SESSION_RE.match(sid))


def claude_projects_root() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "projects"


def codex_home() -> Path:
    base = os.environ.get("CODEX_HOME")
    return Path(base).expanduser() if base else Path.home() / ".codex"


def agy_root() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli"


def encode_claude_project(workspace: Path) -> str:
    """Claude Code 的项目目录名：绝对路径里每个非 ASCII 字母数字的字符（含中文）都换成 '-'。"""
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(workspace).resolve()))


def inside(p: Path, root: Path) -> bool:
    try:
        return p.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _same_id(name: str, sid: str) -> bool:
    return name == sid or name.startswith(sid + ".")


def claude_records(workspace: Path, sid: str) -> list[Path]:
    """优先在本工作区对应的项目目录找；找不到（如长路径被截断加哈希）再在各项目目录里找同名文件。"""
    root = claude_projects_root()
    proj = root / encode_claude_project(workspace)
    found = [p for p in (proj / f"{sid}.jsonl", proj / sid) if p.exists()]
    if not found and root.is_dir():
        for jsonl in root.glob(f"*/{sid}.jsonl"):
            found += [p for p in (jsonl, jsonl.with_suffix("")) if p.exists()]
    return [p for p in found if inside(p, root)]


def agy_records(sid: str) -> list[Path]:
    root = agy_root()
    out = []
    for d in AGY_DIRS:
        base = root / d
        if base.is_dir():
            out += sorted(p for p in base.iterdir() if _same_id(p.name, sid) and inside(p, root))
    return out


def codex_rollouts(sid: str) -> tuple[list[Path], list[Path]]:
    """(未归档的, 已归档的) rollout 文件。只用来判断状态；归档本身交给 Codex。"""
    home = codex_home()

    def find(sub: str) -> list[Path]:
        base = home / sub
        if not base.is_dir():
            return []
        return [p for p in base.rglob(f"rollout-*-{sid}.jsonl") if inside(p, base)]
    return find("sessions"), find("archived_sessions")


def locate(agent: str, workspace: Path, sid: str) -> list[Path]:
    """Claude / Antigravity 的本地记录路径（Codex 走归档，不移动文件）。"""
    if agent == "claude":
        return claude_records(workspace, sid)
    if agent == "antigravity":
        return agy_records(sid)
    return []


def root_of(agent: str) -> Path:
    return claude_projects_root() if agent == "claude" else agy_root()


def move_into(src: Path, agent: str, dest_dir: Path) -> Path:
    """把 src 移到 dest_dir 下，保留它相对该 AI 根目录的子路径（如 conversations/<id>.db、
    Claude 的 <项目目录>/<id>.jsonl：不同项目目录下的同名记录不会互相覆盖）。"""
    rel = src.relative_to(root_of(agent))
    dest = dest_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return dest


def remove(p: Path) -> None:
    """彻底删除（不进回收站）；符号链接只删链接本身。"""
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink()
