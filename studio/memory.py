from __future__ import annotations

import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import AGENTS, DISPLAY

TYPES = ("user", "feedback", "project", "reference")
TAG_RE = re.compile(r"<memory\b([^>]*)>(.*?)</memory>", re.S)
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


@dataclass
class MemoryOp:
    action: str  # add | update | delete
    type: str | None
    id: str | None
    content: str


def parse_tags(text: str) -> tuple[str, list[MemoryOp]]:
    """把 AI 回复里的 <memory> 标记剥离出来，返回 (干净文本, 操作列表)。"""
    ops: list[MemoryOp] = []

    def repl(m: re.Match) -> str:
        attrs = dict(ATTR_RE.findall(m.group(1)))
        content = m.group(2).strip()
        mid = attrs.get("id")
        if mid and (attrs.get("action") == "delete" or not content):
            ops.append(MemoryOp("delete", None, mid, ""))
        elif mid:
            ops.append(MemoryOp("update", None, mid, content))
        elif content:
            mtype = attrs.get("type") if attrs.get("type") in TYPES else "project"
            ops.append(MemoryOp("add", mtype, None, content))
        return ""

    clean = TAG_RE.sub(repl, text).strip()
    return clean, ops


def _summary(content: str) -> str:
    line = content.strip().splitlines()[0] if content.strip() else ""
    return line[:80]


class MemoryStore:
    """目录结构：<root>/<agent>/MEMORY.md + <id>.md；<root>/.trash/<agent>__<id>.md"""

    def __init__(self, root: Path):
        self.root = root
        self.trash = root / ".trash"
        for a in AGENTS:
            (root / a).mkdir(parents=True, exist_ok=True)
        self.trash.mkdir(parents=True, exist_ok=True)

    # 文件读写
    @staticmethod
    def _write(path: Path, meta: dict, content: str) -> None:
        head = "\n".join(f"{k}: {v}" for k, v in meta.items())
        path.write_text(f"---\n{head}\n---\n{content.strip()}\n", encoding="utf-8")

    @staticmethod
    def _read(path: Path) -> dict:
        raw = path.read_text(encoding="utf-8")
        _, head, body = raw.split("---\n", 2)
        meta = dict(line.split(": ", 1) for line in head.strip().splitlines() if ": " in line)
        meta["content"] = body.strip()
        meta["created"] = float(meta.get("created", 0))
        meta["updated"] = float(meta.get("updated", meta["created"]))
        return meta

    def _path(self, agent: str, mid: str) -> Path:
        return self.root / agent / f"{mid}.md"

    def _reindex(self, agent: str) -> None:
        lines = [f"- {m['id']} ({m['type']}) {_summary(m['content'])}" for m in self.list(agent)]
        (self.root / agent / "MEMORY.md").write_text(
            f"# {DISPLAY[agent]} 的记忆\n\n" + "\n".join(lines) + "\n", encoding="utf-8"
        )

    # 增删改查
    def add(self, agent: str, mtype: str, content: str, room: str) -> dict:
        now = time.time()
        mid = time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
        meta = {"id": mid, "agent": agent, "type": mtype, "room": room,
                "created": now, "updated": now}
        self._write(self._path(agent, mid), meta, content)
        self._reindex(agent)
        return {**meta, "content": content.strip()}

    def get(self, agent: str, mid: str) -> dict | None:
        p = self._path(agent, mid)
        return self._read(p) if p.exists() else None

    def update(self, agent: str, mid: str, content: str) -> dict | None:
        m = self.get(agent, mid)
        if not m:
            return None
        m["content"] = content.strip()
        m["updated"] = time.time()
        body = m.pop("content")
        self._write(self._path(agent, mid), m, body)
        self._reindex(agent)
        return {**m, "content": body}

    def delete(self, agent: str, mid: str) -> bool:
        p = self._path(agent, mid)
        if not p.exists():
            return False
        shutil.move(str(p), str(self.trash / f"{agent}__{mid}.md"))
        self._reindex(agent)
        return True

    def restore(self, agent: str, mid: str) -> bool:
        t = self.trash / f"{agent}__{mid}.md"
        if not t.exists():
            return False
        shutil.move(str(t), str(self._path(agent, mid)))
        self._reindex(agent)
        return True

    def list(self, agent: str) -> list[dict]:
        items = [self._read(p) for p in (self.root / agent).glob("*.md") if p.name != "MEMORY.md"]
        return sorted(items, key=lambda m: m["created"])

    def trash_list(self) -> list[dict]:
        return sorted((self._read(p) for p in self.trash.glob("*.md")), key=lambda m: m["created"])

    def purge_trash(self, days: int = 30) -> None:
        cutoff = time.time() - days * 86400
        for p in self.trash.glob("*.md"):
            if p.stat().st_mtime < cutoff:
                p.unlink()

    def index_text(self) -> str:
        lines = []
        for a in AGENTS:
            for m in self.list(a):
                lines.append(f"[{DISPLAY[a]}] {m['id']} ({m['type']}) {_summary(m['content'])}")
        return "\n".join(lines)

    def changes_since(self, ts: float) -> list[dict]:
        out = [m for a in AGENTS for m in self.list(a) if m["updated"] > ts]
        return sorted(out, key=lambda m: m["updated"])

    def apply(self, agent: str, ops: list[MemoryOp], room: str) -> list[dict]:
        """执行 AI 的记忆操作，只能改自己的。返回成功的操作（用于聊天提示）。"""
        results = []
        for op in ops:
            if op.action == "add":
                m = self.add(agent, op.type or "project", op.content, room)
                results.append({"action": "add", "agent": agent, "id": m["id"], "content": m["content"]})
            elif op.action == "update" and self.update(agent, op.id, op.content):
                results.append({"action": "update", "agent": agent, "id": op.id, "content": op.content})
            elif op.action == "delete":
                old = self.get(agent, op.id)
                if old and self.delete(agent, op.id):
                    results.append({"action": "delete", "agent": agent, "id": op.id, "content": old["content"]})
        return results
