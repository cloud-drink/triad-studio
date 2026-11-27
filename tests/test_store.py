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
    assert st == {"session_id": None, "last_seen": 0, "model": None, "effort": None, "mem_seen": 0.0}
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
