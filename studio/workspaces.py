"""最近使用的工作区列表与系统文件夹选择框。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
from pathlib import Path

RECENT_FILE = Path.home() / ".ai-studio" / "recent.json"
RECENT_LIMIT = 20
PICK_SCRIPT = 'POSIX path of (choose folder with prompt "选择工作区")'


def _path(path: Path | None) -> Path:
    # 运行时再取 RECENT_FILE，测试可以整体替换它
    return Path(path) if path is not None else RECENT_FILE


def same_path(a, b: Path) -> bool:
    """a（字符串，可能是前端传来的或清单里记的）与 b 是否指同一个文件夹。"""
    if not isinstance(a, str):
        return False
    if a == str(b):
        return True
    try:
        return Path(a).expanduser().resolve() == Path(b).resolve()
    except (OSError, RuntimeError):
        return False


def load_recent(path: Path | None = None) -> list[str]:
    """读取最近工作区（最新在前）；文件不存在或损坏返回 []，已不存在的文件夹会被过滤掉。"""
    try:
        data = json.loads(_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for p in data:
        if isinstance(p, str) and p not in out and Path(p).is_dir():
            out.append(p)
    return out


def _write_recent(file: Path, items: list[str]) -> list[str]:
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=".recent-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return items


def add_recent(ws: Path, path: Path | None = None, limit: int = RECENT_LIMIT) -> list[str]:
    """把 ws 放到最前（去重、最多 limit 个），原子写入后返回新列表。"""
    file = _path(path)
    item = str(ws)
    items = [item] + [p for p in load_recent(file) if p != item]
    return _write_recent(file, items[:limit])


def remove_recent(ws: Path | str, path: Path | None = None) -> list[str]:
    """从最近项目列表中移除指定工作区，原子写入后返回新列表。"""
    file = _path(path)
    target = Path(ws).expanduser()
    items = [p for p in load_recent(file) if not same_path(p, target)]
    return _write_recent(file, items)


async def pick_folder() -> str | None:
    """弹出 macOS 的“选择文件夹”对话框；用户取消返回 None。"""
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", PICK_SCRIPT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:  # 请求被取消/服务退出：不留下对话框进程
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        return None
    p = out.decode("utf-8", "replace").strip()
    if len(p) > 1:
        p = p.rstrip("/")
    return p or None
