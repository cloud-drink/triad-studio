"""回收站：讨论室回收项的列出 / 恢复 / 彻底删除，结论的删除 / 恢复 / 彻底删除。"""
import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import records, trash
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory
from tests.test_room_delete import (AGY_SID, CLAUDE_SID, CODEX_SID, HDR, TEST_HOSTS, Archiver,
                                    env, make, seed_records, setup_room)  # noqa: F401  (env 是 fixture)


def delete(st, rid):
    return asyncio.run(st.delete_room(rid))


def trash_id(res):
    return Path(res["trash"]).name


def room_names(st):
    return [r["name"] for r in st.store.list_rooms()]


# 删除时备份工作室消息
def test_delete_writes_messages_backup(env):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    st.store.update_agent_state(rid, "claude", last_seen=2, model="m-x", effort="high")
    res = delete(st, rid)
    d = Path(res["trash"])
    data = json.loads((d / "messages.json").read_text(encoding="utf-8"))
    assert data["room"]["name"] == "架构" and data["room"]["id"] == rid
    assert [m["content"] for m in data["messages"]] == ["hi", "hello"]
    assert data["agent_state"]["claude"]["session_id"] == CLAUDE_SID
    assert data["agent_state"]["claude"]["model"] == "m-x"
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sessions"] == {"claude": CLAUDE_SID, "codex": CODEX_SID, "antigravity": AGY_SID}


def test_permanent_delete_writes_no_backup(env):
    home, ws = env
    st = make(ws, home)
    rid = setup_room(st)
    asyncio.run(st.delete_room(rid, permanent=True))
    assert not (home / "trash").exists()


# 列出
def test_list_only_current_workspace_and_skips_broken(env, tmp_path):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    st.memory.add("claude", "project", "本室的", "架构", room_id=rid)
    res = delete(st, rid)
    root = home / "trash"
    other = root / "20260101-000000-别处-1"
    other.mkdir()
    (other / "manifest.json").write_text(json.dumps({"room": {"id": 1, "name": "别处"},
                                                     "workspace": str(tmp_path / "别的工作区")}))
    broken = root / "20260101-000000-坏的-2"
    broken.mkdir()
    (broken / "manifest.json").write_text("{坏")
    (root / "stray.txt").write_text("不是文件夹")
    items = st.list_trash()
    assert [i["id"] for i in items] == [trash_id(res)]
    it = items[0]
    assert it["room_name"] == "架构" and it["messages"] == 2 and it["memories"] == 1
    assert it["messages_backed_up"] is True and it["deleted_at"] > 0
    assert it["agents"] == {"claude": "moved", "codex": "archived", "antigravity": "moved"}


def test_list_empty_without_trash_root(env):
    home, ws = env
    assert make(ws, home).list_trash() == []


# 恢复
def test_restore_brings_everything_back(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    st.store.add_message(rid, "codex", "chat", "第三条")
    st.store.update_agent_state(rid, "claude", last_seen=st.store.last_message_id(rid) - 1)
    mine = st.memory.add("claude", "project", "本室的", "架构", room_id=rid)
    old_ids = [m["id"] for m in st.store.messages(rid)]
    res = delete(st, rid)
    tid = trash_id(res)

    out = asyncio.run(st.restore_room(tid))

    room = out["room"]
    assert room["name"] == "架构" and room["id"] != rid
    assert out["files"]["conflicts"] == [] and out["files"]["errors"] == []
    assert len(out["files"]["restored"]) == 5
    assert (proj / f"{CLAUDE_SID}.jsonl").read_text() == "claude 记录"
    assert (proj / CLAUDE_SID / "sub.txt").exists()
    assert (agy / "conversations" / f"{AGY_SID}.db").exists() and (agy / "brain" / AGY_SID).is_dir()
    assert out["codex"]["status"] == "unarchived" and arch.calls[-1] == ("unarchive", CODEX_SID)
    msgs = st.store.messages(room["id"])
    assert [m["content"] for m in msgs] == ["hi", "hello", "第三条"]
    assert min(m["id"] for m in msgs) > max(old_ids)  # 新 id，不复用
    assert out["messages"] == 3 and out["messages_backed_up"] is True
    claude = st.store.agent_state(room["id"], "claude")
    assert claude["session_id"] == CLAUDE_SID
    assert claude["last_seen"] == msgs[1]["id"]  # 指向新 id 里的同一条
    assert st.store.agent_state(room["id"], "codex")["session_id"] == CODEX_SID
    assert out["memories_restored"] == 1
    m = st.memory.get("claude", mine["id"])
    assert m and m["room_id"] == room["id"]
    assert out["trash_kept"] is False and not (home / "trash" / tid).exists()
    assert st.list_trash() == []
    # 能接着聊：用的还是原来的会话
    asyncio.run(st.room(room["id"]).handle_user("@claude 继续"))
    assert st.store.agent_state(room["id"], "claude")["session_id"] == CLAUDE_SID


def test_restore_renames_on_duplicate_room_name(env):
    home, ws = env
    st = make(ws, home)
    rid = setup_room(st)
    res = delete(st, rid)
    st.store.create_room("架构")
    out = asyncio.run(st.restore_room(trash_id(res)))
    assert out["room"]["name"] == "架构（恢复）"


def test_restore_conflict_keeps_existing_and_retry_does_not_duplicate(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    res = delete(st, rid)
    tid = trash_id(res)
    (proj / f"{CLAUDE_SID}.jsonl").write_text("用户用 CLI 又开了同 ID 会话")

    out = asyncio.run(st.restore_room(tid))

    assert (proj / f"{CLAUDE_SID}.jsonl").read_text() == "用户用 CLI 又开了同 ID 会话"
    assert [c["path"] for c in out["files"]["conflicts"]] == [str(proj / f"{CLAUDE_SID}.jsonl")]
    assert (proj / CLAUDE_SID / "sub.txt").exists()  # 其余照常恢复
    assert (agy / "conversations" / f"{AGY_SID}.db").exists()
    assert out["trash_kept"] is True and (home / "trash" / tid).is_dir()
    new_id = out["room"]["id"]
    items = st.list_trash()
    assert items[0]["restored_room"] == new_id

    again = asyncio.run(st.restore_room(tid))
    assert again["room"]["id"] == new_id and len(st.store.list_rooms()) == 1
    assert len(st.store.messages(new_id)) == 2  # 不重复插入
    assert again["files"]["conflicts"] and again["files"]["errors"] == []

    (proj / f"{CLAUDE_SID}.jsonl").unlink()
    final = asyncio.run(st.restore_room(tid))
    assert final["files"]["conflicts"] == [] and final["trash_kept"] is False
    assert (proj / f"{CLAUDE_SID}.jsonl").read_text() == "claude 记录"
    assert not (home / "trash" / tid).exists() and len(st.store.list_rooms()) == 1


def test_restore_codex_failure_keeps_trash_and_retries(env):
    home, ws = env
    proj, _ = seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    res = delete(st, rid)
    tid = trash_id(res)
    arch.fail = "codex 连不上"
    out = asyncio.run(st.restore_room(tid))
    assert out["codex"] == {"status": "error", "detail": "codex 连不上"}
    assert (proj / f"{CLAUDE_SID}.jsonl").exists()  # 已完成的部分保留
    assert out["room"] and out["trash_kept"] is True
    arch.fail = None
    again = asyncio.run(st.restore_room(tid))
    assert again["codex"]["status"] == "unarchived" and again["trash_kept"] is False
    assert again["room"]["id"] == out["room"]["id"] and len(st.store.list_rooms()) == 1
    assert arch.calls.count(("unarchive", CODEX_SID)) == 2


def test_restore_codex_not_called_when_not_archived(env):
    home, ws = env
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = st.store.create_room("空")["id"]
    res = delete(st, rid)
    out = asyncio.run(st.restore_room(trash_id(res)))
    assert out["codex"]["status"] == "none" and arch.calls == []
    assert out["room"]["name"] == "空" and out["trash_kept"] is False


def test_restore_memory_already_purged_is_reported(env):
    home, ws = env
    st = make(ws, home)
    rid = setup_room(st)
    a = st.memory.add("claude", "project", "一", "架构", room_id=rid)
    st.memory.add("codex", "project", "二", "架构", room_id=rid)
    res = delete(st, rid)
    (st.memory.trash / f"claude__{a['id']}.md").unlink()  # 过期被清掉了
    out = asyncio.run(st.restore_room(trash_id(res)))
    assert out["memories_restored"] == 1 and out["memories_missing"] == 1


def write_legacy_entry(home, ws, tmp_path):
    """第一版删除留下的回收项：只有 manifest.json，没有 messages.json，也没有 sessions。"""
    proj, agy = seed_records(home, ws)
    root = home / "trash"
    d = root / f"20261127-041750-{ws.name}-1"
    moved = []
    for agent, src in (("claude", proj / f"{CLAUDE_SID}.jsonl"),
                       ("antigravity", agy / "conversations" / f"{AGY_SID}.db"),
                       ("antigravity", agy / "annotations" / f"{AGY_SID}.pbtxt")):
        dest = records.move_into(src, agent, d / agent)
        moved.append({"agent": agent, "from": str(src), "to": str(dest)})
    manifest = {
        "room": {"id": 1, "name": "手动验证", "created": 1795776581.7},
        "workspace": str(ws), "deleted_at": 1795781874.1, "messages": 13,
        "agents": {"claude": {"status": "moved", "detail": [m["to"] for m in moved[:1]]},
                   "codex": {"status": "archived", "detail": CODEX_SID},
                   "antigravity": {"status": "moved", "detail": [m["to"] for m in moved[1:]]}},
        "moved": moved, "memories": [], "kept_memories": 0, "ambiguous_memories": 0,
        "conclusions": [], "howto": "旧说明"}
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return d, proj, agy


def test_legacy_entry_without_messages_backup(env, tmp_path):
    home, ws = env
    d, proj, agy = write_legacy_entry(home, ws, tmp_path)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    items = st.list_trash()
    assert len(items) == 1 and items[0]["messages_backed_up"] is False
    assert items[0]["room_name"] == "手动验证" and items[0]["messages"] == 13

    out = asyncio.run(st.restore_room(d.name))

    assert out["room"]["name"] == "手动验证" and out["messages"] == 0
    assert out["messages_backed_up"] is False and "工作室消息未备份" in " ".join(out["notes"])
    assert st.store.messages(out["room"]["id"]) == []
    assert (proj / f"{CLAUDE_SID}.jsonl").exists() and (agy / "conversations" / f"{AGY_SID}.db").exists()
    assert arch.calls == [("unarchive", CODEX_SID)] and out["codex"]["status"] == "unarchived"
    # 会话 ID 从记录文件名推出来，恢复后能接着聊
    assert st.store.agent_state(out["room"]["id"], "claude")["session_id"] == CLAUDE_SID
    assert st.store.agent_state(out["room"]["id"], "antigravity")["session_id"] == AGY_SID
    assert st.store.agent_state(out["room"]["id"], "codex")["session_id"] == CODEX_SID
    assert out["trash_kept"] is False and not d.exists()


def test_tampered_manifest_paths_are_refused(env, tmp_path):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    res = delete(st, rid)
    d = Path(res["trash"])
    outside = tmp_path / "外面"
    outside.mkdir()
    (outside / "victim.txt").write_text("不能动")
    (outside / "bait.txt").write_text("诱饵")
    m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    m["moved"] += [
        {"agent": "claude", "from": str(outside / "x.jsonl"), "to": str(outside / "bait.txt")},
        {"agent": "claude", "from": str(outside / "victim2.txt"), "to": m["moved"][0]["to"]},
        {"agent": "claude", "from": str(records.claude_projects_root() / "../../escape.jsonl"),
         "to": str(d / "nothing")},
        {"agent": "codex", "from": "x", "to": "y"},
        "不是对象",
    ]
    (d / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    out = asyncio.run(st.restore_room(d.name))
    assert len(out["files"]["errors"]) == 5
    assert (outside / "bait.txt").read_text() == "诱饵" and not (outside / "x.jsonl").exists()
    assert not (outside / "victim2.txt").exists()
    assert len(out["files"]["restored"]) == 5 and out["trash_kept"] is True


def test_corrupt_manifest_or_messages_refused(env):
    home, ws = env
    st = make(ws, home)
    rid = setup_room(st)
    res = delete(st, rid)
    d = Path(res["trash"])
    (d / "messages.json").write_text("坏的")
    with pytest.raises(trash.TrashError):
        asyncio.run(st.restore_room(d.name))
    assert st.store.list_rooms() == []
    (d / "manifest.json").write_text("[1, 2]")
    with pytest.raises(trash.TrashError):
        asyncio.run(st.restore_room(d.name))
    with pytest.raises(trash.TrashError):
        asyncio.run(st.purge_room_trash(d.name))
    assert d.is_dir()


@pytest.mark.parametrize("bad", ["..", ".", "", "a/b", "../trash", ".hidden", "x\x00y", "不存在"])
def test_bad_trash_ids_rejected(env, bad):
    home, ws = env
    st = make(ws, home)
    (home / "trash").mkdir()
    with pytest.raises(KeyError):
        asyncio.run(st.restore_room(bad))
    with pytest.raises(KeyError):
        asyncio.run(st.purge_room_trash(bad))
    assert (home / "trash").is_dir()


def test_symlinked_trash_item_rejected(env, tmp_path):
    home, ws = env
    st = make(ws, home)
    target = tmp_path / "别处"
    target.mkdir()
    (target / "manifest.json").write_text(json.dumps({"workspace": str(ws), "room": {"name": "x"}}))
    (home / "trash").mkdir()
    os.symlink(target, home / "trash" / "link")
    assert st.list_trash() == []
    with pytest.raises(KeyError):
        asyncio.run(st.purge_room_trash("link"))
    assert (target / "manifest.json").exists()


def test_other_workspace_entry_not_restorable(env, tmp_path):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    tid = trash_id(delete(st, rid))
    ws2 = tmp_path / "另一个工作区"
    ws2.mkdir()
    st2 = make(ws2, home)
    assert st2.list_trash() == []
    with pytest.raises(KeyError):
        asyncio.run(st2.restore_room(tid))
    with pytest.raises(KeyError):
        asyncio.run(st2.purge_room_trash(tid))
    assert (home / "trash" / tid).is_dir()


async def test_concurrent_restore_rejected(env):
    home, ws = env
    gate = asyncio.Event()

    class Slow(Archiver):
        async def __call__(self, op, thread_id):
            self.calls.append((op, thread_id))
            if op == "unarchive":
                await gate.wait()

    st = make(ws, home, archiver=Slow())
    rid = setup_room(st)
    res = await st.delete_room(rid)
    tid = trash_id(res)
    first = asyncio.create_task(st.restore_room(tid))
    await asyncio.sleep(0.05)
    with pytest.raises(trash.TrashBusy):
        await st.restore_room(tid)
    with pytest.raises(trash.TrashBusy):
        await st.purge_room_trash(tid)
    gate.set()
    out = await first
    assert out["trash_kept"] is False and len(st.store.list_rooms()) == 1


# 彻底删除回收项
def test_purge_removes_folder_and_deletes_codex(env):
    home, ws = env
    seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    tid = trash_id(delete(st, rid))
    out = asyncio.run(st.purge_room_trash(tid))
    assert out["purged"] is True and out["codex"]["status"] == "deleted"
    assert arch.calls[-1] == ("delete", CODEX_SID)
    assert not (home / "trash" / tid).exists() and st.list_trash() == []


def test_purge_codex_failure_still_removes_files(env):
    home, ws = env
    seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    tid = trash_id(delete(st, rid))
    arch.fail = "codex 出错"
    out = asyncio.run(st.purge_room_trash(tid))
    assert out["purged"] is True and out["codex"] == {"status": "error", "detail": "codex 出错"}
    assert not (home / "trash" / tid).exists()


def test_purge_after_partial_restore_keeps_restored_codex(env):
    home, ws = env
    proj, _ = seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    tid = trash_id(delete(st, rid))
    (proj / f"{CLAUDE_SID}.jsonl").write_text("冲突")
    assert asyncio.run(st.restore_room(tid))["trash_kept"] is True
    out = asyncio.run(st.purge_room_trash(tid))
    assert out["codex"]["status"] == "none" and ("delete", CODEX_SID) not in arch.calls
    assert not (home / "trash" / tid).exists() and len(st.store.list_rooms()) == 1


# 结论
def write_conclusion(st, name, text="# 问题\n\n结论"):
    p = st.paths.conclusions / name
    p.write_text(text, encoding="utf-8")
    return p


def test_conclusion_delete_restore_purge(env):
    home, ws = env
    st = make(ws, home)
    folder = st.paths.conclusions
    write_conclusion(st, "架构-1.md", "<!-- studio:room_id=7 -->\n# 怎么拆\n\n两层")
    assert trash.delete_conclusion(folder, "架构-1.md") == {"name": "架构-1.md", "permanent": False}
    assert not (folder / "架构-1.md").exists()
    items = trash.list_conclusion_trash(folder)
    assert len(items) == 1
    assert items[0]["name"] == "架构-1.md" and items[0]["title"] == "怎么拆" and items[0]["room_id"] == 7
    assert items[0]["deleted_at"] > 0
    assert trash.restore_conclusion(folder, "架构-1.md") == {"name": "架构-1.md", "renamed": False}
    assert (folder / "架构-1.md").exists() and trash.list_conclusion_trash(folder) == []

    trash.delete_conclusion(folder, "架构-1.md")
    trash.purge_conclusion(folder, "架构-1.md")
    assert trash.list_conclusion_trash(folder) == [] and not (folder / "架构-1.md").exists()


def test_conclusion_restore_name_conflict(env):
    home, ws = env
    st = make(ws, home)
    folder = st.paths.conclusions
    write_conclusion(st, "a.md", "# 旧")
    trash.delete_conclusion(folder, "a.md")
    write_conclusion(st, "a.md", "# 新")
    assert trash.restore_conclusion(folder, "a.md") == {"name": "a-恢复.md", "renamed": True}
    assert (folder / "a.md").read_text(encoding="utf-8") == "# 新"
    assert (folder / "a-恢复.md").read_text(encoding="utf-8") == "# 旧"
    # 再来一次也不覆盖
    trash.delete_conclusion(folder, "a-恢复.md")
    write_conclusion(st, "a-恢复.md", "# 又一个")
    assert trash.restore_conclusion(folder, "a-恢复.md")["name"] == "a-恢复-恢复.md"


def test_conclusion_delete_twice_same_name_in_trash(env):
    home, ws = env
    st = make(ws, home)
    folder = st.paths.conclusions
    write_conclusion(st, "a.md", "# 一")
    trash.delete_conclusion(folder, "a.md")
    write_conclusion(st, "a.md", "# 二")
    trash.delete_conclusion(folder, "a.md")
    names = sorted(i["name"] for i in trash.list_conclusion_trash(folder))
    assert names == ["a-2.md", "a.md"]


def test_conclusion_permanent_delete(env):
    home, ws = env
    st = make(ws, home)
    folder = st.paths.conclusions
    write_conclusion(st, "a.md")
    assert trash.delete_conclusion(folder, "a.md", permanent=True)["permanent"] is True
    assert not (folder / "a.md").exists() and trash.list_conclusion_trash(folder) == []


@pytest.mark.parametrize("bad", ["../studio.db", "..", ".trash", "a/b.md", "x.txt", "", "不存在.md"])
def test_conclusion_bad_names(env, bad):
    home, ws = env
    st = make(ws, home)
    folder = st.paths.conclusions
    for fn in (lambda: trash.delete_conclusion(folder, bad),
               lambda: trash.restore_conclusion(folder, bad),
               lambda: trash.purge_conclusion(folder, bad)):
        with pytest.raises(KeyError):
            fn()
    assert st.paths.db.exists()


# HTTP
def test_api_trash_rooms(env):
    home, ws = env
    proj, _ = seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    st.store.create_room("架构")
    tid = trash_id(delete(st, rid))
    wsq = {"workspace": str(ws)}
    client = TestClient(create_app(ws, st, allowed_hosts=TEST_HOSTS), headers=HDR)
    with client:
        body = client.get("/api/trash").json()
        assert [r["id"] for r in body["rooms"]] == [tid] and body["conclusions"] == []
        url = f"/api/trash/rooms/{tid}"
        assert client.post(f"{url}/restore", params=wsq, headers={"X-Studio": ""}).status_code == 403
        for bad in ({}, {"workspace": str(home)}):
            assert client.post(f"{url}/restore", params=bad).status_code == 409
            assert client.delete(url, params=bad).status_code == 409
        assert client.post("/api/trash/rooms/不存在/restore", params=wsq).status_code == 404
        assert client.delete("/api/trash/rooms/..", params=wsq).status_code in (404, 405)
        assert client.delete("/api/trash/rooms/.hidden", params=wsq).status_code == 404
        assert (home / "trash").is_dir() and (home / "trash" / tid).is_dir()
        out = client.post(f"{url}/restore", params=wsq).json()
        assert out["room"]["name"] == "架构（恢复）" and out["trash_kept"] is False
        assert "架构（恢复）" in [r["name"] for r in client.get("/api/rooms").json()]
        assert client.post(f"{url}/restore", params=wsq).status_code == 404

        rid2 = setup_room(st, "第二个")
        tid2 = trash_id(delete(st, rid2))
        (Path(home / "trash" / tid2) / "manifest.json").write_text("坏")
        assert client.post(f"/api/trash/rooms/{tid2}/restore", params=wsq).status_code == 422
        rid3 = setup_room(st, "第三个")
        tid3 = trash_id(delete(st, rid3))
        r = client.delete(f"/api/trash/rooms/{tid3}", params=wsq).json()
        assert r["purged"] is True and not (home / "trash" / tid3).exists()


def test_api_conclusions_trash(env):
    home, ws = env
    st = make(ws, home)
    write_conclusion(st, "架构-1.md")
    wsq = {"workspace": str(ws)}
    client = TestClient(create_app(ws, st, allowed_hosts=TEST_HOSTS), headers=HDR)
    with client:
        assert client.delete("/api/conclusions/架构-1.md", params={}).status_code == 409
        assert client.delete("/api/conclusions/架构-1.md", params=wsq,
                             headers={"X-Studio": ""}).status_code == 403
        assert client.delete("/api/conclusions/..%2Fstudio.db", params=wsq).status_code in (404, 405)
        assert client.delete("/api/conclusions/.trash", params=wsq).status_code == 404
        assert st.paths.db.exists()
        assert client.delete("/api/conclusions/架构-1.md", params=wsq).json()["permanent"] is False
        assert client.get("/api/conclusions").json() == []
        assert [c["name"] for c in client.get("/api/trash").json()["conclusions"]] == ["架构-1.md"]
        assert client.post("/api/trash/conclusions/架构-1.md/restore", params={}).status_code == 409
        r = client.post("/api/trash/conclusions/架构-1.md/restore", params=wsq).json()
        assert r == {"name": "架构-1.md", "renamed": False}
        assert [c["name"] for c in client.get("/api/conclusions").json()] == ["架构-1.md"]
        client.delete("/api/conclusions/架构-1.md", params=wsq)
        assert client.delete("/api/trash/conclusions/架构-1.md", params={}).status_code == 409
        assert client.delete("/api/trash/conclusions/架构-1.md", params=wsq).json() == {"ok": True}
        assert client.delete("/api/trash/conclusions/架构-1.md", params=wsq).status_code == 404
        write_conclusion(st, "b.md")
        assert client.delete("/api/conclusions/b.md",
                             params={**wsq, "permanent": "true"}).json()["permanent"] is True
        assert client.get("/api/trash").json()["conclusions"] == []


def test_memory_restore_does_not_overwrite_and_reassigns(tmp_path):
    from studio.memory import MemoryStore
    ms = MemoryStore(tmp_path / "m")
    m = ms.add("claude", "project", "x", "旧室", room_id=1)
    ms.delete("claude", m["id"])
    assert ms.restore("claude", m["id"], room_id=9, room="新室") is True
    got = ms.get("claude", m["id"])
    assert got["room_id"] == 9 and got["room"] == "新室" and got["content"] == "x"
    ms.delete("claude", m["id"])
    (tmp_path / "m" / "claude" / f"{m['id']}.md").write_text("---\n{\"id\": \"x\"}\n---\n新的\n")
    assert ms.restore("claude", m["id"]) is False
    assert (ms.trash / f"claude__{m['id']}.md").exists()
