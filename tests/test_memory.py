import os
import time

from studio.memory import MemoryStore, parse_tags


def test_parse_tags_add_update_delete():
    text = ('好的。<memory type="feedback">用户偏好 FastAPI</memory>\n'
            '<memory id="m1">改后的内容</memory><memory id="m2" action="delete"></memory>')
    clean, ops = parse_tags(text)
    assert clean == "好的。"
    assert [(o.action, o.type, o.id, o.content) for o in ops] == [
        ("add", "feedback", None, "用户偏好 FastAPI"),
        ("update", None, "m1", "改后的内容"),
        ("delete", None, "m2", ""),
    ]


def test_parse_tags_bad_type_defaults_to_project():
    _, ops = parse_tags('<memory type="xx">a</memory>')
    assert ops[0].type == "project"


def test_add_list_index(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("codex", "user", "用户喜欢简洁回答", "架构设计")
    assert ms.list("codex")[0]["content"] == "用户喜欢简洁回答"
    assert ms.list("codex")[0]["room"] == "架构设计"
    idx = ms.index_text()
    assert f"[Codex] {m['id']} (user) 用户喜欢简洁回答" in idx
    assert (tmp_path / "codex" / "MEMORY.md").read_text().count(m["id"]) == 1


def test_update_delete_restore(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("claude", "project", "旧", "r")
    assert ms.update("claude", m["id"], "新")["content"] == "新"
    assert ms.update("codex", m["id"], "越权") is None  # 不能改别人的
    assert ms.delete("claude", m["id"]) is True
    assert ms.list("claude") == []
    assert ms.trash_list()[0]["id"] == m["id"]
    assert ms.restore("claude", m["id"]) is True
    assert ms.list("claude")[0]["content"] == "新"


def test_apply_ops(tmp_path):
    ms = MemoryStore(tmp_path)
    _, ops = parse_tags('<memory type="user">A</memory>')
    res = ms.apply("antigravity", ops, "r")
    assert res[0]["action"] == "add" and res[0]["agent"] == "antigravity"
    _, ops = parse_tags(f'<memory id="{res[0]["id"]}" action="delete"></memory>')
    assert ms.apply("antigravity", ops, "r")[0]["action"] == "delete"
    _, ops = parse_tags('<memory id="nope">x</memory>')
    assert ms.apply("antigravity", ops, "r") == []


def test_changes_since_and_purge(tmp_path):
    ms = MemoryStore(tmp_path)
    t0 = time.time()
    ms.add("claude", "user", "新记忆", "r")
    assert [m["content"] for m in ms.changes_since(t0 - 1)] == ["新记忆"]
    assert ms.changes_since(time.time() + 1) == []
    m = ms.add("claude", "user", "将过期", "r")
    ms.delete("claude", m["id"])
    old = time.time() - 40 * 86400
    for f in (tmp_path / ".trash").iterdir():
        os.utime(f, (old, old))
    ms.purge_trash(30)
    assert ms.trash_list() == []
