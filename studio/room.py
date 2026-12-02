from __future__ import annotations

import asyncio
import fcntl
import inspect
import json
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from . import commands, context, prompts, records, trash, usage
from .adapters import make_adapter
from .adapters.codex import CodexAdapter
from .adapters.base import AgentAdapter
from .config import AGENTS, DISPLAY, Paths
from .hub import Hub
from .memory import (
    CROSS_ROOM_TYPES,
    MemoryStore,
    discover_native_memories,
    format_native_memories,
    parse_tags,
    summarize_native_memories,
)
from .procman import ProcessManager
from .router import HopCounter, ai_mentions, plan_recipients
from .store import Store
from .types import ToolActivity

DELTA_CHAR_BUDGET = 12000  # 一次增量里聊天消息的字数上限，超出时省略最早的
DELTA_MAX_ROWS = 300


DEFAULT_ROOM_NAME = "新讨论室"


def auto_title(text: str, limit: int = 18) -> str:
    """新讨论室按第一条用户消息自动命名：跳过 / 命令与 @ 点名，取首行前若干字。"""
    t = (text or "").strip()
    if not t or t.startswith("/"):
        return ""
    t = re.sub(r"(?:^|\s)@(?:[A-Za-z]+|全部)(?=\s|$)", " ", t)
    first = " ".join(t.splitlines()[0].split()) if t.strip() else ""
    first = first.strip(" ，。,.!?！？")
    if not first:
        return ""
    return first if len(first) <= limit else first[:limit].rstrip() + "…"


MODE_LABELS = {"chat": "自由对话", "discussion": "结构化讨论", "coding": "协作写代码"}


class _Stopped(Exception):
    """回合还没发出输入就被停止。"""


class RoomMismatch(Exception):
    """要删除的讨论室与调用方以为的不是同一个（名字或创建时间对不上）。"""


class WorkspaceLocked(Exception):
    """同一工作区已被另一个工作室实例占用。"""

    def __init__(self, workspace: Path, holder_pid: int | None = None):
        self.workspace = workspace
        self.holder_pid = holder_pid
        who = f"（PID {holder_pid}）" if holder_pid else ""
        super().__init__(f"工作区正被另一个工作室实例占用{who}，请先关闭它再打开本工作区")


class WorkspaceLock:
    """基于 flock 的跨进程 / 跨实例工作区独占锁（.studio/.instance.lock）。"""

    def __init__(self, lock_path: Path, workspace: Path):
        self.lock_path = lock_path
        self.workspace = workspace
        self._fp = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = open(self.lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder_pid = None
            try:
                fp.seek(0)
                meta = json.loads(fp.read() or "{}")
                if isinstance(meta, dict) and isinstance(meta.get("pid"), int):
                    holder_pid = meta["pid"]
            except Exception:
                pass
            fp.close()
            raise WorkspaceLocked(self.workspace, holder_pid) from None
        try:
            fp.seek(0)
            fp.truncate()
            fp.write(json.dumps({"pid": os.getpid(), "started": time.time()}))
            fp.flush()
        except OSError:
            pass
        self._fp = fp

    def release(self) -> None:
        fp, self._fp = self._fp, None
        if fp is None:
            return
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fp.close()
        except OSError:
            pass


FENCE_RE = re.compile(r"^\s*(```|~~~).*?^\s*\1[^\n]*$", re.S | re.M)


def mentionable(text: str) -> str:
    """去掉代码块和「>」引用行：里面的 @ 不算点名。"""
    text = FENCE_RE.sub("", text)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))


class Studio:
    """应用级服务：一个工作区一个实例。"""

    def __init__(self, workspace: Path, adapter_factory=make_adapter,
                 trash_root: Path | None = None, codex_thread_op=None, *, lock: bool = True,
                 bus=None):
        """trash_root：删除讨论室时各家聊天记录的回收站（默认 ~/.ai-studio/trash）。
        codex_thread_op(op, thread_id)：对 Codex 会话执行 archive / unarchive / delete（测试里替换成假的）。
        lock：默认 True，先拿到工作区独占锁再清理残留进程与数据库，防止多开互相破坏。
        bus：可选的跨端 MCP 消息总线实例（MessageBus）。"""
        self.paths = Paths(Path(workspace))
        self.trash_root = trash_root
        self.codex_thread_op = codex_thread_op or self._codex_thread_op
        self.bus = bus
        self.paths.ensure()
        self._lock: WorkspaceLock | None = None
        if lock:
            self._lock = WorkspaceLock(self.paths.instance_lock, self.paths.workspace)
            self._lock.acquire()
        try:
            self.procman = ProcessManager(self.paths.pids, self.paths.logs)
            if lock:
                self.procman.cleanup_stale()  # 先清上次崩溃残留的进程，再动数据库
            self.store = Store(self.paths.db)
            self.store.finish_stale_streaming()  # 上次退出时还在回复的行（崩溃、被强杀）
            self.memory = MemoryStore(self.paths.memory)
        except Exception:
            self.release_lock()
            raise
        self.factory = adapter_factory
        self.hub = Hub()
        self.rooms: dict[int, RoomRuntime] = {}
        self._rooms_lock = threading.RLock()
        self.tasks: set[asyncio.Task] = set()
        self.stop_gen = 0  # “全部停止”次数；排队中的消息据此放弃回复
        self.deleting: set[int] = set()  # 正在删除的讨论室：期间当作不存在
        self.closed = False  # 已关闭（退出 / 切换工作区）：不再开讨论室、不再启动 AI
        self.coding_lock = asyncio.Lock()  # 串行化 worktree 的合并与清理
        self.before_adapter_start = None  # 可选异步钩子：启动新 AI 进程前做全局 LRU 预算回收

    def release_lock(self) -> None:
        lock = getattr(self, "_lock", None)
        if lock is not None:
            lock.release()

    def __del__(self) -> None:
        self.release_lock()

    def room(self, room_id: int) -> RoomRuntime:
        with self._rooms_lock:
            if self.closed or room_id in self.deleting:
                raise KeyError(room_id)
            if room_id not in self.rooms:
                if not self.store.get_room(room_id):
                    raise KeyError(room_id)
                self.rooms[room_id] = RoomRuntime(self, room_id)
            return self.rooms[room_id]

    def spawn(self, coro, room_id: int | None = None) -> asyncio.Task:
        """room_id：归属的讨论室，删除讨论室时会取消它。"""
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        if room_id is not None and room_id in self.rooms:
            rt = self.rooms[room_id]
            rt.tasks.add(task)
            task.add_done_callback(rt.tasks.discard)
        return task

    # 删除讨论室
    async def _codex_thread_op(self, op: str, thread_id: str) -> None:
        await CodexAdapter(self.procman, self.paths.workspace, web=False).thread_op(op, thread_id)

    def _room_conclusions(self, room_id: int) -> list[str]:
        from .discussion import read_conclusion
        out = []
        for p in sorted(self.paths.conclusions.glob("*.md")):
            try:
                if read_conclusion(p.read_text(encoding="utf-8"))[0] == room_id:
                    out.append(p.name)
            except (OSError, UnicodeDecodeError):
                continue
        return out

    def _session_id(self, room_id: int, agent: str, live: dict[str, str] | None = None) -> str | None:
        """数据库里记下的会话 ID；还没存（如第一轮还没结束）时用正在运行的适配器的。"""
        sid = self.store.agent_state(room_id, agent)["session_id"]
        if sid:
            return sid
        if live is None:
            live = self._live_sessions(room_id)
        return live.get(agent)

    def _live_sessions(self, room_id: int) -> dict[str, str]:
        rt = self.rooms.get(room_id)
        if rt is None:
            return {}
        return {a: ad.session_id for a, ad in rt.adapters.items() if ad.session_id}

    def _agent_preview(self, room_id: int, agent: str) -> dict:
        sid = self._session_id(room_id, agent)
        if not sid:
            return {"status": "none", "detail": None}
        if not records.valid_session_id(sid):
            return {"status": "error", "detail": "会话 ID 不合法，不处理"}
        if agent == "codex":
            live, archived = records.codex_rollouts(sid)
            if live:
                return {"status": "exists", "detail": [str(p) for p in live]}
            if archived:
                return {"status": "archived", "detail": [str(p) for p in archived]}
            return {"status": "missing", "detail": sid}
        found = records.locate(agent, self.paths.workspace, sid)
        if found:
            return {"status": "exists", "detail": [str(p) for p in found]}
        return {"status": "missing", "detail": sid}

    def _trash_base(self) -> Path:
        return self.trash_root or records.default_trash_root()

    def _trash_dir(self, room_id: int) -> Path:
        root = self._trash_base()
        base = f"{time.strftime('%Y%m%d-%H%M%S')}-{self.paths.workspace.name}-{room_id}"
        d, n = root / base, 1
        while d.exists():
            n += 1
            d = root / f"{base}-{n}"
        return d

    def _room_memories(self, room_id: int, room: dict) -> tuple[list[dict], int, int]:
        """(要删的记忆, 保留的跨讨论室偏好条数, 认不清归属的旧记忆条数)。
        user / feedback 类记忆是跨讨论室的偏好，删除讨论室时保留；只删 project / reference。"""
        same = sum(1 for r in self.store.list_rooms() if r["name"] == room["name"])
        mems, ambiguous = self.memory.for_room(room_id, room["name"], name_unique=same == 1)
        drop = [m for m in mems if m.get("type") not in CROSS_ROOM_TYPES]
        return drop, len(mems) - len(drop), ambiguous

    def _check_room(self, room_id: int, expect: dict | None) -> dict:
        """讨论室存在且没在删除中；给了 expect（name / created）时还要对得上，否则 RoomMismatch。"""
        room = self.store.get_room(room_id)
        if not room or room_id in self.deleting:
            raise KeyError(room_id)
        if expect is not None:
            try:
                same = (expect.get("name") == room["name"]
                        and abs(float(expect.get("created")) - room["created"]) < 1e-6)
            except (TypeError, ValueError):
                same = False
            if not same:
                raise RoomMismatch(room_id)
        return room

    def delete_preview(self, room_id: int, permanent: bool = False,
                       expect: dict | None = None) -> dict:
        """删除前的确认信息：不做任何改动。"""
        room = self._check_room(room_id, expect)
        drop, kept, ambiguous = self._room_memories(room_id, room)
        return {"deleted": False, "permanent": permanent,
                "messages": self.store.count_messages(room_id),
                "memories": len(drop), "kept_memories": kept, "ambiguous_memories": ambiguous,
                "trash": None if permanent else str(self._trash_dir(room_id)),
                "conclusions": self._room_conclusions(room_id),
                "agents": {a: self._agent_preview(room_id, a) for a in AGENTS}}

    async def delete_room(self, room_id: int, permanent: bool = False,
                          expect: dict | None = None) -> dict:
        """删除讨论室：停掉回复、结束进程，再清理三家的聊天记录和记忆、删数据库行。
        permanent=False：聊天记录移入回收站（Codex 归档）、记忆进记忆回收区，可恢复；
        permanent=True：全部彻底删除（Codex 用 thread/delete）。结论文件保留。
        user / feedback 类记忆（跨讨论室的偏好）两种方式都保留。
        expect：调用方以为的讨论室（name / created），对不上抛 RoomMismatch。"""
        room = self._check_room(room_id, expect)
        self.deleting.add(room_id)
        try:
            return await self._delete_room(room_id, room, permanent)
        finally:
            self.deleting.discard(room_id)

    async def _delete_room(self, room_id: int, room: dict, permanent: bool) -> dict:
        rt = self.rooms.get(room_id)
        live: dict[str, str] = {}
        if rt is not None:
            rt.deleted = True
            await rt.stop()
            tasks = list(rt.tasks)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            live = self._live_sessions(room_id)  # 关进程前记下：第一轮里会话 ID 可能还没存进库
            try:
                await rt.close()
            finally:
                self.rooms.pop(room_id, None)

        from . import coding
        await coding.cleanup_room_worktrees(self, room_id)
        context.cleanup_dir(self.paths.context / f"room-{room_id}")

        # 清理本讨论室写代码阶段产生的临时会话文件（仅处理未被其他讨论室或主会话引用的临时 ID）
        main_sids = {self._session_id(room_id, a, live) for a in AGENTS}
        for cs in self.store.list_coding_sessions(room_id):
            ca, csid = cs["agent"], cs["session_id"]
            if not csid or csid in main_sids or not records.valid_session_id(csid):
                continue
            if ca == "codex":
                continue  # Codex 临时会话避免额外拉起 app-server 拖慢删房
            for p in records.locate(ca, self.paths.workspace, csid):
                try:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
                except OSError:
                    pass

        trash_dir = None if permanent else self._trash_dir(room_id)
        sessions = {a: sid for a in AGENTS
                    if (sid := self._session_id(room_id, a, live)) and records.valid_session_id(sid)}
        moved: list[dict] = []
        agents: dict[str, dict] = {}
        base = {"room": {"id": room_id, "name": room["name"], "created": room["created"]},
                "workspace": str(self.paths.workspace), "deleted_at": time.time(),
                "sessions": sessions, "moved": moved, "agents": agents}
        if trash_dir is not None:
            # 先备份工作室自己的消息与会话状态（会话 ID 以实际用的为准）；写不进去就什么都不动
            backup = self.store.export_room(room_id)
            for a, sid in sessions.items():
                backup["agent_state"].setdefault(a, self.store.agent_state(room_id, a))["session_id"] = sid
            trash.write_backup(trash_dir, backup)
            # 临时清单：中途崩溃 / 被强杀也留下能在回收站里列出、恢复的回收项；每搬一个文件更新一次
            base.update(messages=len(backup["messages"]), incomplete=True)
            trash.write_manifest(trash_dir, base)
        for a in AGENTS:
            agents[a] = await self._clean_agent(room_id, a, trash_dir, permanent, moved, live,
                                                on_move=lambda: trash.write_manifest(trash_dir, base))
            if trash_dir is not None:
                trash.write_manifest(trash_dir, base)

        mems, kept, ambiguous = self._room_memories(room_id, room)
        drop = self.memory.purge if permanent else self.memory.delete
        gone = [m for m in mems if drop(m["agent"], m["id"])]
        conclusions = self._room_conclusions(room_id)
        n = self.store.delete_room(room_id)
        if trash_dir is not None:
            base.pop("incomplete", None)
            manifest = {
                **base, "messages": n,
                "memories": [{"agent": m["agent"], "id": m["id"],
                              "trash": str(self.memory.trash / f"{m['agent']}__{m['id']}.md")}
                             for m in gone],
                "kept_memories": kept, "ambiguous_memories": ambiguous,
                "conclusions": conclusions,
                "howto": "在工作室的「回收站」里恢复（文件搬回、Codex 取消归档、消息写回、记忆从记忆回收区恢复）；"
                         "手动恢复：把 moved 里每项的 to 移回 from，Codex 会话在 Codex 里取消归档。",
            }
            trash.write_manifest(trash_dir, manifest)
        self.hub.publish(room_id, {"type": "room_deleted", "room_id": room_id})
        return {"deleted": True, "permanent": permanent, "messages": n, "memories": len(gone),
                "kept_memories": kept, "ambiguous_memories": ambiguous,
                "trash": None if trash_dir is None else str(trash_dir),
                "conclusions": conclusions, "agents": agents}

    async def _clean_agent(self, room_id: int, agent: str, trash: Path | None,
                           permanent: bool, moved: list[dict], live: dict[str, str],
                           on_move=None) -> dict:
        sid = self._session_id(room_id, agent, live)
        if not sid:
            return {"status": "none", "detail": None}
        if not records.valid_session_id(sid):
            return {"status": "error", "detail": "会话 ID 不合法，未处理"}
        if agent == "codex":
            live, archived = records.codex_rollouts(sid)
            if archived and not live and not permanent:
                return {"status": "archived", "detail": "此前已归档"}
            op = "delete" if permanent else "archive"
            try:
                await self.codex_thread_op(op, sid)
            except Exception as e:
                status = "error" if live or archived else "missing"
                return {"status": status, "detail": str(e) or type(e).__name__}
            return {"status": "deleted" if permanent else "archived", "detail": sid}
        found = records.locate(agent, self.paths.workspace, sid)
        if not found:
            return {"status": "missing", "detail": sid}
        done, errors = [], []
        for p in found:
            try:
                if permanent:
                    records.remove(p)
                    done.append(str(p))
                else:
                    dest = records.move_into(p, agent, trash / agent)
                    moved.append({"agent": agent, "from": str(p), "to": str(dest)})
                    done.append(str(dest))
                    if on_move:
                        on_move()
            except OSError as e:
                errors.append(f"{p}: {e}")
        if errors:
            return {"status": "error", "detail": {"done": done, "errors": errors}}
        return {"status": "deleted" if permanent else "moved", "detail": done}

    # 回收站（讨论室回收项）
    def list_trash(self) -> list[dict]:
        return trash.list_rooms(self._trash_base(), self.paths.workspace)

    def _claim_trash(self, trash_id: str):
        """校验并占用回收项（跨 Studio 实例、跨进程）：不存在 / 不属于本工作区 KeyError，
        清单损坏 TrashError，正在处理 TrashBusy。"""
        return trash.claim(self._trash_base(), trash_id, self.paths.workspace)

    async def restore_room(self, trash_id: str) -> dict:
        """恢复讨论室回收项：记录文件搬回原处（原位置已有则不覆盖、报冲突）、Codex 取消归档、
        消息与会话状态写回数据库（新讨论室 id，会话 ID 不变；与现有讨论室重名时加「（恢复）」）、
        还在记忆回收区的记忆一并恢复。全部成功才删掉回收项；否则保留并在清单里记下已完成的步骤，
        重试时不会重复建讨论室、重复取消归档。"""
        with self._claim_trash(trash_id) as (d, m):
            return await self._restore_room(d, m)

    async def _restore_room(self, d: Path, m: dict) -> dict:
        backup = trash.read_backup(d)  # 损坏就在任何改动之前报错
        backed_up = backup is not None
        state = m.setdefault("restored", {})
        sids = trash.sessions(m)
        notes: list[str] = []

        files = trash.restore_files(d, m)
        trash.write_manifest(d, m)

        sid = sids.get("codex")
        if state.get("codex"):
            codex = {"status": "unarchived", "detail": "此前已取消归档"}
        elif sid and trash.agent_status(m, "codex") == "archived":
            try:
                await self.codex_thread_op("unarchive", sid)
                state["codex"] = True
                codex = {"status": "unarchived", "detail": sid}
            except Exception as e:
                codex = {"status": "error", "detail": str(e) or type(e).__name__}
            trash.write_manifest(d, m)
        else:
            codex = {"status": "none", "detail": None}
            if not sid and trash.agent_status(m, "codex") not in (None, "none"):
                notes.append("清单里没有 Codex 的会话 ID（旧版本删除的讨论室），恢复后 Codex 会开始新的对话")

        room = self.store.get_room(state["room_id"]) if state.get("room_id") else None
        if room is None and not state.get("room_id"):
            orig = m["room"]
            name = str(orig.get("name") or "").strip() or "恢复的讨论室"
            if any(r["name"] == name for r in self.store.list_rooms()):
                name += trash.RENAMED_ROOM
            if backup is None:
                backup = {"room": orig, "messages": [],
                          "agent_state": {a: {"session_id": s} for a, s in sids.items()}}
            try:
                room = self.store.import_room(backup, name)
            except (KeyError, TypeError, ValueError, sqlite3.Error) as e:
                raise trash.TrashError(f"工作室消息备份格式不对：{e}") from None
            state["room_id"] = room["id"]
            state["messages"] = len(backup["messages"])
            trash.write_manifest(d, m)
        elif room is None:
            notes.append("上次恢复出的讨论室已被删除，不再重复恢复")
        if not backed_up:
            notes.append("工作室消息未备份（这是旧版本删除的讨论室），只恢复了各 AI 的记录，讨论室里没有历史消息")

        restored = missing = 0
        for mem in (m.get("memories") or []) if room else []:
            if not isinstance(mem, dict):
                continue
            agent, mid = mem.get("agent"), mem.get("id")
            if self.memory.get(agent, mid):
                continue  # 已经恢复过
            if self.memory.restore(agent, mid, room["id"], room["name"]):
                restored += 1
            else:
                missing += 1
        if missing:
            notes.append(f"{missing} 条记忆已不在记忆回收区（超过 30 天被清理或已彻底删除）")

        kept = bool(files["conflicts"] or files["errors"] or codex["status"] == "error")
        if not kept:
            trash.remove_item(d)
        return {"room": room, "files": files, "codex": codex,
                "messages": state.get("messages", 0), "messages_backed_up": backed_up,
                "memories_restored": restored, "memories_missing": missing,
                "trash_kept": kept, "notes": notes}

    async def purge_room_trash(self, trash_id: str) -> dict:
        """彻底删除回收项：删掉整个文件夹，并对 Codex 会话 thread/delete（已经恢复了的不删）。
        Codex 失败不影响删文件，结果里 codex.status 为 error。"""
        with self._claim_trash(trash_id) as (d, m):
            sid = trash.sessions(m).get("codex")
            restored = (m.get("restored") or {})
            codex = {"status": "none", "detail": None}
            if sid and not restored.get("codex") and not restored.get("room_id") \
                    and trash.agent_status(m, "codex") in ("archived", "error"):
                # 删除前确认这个会话没在用：用户可能已在 Codex 里取消归档，或另一个讨论室接着用它；
                # 删除时归档失败（error）的会话也还是未归档状态，同样不删
                if records.codex_rollouts(sid)[0]:
                    codex["detail"] = "Codex 会话目前未归档（可能已在 Codex 里取消归档或归档失败），未删除"
                elif self.store.session_in_use(sid):
                    codex["detail"] = "本工作区还有讨论室在用这个 Codex 会话，未删除"
                else:
                    try:
                        await self.codex_thread_op("delete", sid)
                        codex = {"status": "deleted", "detail": sid}
                    except Exception as e:
                        codex = {"status": "error", "detail": str(e) or type(e).__name__}
            trash.remove_item(d)
            return {"purged": True, "codex": codex}

    async def stop_all(self) -> None:
        """“全部停止”：中断所有回合，并经各适配器自己的 close 结束进程（下次发消息按会话 ID 重启）。"""
        self.stop_gen += 1
        rooms = list(self.rooms.values())
        for r in rooms:
            await r.stop()
        await asyncio.gather(*(r.close() for r in rooms))
        await self.procman.shutdown_all()  # 兜底：不归任何适配器管的残留

    async def shutdown(self) -> None:
        """关闭工作室：先标记已关闭（进行中的请求不能再起进程），再取消任务、关适配器；
        无论中途出什么错，最后都兜底结束全部进程。"""
        self.closed = True
        self.procman.closed = True
        try:
            tasks = list(self.tasks)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for r in list(self.rooms.values()):  # 期间可能有讨论室被删除：遍历快照
                await r.close()
        finally:
            try:
                await self.procman.shutdown_all()
            finally:
                self.release_lock()

    async def reap_idle(self) -> None:
        minutes = self.store.get_settings()["idle_close_min"]
        for r in list(self.rooms.values()):
            await r.reap_idle(minutes)

    def running_adapters(self) -> list[tuple[float, RoomRuntime, str, AgentAdapter, bool]]:
        """返回本工作区所有存活的适配器：(last_used, room, agent, adapter, is_busy)。"""
        out: list[tuple[float, RoomRuntime, str, AgentAdapter, bool]] = []
        for r in list(self.rooms.values()):
            room_busy = (r.discussion is not None) or (r.coding is not None)
            for a, ad in list(r.adapters.items()):
                if ad.running:
                    busy = room_busy or (a in r.active)
                    out.append((r.last_used.get(a, 0.0), r, a, ad, busy))
        return out

    def idle_adapters(self) -> list[tuple[float, RoomRuntime, str, AgentAdapter]]:
        """返回本工作区可被 LRU 回收的空闲存活适配器（按最久未使用升序）。"""
        idle = [(ts, r, a, ad) for ts, r, a, ad, busy in self.running_adapters() if not busy]
        idle.sort(key=lambda x: x[0])
        return idle

    def running_count(self) -> int:
        return len(self.running_adapters())

    def busy_rooms(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for rid, r in list(self.rooms.items()):
            active = [a for a in AGENTS if a in r.active]
            if active:
                out[rid] = active
        return out

    # 模型列表缓存（读取失败时兜底）
    def cached_models(self, agent: str) -> list[dict]:
        try:
            return json.loads(self.paths.models_cache.read_text()).get(agent, [])
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def cache_models(self, agent: str, models: list[dict]) -> None:
        try:
            data = json.loads(self.paths.models_cache.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        data[agent] = models
        self.paths.models_cache.write_text(json.dumps(data, ensure_ascii=False))


class RoomRuntime:
    def __init__(self, studio: Studio, room_id: int):
        self.s = studio
        self.id = room_id
        self.name = studio.store.get_room(room_id)["name"]
        self.adapters: dict[str, AgentAdapter] = {}
        self.last_used: dict[str, float] = {}
        self.active: set[str] = set()
        self.live_activity: dict[int, list[dict]] = {}
        self.lock = asyncio.Lock()
        self.cancelled = False
        self.stop_gen = 0  # 每次“停止”+1；排队等锁的消息发现它变了就不再触发回复
        self.hops = HopCounter()
        self.discussion = None  # 进行中的 DiscussionState
        self.coding = None  # 进行中的 CodingRunState
        self.pending_mode: str | None = None  # AI 已请求、尚未拿到讨论室锁的模式（防止同一回合重复切换）
        self.bus_msg_ids: dict[str, int] = {}  # flight_id -> 讨论室中对应的 kind="bus" 消息 id
        self.tasks: set[asyncio.Task] = set()  # 本讨论室的后台任务（删除时取消）
        self._prewarming: set[str] = set()     # 正在预热启动中的 AI
        self.deleted = False

    # 基础
    def settings(self) -> dict:
        return self.s.store.get_settings()

    def publish(self, **event) -> None:
        self.s.hub.publish(self.id, event)

    def post(self, author: str, kind: str, content: str, status: str = "done",
             meta: dict | None = None) -> dict:
        msg = self.s.store.add_message(self.id, author, kind, content, status=status, meta=meta)
        self.publish(type="message", message=msg)
        if author == "user" and kind == "chat" and self.name == DEFAULT_ROOM_NAME:
            title = auto_title(content)
            if title:
                self.rename(title)
        return msg

    def rename(self, name: str) -> dict:
        room = self.s.store.rename_room(self.id, name)
        self.name = name
        self.publish(type="room_renamed", room_id=self.id, name=name)
        return room

    def export_markdown(self) -> str:
        """把整个讨论室导出为 Markdown（对话、跨端传话、模式切换与轮次分隔），流式中的空行不导出。"""
        import datetime as _dt
        lines = [f"# {self.name}", ""]
        for m in self.s.store.all_messages(self.id):
            if m["status"] != "done" or not (m["content"] or "").strip():
                continue
            ts = _dt.datetime.fromtimestamp(m["created"]).strftime("%Y-%m-%d %H:%M")
            who = "你" if m["author"] == "user" else DISPLAY.get(m["author"], m["author"])
            if m["kind"] == "chat":
                lines += [f"### {who} · {ts}", "", m["content"].strip(), ""]
            elif m["kind"] == "bus":
                f = (m.get("meta") or {}).get("flight") or {}
                to = DISPLAY.get(f.get("to_agent", ""), f.get("to_agent", "同伴"))
                lines += [f"> ✈ {who} → {to}：{m['content'].strip()}", ""]
            elif m["kind"] == "mode":
                mm = (m.get("meta") or {}).get("mode") or {}
                label = MODE_LABELS.get(mm.get("kind", ""), "协作")
                lines += [f"> ⇢ {who} 切换到「{label}」：{m['content'].strip()}", ""]
            elif m["kind"] == "round":
                lines += [f"---", f"**{m['content'].strip('─ ').strip()}**", ""]
            elif m["kind"] == "system":
                lines += [f"> {m['content'].strip()}", ""]
        return "\n".join(lines).rstrip() + "\n"

    def _finish_slot(self, slot_id: int, agent: str, clean: str, error: str | None,
                     stopped: bool, memory: list[dict] | None = None,
                     activity: list[dict] | None = None) -> None:
        """收尾预留行：有文本→正文（出错记 meta.error）；无文本→原位改为系统提示。"""
        meta: dict = {}
        if memory:
            meta["memory"] = memory
        if activity:
            meta["activity"] = activity
        if clean:
            if error:
                meta["error"] = error
            fields = {"content": clean}
        elif error or stopped:
            fields = {"kind": "system", "content": f"{DISPLAY[agent]}：{error or '已停止'}"}
        else:
            fields = {"kind": "system", "content": f"{DISPLAY[agent]} 没有回复"}
        msg = self.s.store.update_message(slot_id, status="done", meta=meta, **fields)
        self.publish(type="message_update", message=msg)

    def _record_activity(self, slot: int, agent: str, activity: list[dict], kind: str, text: str,
                         tool: ToolActivity | None = None) -> None:
        if not isinstance(text, str):
            return
        previous = activity[-1] if activity else None
        index = len(activity)
        if tool:
            matched = next((i for i, item in enumerate(activity)
                            if tool.id and item.get("tool_id") == tool.id), None)
            prior = activity[matched] if matched is not None else {}
            if not text and not prior:
                return
            item = {**prior, "kind": "tool", "text": text.strip()[:4000] or prior.get("text", "")}
            for key, value in (("tool_id", tool.id), ("action", tool.action),
                               ("state", tool.state), ("detail", tool.detail)):
                if isinstance(value, str) and value:
                    item[key] = value[:4000] if key == "detail" else value
            if item == prior:
                return
            item["revision"] = prior.get("revision", 0) + 1
            if matched is not None:
                index = matched
        elif kind in ("summary", "commentary") and previous and previous["kind"] == kind:
            item = {"kind": kind, "text": (previous["text"] + text)[:6000]}
            index -= 1
            if item == previous:
                return
        else:
            item = {"kind": kind, "text": text[:6000] if kind in ("summary", "commentary") else text.strip()[:300]}
            if not item["text"] or item == previous:
                return
        if index == len(activity):
            activity.append(item)
        else:
            activity[index] = item
        self.publish(type="activity", agent=agent, message_id=slot, index=index, **item)

    def messages(self, after: int = 0, before: int = 0, limit: int = 1000) -> list[dict]:
        messages = self.s.store.messages(self.id, after=after, before=before, limit=limit)
        for message in messages:
            if message["status"] == "streaming" and (activity := self.live_activity.get(message["id"])):
                message["meta"]["activity"] = [item.copy() for item in activity]
        return messages

    def desired(self, agent: str) -> tuple[str | None, str | None, bool, str]:
        """该 AI 应使用的 (模型, 强度, 联网, 权限级别)：讨论室自己的选择优先，其次是设置里的默认。"""
        st = self.s.store.agent_state(self.id, agent)
        cfg = self.settings()
        return (st["model"] or cfg["default_models"].get(agent),
                st["effort"] or cfg["default_efforts"].get(agent),
                bool(cfg["web_search"]),
                cfg.get("permission_mode") or "read-only")

    def adapter(self, agent: str) -> AgentAdapter:
        with self.s._rooms_lock:
            if self.deleted or self.s.closed:
                raise RuntimeError("讨论室已删除或工作室已关闭")
            if agent not in self.adapters:
                st = self.s.store.agent_state(self.id, agent)
                model, effort, web, perm = self.desired(agent)
                extra: dict = {}
                if self.s.bus is not None:
                    try:
                        sig = inspect.signature(self.s.factory)
                        accepts_bus = "bus_config" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        )
                    except (TypeError, ValueError):
                        accepts_bus = False
                    if accepts_bus:
                        extra["bus_config"] = {
                            "sock": self.s.bus.sock_path,
                            "room_id": self.id,
                            "config_dir": self.s.paths.context,
                            "workspace": str(self.s.paths.workspace.resolve()),
                        }
                self.adapters[agent] = self.s.factory(
                    agent, self.s.procman, self.s.paths.workspace,
                    session_id=st["session_id"], model=model, effort=effort, web=web, permission=perm,
                    **extra)
            return self.adapters[agent]

    def _sync_settings(self, agent: str, adapter: AgentAdapter) -> None:
        """设置改动（联网、权限级别、默认模型/强度）对已存在的适配器也生效：不同才应用，避免无谓重启。"""
        model, effort, web, perm = self.desired(agent)
        if adapter.web != web:
            adapter.set_web(web)
        if adapter.permission != perm:
            adapter.set_permission(perm)
        if (adapter.model, adapter.effort) != (model, effort):
            adapter.set_model(model, effort)

    def set_model(self, agent: str, model: str | None, effort: str | None) -> None:
        self.s.store.update_agent_state(self.id, agent, model=model, effort=effort)
        if agent in self.adapters:
            self.adapters[agent].set_model(*self.desired(agent)[:2])  # 清空时退回默认

    def agent_usage(self, agent: str) -> dict:
        st = self.s.store.agent_state(self.id, agent)
        model, _, _, _ = self.desired(agent)
        try:
            raw = json.loads(st.get("usage_json") or "{}")
        except (TypeError, ValueError):
            raw = {}
        return usage.normalize_usage(agent, model, raw)

    def agent_info(self) -> list[dict]:
        out = []
        for a in AGENTS:
            model, effort, _, _ = self.desired(a)
            out.append({"id": a, "name": DISPLAY[a], "model": model, "effort": effort,
                        "running": a in self.adapters and self.adapters[a].running,
                        "busy": a in self.active,
                        "usage": self.agent_usage(a)})
        return out

    async def reset_sessions(self, targets: list[str] | None = None) -> None:
        """重置指定 AI（默认全部）在本讨论室的会话 ID、进程与上下文窗口计量，保留聊天历史。"""
        picked = [a for a in (targets or list(AGENTS)) if a in AGENTS]
        latest_id = self.s.store.last_message_id(self.id)
        for a in picked:
            ad = self.adapters.pop(a, None)
            if ad is not None:
                try:
                    await ad.close()
                except Exception:
                    pass
            self.s.store.update_agent_state(
                self.id, a, session_id=None, last_seen=latest_id, mem_seen=0.0, usage_json="{}",
            )
            self.publish(type="usage", agent=a, usage=self.agent_usage(a))
        nm = self.s.store.get_room_native_memory(self.id)
        if nm["sent"]:
            sent = {k: v for k, v in nm["sent"].items() if k not in picked}
            if sent != nm["sent"]:
                self.s.store.update_room_native_memory(self.id, sent=sent)

    def status(self) -> dict:
        return {"mode": self.current_mode(),
                "discussion": self.discussion is not None,
                "coding": self.coding is not None,
                "busy": [a for a in AGENTS if a in self.active]}

    # 一次 AI 回复
    def _gen(self) -> tuple[int, int]:
        return self.stop_gen, self.s.stop_gen

    def chat_delta(self, agent: str, after: int, upto: int | None = None,
                   *, user_only: bool = True) -> list[str]:
        """agent 没看过的聊天消息（after < id <= upto）：
        默认只送用户发言（user_only=True），不再把其他 AI 的长篇回复强塞进提示词；
        同伴协作改由 triad_bus MCP 自主发送精简摘要或按需 read_message。"""
        rows, total = self.s.store.recent_chats(self.id, after, upto, exclude_author=agent,
                                                limit=DELTA_MAX_ROWS)
        if user_only:
            rows = [m for m in rows if m["author"] == "user"]
            total = len(rows)
        archive_dir = self.s.paths.context / f"room-{self.id}"
        lines: list[str] = []
        used = 0
        for m in reversed(rows):
            label = "你" if m["author"] == "user" else DISPLAY.get(m["author"], m["author"])
            body = context.compact_text(
                m["content"],
                archive_dir=archive_dir,
                workspace=self.s.paths.workspace,
                rel_name=f"msg-{m['id']}.md",
                limit=context.CHAT_MSG_COMPACT_LIMIT,
            )
            line = prompts.chat_line(label, body)
            if lines and used + len(line) > DELTA_CHAR_BUDGET:
                break
            if len(line) > DELTA_CHAR_BUDGET:  # 兜底
                line = line[:DELTA_CHAR_BUDGET] + "…（已截断）"
            lines.append(line)
            used += len(line)
        lines.reverse()
        if total > len(lines):
            lines.insert(0, f"（更早的 {total - len(lines)} 条消息已省略）")
        return lines

    def enqueue_bus_flight(self, flight: dict) -> None:
        """在讨论室落盘一条跨端消息飞递卡片；
        - 普通聊天室模式：异步唤醒目标 AI 处理该精简消息；
        - 协作写代码模式（self.coding 进行中）：交给当前写代码编排器统一调度，不抢占讨论室锁。"""
        if self.deleted or self.s.closed:
            return
        msg = self.post(
            flight["from_agent"],
            "bus",
            flight["summary"],
            status="done",
            meta={"flight": dict(flight)},
        )
        self.bus_msg_ids[flight["id"]] = msg["id"]
        if self.coding is not None and hasattr(self.coding, "bus_queue"):
            self.coding.bus_queue.append(dict(flight))
            return
        self.s.spawn(self._deliver_bus_flight(dict(flight)), room_id=self.id)

    def post_coding_bus(
        self,
        from_agent: str,
        to_agent: str,
        summary: str,
        *,
        refs: list[str] | None = None,
        reply_to: str | None = None,
        status: str = "queued",
    ) -> dict:
        """协作写代码阶段兜底生成一条可视化的总线交接卡片（当 AI 未显式调用 triad_bus.send_message 时使用）。"""
        import uuid as _uuid
        now = time.time()
        clean = (summary or "").strip()
        short = " ".join(clean.split())
        preview = short if len(short) <= 96 else short[:95] + "…"
        fid = f"bus-{_uuid.uuid4().hex[:10]}"
        flight = {
            "id": fid,
            "scope": "studio",
            "room_id": self.id,
            "room_name": self.name,
            "workspace_name": self.s.paths.workspace.name,
            "workspace_path": str(self.s.paths.workspace.resolve()),
            "from_agent": from_agent,
            "to_agent": to_agent,
            "from_label": DISPLAY.get(from_agent, from_agent),
            "to_label": DISPLAY.get(to_agent, to_agent),
            "summary": clean[:2000],
            "preview": preview,
            "refs": [r for r in (refs or []) if isinstance(r, str) and r.strip()][:10],
            "reply_to": reply_to,
            "expect_reply": False,
            "status": status,
            "created": now,
            "updated": now,
        }
        if self.s.bus is not None:
            self.s.bus._record_flight(flight)
        msg = self.post(from_agent, "bus", flight["summary"], status="done", meta={"flight": dict(flight)})
        self.bus_msg_ids[fid] = msg["id"]
        return flight

    def _sync_bus_msg(self, flight_id: str, **updates) -> None:
        if self.s.bus is not None:
            updated = self.s.bus.update_flight(flight_id, **updates)
        else:
            updated = None
        mid = self.bus_msg_ids.get(flight_id)
        if mid is not None and updated is not None:
            m = self.s.store.update_message(mid, meta={"flight": dict(updated)})
            self.publish(type="message_update", message=m)

    async def _deliver_bus_flight(self, flight: dict) -> None:
        fid = flight["id"]
        to_agent = flight["to_agent"]
        gen = self._gen()
        async with self.lock:
            if self.deleted or self.s.closed or self._gen() != gen:
                self._sync_bus_msg(fid, status="failed")
                return
            self.cancelled = False
            self._sync_bus_msg(fid, status="processing")
            reply = await self.run_turn(to_agent, body=prompts.bus_delivery(flight))
            if self.cancelled:
                self._sync_bus_msg(fid, status="failed")
            else:
                self._sync_bus_msg(fid, status="delivered" if reply else "failed")

    def memory_index(self) -> str:
        return prompts.memory_index([m for a in AGENTS for m in self.s.memory.list(a)])

    def native_memory_state(self) -> dict:
        """返回当前讨论室的只读原生记忆发现列表与已选状态。"""
        items = discover_native_memories(self.s.paths.workspace)
        cfg = self.s.store.get_room_native_memory(self.id)
        valid_ids = {it["id"] for it in items}
        selected = [i for i in cfg["item_ids"] if i in valid_ids]
        return {
            "room_id": self.id,
            "enabled": bool(cfg["enabled"]),
            "item_ids": selected,
            "active_count": len(selected) if cfg["enabled"] else 0,
            "items": items,
            "counts": summarize_native_memories(items),
            "read_only": True,
        }

    def set_native_memory(self, enabled: bool, item_ids: list[str]) -> dict:
        items = discover_native_memories(self.s.paths.workspace)
        valid_ids = {it["id"] for it in items}
        cleaned = [i for i in item_ids if isinstance(i, str) and i in valid_ids]
        self.s.store.update_room_native_memory(self.id, enabled=bool(enabled), item_ids=cleaned)
        st = self.native_memory_state()
        self.publish(
            type="room_native_memory",
            enabled=st["enabled"],
            item_ids=st["item_ids"],
            active_count=st["active_count"],
            counts=st["counts"],
        )
        return st

    def _native_memory_payload(self) -> tuple[str, str, dict[str, str]]:
        cfg = self.s.store.get_room_native_memory(self.id)
        if not cfg["enabled"] or not cfg["item_ids"]:
            return "", "", cfg["sent"]
        by_id = {it["id"]: it for it in discover_native_memories(self.s.paths.workspace)}
        picked = [by_id[i] for i in cfg["item_ids"] if i in by_id]
        text, sig = format_native_memories(picked)
        return text, sig, cfg["sent"]

    def build_input(self, agent: str, body: str | None, first: bool = False,
                    upto: int | None = None) -> str:
        """first=True：当作新会话的第一轮（如原会话无法恢复），重新带上开场说明。
        upto：增量只取到这条消息为止（讨论里同一轮的 AI 共用一个快照）。"""
        text, _ = self._build_input_with_native(agent, body, first=first, upto=upto)
        return text

    def _build_input_with_native(self, agent: str, body: str | None, first: bool = False,
                                 upto: int | None = None) -> tuple[str, str]:
        st = self.s.store.agent_state(self.id, agent)
        native_text, native_sig, native_sent = self._native_memory_payload()
        sent_sig = ""
        parts = []
        if first or not st["session_id"]:
            cfg = self.settings()
            lead = cfg.get("default_agent") if cfg.get("default_agent") in AGENTS else "claude"
            parts.append(prompts.preamble(agent, self.name, "",
                                          cfg["web_search"], cfg.get("permission_mode", "read-only"),
                                          native_memory=native_text, lead=agent == lead))
            if native_sig:
                sent_sig = native_sig
        else:
            if native_sig and native_sent.get(agent) != native_sig:
                parts.append(prompts.native_memory_update(native_text))
                sent_sig = native_sig
        if body is None:
            parts.append(prompts.wrap_delta(agent, self.chat_delta(agent, st["last_seen"], upto, user_only=True)))
        else:
            # 讨论回合或跨端 MCP 投递：仅在结构化讨论时附带讨论前未读的用户消息；MCP 投递直接给精简报文
            d, cap = self.discussion, upto
            if d is not None and d.start_id:
                cap = d.start_id if upto is None else min(upto, d.start_id)
                pending = self.chat_delta(agent, st["last_seen"], cap, user_only=True)
                if pending:
                    parts.append(prompts.pending_chats(pending))
            parts.append(body)
        return "\n\n".join(parts), sent_sig

    def _take_context_reset(self, agent: str, adapter: AgentAdapter) -> bool:
        """适配器换了新会话（原会话无法恢复）时提示用户并清掉标记。
        仅在数据库已记录过历史会话 ID（即确实有过对话上下文）时才弹“上下文已丢失”提示。"""
        if not adapter.context_reset:
            return False
        adapter.context_reset = False
        if self.s.store.agent_state(self.id, agent).get("session_id"):
            self.post("system", "system",
                      f"{DISPLAY[agent]} 的上一段会话无法恢复，已开启新会话（之前的上下文已丢失）")
        return True

    async def prewarm(self, agent: str | None = None) -> dict:
        """进入讨论室时按需预热默认主理 AI（已存活则仅刷新 last_used，不重启）。"""
        cfg = self.settings()
        target = agent if agent in AGENTS else (
            cfg.get("default_agent") if cfg.get("default_agent") in AGENTS else "claude"
        )
        if self.deleted or self.s.closed:
            return {"agent": target, "running": False, "prewarmed": False}
        ad = self.adapter(target)
        self._sync_settings(target, ad)
        if ad.running:
            self.last_used[target] = time.time()
            return {"agent": target, "running": True, "prewarmed": False}
        if target in self._prewarming or target in self.active:
            return {"agent": target, "running": False, "prewarmed": False, "starting": True}
        self._prewarming.add(target)
        try:
            hook = self.s.before_adapter_start
            if hook is not None:
                await hook(exclude=(self.id, target))
            if self.deleted or self.s.closed:
                return {"agent": target, "running": False, "prewarmed": False}
            await asyncio.wait_for(ad.ensure_started(), min(90, cfg.get("turn_timeout_sec", 300)))
            self.last_used[target] = time.time()
            # 不在预热阶段消费 ad.context_reset：留给下一次真实 run_turn 统一提示并重发开场 preamble
            return {"agent": target, "running": ad.running, "prewarmed": True}
        except Exception:
            return {"agent": target, "running": ad.running, "prewarmed": False}
        finally:
            self._prewarming.discard(target)

    async def run_turn(self, agent: str, body: str | None = None, upto: int | None = None) -> str | None:
        """让一个 AI 回复一次。返回去掉记忆标记后的回复文本；出错且无内容时返回 None。
        upto：本次输入只包含到这条消息（不给则取发送时的最新消息）。
        第一次 await 之前就预留消息行，所以并行回合里各行顺序 = 调用顺序，与谁先完成无关。"""
        adapter = self.adapter(agent)
        self._sync_settings(agent, adapter)
        was_running = bool(adapter.running)
        activity = [{"kind": "phase", "text": "等待模型响应" if was_running else "正在启动会话"}]
        slot = self.post(agent, "chat", "", status="streaming", meta={"activity": activity.copy()})["id"]
        self.active.add(agent)
        self.publish(type="turn_start", agent=agent, message_id=slot)
        chunks: list[str] = []
        self.live_activity[slot] = activity
        error = None
        stopped = False
        sent_upto = None  # 输入真正发出后才记下；没发出去就不推进 last_seen
        finished = False  # 收到 done 事件
        streaming_answer = False
        gen = None
        started_at = time.time()
        prompt_sent = ""
        native_sig_sent = ""
        exact_usage: dict | None = None
        was_reset = False
        try:
            if self.settings().get("auto_split_rules", True):
                splits = context.auto_split_oversized_rules(self.s.paths.workspace, self.s.paths.backups)
                for sp in splits:
                    self.post(
                        "system", "system",
                        f"规则文件 `{sp['rel_path']}` 超过 20 KB（{sp['orig_bytes'] / 1024:.1f} KB），"
                        f"已自动无损拆分为精简主文件（{sp['new_bytes'] / 1024:.1f} KB）+ `{sp['status_path']}` + `{sp['history_path']}`，"
                        f"原文件已备份至 `.studio/backups/{sp['backup_name']}`（可在右侧面板一键还原）。",
                    )
            timeout = self.settings()["turn_timeout_sec"]
            # 先启动再组织输入：启动时若原会话恢复失败（context_reset），这一轮就要带开场说明
            if not adapter.running and self.s.before_adapter_start is not None:
                await self.s.before_adapter_start(exclude=(self.id, agent))
            try:
                await asyncio.wait_for(adapter.ensure_started(), timeout)
            except asyncio.TimeoutError:
                raise RuntimeError(f"启动超过 {timeout} 秒没有完成") from None
            first = self._take_context_reset(agent, adapter)
            was_reset = first
            snap = upto if upto is not None else self.s.store.last_message_id(self.id)
            # 别的 AI 还在回复的行不能被跳过：只看到它之前，等它完成后下一轮再送达
            fs = self.s.store.first_streaming_id(self.id, exclude=slot)
            if fs is not None:
                snap = min(snap, fs - 1)
            text, native_sig_sent = self._build_input_with_native(agent, body, first=first, upto=snap)
            if self.cancelled:  # 启动期间被停止：不发送，也不推进 last_seen
                raise _Stopped
            sent_upto = snap
            prompt_sent = text
            gen = adapter.send(text).__aiter__()
            if not was_running:
                self._record_activity(slot, agent, activity, "phase", "等待模型响应")
            while True:
                try:
                    ev = await asyncio.wait_for(gen.__anext__(), timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    error = f"超过 {timeout} 秒没有输出，已中断"
                    await adapter.interrupt()
                    await adapter.close()
                    break
                if ev.kind == "delta":
                    if not streaming_answer and ev.text.strip():
                        streaming_answer = True
                        self._record_activity(slot, agent, activity, "phase", "开始输出回复")
                    chunks.append(ev.text)
                    self.publish(type="delta", agent=agent, text=ev.text, message_id=slot)
                elif ev.kind == "usage" and isinstance(ev.usage, dict):
                    prev_cw = exact_usage.get("context_window") if isinstance(exact_usage, dict) else None
                    exact_usage = dict(ev.usage)
                    if not exact_usage.get("context_window") and prev_cw:
                        exact_usage["context_window"] = prev_cw
                elif ev.kind == "tool":
                    if ev.text:
                        self.publish(type="tool", agent=agent, text=ev.text, message_id=slot)
                    self._record_activity(slot, agent, activity, ev.kind, ev.text, ev.tool)
                elif ev.kind in ("status", "summary", "commentary"):
                    self._record_activity(slot, agent, activity, ev.kind, ev.text)
                elif ev.kind == "error":
                    error = ev.text
                    break
                elif ev.kind == "done":
                    finished = True
                    if not chunks and ev.text:
                        chunks.append(ev.text)
                        self._record_activity(slot, agent, activity, "phase", "已收到完整回复")
                    break
        except _Stopped:
            stopped = True
        except asyncio.CancelledError:  # 工作室关闭/切换、删除讨论室：预留行也要收尾，不能停在 streaming
            self.active.discard(agent)
            try:
                if adapter is not None and adapter.session_id:  # 第一轮被打断也要记下会话 ID（删除时要找记录）
                    self.s.store.update_agent_state(self.id, agent, session_id=adapter.session_id)
            finally:
                self._finish_slot(slot, agent, "".join(chunks).strip(), "回复被中断", True, activity=activity)
                self.publish(type="turn_end", agent=agent)
            raise
        except Exception as e:  # 进程崩溃、断线等
            error = str(e) or type(e).__name__
            if adapter is not None:
                await adapter.close()
        finally:
            if gen is not None:  # 提前 break 时立即收尾生成器（让适配器的 finally 跑完）
                try:
                    await gen.aclose()
                except Exception:
                    pass
            self.active.discard(agent)
            self.last_used[agent] = time.time()
            self.live_activity.pop(slot, None)
        clean = "".join(chunks).strip()
        try:
            if sent_upto is not None:
                # 回合中途换了新会话：新会话没见过开场说明，存 None 让下一轮重新带上
                reset_mid = self._take_context_reset(agent, adapter)
                seen = {"last_seen": sent_upto, "mem_seen": started_at} if finished or chunks else {}
                extra_usage: dict = {}
                if finished or chunks or exact_usage:
                    model_cur = self.desired(agent)[0]
                    st_cur = self.s.store.agent_state(self.id, agent)
                    try:
                        prev_u = json.loads(st_cur.get("usage_json") or "{}")
                    except (TypeError, ValueError):
                        prev_u = {}
                    new_u = usage.merge_turn_usage(
                        agent, model_cur, prev_u, exact_usage,
                        prompt_text=prompt_sent, reply_text=clean,
                        reset=(was_reset or reset_mid or not st_cur.get("session_id")),
                    )
                    extra_usage["usage_json"] = json.dumps(new_u, ensure_ascii=False)
                    self.publish(type="usage", agent=agent, usage=new_u)
                self.s.store.update_agent_state(
                    self.id, agent, session_id=None if reset_mid else adapter.session_id,
                    **seen, **extra_usage)
                if native_sig_sent and (finished or chunks) and not reset_mid:
                    nm_cur = self.s.store.get_room_native_memory(self.id)
                    if nm_cur["sent"].get(agent) != native_sig_sent:
                        nm_cur["sent"][agent] = native_sig_sent
                        self.s.store.update_room_native_memory(self.id, sent=nm_cur["sent"])
        except Exception as e:  # 保存状态失败：照样收尾，错误记在这条回复上
            error = error or f"保存失败：{str(e) or type(e).__name__}"
        finally:  # 预留行无论如何都要收尾，不能停在 streaming
            self._finish_slot(slot, agent, clean, error, stopped or self.cancelled, None, activity)
            self.publish(type="turn_end", agent=agent)
        return clean or None

    async def run_coding_turn(self, agent: str, prompt: str, *, cwd: Path, writable: bool = False,
                              permission: str | None = None, state=None,
                              phase_label: str | None = None,
                              fallback_prompt: str | None = None) -> str | None:
        """协作写代码专用回合：按指定目录与权限启停进程，结束后必关闭。
        同一任务内（state.sessions）自动按 session_id 续聊以省去重复上下文；若原会话无法恢复则回退至 fallback_prompt。"""
        if self.deleted or self.s.closed:
            return None
        eff_perm = permission or ("edit" if writable else "read-only")
        prev_sid = None
        if state is not None and hasattr(state, "sessions"):
            saved = state.sessions.get(agent)
            if saved and saved[1] == cwd and saved[2] == eff_perm:
                prev_sid = saved[0]
        activity = [{"kind": "phase", "text": "正在准备协作代码环境"}]
        slot = self.post(agent, "chat", "", status="streaming", meta={"activity": activity.copy()})["id"]
        self.active.add(agent)
        self.publish(type="turn_start", agent=agent, message_id=slot)
        chunks: list[str] = []
        self.live_activity[slot] = activity
        error = None
        stopped = False
        streaming_answer = False
        gen = None
        adapter = None
        pool_key = None
        reused_proc = False
        try:
            model, effort, web, _ = self.desired(agent)
            timeout = self.settings()["turn_timeout_sec"]
            pool_key = (agent, str(cwd.resolve()), model, effort, bool(web), eff_perm)
            if state is not None and hasattr(state, "pool"):
                pooled = state.pool.get(pool_key)
                if pooled is not None and getattr(pooled, "running", False):
                    adapter = pooled
                    reused_proc = True
                else:
                    # 同一 AI 若配置变更（目录/权限不同），先关掉旧池中进程再新建
                    for old_k in [k for k in list(state.pool) if k[0] == agent]:
                        old_ad = state.pool.pop(old_k, None)
                        if old_ad is not None:
                            try:
                                await old_ad.close()
                            except Exception:
                                pass
            if adapter is None:
                extra: dict = {}
                if self.s.bus is not None:
                    try:
                        sig = inspect.signature(self.s.factory)
                        accepts_bus = "bus_config" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        )
                    except (TypeError, ValueError):
                        accepts_bus = False
                    if accepts_bus:
                        extra["bus_config"] = {
                            "sock": self.s.bus.sock_path,
                            "room_id": self.id,
                            "config_dir": self.s.paths.context,
                            "workspace": str(self.s.paths.workspace.resolve()),
                        }
                adapter = self.s.factory(
                    agent, self.s.procman, cwd,
                    session_id=prev_sid, model=model, effort=effort, web=web,
                    writable=eff_perm != "read-only", permission=eff_perm,
                    **extra,
                )
            if state is not None:
                state.adapters[agent] = adapter
                if hasattr(state, "pool"):
                    state.pool[pool_key] = adapter
            try:
                await asyncio.wait_for(adapter.ensure_started(), timeout)
            except asyncio.TimeoutError:
                raise RuntimeError(f"启动超过 {timeout} 秒没有完成") from None
            if self.cancelled or (state is not None and state.cancelled):
                raise _Stopped
            # 若期望续聊但 CLI 未能恢复原会话，自动回退到带完整上下文的 fallback_prompt
            active_prompt = prompt
            if prev_sid and getattr(adapter, "context_reset", False) and fallback_prompt:
                adapter.context_reset = False
                active_prompt = fallback_prompt
            gen = adapter.send(active_prompt).__aiter__()
            self._record_activity(
                slot, agent, activity, "phase",
                phase_label or ("正在编写与检查代码" if eff_perm != "read-only" else "正在分析与评审"),
            )
            while True:
                try:
                    ev = await asyncio.wait_for(gen.__anext__(), timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    error = f"超过 {timeout} 秒没有输出，已中断"
                    await adapter.interrupt()
                    break
                if ev.kind == "delta":
                    if not streaming_answer and ev.text.strip():
                        streaming_answer = True
                        self._record_activity(slot, agent, activity, "phase", "开始输出说明")
                    chunks.append(ev.text)
                    self.publish(type="delta", agent=agent, text=ev.text, message_id=slot)
                elif ev.kind == "tool":
                    if ev.text:
                        self.publish(type="tool", agent=agent, text=ev.text, message_id=slot)
                    self._record_activity(slot, agent, activity, ev.kind, ev.text, ev.tool)
                elif ev.kind in ("status", "summary", "commentary"):
                    self._record_activity(slot, agent, activity, ev.kind, ev.text)
                elif ev.kind == "error":
                    error = ev.text
                    break
                elif ev.kind == "done":
                    if not chunks and ev.text:
                        chunks.append(ev.text)
                        self._record_activity(slot, agent, activity, "phase", "已收到完整回复")
                    break
        except _Stopped:
            stopped = True
        except asyncio.CancelledError:
            self.active.discard(agent)
            self._finish_slot(slot, agent, "".join(chunks).strip(), "任务被中断", True, activity=activity)
            self.publish(type="turn_end", agent=agent)
            raise
        except Exception as e:
            error = str(e) or type(e).__name__
        finally:
            keep_pooled = (
                state is not None and hasattr(state, "pool") and pool_key is not None
                and adapter is not None and not stopped and not error
                and not self.cancelled and not state.cancelled
                and getattr(adapter, "running", False)
            )
            if adapter is not None and adapter.session_id and state is not None:
                try:
                    self.s.store.add_coding_session(self.id, state.task_id, agent, adapter.session_id)
                except Exception:
                    pass
            if (state is not None and hasattr(state, "sessions") and adapter is not None
                    and adapter.session_id and not stopped and not error
                    and not self.cancelled and not state.cancelled):
                state.sessions[agent] = (adapter.session_id, cwd, eff_perm)
            if gen is not None:
                try:
                    await gen.aclose()
                except Exception:
                    pass
            if state is not None:
                state.adapters.pop(agent, None)
            if adapter is not None and not keep_pooled:
                if state is not None and hasattr(state, "pool") and pool_key is not None:
                    if state.pool.get(pool_key) is adapter:
                        state.pool.pop(pool_key, None)
                try:
                    await adapter.close()
                except Exception:
                    pass
            self.active.discard(agent)
            self.last_used[agent] = time.time()
            self.live_activity.pop(slot, None)
        clean = "".join(chunks).strip()
        self._finish_slot(slot, agent, clean, error, stopped or self.cancelled or (state is not None and state.cancelled), None, activity)
        self.publish(type="turn_end", agent=agent)
        return clean or None

    # 群聊
    async def handle_user(self, text: str) -> None:
        text = text.strip()
        if not text or self.deleted:
            return
        gen = self._gen()
        if self.discussion is not None:
            self.post("user", "chat", text)
            self.discussion.notes.append(text)
            return
        if self.coding is not None:
            self.post("user", "chat", text)
            if hasattr(self.coding, "user_notes"):
                self.coding.user_notes.append(text)
            if getattr(self.coding, "mode", "") == "parallel":
                self.post("system", "system", "已记录你的建议（并行分支已在独立执行中，建议将在汇总与合并审阅阶段保留）。")
            else:
                self.post("system", "system", "已收到你的中途建议，将在下一个协作节点自动带给执行/评审 AI。")
            return
        if text.startswith("/讨论"):
            from .discussion import DiscussionState, parse_command, run_discussion
            question, rounds = parse_command(text, self.settings()["discussion_rounds"])
            msg = self.post("user", "chat", text)
            if not question:
                self.post("system", "system", "用法：/讨论 你的问题 [轮数=3]")
                return
            # 等锁期间就算“讨论中”：这时发来的消息作为插话
            self.discussion = state = DiscussionState(question, rounds, start_id=msg["id"])
            await self._run_discussion_state(state, gen)
            return
        from . import coding, worktree
        parsed_code = coding.parse_coding_command(text)
        if parsed_code is not None:
            mode, body, agents, rounds = parsed_code
            self.post("user", "chat", text)
            if not body:
                self.post("system", "system",
                          "用法：/写代码 任务 [@claude @codex] [轮数=2]  |  /领导写代码 任务 [@老大 @成员] [轮数=3]  |  /并行写代码 任务 [@claude @codex]")
                return
            try:
                await coding.start_coding_task(self, mode, body, agents, rounds)
            except (ValueError, worktree.GitError) as e:
                self.post("system", "system", f"无法启动协作写代码：{e}")
            return
        if await commands.try_handle_command(self, text, gen):
            return
        self.post("user", "chat", text)
        async with self.lock:
            if self._gen() != gen:  # 排队时被停止：消息已保存，下次增量会带上
                return
            self.cancelled = False
            self.hops.reset()
            cfg = self.settings()
            lead = cfg.get("default_agent") if cfg.get("default_agent") in AGENTS else "claude"
            queue, _ = plan_recipients(text, lead)
            while queue and not self.cancelled and self.discussion is None and self.pending_mode is None:
                agent = queue.pop(0)
                await self.run_turn(agent)

    def _update_mode_card(self, msg_id: int | None, **fields) -> None:
        """更新由 AI 自动发起的模式切换卡片状态（queued → running → done / stopped）。"""
        if not msg_id:
            return
        m = self.s.store.get_message(msg_id)
        if not m or m.get("kind") != "mode":
            return
        meta = dict(m.get("meta") or {})
        meta["mode"] = {**(meta.get("mode") or {}), **fields}
        m = self.s.store.update_message(msg_id, meta=meta)
        if m:
            self.publish(type="message_update", message=m)

    async def _run_discussion_state(self, state, gen) -> None:
        from .discussion import run_discussion
        card = state.start_id if state.origin != "user" else None
        result = None
        try:
            async with self.lock:
                if self._gen() != gen:  # 排队时被停止
                    return
                self.cancelled = False
                self._update_mode_card(card, status="running")
                result = await run_discussion(self, state.question, state.rounds, state)
        finally:
            if self.discussion is state:
                self.discussion = None
            self._update_mode_card(card, status="done" if result else "stopped",
                                   conclusion=result.name if result else None)

    def current_mode(self) -> str:
        if self.pending_mode == "coding" and self.coding is None:
            return "coding"
        if self.discussion is not None:
            return "discussion"
        if self.coding is not None:
            return f"coding:{getattr(self.coding, 'mode', '')}".rstrip(":")
        return "chat"

    async def request_mode(self, sender: str, kind: str, args: dict) -> dict:
        """自由对话中由 AI（通常是主理 AI）通过 triad_bus 工具自主切换协作模式。
        不自建意图识别：是否切换完全交给 CLI 自身的推理与工具调用；这里只做校验、落卡片与排队。
        新模式在当前回合结束、讨论室锁释放后自动开始。"""
        if self.deleted or self.s.closed:
            return {"ok": False, "error": "讨论室已删除或工作室已关闭"}
        if self.discussion is not None or self.coding is not None or self.pending_mode is not None:
            return {"ok": False, "error": f"当前已在「{MODE_LABELS.get(self.current_mode().split(':')[0], '协作')}」中，不能再切换模式；请直接回复。"}
        # 在第一个 await 之前同步占位，避免同一回合内并发/重试的工具调用被重复受理
        self.pending_mode = kind
        try:
            res = await self._request_mode(sender, kind, args)
        except BaseException:
            self.pending_mode = None
            raise
        # 讨论已通过 self.discussion 占位；写代码要等任务拿到讨论室锁（或排队时被取消）才释放
        if not (res.get("ok") and kind == "coding"):
            self.pending_mode = None
        return res

    async def _request_mode(self, sender: str, kind: str, args: dict) -> dict:
        from . import coding, worktree
        from .discussion import DiscussionState
        raw_agents = args.get("agents") or []
        agents: list[str] = []
        for x in raw_agents if isinstance(raw_agents, list) else []:
            a = {"agy": "antigravity", "gemini": "antigravity"}.get(str(x).strip().lower(), str(x).strip().lower())
            if a in AGENTS and a not in agents:
                agents.append(a)
        gen = self._gen()
        reason = str(args.get("reason") or "").strip()[:300]
        if kind == "discussion":
            question = str(args.get("question") or "").strip()
            if not question:
                return {"ok": False, "error": "question 不能为空"}
            members = agents or list(AGENTS)
            if len(members) < 2:
                return {"ok": False, "error": "结构化讨论至少需要 2 位 AI 参与"}
            try:
                rounds = int(args.get("rounds") or self.settings()["discussion_rounds"])
            except (TypeError, ValueError):
                rounds = int(self.settings()["discussion_rounds"])
            rounds = max(1, min(5, rounds))
            card = self.post(sender, "mode", question, meta={"mode": {
                "kind": "discussion", "origin": sender, "agents": members, "rounds": rounds,
                "reason": reason, "status": "queued"}})
            state = DiscussionState(question, rounds, start_id=card["id"], agents=members, origin=sender)
            self.discussion = state
            self.publish(type="mode", mode="discussion", origin=sender, message_id=card["id"])
            self.s.spawn(self._run_discussion_state(state, gen), room_id=self.id)
            return {"ok": True, "mode": "discussion", "agents": members, "rounds": rounds,
                    "note": "讨论将在你本轮回复结束后自动开始；请用一两句话告诉用户你发起了讨论，然后结束本轮。"}
        if kind == "coding":
            task = str(args.get("task") or "").strip()
            mode = str(args.get("mode") or "serial").strip().lower()
            mode = {"lead": "leader", "领导": "leader", "并行": "parallel", "串行": "serial"}.get(mode, mode)
            if mode not in ("serial", "leader", "parallel"):
                return {"ok": False, "error": "mode 只能是 serial / leader / parallel"}
            sub = args.get("agent_tasks") if isinstance(args.get("agent_tasks"), dict) else {}
            agent_prompts = {k: str(v) for k, v in sub.items() if k in AGENTS and str(v).strip()}
            leader = str(args.get("leader") or "").strip().lower() or None
            if mode == "leader" and leader in AGENTS:
                agents = [leader] + [a for a in (agents or list(AGENTS)) if a != leader]
            try:
                rounds = int(args.get("rounds") or (3 if mode == "leader" else 2))
            except (TypeError, ValueError):
                rounds = 2
            try:
                info = await coding.start_coding_task(
                    self, mode, task, agents or None, rounds,
                    agent_prompts=agent_prompts or None,
                    leader=leader if leader in AGENTS else None)
            except (ValueError, worktree.GitError) as e:
                return {"ok": False, "error": f"无法启动协作写代码：{e}"}
            card = self.post(sender, "mode", info.get("prompt") or task, meta={"mode": {
                "kind": "coding", "coding_mode": mode, "origin": sender,
                "agents": info.get("agents") or agents, "rounds": info.get("rounds", rounds),
                "task_id": info.get("id"), "reason": reason, "status": "queued"}})
            self.publish(type="mode", mode=f"coding:{mode}", origin=sender, message_id=card["id"])
            return {"ok": True, "mode": "coding", "coding_mode": mode, "task_id": info.get("id"),
                    "agents": info.get("agents"),
                    "note": "协作写代码任务已排队，将在你本轮回复结束后自动开始；请简短告诉用户分工安排，然后结束本轮。"}
        return {"ok": False, "error": f"不支持的模式：{kind}"}

    # 控制
    async def stop(self) -> None:
        self.cancelled = True
        self.stop_gen += 1
        if self.discussion is not None:
            self.discussion.cancelled = True
        if self.coding is not None:
            self.coding.cancelled = True
            for ad in list(self.coding.adapters.values()):
                try:
                    await ad.interrupt()
                except Exception:
                    pass
        for a in list(self.active):
            if a in self.adapters:
                await self.adapters[a].interrupt()

    async def reap_idle(self, minutes: float) -> None:
        now = time.time()
        for a, ad in list(self.adapters.items()):
            if ad.running and a not in self.active and now - self.last_used.get(a, 0) > minutes * 60:
                await ad.close()

    async def close(self) -> None:
        extra = list(self.coding.adapters.values()) if self.coding is not None else []
        await asyncio.gather(*(ad.close() for ad in [*list(self.adapters.values()), *extra]))
