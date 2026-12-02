from __future__ import annotations

import contextlib
import functools
import json
import sqlite3
import threading
import time
from pathlib import Path

from .config import AGENTS, default_settings

# AUTOINCREMENT：删掉的讨论室 / 消息 id 永不复用（否则前端拿旧 id 可能操作到新讨论室）
ROOMS_COLS = "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created REAL NOT NULL, native_memory_json TEXT NOT NULL DEFAULT '{}'"
MESSAGES_COLS = """id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER NOT NULL, author TEXT NOT NULL,
  kind TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'done', meta TEXT NOT NULL DEFAULT '{}'"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms(ROOMS_COLS);
CREATE TABLE IF NOT EXISTS messages(MESSAGES_COLS);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
CREATE TABLE IF NOT EXISTS agent_state(
  room_id INTEGER NOT NULL, agent TEXT NOT NULL, session_id TEXT,
  last_seen INTEGER NOT NULL DEFAULT 0, model TEXT, effort TEXT,
  mem_seen REAL NOT NULL DEFAULT 0, usage_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(room_id, agent));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coding_tasks(
  id TEXT PRIMARY KEY, room_id INTEGER NOT NULL, mode TEXT NOT NULL,
  prompt TEXT NOT NULL, agents TEXT NOT NULL, roles TEXT NOT NULL DEFAULT '{}',
  agent_prompts TEXT NOT NULL DEFAULT '{}', permissions TEXT NOT NULL DEFAULT '{}',
  worktree_mode TEXT NOT NULL DEFAULT 'direct',
  rounds INTEGER NOT NULL DEFAULT 2,
  status TEXT NOT NULL, base_ref TEXT, base_branch TEXT,
  summary TEXT NOT NULL DEFAULT '', error TEXT,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_coding_tasks_room ON coding_tasks(room_id, created DESC);
CREATE TABLE IF NOT EXISTS coding_candidates(
  task_id TEXT NOT NULL, agent TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'coder',
  branch TEXT, worktree_path TEXT, head_sha TEXT, merge_base_head TEXT,
  status TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  files_json TEXT NOT NULL DEFAULT '[]', diff_stat TEXT NOT NULL DEFAULT '',
  diff_text TEXT NOT NULL DEFAULT '', error TEXT, updated REAL NOT NULL,
  PRIMARY KEY(task_id, agent));
CREATE TABLE IF NOT EXISTS coding_sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  room_id INTEGER NOT NULL,
  task_id TEXT NOT NULL,
  agent TEXT NOT NULL,
  session_id TEXT NOT NULL,
  created REAL NOT NULL,
  UNIQUE(room_id, agent, session_id));
CREATE INDEX IF NOT EXISTS idx_coding_sessions_room ON coding_sessions(room_id);
""".replace("ROOMS_COLS", ROOMS_COLS).replace("MESSAGES_COLS", MESSAGES_COLS)

STATE_FIELDS = ("session_id", "last_seen", "model", "effort", "mem_seen", "usage_json")
MESSAGE_COLUMNS = {"status": "TEXT NOT NULL DEFAULT 'done'", "meta": "TEXT NOT NULL DEFAULT '{}'"}
INTERRUPTED = "（回复中断）"


def _msg(row) -> dict:
    m = dict(row)
    m["meta"] = json.loads(m.get("meta") or "{}")
    return m


def _locked(fn):
    """串行化同一 SQLite 连接上的跨线程访问（FastAPI 同步路由在线程池运行，异步任务在事件循环线程运行）。"""
    @functools.wraps(fn)
    def wrapper(self: Store, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class Store:
    """线程安全的 SQLite 存储：通过可重入锁串行化事件循环线程与 FastAPI 线程池的并发读写。"""

    def __init__(self, path: Path):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=10.0)
        self.db.row_factory = sqlite3.Row
        with contextlib.suppress(sqlite3.Error):
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def _migrate(self) -> None:
        """旧库：messages 表没有 status/meta 列就补上（旧数据视为 done）；
        rooms / messages 不是 AUTOINCREMENT 就重建表（数据原样保留）。"""
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(messages)")}
        for col, decl in MESSAGE_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE messages ADD COLUMN {col} {decl}")
        for table, col, decl in (
            ("rooms", "native_memory_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("agent_state", "usage_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("coding_tasks", "roles", "TEXT NOT NULL DEFAULT '{}'"),
            ("coding_tasks", "agent_prompts", "TEXT NOT NULL DEFAULT '{}'"),
            ("coding_tasks", "permissions", "TEXT NOT NULL DEFAULT '{}'"),
            ("coding_tasks", "worktree_mode", "TEXT NOT NULL DEFAULT 'direct'"),
            ("coding_candidates", "role", "TEXT NOT NULL DEFAULT 'coder'"),
            ("coding_candidates", "head_sha", "TEXT"),
            ("coding_candidates", "merge_base_head", "TEXT"),
        ):
            cols = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
            if cols and col not in cols:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        self.db.commit()
        for table, cols in (("rooms", ROOMS_COLS), ("messages", MESSAGES_COLS)):
            sql = self.db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                  (table,)).fetchone()[0]
            if "AUTOINCREMENT" in sql.upper():
                continue
            names = ", ".join(r["name"] for r in self.db.execute(f"PRAGMA table_info({table})"))
            index = ("CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);"
                     if table == "messages" else "")
            self.db.executescript(f"""
                BEGIN;
                CREATE TABLE {table}__new({cols});
                INSERT INTO {table}__new({names}) SELECT {names} FROM {table};
                DROP TABLE {table};
                ALTER TABLE {table}__new RENAME TO {table};
                {index}
                COMMIT;""")

    # 讨论室
    @staticmethod
    def _parse_native_memory(raw) -> dict:
        try:
            data = json.loads(raw or "{}") if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        item_ids = [str(x) for x in (data.get("item_ids") or []) if isinstance(x, str) and x.strip()]
        seen_ids: list[str] = []
        for x in item_ids:
            if x not in seen_ids:
                seen_ids.append(x)
        sent_raw = data.get("sent") if isinstance(data.get("sent"), dict) else {}
        sent = {a: str(sent_raw[a]) for a in AGENTS if isinstance(sent_raw.get(a), str)}
        return {"enabled": bool(data.get("enabled")), "item_ids": seen_ids, "sent": sent}

    def _room_dict(self, row) -> dict:
        d = dict(row)
        nm = self._parse_native_memory(d.pop("native_memory_json", "{}"))
        d["native_memory"] = {"enabled": nm["enabled"], "item_ids": nm["item_ids"]}
        return d

    @_locked
    def create_room(self, name: str, native_memory: dict | None = None) -> dict:
        nm = self._parse_native_memory(native_memory)
        cur = self.db.execute(
            "INSERT INTO rooms(name, created, native_memory_json) VALUES(?, ?, ?)",
            (name, time.time(), json.dumps(nm, ensure_ascii=False)),
        )
        self.db.commit()
        return self.get_room(cur.lastrowid)

    @_locked
    def get_room(self, room_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        return self._room_dict(row) if row else None

    @_locked
    def list_rooms(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT r.*, COALESCE(MAX(m.created), r.created) AS last_activity, COUNT(m.id) AS message_count "
            "FROM rooms r LEFT JOIN messages m ON m.room_id = r.id GROUP BY r.id ORDER BY r.id"
        ).fetchall()
        return [self._room_dict(r) for r in rows]

    @_locked
    def rename_room(self, room_id: int, name: str) -> dict | None:
        self.db.execute("UPDATE rooms SET name=? WHERE id=?", (name, room_id))
        self.db.commit()
        return self.get_room(room_id)

    @_locked
    def all_messages(self, room_id: int) -> list[dict]:
        rows = self.db.execute("SELECT * FROM messages WHERE room_id=? ORDER BY id", (room_id,)).fetchall()
        return [_msg(r) for r in rows]

    @_locked
    def search_messages(self, query: str, room_id: int | None = None, limit: int = 50) -> list[dict]:
        """在对话、跨端消息与模式卡片里做大小写不敏感的子串搜索（新的在前）。"""
        q = (query or "").strip()
        if not q:
            return []
        pat = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql = ("SELECT m.*, r.name AS room_name FROM messages m JOIN rooms r ON r.id = m.room_id "
               "WHERE m.kind IN ('chat','bus','mode') AND m.status='done' AND m.content LIKE ? ESCAPE '\\'")
        args: list = [pat]
        if room_id is not None:
            sql += " AND m.room_id=?"
            args.append(room_id)
        sql += " ORDER BY m.id DESC LIMIT ?"
        args.append(max(1, min(200, int(limit))))
        out = []
        for row in self.db.execute(sql, args).fetchall():
            d = _msg(row)
            d["room_name"] = row["room_name"]
            out.append(d)
        return out

    @_locked
    def get_room_native_memory(self, room_id: int) -> dict:
        row = self.db.execute("SELECT native_memory_json FROM rooms WHERE id=?", (room_id,)).fetchone()
        if not row:
            return {"enabled": False, "item_ids": [], "sent": {}}
        return self._parse_native_memory(row["native_memory_json"])

    @_locked
    def update_room_native_memory(self, room_id: int, *, enabled: bool | None = None,
                                  item_ids: list[str] | None = None,
                                  sent: dict[str, str] | None = None) -> dict:
        cur = self.get_room_native_memory(room_id)
        if enabled is not None:
            cur["enabled"] = bool(enabled)
        if item_ids is not None:
            dedup: list[str] = []
            for x in item_ids:
                if isinstance(x, str) and x.strip() and x not in dedup:
                    dedup.append(x)
            cur["item_ids"] = dedup
        if sent is not None:
            cur["sent"] = {a: str(sent[a]) for a in AGENTS if isinstance(sent.get(a), str)}
        self.db.execute(
            "UPDATE rooms SET native_memory_json=? WHERE id=?",
            (json.dumps(cur, ensure_ascii=False), room_id),
        )
        self.db.commit()
        return cur

    @_locked
    def delete_room(self, room_id: int) -> int:
        """删掉讨论室及其消息、各 AI 会话状态与写代码临时会话记录，返回删掉的消息数。"""
        n = self.db.execute("DELETE FROM messages WHERE room_id=?", (room_id,)).rowcount
        self.db.execute("DELETE FROM agent_state WHERE room_id=?", (room_id,))
        self.db.execute("DELETE FROM coding_sessions WHERE room_id=?", (room_id,))
        self.db.execute("DELETE FROM rooms WHERE id=?", (room_id,))
        self.db.commit()
        return n

    @_locked
    def export_room(self, room_id: int) -> dict:
        """讨论室的全部数据（删除前备份到回收站用）：{room, messages, agent_state:{agent: 状态}}。"""
        rows = self.db.execute("SELECT * FROM messages WHERE room_id=? ORDER BY id", (room_id,)).fetchall()
        states = self.db.execute("SELECT * FROM agent_state WHERE room_id=?", (room_id,)).fetchall()
        return {"room": self.get_room(room_id), "messages": [_msg(r) for r in rows],
                "agent_state": {r["agent"]: {k: r[k] for k in STATE_FIELDS} for r in states}}

    @_locked
    def import_room(self, data: dict, name: str) -> dict:
        """按 export_room 的格式新建讨论室（新 id），在一个事务里插入消息与各 AI 会话状态；
        last_seen 换算成新消息 id（指向同一条消息）。返回新讨论室。"""
        room = data.get("room") or {}
        created = room.get("created")
        created = float(created) if isinstance(created, (int, float)) else time.time()
        with self.db:  # 中途出错整体回滚，不留半个讨论室
            nm_json = json.dumps(self._parse_native_memory(room.get("native_memory")), ensure_ascii=False)
            rid = self.db.execute("INSERT INTO rooms(name, created, native_memory_json) VALUES(?, ?, ?)",
                                  (name, created, nm_json)).lastrowid
            id_map: list[tuple[int, int]] = []  # (旧 id, 新 id)，按旧 id 升序
            msgs = sorted(data.get("messages") or [], key=lambda m: int(m.get("id") or 0))
            for m in msgs:
                status = str(m.get("status") or "done")
                kind, content = str(m["kind"]), str(m["content"])
                if status == "streaming":  # 同 finish_stale_streaming：空的改成“回复中断”提示
                    status = "done"
                    if not content:
                        kind, content = "system", INTERRUPTED
                cur = self.db.execute(
                    "INSERT INTO messages(room_id, author, kind, content, created, status, meta)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (rid, str(m["author"]), kind, content,
                     float(m.get("created") or created), status,
                     json.dumps(m.get("meta") or {}, ensure_ascii=False)))
                id_map.append((int(m.get("id") or 0), cur.lastrowid))
            self._settle_mode_cards(rid)
            for agent, st in (data.get("agent_state") or {}).items():
                if agent not in AGENTS or not isinstance(st, dict):
                    continue
                old_seen = int(st.get("last_seen") or 0)
                seen = max((new for old, new in id_map if old <= old_seen), default=0)
                self.db.execute(
                    "INSERT OR REPLACE INTO agent_state(room_id, agent, session_id, last_seen, model, effort, mem_seen, usage_json)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (rid, agent, st.get("session_id"), seen, st.get("model"), st.get("effort"),
                     float(st.get("mem_seen") or 0), str(st.get("usage_json") or "{}")))
        return self.get_room(rid)

    @_locked
    def add_coding_session(self, room_id: int, task_id: str, agent: str, session_id: str) -> None:
        if not session_id:
            return
        self.db.execute(
            "INSERT OR IGNORE INTO coding_sessions(room_id, task_id, agent, session_id, created)"
            " VALUES(?,?,?,?,?)",
            (room_id, task_id, agent, session_id, time.time()),
        )
        self.db.commit()

    @_locked
    def list_coding_sessions(self, room_id: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT room_id, task_id, agent, session_id, created FROM coding_sessions WHERE room_id=? ORDER BY id",
            (room_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    @_locked
    def session_in_use(self, session_id: str) -> bool:
        """有讨论室的某个 AI（或写代码临时会话）正在用这个会话 ID。"""
        if self.db.execute("SELECT 1 FROM agent_state WHERE session_id=? LIMIT 1",
                           (session_id,)).fetchone() is not None:
            return True
        return self.db.execute("SELECT 1 FROM coding_sessions WHERE session_id=? LIMIT 1",
                               (session_id,)).fetchone() is not None

    @_locked
    def count_messages(self, room_id: int) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM messages WHERE room_id=?",
                                   (room_id,)).fetchone()[0])

    # 消息
    @_locked
    def add_message(self, room_id: int, author: str, kind: str, content: str,
                    status: str = "done", meta: dict | None = None) -> dict:
        now = time.time()
        meta = meta or {}
        cur = self.db.execute(
            "INSERT INTO messages(room_id, author, kind, content, created, status, meta)"
            " VALUES(?,?,?,?,?,?,?)",
            (room_id, author, kind, content, now, status, json.dumps(meta, ensure_ascii=False)),
        )
        self.db.commit()
        return {"id": cur.lastrowid, "room_id": room_id, "author": author, "kind": kind,
                "content": content, "created": now, "status": status, "meta": meta}

    @_locked
    def get_message(self, message_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        return _msg(row) if row else None

    @_locked
    def update_message(self, message_id: int, *, content: str | None = None, kind: str | None = None,
                       status: str | None = None, meta: dict | None = None) -> dict:
        """原位更新（只改给出的字段），返回更新后的消息。"""
        fields = {"content": content, "kind": kind, "status": status,
                  "meta": None if meta is None else json.dumps(meta, ensure_ascii=False)}
        sets = {k: v for k, v in fields.items() if v is not None}
        if sets:
            self.db.execute(
                f"UPDATE messages SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
                (*sets.values(), message_id))
            self.db.commit()
        return self.get_message(message_id)

    @_locked
    def first_streaming_id(self, room_id: int, exclude: int | None = None) -> int | None:
        """该讨论室最早一条还在回复中的消息 id（可排除自己的预留行）。"""
        row = self.db.execute(
            "SELECT MIN(id) FROM messages WHERE room_id=? AND status='streaming' AND id!=?",
            (room_id, exclude if exclude is not None else -1)).fetchone()
        return row[0]

    @_locked
    def finish_stale_streaming(self) -> int:
        """启动时收尾上次遗留的 streaming 行和运行中的写代码任务。"""
        cur = self.db.execute(
            "UPDATE messages SET kind='system', content=?, status='done'"
            " WHERE status='streaming' AND content=''", (INTERRUPTED,))
        n = cur.rowcount
        n += self.db.execute("UPDATE messages SET status='done' WHERE status='streaming'").rowcount
        now = time.time()
        self.db.execute(
            "UPDATE coding_candidates SET status='cancelled', updated=? WHERE status IN ('pending', 'running')",
            (now,))
        # 并行任务如果已有 ready 候选则转为待确认，其余运行中任务标为已中断
        for row in self.db.execute("SELECT id FROM coding_tasks WHERE status='running'").fetchall():
            has_ready = self.db.execute(
                "SELECT 1 FROM coding_candidates WHERE task_id=? AND status='ready' LIMIT 1",
                (row["id"],)).fetchone() is not None
            self.db.execute(
                "UPDATE coding_tasks SET status=?, error=COALESCE(error, ?), updated=? WHERE id=?",
                ("awaiting_review" if has_ready else "cancelled",
                 None if has_ready else "工作室上次退出时任务中断", now, row["id"]))
        self._settle_mode_cards()
        self.db.commit()
        return n

    def _settle_mode_cards(self, room_id: int | None = None) -> None:
        """收尾停在「即将开始 / 进行中」的模式切换卡片（崩溃、退出或从回收站恢复后）：
        写代码卡片对齐任务的真实状态，讨论卡片标为已停止。调用方负责提交事务。"""
        sql = ("SELECT id, meta FROM messages WHERE kind='mode' AND "
               "json_extract(meta, '$.mode.status') IN ('queued','pending','running','merging')")
        args: tuple = ()
        if room_id is not None:
            sql += " AND room_id=?"
            args = (room_id,)
        for row in self.db.execute(sql, args).fetchall():
            meta = json.loads(row["meta"] or "{}")
            mode = meta.get("mode") or {}
            status = "stopped"
            if mode.get("task_id"):
                t = self.db.execute("SELECT status FROM coding_tasks WHERE id=?", (mode["task_id"],)).fetchone()
                status = t["status"] if t else "cancelled"
                if status in ("queued", "pending", "running", "merging"):
                    continue
            meta["mode"] = {**mode, "status": status}
            self.db.execute("UPDATE messages SET meta=? WHERE id=?",
                            (json.dumps(meta, ensure_ascii=False), row["id"]))

    @_locked
    def find_mode_card(self, room_id: int, task_id: str) -> int | None:
        row = self.db.execute(
            "SELECT id FROM messages WHERE room_id=? AND kind='mode' AND json_extract(meta, '$.mode.task_id')=? "
            "ORDER BY id DESC LIMIT 1", (room_id, task_id)).fetchone()
        return row["id"] if row else None

    @_locked
    def messages(self, room_id: int, after: int = 0, limit: int = 1000, before: int = 0) -> list[dict]:
        lim = max(1, min(1000, int(limit or 1000)))
        if before > 0:
            rows = self.db.execute(
                "SELECT * FROM messages WHERE room_id=? AND id<? ORDER BY id DESC LIMIT ?",
                (room_id, before, lim),
            ).fetchall()
            return [_msg(r) for r in reversed(rows)]
        if after == 0 and lim < 1000:
            rows = self.db.execute(
                "SELECT * FROM messages WHERE room_id=? ORDER BY id DESC LIMIT ?",
                (room_id, lim),
            ).fetchall()
            return [_msg(r) for r in reversed(rows)]
        rows = self.db.execute(
            "SELECT * FROM messages WHERE room_id=? AND id>? ORDER BY id LIMIT ?",
            (room_id, after, lim),
        ).fetchall()
        return [_msg(r) for r in rows]

    @_locked
    def recent_chats(self, room_id: int, after: int, upto: int | None = None,
                     exclude_author: str | None = None, limit: int = 200) -> tuple[list[dict], int]:
        """after < id <= upto 的已完成聊天消息（kind='chat'、status='done'，可排除某作者）：
        返回 (最新 limit 条按 id 升序, 总条数)。"""
        where = "room_id=? AND kind='chat' AND status='done' AND id>? AND id<=? AND author!=?"
        args = (room_id, after, upto if upto is not None else 2**62, exclude_author or "")
        rows = self.db.execute(
            f"SELECT * FROM messages WHERE {where} ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        total = self.db.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", args).fetchone()[0]
        return [_msg(r) for r in reversed(rows)], int(total)

    @_locked
    def last_message_id(self, room_id: int) -> int:
        row = self.db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM messages WHERE room_id=?", (room_id,)
        ).fetchone()
        return int(row[0])

    # 各 AI 在各讨论室的会话状态
    @_locked
    def agent_state(self, room_id: int, agent: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM agent_state WHERE room_id=? AND agent=?", (room_id, agent)
        ).fetchone()
        if not row:
            return {"session_id": None, "last_seen": 0, "model": None,
                    "effort": None, "mem_seen": 0.0, "usage_json": "{}"}
        keys = set(row.keys())
        return {k: (row[k] if k in keys else "{}") for k in STATE_FIELDS}

    @_locked
    def update_agent_state(self, room_id: int, agent: str, **fields) -> None:
        state = self.agent_state(room_id, agent)
        state.update({k: v for k, v in fields.items() if k in STATE_FIELDS})
        self.db.execute(
            "INSERT OR REPLACE INTO agent_state(room_id, agent, session_id, last_seen, model, effort, mem_seen, usage_json)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (room_id, agent, state["session_id"], state["last_seen"], state["model"],
             state["effort"], state["mem_seen"], state.get("usage_json") or "{}"),
        )
        self.db.commit()

    # 设置
    @_locked
    def get_settings(self) -> dict:
        settings = default_settings()
        for row in self.db.execute("SELECT key, value FROM settings").fetchall():
            if row["key"] in settings:
                settings[row["key"]] = json.loads(row["value"])
        return settings

    @_locked
    def update_settings(self, patch: dict) -> dict:
        allowed = default_settings()
        for k, v in patch.items():
            if k in allowed:
                self.db.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
        self.db.commit()
        return self.get_settings()

    @_locked
    def close(self) -> None:
        try:
            self.db.close()
        except Exception:
            pass

    # 第二期：协作写代码任务与候选分支
    def _candidate_dict(self, row, include_diff: bool) -> dict:
        keys = set(row.keys())
        d = {
            "task_id": row["task_id"],
            "agent": row["agent"],
            "role": row["role"] or "coder",
            "branch": row["branch"],
            "worktree_path": row["worktree_path"],
            "head_sha": row["head_sha"] if "head_sha" in keys else None,
            "merge_base_head": row["merge_base_head"] if "merge_base_head" in keys else None,
            "status": row["status"],
            "summary": row["summary"],
            "files": json.loads(row["files_json"] or "[]"),
            "diff_stat": row["diff_stat"],
            "error": row["error"],
            "updated": row["updated"],
        }
        if include_diff:
            d["diff_text"] = row["diff_text"]
        return d

    @_locked
    def _task_dict(self, row, include_diff: bool = False) -> dict:
        order = {a: i for i, a in enumerate(AGENTS)}
        cands = self.db.execute(
            "SELECT * FROM coding_candidates WHERE task_id=?", (row["id"],)
        ).fetchall()
        keys = set(row.keys())
        agents = json.loads(row["agents"] or "[]")
        roles = json.loads(row["roles"] or "{}")
        agent_prompts = json.loads(row["agent_prompts"] or "{}") if "agent_prompts" in keys else {}
        permissions = json.loads(row["permissions"] or "{}") if "permissions" in keys else {}
        rank = {a: i for i, a in enumerate(agents)}
        items = [self._candidate_dict(c, include_diff) for c in cands]
        for it in items:
            it["agent_prompt"] = agent_prompts.get(it["agent"], "")
            it["permission"] = permissions.get(it["agent"])
        items.sort(key=lambda c: (rank.get(c["agent"], 99), order.get(c["agent"], 99)))
        return {
            "id": row["id"],
            "room_id": row["room_id"],
            "mode": row["mode"],
            "worktree_mode": row["worktree_mode"] if "worktree_mode" in keys else "direct",
            "prompt": row["prompt"],
            "agents": agents,
            "roles": roles,
            "agent_prompts": agent_prompts,
            "permissions": permissions,
            "rounds": row["rounds"],
            "status": row["status"],
            "base_ref": row["base_ref"],
            "base_branch": row["base_branch"],
            "summary": row["summary"],
            "error": row["error"],
            "created": row["created"],
            "updated": row["updated"],
            "candidates": items,
        }

    @_locked
    def create_coding_task(self, *, task_id: str, room_id: int, mode: str, prompt: str,
                           agents: list[str], roles: dict[str, str] | None = None,
                           agent_prompts: dict[str, str] | None = None,
                           permissions: dict[str, str] | None = None,
                           worktree_mode: str = "direct",
                           rounds: int = 2, base_ref: str | None = None,
                           base_branch: str | None = None) -> dict:
        now = time.time()
        self.db.execute(
            "INSERT INTO coding_tasks(id, room_id, mode, prompt, agents, roles, agent_prompts, permissions, worktree_mode, rounds, status, base_ref, base_branch, created, updated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, room_id, mode, prompt, json.dumps(agents, ensure_ascii=False),
             json.dumps(roles or {}, ensure_ascii=False),
             json.dumps(agent_prompts or {}, ensure_ascii=False),
             json.dumps(permissions or {}, ensure_ascii=False),
             worktree_mode,
             rounds, "running", base_ref, base_branch, now, now),
        )
        self.db.commit()
        return self.get_coding_task(task_id)

    @_locked
    def get_coding_task(self, task_id: str, include_diff: bool = True) -> dict | None:
        row = self.db.execute("SELECT * FROM coding_tasks WHERE id=?", (task_id,)).fetchone()
        return self._task_dict(row, include_diff=include_diff) if row else None

    @_locked
    def list_coding_tasks(self, room_id: int | None = None, limit: int = 50) -> list[dict]:
        if room_id is not None:
            rows = self.db.execute(
                "SELECT * FROM coding_tasks WHERE room_id=? ORDER BY created DESC LIMIT ?",
                (room_id, limit),
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM coding_tasks ORDER BY created DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._task_dict(r, include_diff=False) for r in rows]

    @_locked
    def update_coding_task(self, task_id: str, **fields) -> dict | None:
        allowed = ("status", "base_ref", "base_branch", "summary", "error")
        sets = {k: v for k, v in fields.items() if k in allowed}
        sets["updated"] = time.time()
        self.db.execute(
            f"UPDATE coding_tasks SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
            (*sets.values(), task_id),
        )
        self.db.commit()
        return self.get_coding_task(task_id, include_diff=False)

    @_locked
    def upsert_coding_candidate(self, task_id: str, agent: str, **fields) -> None:
        row = self.db.execute(
            "SELECT * FROM coding_candidates WHERE task_id=? AND agent=?", (task_id, agent)
        ).fetchone()
        now = time.time()
        cur = dict(row) if row else {
            "task_id": task_id, "agent": agent, "role": "coder", "branch": None, "worktree_path": None,
            "head_sha": None, "merge_base_head": None,
            "status": "pending", "summary": "", "files_json": "[]",
            "diff_stat": "", "diff_text": "", "error": None, "updated": now,
        }
        cur.setdefault("head_sha", None)
        cur.setdefault("merge_base_head", None)
        if "files" in fields:
            cur["files_json"] = json.dumps(fields.pop("files") or [], ensure_ascii=False)
        for k in ("role", "branch", "worktree_path", "head_sha", "merge_base_head",
                  "status", "summary", "diff_stat", "diff_text", "error"):
            if k in fields:
                cur[k] = fields[k]
        cur["updated"] = now
        self.db.execute(
            "INSERT OR REPLACE INTO coding_candidates"
            "(task_id, agent, role, branch, worktree_path, head_sha, merge_base_head, status, summary, files_json, diff_stat, diff_text, error, updated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, agent, cur["role"], cur["branch"], cur["worktree_path"], cur["head_sha"], cur["merge_base_head"],
             cur["status"], cur["summary"], cur["files_json"], cur["diff_stat"], cur["diff_text"], cur["error"], cur["updated"]),
        )
        self.db.commit()

    @_locked
    def delete_room_coding_tasks(self, room_id: int) -> None:
        ids = [r["id"] for r in self.db.execute("SELECT id FROM coding_tasks WHERE room_id=?", (room_id,)).fetchall()]
        for tid in ids:
            self.db.execute("DELETE FROM coding_candidates WHERE task_id=?", (tid,))
        self.db.execute("DELETE FROM coding_tasks WHERE room_id=?", (room_id,))
        self.db.commit()
