import time

from fastapi.testclient import TestClient

from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory


def wait_for(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timeout")


def make_client(tmp_path):
    st = Studio(tmp_path, adapter_factory=fake_factory(lambda a, t: f"{a} 回复"))
    return TestClient(create_app(tmp_path, st)), st


def test_rooms_messages_flow(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "架构"}).json()
        assert client.get("/api/rooms").json()[0]["name"] == "架构"
        assert client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@codex hi"}).status_code == 202
        msgs = wait_for(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                                 if m["author"] == "codex"])
        assert msgs[0]["content"] == "codex 回复"
        assert client.post(f"/api/rooms/{room['id']}/stop").json() == {"ok": True}


def test_websocket_receives_events(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        with client.websocket_connect(f"/ws/rooms/{room['id']}") as ws:
            client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude hi"})
            types = set()
            while "turn_end" not in types:
                types.add(ws.receive_json()["type"])
            assert {"message", "turn_start", "delta", "turn_end"} <= types


def test_agents_models_and_settings(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        agents = client.get(f"/api/rooms/{room['id']}/agents").json()
        assert [a["id"] for a in agents] == ["claude", "codex", "antigravity"]
        models = client.get(f"/api/rooms/{room['id']}/models/codex").json()
        assert models["models"][0]["id"] == "codex-m1" and models["cached"] is False
        assert st.cached_models("codex")[0]["id"] == "codex-m1"
        r = client.put(f"/api/rooms/{room['id']}/agents/codex", json={"model": "codex-m1", "effort": "high"})
        assert r.json()["model"] == "codex-m1" and r.json()["effort"] == "high"
        assert client.put(f"/api/rooms/{room['id']}/agents/nobody", json={}).status_code == 404
        assert client.put("/api/settings", json={"discussion_rounds": 4}).json()["discussion_rounds"] == 4
        assert client.put("/api/settings", json={"discussion_rounds": "x"}).status_code == 422
        assert client.get("/api/settings").json()["discussion_rounds"] == 4
        state = client.get("/api/state").json()
        assert state["workspace"] == str(tmp_path) and "processes" in state
        assert client.post("/api/stop-all").json()["ok"] is True


def test_models_fall_back_to_cache(tmp_path):
    def broken(agent, procman, workspace, **kw):
        ad = fake_factory(lambda a, t: "")(agent, procman, workspace, **kw)
        ad._models = []

        async def fail():
            raise ConnectionError("启动失败")
        ad.start = fail
        return ad

    st = Studio(tmp_path, adapter_factory=broken)
    st.cache_models("claude", [{"id": "old", "name": "旧", "efforts": []}])
    with TestClient(create_app(tmp_path, st)) as client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        res = client.get(f"/api/rooms/{room['id']}/models/claude").json()
        assert res["cached"] is True and res["models"][0]["id"] == "old" and "启动失败" in res["error"]


def test_memory_endpoints(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        m = st.memory.add("codex", "user", "偏好A", "r")
        assert client.get("/api/memory").json()["codex"][0]["content"] == "偏好A"
        client.put(f"/api/memory/codex/{m['id']}", json={"content": "偏好B"})
        assert st.memory.get("codex", m["id"])["content"] == "偏好B"
        client.delete(f"/api/memory/codex/{m['id']}")
        assert client.get("/api/memory/trash").json()[0]["id"] == m["id"]
        client.post(f"/api/memory/codex/{m['id']}/restore")
        assert st.memory.get("codex", m["id"]) is not None
        assert client.delete("/api/memory/codex/not-an-id").status_code == 404
        assert client.put("/api/memory/nobody/x", json={"content": "y"}).status_code == 404


def test_conclusions_and_unknown_room(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        (st.paths.conclusions / "r-1.md").write_text("# 问题\n\n结论", encoding="utf-8")
        (st.paths.conclusions / "empty.md").write_text("", encoding="utf-8")
        names = [c["name"] for c in client.get("/api/conclusions").json()]
        assert set(names) == {"r-1.md", "empty.md"}
        assert "结论" in client.get("/api/conclusions/r-1.md").json()["content"]
        assert client.get("/api/conclusions/..%2Fstudio.db").status_code == 404
        assert client.get("/api/rooms/999/messages").status_code == 404
        assert client.get("/").status_code == 200
