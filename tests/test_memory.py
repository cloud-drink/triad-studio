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
    _, ops = parse_tags('<memory type="user">B</memory>')
    mid = ms.apply("antigravity", ops, "r")[0]["id"]
    _, ops = parse_tags(f'<memory id="{mid}">B2</memory>')
    up = ms.apply("antigravity", ops, "r")[0]
    assert up["action"] == "update" and up["content"] == "B2" and up["old"] == "B"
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


def test_path_traversal_ids_rejected(tmp_path):
    ms = MemoryStore(tmp_path)
    victim = ms.add("codex", "user", "原文", "r")
    evil = f"../codex/{victim['id']}"
    assert ms.get("claude", evil) is None
    assert ms.update("claude", evil, "篡改") is None
    assert ms.delete("claude", evil) is False
    assert ms.restore("claude", evil) is False
    assert ms.get("codex", victim["id"])["content"] == "原文"
    outside = tmp_path / "doc.md"
    outside.write_text("keep", encoding="utf-8")
    assert ms.update("claude", "../../doc", "x") is None
    assert ms.delete("claude", "../doc") is False
    assert outside.read_text() == "keep"
    assert ms.get("nobody", victim["id"]) is None
    assert ms.update("nobody", victim["id"], "x") is None
    assert ms.delete("nobody", victim["id"]) is False
    assert ms.restore("nobody", victim["id"]) is False


def test_header_injection_room_name(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("claude", "project", "正文", "room\ntype: reference\n---\nevil")
    got = ms.list("claude")[0]
    assert got["room"] == "room\ntype: reference\n---\nevil"
    assert got["type"] == "project" and got["content"] == "正文"
    assert isinstance(got["created"], float) and isinstance(got["updated"], float)
    assert ms.get("claude", m["id"])["id"] == m["id"]


def test_malformed_files_skipped(tmp_path):
    ms = MemoryStore(tmp_path)
    ms.add("claude", "user", "好的", "r")
    (tmp_path / "claude" / "notes.md").write_text("手写笔记，没有头部", encoding="utf-8")
    (tmp_path / ".trash" / "junk.md").write_text("---\nbad", encoding="utf-8")
    assert len(ms.list("claude")) == 1
    assert ms.trash_list() == []
    assert "好的" in ms.index_text()
    assert len(ms.changes_since(0)) == 1


def test_trash_age_counts_from_deletion(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("claude", "user", "旧", "r")
    p = tmp_path / "claude" / f"{m['id']}.md"
    old = time.time() - 40 * 86400
    os.utime(p, (old, old))
    ms.delete("claude", m["id"])
    ms.purge_trash()
    assert len(ms.trash_list()) == 1


def test_parse_tags_ignores_code_fences():
    text = '语法如下：\n```\n<memory type="user">示例</memory>\n```\n<memory type="user">真的</memory>'
    clean, ops = parse_tags(text)
    assert [o.content for o in ops] == ["真的"]
    assert '<memory type="user">示例</memory>' in clean


def test_bad_header_types_skipped(tmp_path):
    ms = MemoryStore(tmp_path)
    (tmp_path / "codex" / "20260101-abcdef.md").write_text('---\n{"id": "20260101-abcdef", "created": [1]}\n---\nx\n')
    (tmp_path / "codex" / "20260101-abcde0.md").write_text('---\n["x"]\n---\nx\n')
    assert ms.list("codex") == []


def test_missing_type_defaults_to_project(tmp_path):
    ms = MemoryStore(tmp_path)
    (tmp_path / "codex" / "20260101-abcdef.md").write_text('---\n{"id": "20260101-abcdef", "created": 1}\n---\nx\n')
    assert ms.list("codex")[0]["type"] == "project"
    assert "(project)" in ms.index_text()


def test_add_unknown_agent_raises(tmp_path):
    import pytest

    ms = MemoryStore(tmp_path)
    with pytest.raises(ValueError):
        ms.add("nobody", "user", "x", "r")
