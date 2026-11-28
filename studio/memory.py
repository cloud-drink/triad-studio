from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import records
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


# ---------------------------------------------------------------------------
# 外部原生记忆（只读发现与格式化；绝不写回任何原生目录，不触碰 AGENTS.md / CLAUDE.md）
# ---------------------------------------------------------------------------

MAX_NATIVE_FILE_BYTES = 256_000
NATIVE_LINK_LINE_RE = re.compile(r"^\s*(?:[-*+]\s+\[[^\]]+\]\([^)]+\.md\)|#{1,6}\s+)")
NATIVE_FM_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.S)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1].strip()
    return s


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    """轻量解析 Markdown YAML frontmatter 的常用字段（name / description / type），不引入外部依赖。"""
    m = NATIVE_FM_RE.match(raw)
    if not m:
        return {}, raw.strip()
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        val = _strip_quotes(v)
        if key in ("name", "title", "description", "type") and val and key not in meta:
            meta[key] = val
    return meta, raw[m.end():].strip()


def _is_pure_link_index(body: str) -> bool:
    lines = [ln for ln in body.splitlines() if ln.strip()]
    return bool(lines) and all(NATIVE_LINK_LINE_RE.match(ln) for ln in lines)


def _read_text_safe(p: Path, root: Path) -> str | None:
    if not records.inside(p, root) or not p.is_file():
        return None
    try:
        if p.stat().st_size > MAX_NATIVE_FILE_BYTES:
            raw = p.read_bytes()[:MAX_NATIVE_FILE_BYTES].decode("utf-8", errors="replace")
        else:
            raw = p.read_text(encoding="utf-8", errors="replace")
        return raw.strip()
    except OSError:
        return None


def _workspace_mentioned(text: str, ws_str: str) -> bool:
    if not ws_str:
        return False
    return ws_str in text or (ws_str.rstrip("/") + "/") in text


def _discover_claude_native(workspace: Path) -> list[dict]:
    root = records.claude_projects_root()
    mem_dir = root / records.encode_claude_project(workspace) / "memory"
    if not mem_dir.is_dir() or not records.inside(mem_dir, root):
        return []
    md_files = sorted(
        (p for p in mem_dir.glob("*.md") if records.inside(p, mem_dir) and p.is_file()),
        key=lambda p: (p.name.lower() == "memory.md", p.name.lower()),
    )
    has_topics = any(p.name.lower() != "memory.md" for p in md_files)
    items: list[dict] = []
    for p in md_files:
        raw = _read_text_safe(p, mem_dir)
        if not raw:
            continue
        meta, body = _parse_frontmatter(raw)
        if not body:
            continue
        if p.name.lower() == "memory.md" and has_topics and _is_pure_link_index(body):
            continue
        title = meta.get("name") or meta.get("title") or p.stem
        desc = meta.get("description") or _summary(body)
        mtype = meta.get("type") if meta.get("type") in TYPES else "project"
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        items.append({
            "id": f"claude:{p.name}",
            "provider": "claude",
            "provider_name": DISPLAY["claude"],
            "scope": "project",
            "matches_workspace": True,
            "mtype": mtype,
            "title": title,
            "description": desc[:180],
            "filename": p.name,
            "path": str(p),
            "size": len(body),
            "updated": mtime,
            "content": body,
            "read_only": True,
        })
    return items


def _discover_codex_native(workspace: Path) -> list[dict]:
    mem_dir = records.codex_home() / "memories"
    if not mem_dir.is_dir():
        return []
    ws_str = str(Path(workspace).resolve())
    items: list[dict] = []

    summary_path = mem_dir / "memory_summary.md"
    raw_sum = _read_text_safe(summary_path, mem_dir)
    if raw_sum:
        _, body = _parse_frontmatter(raw_sum)
        if body:
            matched = _workspace_mentioned(body, ws_str)
            try:
                mtime = summary_path.stat().st_mtime
            except OSError:
                mtime = 0.0
            items.append({
                "id": "codex:memory_summary.md",
                "provider": "codex",
                "provider_name": DISPLAY["codex"],
                "scope": "project" if matched else "global",
                "matches_workspace": matched,
                "mtype": "user",
                "title": "Codex 用户画像与全局偏好",
                "description": _summary(body.lstrip("v1\n "))[:180],
                "filename": "memory_summary.md",
                "path": str(summary_path),
                "size": len(body),
                "updated": mtime,
                "content": body,
                "read_only": True,
            })

    mem_path = mem_dir / "MEMORY.md"
    raw_mem = _read_text_safe(mem_path, mem_dir)
    if raw_mem:
        try:
            mtime = mem_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        # 按顶层 "# " 分组拆分，便于只勾选与当前工作区匹配的条目
        parts = re.split(r"(?m)^(?=#\s+)", raw_mem)
        sections = [s.strip() for s in parts if s.strip()]
        if len(sections) > 1 or (sections and sections[0].startswith("# ")):
            for idx, sec in enumerate(sections, 1):
                first_line = sec.splitlines()[0].lstrip("#").strip() or f"Codex 记忆分段 {idx}"
                matched = _workspace_mentioned(sec, ws_str)
                rest_lines = [ln.strip() for ln in sec.splitlines()[1:] if ln.strip()]
                desc = (rest_lines[0] if rest_lines else first_line)[:180]
                items.append({
                    "id": f"codex:MEMORY.md#{idx}",
                    "provider": "codex",
                    "provider_name": DISPLAY["codex"],
                    "scope": "project" if matched else "global",
                    "matches_workspace": matched,
                    "mtype": "project",
                    "title": first_line[:100],
                    "description": desc,
                    "filename": f"MEMORY.md #{idx}",
                    "path": str(mem_path),
                    "size": len(sec),
                    "updated": mtime,
                    "content": sec,
                    "read_only": True,
                })
        else:
            matched = _workspace_mentioned(raw_mem, ws_str)
            items.append({
                "id": "codex:MEMORY.md",
                "provider": "codex",
                "provider_name": DISPLAY["codex"],
                "scope": "project" if matched else "global",
                "matches_workspace": matched,
                "mtype": "project",
                "title": "Codex 记忆笔记",
                "description": _summary(raw_mem)[:180],
                "filename": "MEMORY.md",
                "path": str(mem_path),
                "size": len(raw_mem),
                "updated": mtime,
                "content": raw_mem,
                "read_only": True,
            })
    return items


def _discover_agy_native(workspace: Path) -> list[dict]:
    kb_dir = Path.home() / ".gemini" / "antigravity" / "knowledge"
    if not kb_dir.is_dir():
        return []
    ws_str = str(Path(workspace).resolve())
    items: list[dict] = []
    for entry in sorted(kb_dir.iterdir()):
        if not entry.is_dir() or not records.inside(entry, kb_dir):
            continue
        meta_title = entry.name
        meta_summary = ""
        meta_path = entry / "metadata.json"
        if meta_path.is_file() and records.inside(meta_path, kb_dir):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(meta, dict):
                    meta_title = str(meta.get("title") or meta_title)
                    meta_summary = str(meta.get("summary") or "")
            except (OSError, ValueError):
                pass
        art_dir = entry / "artifacts"
        if not art_dir.is_dir() or not records.inside(art_dir, kb_dir):
            continue
        for md in sorted(art_dir.rglob("*.md")):
            raw = _read_text_safe(md, kb_dir)
            if not raw:
                continue
            _, body = _parse_frontmatter(raw)
            if not body:
                continue
            rel = md.relative_to(kb_dir).as_posix()
            matched = _workspace_mentioned(meta_summary + "\n" + body, ws_str)
            try:
                mtime = md.stat().st_mtime
            except OSError:
                mtime = 0.0
            items.append({
                "id": f"antigravity:{rel}",
                "provider": "antigravity",
                "provider_name": DISPLAY["antigravity"],
                "scope": "project" if matched else "global",
                "matches_workspace": matched,
                "mtype": "reference",
                "title": f"{meta_title} / {md.stem}" if md.stem.lower() != "overview" else meta_title,
                "description": (meta_summary or _summary(body))[:180],
                "filename": rel,
                "path": str(md),
                "size": len(body),
                "updated": mtime,
                "content": body,
                "read_only": True,
            })
    return items


def discover_native_memories(workspace: Path) -> list[dict]:
    """只读发现三家 CLI 各自的原生记忆（绝不写入原生目录，也不触碰项目内 AGENTS.md / CLAUDE.md）。"""
    order = {a: i for i, a in enumerate(AGENTS)}
    items = (
        _discover_claude_native(workspace)
        + _discover_codex_native(workspace)
        + _discover_agy_native(workspace)
    )
    items.sort(key=lambda x: (not x["matches_workspace"], order.get(x["provider"], 9), -float(x["updated"])))
    return items


def summarize_native_memories(items: list[dict]) -> dict:
    by_provider = {a: 0 for a in AGENTS}
    project = 0
    for it in items:
        p = it.get("provider")
        if p in by_provider:
            by_provider[p] += 1
        if it.get("matches_workspace"):
            project += 1
    return {
        "total": len(items),
        "project": project,
        "global": len(items) - project,
        "by_provider": by_provider,
    }


def format_native_memories(items: list[dict], *, max_item_chars: int = 2400,
                           max_total_chars: int = 8000) -> tuple[str, str]:
    """将本讨论室选中的只读原生记忆格式化为受预算控制的注入文本与内容签名 (text, sig)。"""
    if not items:
        return "", ""
    blocks: list[str] = []
    used = 0
    for it in items:
        body = (it.get("content") or "").strip()
        if not body:
            continue
        if len(body) > max_item_chars:
            body = body[:max_item_chars].rstrip() + f"\n…（已截断，完整只读原文见：{it.get('path', '')}）"
        scope_cn = "本项目" if it.get("matches_workspace") else "全局"
        head = f"### [{it.get('provider_name', it.get('provider', ''))} 原生 · {scope_cn} · {it.get('mtype', 'project')}] {it.get('title', '')}"
        block = f"{head}\n{body}"
        if blocks and used + len(block) > max_total_chars:
            remain = max_total_chars - used
            if remain > 200:
                blocks.append(block[:remain].rstrip() + "\n…（已达原生记忆注入预算上限，其余条目省略）")
            break
        if len(block) > max_total_chars:
            block = block[:max_total_chars].rstrip() + "\n…（已达原生记忆注入预算上限）"
        blocks.append(block)
        used += len(block)
    text = "\n\n".join(blocks).strip()
    if not text:
        return "", ""
    sig = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return text, sig
