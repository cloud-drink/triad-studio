import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio import records
from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory

HDR = {"X-Studio": "1"}
TEST_HOSTS = ["testserver", "127.0.0.1", "localhost"]
CLAUDE_SID = "11111111-2222-3333-4444-555555555555"
AGY_SID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CODEX_SID = "01a21cb8-149a-7580-8b91-7aaf05066f37"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """把 HOME / CLAUDE_CONFIG_DIR / CODEX_HOME 都指到临时目录，绝不碰真实记录。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    ws = tmp_path / "工作区 ws"
    ws.mkdir()
    for root in (records.claude_projects_root(), records.codex_home(), records.agy_root(),
                 records.default_trash_root()):
        assert root.is_relative_to(tmp_path), root
    return home, ws


class Archiver:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    async def __call__(self, op, thread_id):
        self.calls.append((op, thread_id))
        if self.fail:
            raise RuntimeError(self.fail)


def make(ws, home, registry=None, archiver=None, *, lock: bool = True):
    return Studio(ws, adapter_factory=fake_factory(lambda a, t: f"{a} 回复", registry),
                  trash_root=home / "trash", codex_thread_op=archiver or Archiver(), lock=lock)


def seed_records(home, ws):
    proj = home / ".claude" / "projects" / records.encode_claude_project(ws)
    proj.mkdir(parents=True)
    (proj / f"{CLAUDE_SID}.jsonl").write_text("claude 记录")
    (proj / CLAUDE_SID).mkdir()
    (proj / CLAUDE_SID / "sub.txt").write_text("x")
    (proj / "other-session.jsonl").write_text("别的会话")
    agy = home / ".gemini" / "antigravity-cli"
    (agy / "conversations").mkdir(parents=True)
    (agy / "conversations" / f"{AGY_SID}.db").write_text("agy 记录")
    (agy / "conversations" / "other.db").write_text("别的")
    (agy / "brain" / AGY_SID).mkdir(parents=True)
    (agy / "annotations").mkdir()
    (agy / "annotations" / f"{AGY_SID}.pbtxt").write_text("a")
    codex = home / ".codex" / "sessions" / "2026" / "11" / "27"
    codex.mkdir(parents=True)
    (codex / f"rollout-2026-11-27T03-15-55-{CODEX_SID}.jsonl").write_text("{}")
    return proj, agy


def setup_room(st, name="架构"):
    rid = st.store.create_room(name)["id"]
    st.store.add_message(rid, "user", "chat", "hi")
    st.store.add_message(rid, "claude", "chat", "hello")
    st.store.update_agent_state(rid, "claude", session_id=CLAUDE_SID)
    st.store.update_agent_state(rid, "codex", session_id=CODEX_SID)
    st.store.update_agent_state(rid, "antigravity", session_id=AGY_SID)
    return rid


def test_encode_claude_project_matches_cli_naming():
    assert records.encode_claude_project(Path("/Users/yehaowei/my-project/ai脑力工作室")) \
        == "-Users-yehaowei-my-project-ai-----"


def test_claude_root_respects_config_dir(env, monkeypatch, tmp_path):
    home, _ = env
    assert records.claude_projects_root() == home / ".claude" / "projects"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    assert records.claude_projects_root() == tmp_path / "cfg" / "projects"


@pytest.mark.parametrize("sid", ["../x", "a/b", "..", "", ".hidden", "a\x00b", "x" * 200, None])
def test_bad_session_ids_rejected(sid):
    assert not records.valid_session_id(sid)


def test_traversal_session_id_touches_nothing(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    st.store.update_agent_state(rid, "claude", session_id="../other-session")
    st.store.update_agent_state(rid, "antigravity", session_id="../conversations/other")
    res = asyncio.run(st.delete_room(rid))
    assert res["agents"]["claude"]["status"] == "error"
    assert res["agents"]["antigravity"]["status"] == "error"
    assert (proj / "other-session.jsonl").exists() and (agy / "conversations" / "other.db").exists()


def test_preview_reports_counts_without_changes(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    other = st.store.create_room("别的")["id"]
    st.memory.add("claude", "project", "属于本室", "架构", room_id=rid)
    st.memory.add("codex", "reference", "旧记忆只记了名字", "架构")
    st.memory.add("codex", "project", "别的讨论室", "别的", room_id=other)
    st.memory.add("claude", "user", "用户偏好", "架构", room_id=rid)
    p = st.delete_preview(rid)
    assert p["deleted"] is False and p["messages"] == 2 and p["memories"] == 2
    assert p["kept_memories"] == 1 and p["ambiguous_memories"] == 0
    assert p["agents"]["claude"]["status"] == "exists"
    assert p["agents"]["codex"]["status"] == "exists"
    assert p["agents"]["antigravity"]["status"] == "exists"
    assert len(p["agents"]["antigravity"]["detail"]) == 3
    assert (proj / f"{CLAUDE_SID}.jsonl").exists() and st.store.get_room(rid)
    assert not (home / "trash").exists()


def test_preview_without_sessions(env):
    home, ws = env
    st = make(ws, home)
    rid = st.store.create_room("空")["id"]
    p = st.delete_preview(rid)
    assert p["messages"] == 0 and p["memories"] == 0
    assert all(a["status"] == "none" for a in p["agents"].values())


def test_delete_moves_records_and_cleans_up(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    reg = {}
    arch = Archiver()
    st = make(ws, home, reg, arch)
    rid = setup_room(st)
    keep = setup_room(st, "保留")
    asyncio.run(st.room(rid).handle_user("@claude hi"))  # 起一个适配器
    st.store.update_agent_state(rid, "claude", session_id=CLAUDE_SID)
    mine = st.memory.add("claude", "project", "本室的", "架构", room_id=rid)
    legacy = st.memory.add("codex", "reference", "旧记忆", "架构")
    other = st.memory.add("codex", "project", "保留室的", "保留", room_id=keep)
    pref = st.memory.add("codex", "feedback", "跨讨论室的偏好", "架构", room_id=rid)
    n_msgs = len(st.store.messages(rid))

    res = asyncio.run(st.delete_room(rid))

    assert res["deleted"] is True and res["messages"] == n_msgs and res["memories"] == 2
    assert res["kept_memories"] == 1 and st.memory.get("codex", pref["id"]) is not None
    trash = Path(res["trash"])
    assert trash.parent == home / "trash" and trash.name.endswith(f"-{ws.name}-{rid}")
    assert res["agents"]["claude"]["status"] == "moved"
    assert (trash / "claude" / proj.name / f"{CLAUDE_SID}.jsonl").read_text() == "claude 记录"
    assert (trash / "claude" / proj.name / CLAUDE_SID / "sub.txt").exists()
    assert not (proj / f"{CLAUDE_SID}.jsonl").exists() and (proj / "other-session.jsonl").exists()
    assert res["agents"]["antigravity"]["status"] == "moved"
    assert (trash / "antigravity" / "conversations" / f"{AGY_SID}.db").exists()
    assert (trash / "antigravity" / "brain" / AGY_SID).is_dir()
    assert not (agy / "conversations" / f"{AGY_SID}.db").exists()
    assert (agy / "conversations" / "other.db").exists()
    assert res["agents"]["codex"]["status"] == "archived" and arch.calls == [("archive", CODEX_SID)]
    # 记忆进回收区，别的讨论室的不动
    assert st.memory.get("claude", mine["id"]) is None and st.memory.get("codex", legacy["id"]) is None
    assert st.memory.get("codex", other["id"]) is not None
    assert {m["id"] for m in st.memory.trash_list()} == {mine["id"], legacy["id"]}
    # 数据库
    assert st.store.get_room(rid) is None and st.store.messages(rid) == []
    assert st.store.agent_state(rid, "claude")["session_id"] is None
    assert st.store.get_room(keep) and len(st.store.messages(keep)) == 2
    assert st.store.agent_state(keep, "claude")["session_id"] == CLAUDE_SID
    # 进程已关、运行时已移除
    assert reg["claude"][0].closed >= 1 and not reg["claude"][0].running
    assert rid not in st.rooms
    # 清单
    manifest = json.loads((trash / "manifest.json").read_text())
    assert manifest["room"]["id"] == rid and manifest["room"]["name"] == "架构"
    moved = {(e["agent"], e["from"]) for e in manifest["moved"]}
    assert ("claude", str(proj / f"{CLAUDE_SID}.jsonl")) in moved
    assert manifest["agents"]["codex"]["status"] == "archived"
    assert {m["id"] for m in manifest["memories"]} == {mine["id"], legacy["id"]}


def test_delete_codex_archive_failure_does_not_abort(env):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home, archiver=Archiver(fail="连接失败"))
    rid = setup_room(st)
    res = asyncio.run(st.delete_room(rid))
    assert res["deleted"] is True
    assert res["agents"]["codex"] == {"status": "error", "detail": "连接失败"}
    assert res["agents"]["claude"]["status"] == "moved"


def test_permanent_delete_removes_everything(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    arch = Archiver()
    st = make(ws, home, archiver=arch)
    rid = setup_room(st)
    mine = st.memory.add("claude", "project", "本室的", "架构", room_id=rid)
    keep = st.memory.add("claude", "project", "别的", "别处", room_id=rid + 1)
    pref = st.memory.add("claude", "user", "用户偏好", "架构", room_id=rid)
    res = asyncio.run(st.delete_room(rid, permanent=True))
    assert res["deleted"] is True and res["permanent"] is True and res["trash"] is None
    assert res["memories"] == 1 and res["kept_memories"] == 1
    assert st.memory.get("claude", pref["id"]) is not None
    assert res["agents"]["claude"]["status"] == "deleted"
    assert res["agents"]["antigravity"]["status"] == "deleted"
    assert res["agents"]["codex"]["status"] == "deleted"
    assert arch.calls == [("delete", CODEX_SID)]
    assert not (proj / f"{CLAUDE_SID}.jsonl").exists() and not (proj / CLAUDE_SID).exists()
    assert (proj / "other-session.jsonl").exists()
    assert not (agy / "conversations" / f"{AGY_SID}.db").exists()
    assert not (agy / "brain" / AGY_SID).exists()
    assert not (agy / "annotations" / f"{AGY_SID}.pbtxt").exists()
    assert (agy / "conversations" / "other.db").exists()
    assert not (home / "trash").exists()
    assert st.memory.get("claude", mine["id"]) is None and st.memory.trash_list() == []
    assert st.memory.get("claude", keep["id"]) is not None
    assert st.store.get_room(rid) is None


def test_permanent_delete_rejects_traversal(env):
    home, ws = env
    proj, agy = seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    st.store.update_agent_state(rid, "claude", session_id="../other-session")
    res = asyncio.run(st.delete_room(rid, permanent=True))
    assert res["agents"]["claude"]["status"] == "error"
    assert (proj / "other-session.jsonl").exists()


def test_memory_purge_validates(tmp_path):
    from studio.memory import MemoryStore
    ms = MemoryStore(tmp_path / "m")
    m = ms.add("claude", "user", "x", "r")
    assert ms.purge("claude", "../../etc") is False and ms.purge("nobody", m["id"]) is False
    assert ms.purge("claude", m["id"]) is True
    assert ms.get("claude", m["id"]) is None and ms.trash_list() == []


def test_delete_missing_records(env):
    home, ws = env
    st = make(ws, home)
    rid = setup_room(st)
    res = asyncio.run(st.delete_room(rid))
    assert res["agents"]["claude"]["status"] == "missing"
    assert res["agents"]["antigravity"]["status"] == "missing"


def test_memory_records_room_id(env):
    home, ws = env
    st = make(ws, home)
    rid = st.store.create_room("r")["id"]
    from studio.memory import MemoryOp
    m = st.memory.apply("claude", [MemoryOp("add", "user", None, "记住")], "r", room_id=rid)[0]
    assert st.memory.get("claude", m["id"])["room_id"] == rid


async def test_delete_cancels_running_turn(env):
    home, ws = env
    reg = {}
    hold = asyncio.Event()
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "x", reg, hold=hold),
                trash_root=home / "trash", codex_thread_op=Archiver())
    rid = st.store.create_room("r")["id"]
    st.spawn(st.room(rid).handle_user("@claude 长任务"), room_id=rid)
    for _ in range(100):
        if reg.get("claude") and reg["claude"][0].inputs:
            break
        await asyncio.sleep(0.01)
    await st.delete_room(rid)
    await asyncio.sleep(0.05)
    assert st.store.messages(rid) == [] and st.store.get_room(rid) is None
    assert st.store.agent_state(rid, "claude")["session_id"] is None


def ident(st, rid):
    room = st.store.get_room(rid)
    return {"name": room["name"], "created": room["created"], "workspace": str(st.paths.workspace)}


def test_api_delete_and_preview(env):
    home, ws = env
    seed_records(home, ws)
    st = make(ws, home)
    rid = setup_room(st)
    q = ident(st, rid)
    client = TestClient(create_app(ws, st, allowed_hosts=TEST_HOSTS), headers=HDR)
    with client:
        p = client.get(f"/api/rooms/{rid}/delete-preview", params=q).json()
        assert p["messages"] == 2 and p["deleted"] is False
        assert client.delete(f"/api/rooms/{rid}", params=q, headers={"X-Studio": ""}).status_code == 403
        r = client.delete(f"/api/rooms/{rid}", params=q).json()
        assert r["deleted"] is True and r["messages"] == 2 and r["permanent"] is False
        rid2 = setup_room(st, "另一个")
        r2 = client.delete(f"/api/rooms/{rid2}", params={**ident(st, rid2), "permanent": "true"}).json()
        assert r2["permanent"] is True and r2["trash"] is None
        assert client.delete(f"/api/rooms/{rid}", params=q).status_code == 404
        assert client.get(f"/api/rooms/{rid}/delete-preview", params=q).status_code == 404
        assert client.get(f"/api/rooms/{rid}/messages").status_code == 404
        assert rid not in [x["id"] for x in client.get("/api/rooms").json()]


def test_legacy_memories_with_duplicate_room_name_are_ambiguous(env):
    home, ws = env
    st = make(ws, home)
    rid = st.store.create_room("同名")["id"]
    twin = st.store.create_room("同名")["id"]
    legacy = st.memory.add("claude", "project", "旧记忆，不知道属于哪个", "同名")
    mine = st.memory.add("claude", "project", "明确属于本室", "同名", room_id=rid)
    p = st.delete_preview(rid)
    assert p["memories"] == 1 and p["ambiguous_memories"] == 1
    res = asyncio.run(st.delete_room(rid))
    assert res["memories"] == 1 and res["ambiguous_memories"] == 1
    assert st.memory.get("claude", legacy["id"]) is not None
    assert st.memory.get("claude", mine["id"]) is None
    # 只剩一个同名讨论室后，旧记忆就能按名字认了
    assert st.delete_preview(twin)["memories"] == 1


def test_delete_checks_room_identity(env):
    from studio.room import RoomMismatch
    home, ws = env
    st = make(ws, home)
    room = st.store.create_room("r")
    rid = room["id"]
    good = {"name": "r", "created": room["created"]}
    for bad in ({"name": "别的", "created": room["created"]}, {"name": "r", "created": room["created"] + 1}):
        with pytest.raises(RoomMismatch):
            st.delete_preview(rid, expect=bad)
        with pytest.raises(RoomMismatch):
            asyncio.run(st.delete_room(rid, expect=bad))
    assert st.store.get_room(rid)
    assert st.delete_preview(rid, expect=good)["deleted"] is False
    assert asyncio.run(st.delete_room(rid, expect=good))["deleted"] is True


def test_api_delete_requires_matching_identity(env):
    home, ws = env
    st = make(ws, home)
    room = st.store.create_room("r")
    rid = room["id"]
    q = {"name": "r", "created": room["created"], "workspace": str(st.paths.workspace)}
    client = TestClient(create_app(ws, st, allowed_hosts=TEST_HOSTS), headers=HDR)
    with client:
        for bad in ({}, {**q, "name": "x"}, {**q, "created": room["created"] + 1},
                    {**q, "workspace": str(home)}):
            for call in (lambda: client.get(f"/api/rooms/{rid}/delete-preview", params=bad),
                         lambda: client.delete(f"/api/rooms/{rid}", params=bad)):
                r = call()
                assert r.status_code == 409 and r.json()["detail"]
        assert st.store.get_room(rid)
        assert client.get(f"/api/rooms/{rid}/delete-preview", params=q).status_code == 200
        assert client.delete(f"/api/rooms/{rid}", params=q).json()["deleted"] is True
        assert client.delete(f"/api/rooms/{rid}", params=q).status_code == 404


def test_claude_move_keeps_project_dir(env, tmp_path):
    home, ws = env
    root = records.claude_projects_root()
    srcs = []
    for proj in ("-a-proj", "-b-proj"):
        (root / proj).mkdir(parents=True)
        f = root / proj / "same.jsonl"
        f.write_text(proj)
        srcs.append(f)
    dests = [records.move_into(f, "claude", tmp_path / "t" / "claude") for f in srcs]
    assert dests[0] != dests[1]
    assert dests[0] == tmp_path / "t" / "claude" / "-a-proj" / "same.jsonl"
    assert [d.read_text() for d in dests] == ["-a-proj", "-b-proj"]


async def _wait_input(reg, agent="claude"):
    for _ in range(200):
        if reg.get(agent) and reg[agent][0].inputs:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("回合没开始")


async def test_delete_during_first_turn_finds_live_session(env):
    home, ws = env
    reg = {}
    hold = asyncio.Event()
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "x", reg, hold=hold),
                trash_root=home / "trash", codex_thread_op=Archiver())
    rid = st.store.create_room("r")["id"]
    proj = records.claude_projects_root() / records.encode_claude_project(ws)
    proj.mkdir(parents=True)
    (proj / "fake-claude-1.jsonl").write_text("第一轮的记录")
    st.spawn(st.room(rid).handle_user("@claude 长任务"), room_id=rid)
    await _wait_input(reg)
    assert st.store.agent_state(rid, "claude")["session_id"] is None  # 第一轮还没存
    assert st.delete_preview(rid)["agents"]["claude"]["status"] == "exists"
    res = await st.delete_room(rid)
    assert res["agents"]["claude"]["status"] == "moved"
    assert not (proj / "fake-claude-1.jsonl").exists()


async def test_cancelled_turn_saves_session_id(env):
    home, ws = env
    reg = {}
    hold = asyncio.Event()
    st = Studio(ws, adapter_factory=fake_factory(lambda a, t: "x", reg, hold=hold),
                trash_root=home / "trash", codex_thread_op=Archiver())
    rid = st.store.create_room("r")["id"]
    t = asyncio.create_task(st.room(rid).handle_user("@claude 长任务"))
    await _wait_input(reg)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert st.store.agent_state(rid, "claude")["session_id"] == "fake-claude-1"
    assert all(m["status"] == "done" for m in st.store.messages(rid))
