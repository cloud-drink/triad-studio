from studio.store import Store


def test_rooms_and_messages(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("架构设计")
    assert s.get_room(r["id"])["name"] == "架构设计"
    assert [x["name"] for x in s.list_rooms()] == ["架构设计"]
    m1 = s.add_message(r["id"], "user", "chat", "你好")
    m2 = s.add_message(r["id"], "claude", "chat", "嗨")
    assert s.last_message_id(r["id"]) == m2["id"]
    assert [m["content"] for m in s.messages(r["id"], after=m1["id"])] == ["嗨"]


def test_agent_state_defaults_and_update(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("x")
    st = s.agent_state(r["id"], "codex")
    assert st == {"session_id": None, "last_seen": 0, "model": None, "effort": None, "mem_seen": 0.0, "usage_json": "{}"}
    s.update_agent_state(r["id"], "codex", session_id="t1", last_seen=5)
    s.update_agent_state(r["id"], "codex", model="gpt-6.2-sol")
    st = s.agent_state(r["id"], "codex")
    assert st["session_id"] == "t1" and st["last_seen"] == 5 and st["model"] == "gpt-6.2-sol"


def test_settings_merge_defaults(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    assert s.get_settings()["discussion_rounds"] == 3
    s.update_settings({"discussion_rounds": 5, "unknown_key": 1})
    got = s.get_settings()
    assert got["discussion_rounds"] == 5 and "unknown_key" not in got
    assert Store(tmp_path / "db.sqlite").get_settings()["discussion_rounds"] == 5


def test_add_and_update_message_status_meta(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("x")
    m = s.add_message(r["id"], "user", "chat", "你好")
    assert m["status"] == "done" and m["meta"] == {}
    slot = s.add_message(r["id"], "codex", "chat", "", status="streaming")
    assert slot["status"] == "streaming"
    assert s.first_streaming_id(r["id"]) == slot["id"]
    assert [x["id"] for x in s.recent_chats(r["id"], 0)[0]] == [m["id"]]  # 不含 streaming 行
    got = s.update_message(slot["id"], content="答", status="done", meta={"error": "e"})
    assert got["content"] == "答" and got["status"] == "done" and got["meta"] == {"error": "e"}
    assert got["kind"] == "chat" and got["author"] == "codex"
    assert s.update_message(slot["id"], kind="system")["content"] == "答"  # 没给的字段不变
    assert s.first_streaming_id(r["id"]) is None
    stored = s.messages(r["id"])[-1]
    assert stored["meta"] == {"error": "e"} and stored["kind"] == "system"


def test_first_streaming_id_can_exclude_own_row(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("x")
    a = s.add_message(r["id"], "claude", "chat", "", status="streaming")
    b = s.add_message(r["id"], "codex", "chat", "", status="streaming")
    assert s.first_streaming_id(r["id"]) == a["id"]
    assert s.first_streaming_id(r["id"], exclude=a["id"]) == b["id"]


def test_migrates_old_db_without_status(tmp_path):
    import sqlite3
    path = tmp_path / "db.sqlite"
    db = sqlite3.connect(str(path))
    db.executescript("""
    CREATE TABLE rooms(id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
    CREATE TABLE messages(
      id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, author TEXT NOT NULL,
      kind TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL);
    INSERT INTO rooms(name, created) VALUES('旧', 0);
    INSERT INTO messages(room_id, author, kind, content, created) VALUES(1, 'user', 'chat', '旧消息', 0);
    """)
    db.commit()
    db.close()
    s = Store(path)
    m = s.messages(1)[0]
    assert m["content"] == "旧消息" and m["status"] == "done" and m["meta"] == {}
    assert s.recent_chats(1, 0)[1] == 1
    Store(path)  # 再次打开不重复迁移


def test_finish_stale_streaming(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("x")
    a = s.add_message(r["id"], "claude", "chat", "", status="streaming")
    b = s.add_message(r["id"], "codex", "chat", "半截", status="streaming")
    s.add_message(r["id"], "user", "chat", "完成的")
    assert s.finish_stale_streaming() == 2
    rows = {m["id"]: m for m in s.messages(r["id"])}
    assert rows[a["id"]]["kind"] == "system" and rows[a["id"]]["content"] == "（回复中断）"
    assert rows[b["id"]]["kind"] == "chat" and rows[b["id"]]["content"] == "半截"
    assert all(m["status"] == "done" for m in rows.values())
    assert s.finish_stale_streaming() == 0


def test_ids_not_reused_after_delete(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    s.create_room("a")
    b = s.create_room("b")
    m = s.add_message(b["id"], "user", "chat", "x")
    s.delete_room(b["id"])
    c = s.create_room("c")
    assert c["id"] > b["id"]
    assert s.add_message(c["id"], "user", "chat", "y")["id"] > m["id"]


def test_migrates_old_tables_to_autoincrement(tmp_path):
    import sqlite3
    path = tmp_path / "db.sqlite"
    db = sqlite3.connect(str(path))
    db.executescript("""
    CREATE TABLE rooms(id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
    CREATE TABLE messages(
      id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, author TEXT NOT NULL,
      kind TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL,
      status TEXT NOT NULL DEFAULT 'done', meta TEXT NOT NULL DEFAULT '{}');
    INSERT INTO rooms(id, name, created) VALUES(1, '一', 1.5), (3, '三', 2.5);
    INSERT INTO messages(id, room_id, author, kind, content, created, status, meta)
      VALUES(1, 1, 'user', 'chat', '甲', 0, 'done', '{"a":1}'), (7, 3, 'claude', 'chat', '乙', 0, 'done', '{}');
    """)
    db.commit()
    db.close()
    s = Store(path)
    assert [(r["id"], r["name"], r["created"]) for r in s.list_rooms()] == [(1, "一", 1.5), (3, "三", 2.5)]
    assert s.messages(1)[0]["meta"] == {"a": 1} and s.messages(3)[0]["content"] == "乙"
    sql = " ".join(r[0] for r in s.db.execute("SELECT sql FROM sqlite_master WHERE name IN ('rooms','messages')"))
    assert sql.count("AUTOINCREMENT") == 2
    s.delete_room(3)
    assert s.create_room("新")["id"] == 4
    assert s.add_message(1, "user", "chat", "丙")["id"] == 8
    assert s.db.execute("SELECT name FROM sqlite_master WHERE name='idx_messages_room'").fetchone()
    Store(path)  # 再次打开不重复迁移
    assert Store(path).get_room(1)["name"] == "一"
