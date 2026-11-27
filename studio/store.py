from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .config import default_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, author TEXT NOT NULL,
  kind TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
CREATE TABLE IF NOT EXISTS agent_state(
  room_id INTEGER NOT NULL, agent TEXT NOT NULL, session_id TEXT,
  last_seen INTEGER NOT NULL DEFAULT 0, model TEXT, effort TEXT,
  mem_seen REAL NOT NULL DEFAULT 0, PRIMARY KEY(room_id, agent));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

STATE_FIELDS = ("session_id", "last_seen", "model", "effort", "mem_seen")


class Store:
    """所有方法都在事件循环线程里同步调用；SQLite 操作很快，不另开线程。"""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    # 讨论室
    def create_room(self, name: str) -> dict:
        cur = self.db.execute(
            "INSERT INTO rooms(name, created) VALUES(?, ?)", (name, time.time())
        )
        self.db.commit()
        return self.get_room(cur.lastrowid)

    def get_room(self, room_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        return dict(row) if row else None

    def list_rooms(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM rooms ORDER BY id")]

    # 消息
    def add_message(self, room_id: int, author: str, kind: str, content: str) -> dict:
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO messages(room_id, author, kind, content, created) VALUES(?,?,?,?,?)",
            (room_id, author, kind, content, now),
        )
        self.db.commit()
        return {"id": cur.lastrowid, "room_id": room_id, "author": author,
                "kind": kind, "content": content, "created": now}

    def messages(self, room_id: int, after: int = 0, limit: int = 1000) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM messages WHERE room_id=? AND id>? ORDER BY id LIMIT ?",
            (room_id, after, limit),
        )
        return [dict(r) for r in rows]

    def recent_chats(self, room_id: int, after: int, upto: int | None = None,
                     exclude_author: str | None = None, limit: int = 200) -> tuple[list[dict], int]:
        """after < id <= upto 的聊天消息（kind='chat'，可排除某作者）：返回 (最新 limit 条按 id 升序, 总条数)。"""
        where = "room_id=? AND kind='chat' AND id>? AND id<=? AND author!=?"
        args = (room_id, after, upto if upto is not None else 2**62, exclude_author or "")
        rows = self.db.execute(
            f"SELECT * FROM messages WHERE {where} ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        total = self.db.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", args).fetchone()[0]
        return [dict(r) for r in reversed(rows)], int(total)

    def last_message_id(self, room_id: int) -> int:
        row = self.db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM messages WHERE room_id=?", (room_id,)
        ).fetchone()
        return int(row[0])

    # 各 AI 在各讨论室的会话状态
    def agent_state(self, room_id: int, agent: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM agent_state WHERE room_id=? AND agent=?", (room_id, agent)
        ).fetchone()
        if not row:
            return {"session_id": None, "last_seen": 0, "model": None,
                    "effort": None, "mem_seen": 0.0}
        return {k: row[k] for k in STATE_FIELDS}

    def update_agent_state(self, room_id: int, agent: str, **fields) -> None:
        state = self.agent_state(room_id, agent)
        state.update({k: v for k, v in fields.items() if k in STATE_FIELDS})
        self.db.execute(
            "INSERT OR REPLACE INTO agent_state(room_id, agent, session_id, last_seen, model, effort, mem_seen)"
            " VALUES(?,?,?,?,?,?,?)",
            (room_id, agent, state["session_id"], state["last_seen"], state["model"],
             state["effort"], state["mem_seen"]),
        )
        self.db.commit()

    # 设置
    def get_settings(self) -> dict:
        settings = default_settings()
        for row in self.db.execute("SELECT key, value FROM settings"):
            if row["key"] in settings:
                settings[row["key"]] = json.loads(row["value"])
        return settings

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
