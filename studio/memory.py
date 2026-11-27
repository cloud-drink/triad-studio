from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import AGENTS, DISPLAY

TYPES = ("user", "feedback", "project", "reference")
CROSS_ROOM_TYPES = ("user", "feedback")  # 跨讨论室的偏好：删除讨论室时默认保留
TAG_RE = re.compile(r"<memory\b([^>]*)>(.*?)</memory>", re.S)
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
ID_RE = re.compile(r"^\d{8}-[0-9a-f]{6}$")
FENCE_RE = re.compile(r"```.*?(?:```|\Z)", re.S)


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

    # 先把 ``` 围栏代码块换成占位符，避免执行 AI 引用的示例语法
    fences: list[str] = []

    def hide(m: re.Match) -> str:
        fences.append(m.group(0))
        return f"\x00FENCE{len(fences) - 1}\x00"

    clean = TAG_RE.sub(repl, FENCE_RE.sub(hide, text))
    for i, f in enumerate(fences):
        clean = clean.replace(f"\x00FENCE{i}\x00", f)
    return clean.strip(), ops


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
        head = json.dumps(meta, ensure_ascii=False)
        path.write_text(f"---\n{head}\n---\n{content.strip()}\n", encoding="utf-8")

    @staticmethod
    def _read(path: Path) -> dict:
        raw = path.read_text(encoding="utf-8")
        _, head, body = raw.split("---\n", 2)
        meta = json.loads(head)
        if not isinstance(meta, dict) or "id" not in meta:
            raise ValueError("bad header")
        meta.setdefault("type", "project")
        meta["content"] = body.strip()
        meta["created"] = float(meta.get("created", 0))
        meta["updated"] = float(meta.get("updated", meta["created"]))
        return meta

    @classmethod
    def _try_read(cls, path: Path) -> dict | None:
        try:
            return cls._read(path)
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _path(self, agent: str, mid: str) -> Path | None:
        """校验 agent/id 后返回路径；非法返回 None（防路径穿越）。"""
        if agent not in AGENTS or not isinstance(mid, str) or not ID_RE.match(mid):
            return None
        p = self.root / agent / f"{mid}.md"
        if not p.resolve().is_relative_to((self.root / agent).resolve()):
            return None
        return p

    def _trash_path(self, agent: str, mid: str) -> Path | None:
        if self._path(agent, mid) is None:
            return None
        return self.trash / f"{agent}__{mid}.md"

    def _reindex(self, agent: str) -> None:
        lines = [f"- {m['id']} ({m['type']}) {_summary(m['content'])}" for m in self.list(agent)]
        (self.root / agent / "MEMORY.md").write_text(
            f"# {DISPLAY[agent]} 的记忆\n\n" + "\n".join(lines) + "\n", encoding="utf-8"
        )

    # 增删改查
    def add(self, agent: str, mtype: str, content: str, room: str,
            room_id: int | None = None) -> dict:
        now = time.time()
        mid = time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
        path = self._path(agent, mid)
        if path is None:
            raise ValueError(f"未知的 AI：{agent!r}")
        meta = {"id": mid, "agent": agent, "type": mtype, "room": room,
                "created": now, "updated": now}
        if room_id is not None:
            meta["room_id"] = room_id
        self._write(path, meta, content)
        self._reindex(agent)
        return {**meta, "content": content.strip()}

    def get(self, agent: str, mid: str) -> dict | None:
        p = self._path(agent, mid)
        return self._try_read(p) if p and p.exists() else None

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
        if p is None or not p.exists():
            return False
        dest = self._trash_path(agent, mid)
        shutil.move(str(p), str(dest))
        os.utime(dest, None)  # 30 天从进回收站起算
        self._reindex(agent)
        return True

    def purge(self, agent: str, mid: str) -> bool:
        """彻底删除（不进回收区）。"""
        p = self._path(agent, mid)
        if p is None or not p.exists():
            return False
        p.unlink()
        self._reindex(agent)
        return True

    def restore(self, agent: str, mid: str, room_id: int | None = None,
                room: str | None = None) -> bool:
        """从回收区恢复；同 id 的记忆已存在则不覆盖（返回 False）。
        给了 room_id 时改记到这个讨论室名下（恢复的讨论室是新 id）。"""
        t = self._trash_path(agent, mid)
        p = self._path(agent, mid)
        if t is None or not t.exists() or p.exists():
            return False
        shutil.move(str(t), str(p))
        if room_id is not None:
            m = self._try_read(p)
            if m:
                body = m.pop("content")
                m["room_id"] = room_id
                if room is not None:
                    m["room"] = room
                self._write(p, m, body)
        self._reindex(agent)
        return True

    def list(self, agent: str) -> list[dict]:
        items = [self._try_read(p) for p in (self.root / agent).glob("*.md") if p.name != "MEMORY.md"]
        return sorted((m for m in items if m), key=lambda m: m["created"])

    def trash_list(self) -> list[dict]:
        items = [self._try_read(p) for p in self.trash.glob("*.md")]
        return sorted((m for m in items if m), key=lambda m: m["created"])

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

    def for_room(self, room_id: int, room_name: str, name_unique: bool = True) -> tuple[list[dict], int]:
        """属于某讨论室的记忆：有 room_id 的按 id 认；旧记忆没有 room_id，只能按讨论室名认——
        只在该名字只有这一个讨论室在用（name_unique）时才认，否则不认、只计数。
        返回 (属于它的记忆, 认不清归属的旧记忆条数)。"""
        mine, ambiguous = [], 0
        for a in AGENTS:
            for m in self.list(a):
                if m.get("room_id") == room_id:
                    mine.append(m)
                elif "room_id" not in m and m.get("room") == room_name:
                    if name_unique:
                        mine.append(m)
                    else:
                        ambiguous += 1
        return mine, ambiguous

    def apply(self, agent: str, ops: list[MemoryOp], room: str,
              room_id: int | None = None) -> list[dict]:
        """执行 AI 的记忆操作，只能改自己的。返回成功的操作（用于聊天提示）。"""
        results = []
        for op in ops:
            if op.action == "add":
                m = self.add(agent, op.type or "project", op.content, room, room_id)
                results.append({"action": "add", "agent": agent, "id": m["id"], "content": m["content"]})
            elif op.action == "update":
                prev = self.get(agent, op.id)
                if prev and self.update(agent, op.id, op.content):
                    results.append({"action": "update", "agent": agent, "id": op.id,
                                    "content": op.content, "old": prev["content"]})
            elif op.action == "delete":
                old = self.get(agent, op.id)
                if old and self.delete(agent, op.id):
                    results.append({"action": "delete", "agent": agent, "id": op.id, "content": old["content"]})
        return results
