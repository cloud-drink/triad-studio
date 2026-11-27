"""回收站。

- 讨论室：删除时在 ~/.ai-studio/trash/<回收项>/ 留下 manifest.json（各家记录原路径 from / 现路径 to、
  Codex 状态、会话 ID、进了记忆回收区的记忆）和 messages.json（工作室自己的消息与会话状态；
  第一版删除的回收项没有它）。这里负责列出、把文件搬回原处、彻底删除回收项；
  Codex 取消归档 / 删除、写回数据库由 Studio 调度（room.py）。
- 结论：删除的结论移到 .studio/conclusions/.trash/，可恢复或彻底删除。

安全规则同 records.py：回收项 / 结论名先校验（不含 /、不以 . 开头），解析后必须仍在预期目录下；
恢复只认 manifest 里 to 在该回收项内、from 在对应 AI 记录根目录下的条目，原位置已有文件不覆盖。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import records
from .config import AGENTS
from .discussion import conclusion_info
from .workspaces import same_path

MANIFEST = "manifest.json"
MESSAGES = "messages.json"
FILE_AGENTS = ("claude", "antigravity")  # 记录文件移进回收站的两家；Codex 走归档
RENAMED_ROOM = "（恢复）"
RENAMED_CONCLUSION = "-恢复"


class TrashError(Exception):
    """回收项的清单 / 消息备份损坏，或文件操作失败；不做任何改动（或已完成的部分保留）。"""


class TrashBusy(Exception):
    """这个回收项正在被恢复或彻底删除。"""


def valid_name(name) -> bool:
    return (isinstance(name, str) and 0 < len(name) <= 255 and not name.startswith(".")
            and not any(c in name for c in "/\\\x00"))


def _child(folder: Path, name) -> Path | None:
    """folder 下名为 name 的直接子项（不是符号链接）；名字不合法或越界返回 None。"""
    if not valid_name(name):
        return None
    p = folder / name
    try:
        if p.is_symlink() or p.resolve().parent != folder.resolve():
            return None
    except (OSError, RuntimeError):
        return None
    return p


def _write_json(path: Path, data) -> None:
    """先写临时文件再改名：中途崩溃不会留下写了一半的文件。"""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# 讨论室回收项
def write_backup(d: Path, data: dict) -> None:
    d.mkdir(parents=True, exist_ok=True)
    _write_json(d / MESSAGES, data)


def write_manifest(d: Path, manifest: dict) -> None:
    _write_json(d / MANIFEST, manifest)


def read_manifest(d: Path) -> dict:
    try:
        m = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise TrashError(f"回收项清单读不出来：{e}") from None
    if not isinstance(m, dict) or not isinstance(m.get("room"), dict):
        raise TrashError("回收项清单格式不对")
    return m


def read_backup(d: Path) -> dict | None:
    """messages.json；没有（第一版删除的回收项）返回 None，损坏抛 TrashError。"""
    p = d / MESSAGES
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise TrashError(f"工作室消息备份读不出来：{e}") from None
    msgs = data.get("messages") if isinstance(data, dict) else None
    if (not isinstance(msgs, list) or not isinstance(data.get("agent_state") or {}, dict)
            or not all(isinstance(m, dict) and all(isinstance(m.get(k), str)
                                                    for k in ("author", "kind", "content"))
                       for m in msgs)):
        raise TrashError("工作室消息备份格式不对")
    return data


def load(root: Path, trash_id, workspace: Path) -> tuple[Path, dict]:
    """当前工作区的回收项文件夹与清单。不存在 / 名字不合法 / 不属于该工作区抛 KeyError；
    清单损坏抛 TrashError。"""
    d = _child(root, trash_id)
    if d is None or not d.is_dir():
        raise KeyError(trash_id)
    m = read_manifest(d)
    if not same_path(m.get("workspace"), workspace):
        raise KeyError(trash_id)
    return d, m


def sessions(m: dict) -> dict[str, str]:
    """各 AI 的会话 ID。新清单直接记在 sessions 里；第一版清单没有，就从记录文件名
    （Claude 的 <ID>.jsonl、Antigravity 的 conversations/<ID>.db 等）和 Codex 的 detail 里推。"""
    out: dict[str, str] = {}
    saved = m.get("sessions")
    if isinstance(saved, dict):
        return {a: s for a, s in saved.items() if a in AGENTS and records.valid_session_id(s)}
    for e in m.get("moved") or []:
        if isinstance(e, dict) and e.get("agent") in FILE_AGENTS and isinstance(e.get("from"), str):
            sid = Path(e["from"]).name.split(".")[0]
            if records.valid_session_id(sid):
                out.setdefault(e["agent"], sid)
    codex = (m.get("agents") or {}).get("codex")
    if isinstance(codex, dict) and records.valid_session_id(codex.get("detail")):
        out["codex"] = codex["detail"]
    return out


def agent_status(m: dict, agent: str) -> str | None:
    a = (m.get("agents") or {}).get(agent)
    return a.get("status") if isinstance(a, dict) else None


def summary(d: Path, m: dict) -> dict:
    room = m["room"]
    restored = m.get("restored") or {}
    return {
        "id": d.name, "room_name": str(room.get("name") or ""), "room_id": room.get("id"),
        "deleted_at": m.get("deleted_at"), "messages": m.get("messages") or 0,
        "messages_backed_up": (d / MESSAGES).is_file(),
        "agents": {a: agent_status(m, a) for a in AGENTS},
        "memories": len(m.get("memories") or []),
        "conclusions": m.get("conclusions") or [],
        "restored_room": restored.get("room_id"),  # 上次恢复了一半：已重新建出的讨论室 id
    }


def list_rooms(trash_root: Path, workspace: Path) -> list[dict]:
    """当前工作区的讨论室回收项，最近删除的在前。清单损坏的、别的工作区的不列出。"""
    if not trash_root.is_dir():
        return []
    out = []
    for p in trash_root.iterdir():
        d = _child(trash_root, p.name)
        if d is None or not d.is_dir():
            continue
        try:
            m = read_manifest(d)
        except TrashError:
            continue
        if same_path(m.get("workspace"), workspace):
            out.append(summary(d, m))
    return sorted(out, key=lambda i: i["deleted_at"] or 0, reverse=True)


def restore_files(d: Path, m: dict) -> dict:
    """把 moved 里每项从 to 搬回 from。原位置已有东西 → 不覆盖，记为冲突；
    路径越界 / 条目格式不对 / 回收站里找不到 → 记为错误；其余照常。
    搬回成功的记在 m["restored"]["files"]（重试时不再当成错误）。"""
    state = m.setdefault("restored", {})
    done = set(state.get("files") or [])
    restored, conflicts, errors = [], [], []
    for e in m.get("moved") or []:
        if not (isinstance(e, dict) and e.get("agent") in FILE_AGENTS
                and isinstance(e.get("from"), str) and isinstance(e.get("to"), str)):
            errors.append({"agent": None, "path": None, "detail": "清单条目格式不对，未处理"})
            continue
        agent, src, dest = e["agent"], Path(e["to"]), Path(e["from"])
        if not (records.inside(src, d) and records.inside(dest, records.root_of(agent))):
            errors.append({"agent": agent, "path": e["from"], "detail": "路径越界，未处理"})
            continue
        here = src.exists() or src.is_symlink()
        if not here and e["from"] in done:
            restored.append(e["from"])  # 上次已搬回
            continue
        if dest.exists() or dest.is_symlink():
            if here:
                conflicts.append({"agent": agent, "path": e["from"],
                                  "detail": "原位置已有同名文件，未覆盖（回收站里的保留）"})
            else:
                errors.append({"agent": agent, "path": e["from"], "detail": "回收站里找不到这个文件"})
            continue
        if not here:
            errors.append({"agent": agent, "path": e["from"], "detail": "回收站里找不到这个文件"})
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
        except OSError as ex:
            errors.append({"agent": agent, "path": e["from"], "detail": str(ex)})
            continue
        done.add(e["from"])
        restored.append(e["from"])
    state["files"] = sorted(done)
    return {"restored": restored, "conflicts": conflicts, "errors": errors}


def remove_item(d: Path) -> None:
    """删除整个回收项文件夹（d 已由 load 校验过：在回收站根目录下、不是符号链接）。
    里面的符号链接只删链接本身。"""
    try:
        shutil.rmtree(d)
    except OSError as e:
        raise TrashError(f"删除回收项失败：{e}") from None


# 结论
def conclusion_trash(folder: Path) -> Path:
    return folder / ".trash"


def _conclusion(folder: Path, name) -> Path:
    p = _child(folder, name)
    if p is None or p.suffix != ".md" or not p.is_file():
        raise KeyError(name)
    return p


def _free_name(folder: Path, stem: str, sep: str) -> Path:
    """folder 下不重名的 <stem>.md / <stem><sep>.md / <stem><sep>2.md ……（sep 为 -恢复 时）
    或 <stem>-2.md、<stem>-3.md ……（sep 为空时）。"""
    p = folder / f"{stem}.md"
    n = 1
    while p.exists() or p.is_symlink():
        n += 1
        p = folder / (f"{stem}{sep}{'' if n == 2 else n - 1}.md" if sep else f"{stem}-{n}.md")
    return p


def delete_conclusion(folder: Path, name, permanent: bool = False) -> dict:
    """删除结论：默认移入 .trash/（重名时加 -2、-3），permanent=True 直接删除。不存在抛 KeyError。"""
    p = _conclusion(folder, name)
    if permanent:
        p.unlink()
        return {"name": p.name, "permanent": True}
    t = conclusion_trash(folder)
    t.mkdir(exist_ok=True)
    shutil.move(str(p), str(_free_name(t, p.stem, "")))
    return {"name": p.name, "permanent": False}


def list_conclusion_trash(folder: Path) -> list[dict]:
    """[{name, title, mtime, room_id, deleted_at}]，最近删除的在前；deleted_at 取文件状态变更时间
    （移入回收站时更新）。"""
    t = conclusion_trash(folder)
    if not t.is_dir():
        return []
    out = []
    for p in t.glob("*.md"):
        if p.is_symlink():
            continue
        info = conclusion_info(p)
        if info:
            try:
                info["deleted_at"] = p.stat().st_ctime
            except OSError:
                continue
            out.append(info)
    return sorted(out, key=lambda c: c["deleted_at"], reverse=True)


def restore_conclusion(folder: Path, name) -> dict:
    """搬回结论文件夹；同名已存在时改名 <原名>-恢复.md（再重名 -恢复2 ……），不覆盖。"""
    p = _conclusion(conclusion_trash(folder), name)
    dest = _free_name(folder, p.stem, RENAMED_CONCLUSION)
    shutil.move(str(p), str(dest))
    return {"name": dest.name, "renamed": dest.name != p.name}


def purge_conclusion(folder: Path, name) -> None:
    _conclusion(conclusion_trash(folder), name).unlink()
