"""回收站。

- 讨论室：删除时在 ~/.ai-studio/trash/<回收项>/ 留下 manifest.json（各家记录原路径 from / 现路径 to、
  Codex 状态、会话 ID、进了记忆回收区的记忆）和 messages.json（工作室自己的消息与会话状态；
  第一版删除的回收项没有它）。这里负责列出、把文件搬回原处、彻底删除回收项；
  Codex 取消归档 / 删除、写回数据库由 Studio 调度（room.py）。
- 结论：删除的结论移到 .studio/conclusions/.trash/，可恢复或彻底删除。

安全规则同 records.py：回收项 / 结论名先校验（不含 /、不以 . 开头），解析后必须仍在预期目录下；
恢复只认符合 move_into 镜像关系的条目：to 严格在 <回收项>/<agent>/ 下，且相对它的子路径与 from 相对
该 AI 记录根目录的子路径相同（两层：Claude 为 <项目目录>/<名>，Antigravity 为 <AGY_DIRS 之一>/<名>），
名字与该 AI 的会话 ID 一致；原位置已有文件不覆盖。
同一回收项同时只允许一个恢复 / 彻底删除：进程内按解析后的路径加锁，另加回收站根目录下的
.<回收项>.lock 文件锁（flock，跨进程，如同时开了两个工作室）。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import threading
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
STATE_TYPES = {"session_id": (str,), "last_seen": (int,), "model": (str,), "effort": (str,),
               "mem_seen": (int, float)}  # 都可以是 null
_busy: set[str] = set()  # 本进程里正在处理的回收项（解析后的路径）
_busy_lock = threading.Lock()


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


def _num(v, kinds=(int, float)) -> bool:
    return isinstance(v, kinds) and not isinstance(v, bool)


def _manifest_ok(m) -> bool:
    if not isinstance(m, dict) or not isinstance(m.get("room"), dict):
        return False
    types = {"deleted_at": (int, float), "messages": (int,), "restored": (dict,), "memories": (list,),
             "moved": (list,), "agents": (dict,), "sessions": (dict,), "conclusions": (list,)}
    for k, kinds in types.items():
        v = m.get(k)
        if v is not None and not (_num(v, kinds) if kinds[0] in (int, float) else isinstance(v, kinds)):
            return False
    r = m.get("restored") or {}
    files, rid = r.get("files"), r.get("room_id")
    return ((files is None or isinstance(files, list) and all(isinstance(f, str) for f in files))
            and (rid is None or _num(rid, (int,))))


def read_manifest(d: Path) -> dict:
    try:
        m = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise TrashError(f"回收项清单读不出来：{e}") from None
    if not _manifest_ok(m):
        raise TrashError("回收项清单格式不对")
    return m


def _state_ok(st) -> bool:
    return isinstance(st, dict) and all(
        st.get(k) is None or (_num(st[k], kinds) if kinds[0] is not str else isinstance(st[k], str))
        for k, kinds in STATE_TYPES.items())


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
    states = (data.get("agent_state") or {}) if isinstance(data, dict) else None
    if (not isinstance(msgs, list) or not isinstance(states, dict)
            or not all(_state_ok(st) for st in states.values())
            or not all(isinstance(m, dict) and all(isinstance(m.get(k), str)
                                                    for k in ("author", "kind", "content"))
                       for m in msgs)):
        raise TrashError("工作室消息备份格式不对")
    return data


def lock_path(root: Path, trash_id: str) -> Path:
    """回收项的文件锁：放在回收站根目录（以 . 开头，不会被当成回收项列出），回收项删掉后一并删除。"""
    return root / f".{trash_id}.lock"


def _flock(path: Path) -> int:
    """拿到 path 上的排他 flock（不等待），返回文件描述符；别人拿着抛 TrashBusy。
    拿到后确认锁文件没被换掉（别的进程释放时会删掉它），换掉了就重来。"""
    for _ in range(5):
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise TrashBusy(path.name) from None
        except OSError:
            os.close(fd)
            raise
        try:
            same = os.fstat(fd).st_ino == os.stat(path).st_ino
        except FileNotFoundError:
            same = False
        if same:
            return fd
        os.close(fd)
    raise TrashBusy(path.name)


@contextlib.contextmanager
def claim(root: Path, trash_id, workspace: Path):
    """校验并占用当前工作区的回收项，产出 (文件夹, 清单)。不存在 / 名字不合法 / 不属于该工作区抛 KeyError；
    清单损坏抛 TrashError；正被（本进程或别的进程）恢复 / 彻底删除抛 TrashBusy。
    清单在拿到锁之后才读：等别人处理完再进来，读到的是别人改过的清单（或回收项已不存在）。"""
    d = _child(root, trash_id)
    if d is None or not d.is_dir():
        raise KeyError(trash_id)
    key = str(d.resolve())
    with _busy_lock:
        if key in _busy:
            raise TrashBusy(trash_id)
        _busy.add(key)
    fd = None
    lock = lock_path(root, trash_id)
    try:
        fd = _flock(lock)
        if not d.is_dir():
            raise KeyError(trash_id)
        m = read_manifest(d)
        if not same_path(m.get("workspace"), workspace):
            raise KeyError(trash_id)
        yield d, m
    finally:
        if fd is not None:
            if not d.exists():  # 回收项已删：锁文件也收拾掉（持锁时删，别人拿到旧文件的锁会发现被换掉）
                with contextlib.suppress(OSError):
                    lock.unlink()
            os.close(fd)
        with _busy_lock:
            _busy.discard(key)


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
        "incomplete": bool(m.get("incomplete")),  # 删除中途中断（崩溃 / 被强杀）留下的回收项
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
            if same_path(m.get("workspace"), workspace):
                out.append(summary(d, m))
        except (TrashError, OSError, TypeError, ValueError, AttributeError):
            continue  # 一项坏了不影响列出其余的
    return sorted(out, key=lambda i: i["deleted_at"] or 0, reverse=True)


def _lexical(p: Path) -> Path:
    """解析父目录、不跟随最后一级（回收站里的记录本身可能是符号链接）。"""
    return p.parent.resolve() / p.name


def _mirror_ok(d: Path, agent: str, src: Path, dest: Path, sid: str | None) -> bool:
    """条目是否符合 move_into 产生的镜像关系（见模块说明）。"""
    if not sid or src.name in ("", ".", "..") or dest.name in ("", ".", ".."):
        return False
    try:
        rel = _lexical(src).relative_to((d / agent).resolve())
        if rel != _lexical(dest).relative_to(records.root_of(agent).resolve()):
            return False
    except (ValueError, OSError, RuntimeError):
        return False
    if len(rel.parts) != 2 or not records._same_id(rel.parts[1], sid):
        return False
    return agent != "antigravity" or rel.parts[0] in records.AGY_DIRS


def restore_files(d: Path, m: dict) -> dict:
    """把 moved 里每项从 to 搬回 from。原位置已有东西 → 不覆盖，记为冲突；
    路径越界 / 条目格式不对 / 回收站里找不到 → 记为错误；其余照常。
    搬回成功的记在 m["restored"]["files"]（重试时不再当成错误）。"""
    state = m.setdefault("restored", {})
    done = set(state.get("files") or [])
    sids = sessions(m)
    restored, conflicts, errors = [], [], []
    for e in m.get("moved") or []:
        if not (isinstance(e, dict) and e.get("agent") in FILE_AGENTS
                and isinstance(e.get("from"), str) and isinstance(e.get("to"), str)):
            errors.append({"agent": None, "path": None, "detail": "清单条目格式不对，未处理"})
            continue
        agent, src, dest = e["agent"], Path(e["to"]), Path(e["from"])
        if not _mirror_ok(d, agent, src, dest, sids.get(agent)):
            errors.append({"agent": agent, "path": e["from"],
                           "detail": "路径不对（越界、与原路径对不上或不是该 AI 的会话记录），未处理"})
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
        # 已知竞态：上面检查过 dest 不存在，到真正搬动之间若别的程序（如同 ID 的 CLI 会话）恰好建出了
        # dest，文件会被覆盖、文件夹会被搬进 dest 里面。窗口只有几毫秒，且恢复由用户手动触发，暂不处理。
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
