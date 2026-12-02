import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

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


TEST_HOSTS = ["testserver", "127.0.0.1", "localhost"]
HDR = {"X-Studio": "1"}


def make_client(tmp_path, registry=None):
    st = Studio(tmp_path, adapter_factory=fake_factory(lambda a, t: f"{a} 回复", registry))
    return TestClient(create_app(tmp_path, st, allowed_hosts=TEST_HOSTS), headers=HDR), st


def test_rooms_messages_flow(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "架构"}).json()
        assert client.get("/api/rooms").json()[0]["name"] == "架构"
        assert client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@codex hi"}).status_code == 202
        msgs = wait_for(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                                 if m["author"] == "codex" and m["status"] == "done"])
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
    with TestClient(create_app(tmp_path, st, allowed_hosts=TEST_HOSTS), headers=HDR) as client:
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


def test_workspace_image_serves_only_same_origin_workspace_images(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    image = root / "示意 图.svg"
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>'
    image.write_text(svg, encoding="utf-8")
    outside = tmp_path / "outside.svg"
    outside.write_text(svg, encoding="utf-8")
    (root / "symlink.svg").symlink_to(outside)
    (root / ".hidden.svg").write_text(svg, encoding="utf-8")
    (root / "page.html").write_text("<html>", encoding="utf-8")
    headers = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "image"}
    route = "/api/workspace/image"
    client, _ = make_client(root)
    with client:
        for path in [image.name, str(image)]:
            result = client.get(route, params={"workspace": str(root), "path": path}, headers=headers)
            assert result.status_code == 200 and result.text == svg
            assert result.headers["content-type"] == "image/svg+xml"
            assert "sandbox" in result.headers["content-security-policy"]
        for path in ["../outside.svg", "symlink.svg", ".hidden.svg", "page.html", "\0.svg"]:
            assert client.get(route, params={"workspace": str(root), "path": path}, headers=headers).status_code == 404
        params = {"workspace": str(root), "path": image.name}
        assert client.get(route, params=params).status_code == 403
        assert client.get(route, params=params, headers={**headers, "Sec-Fetch-Site": "same-site"}).status_code == 403
        assert client.get(route, params={**params, "workspace": str(tmp_path)}, headers=headers).status_code == 409


def test_bad_host_rejected(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        assert client.get("/api/rooms", headers={"Host": "evil.example"}).status_code == 400
        assert client.get("/api/rooms", headers={"Host": "127.0.0.1:8765"}).status_code == 200
        assert client.get("/api/rooms", headers={"Host": "localhost:9"}).status_code == 200
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/rooms/1", headers={"Host": "evil.example"}) as ws:
                ws.receive_json()


def test_default_hosts_are_loopback_only(tmp_path):
    st = Studio(tmp_path, adapter_factory=fake_factory(lambda a, t: ""))
    with TestClient(create_app(tmp_path, st), headers=HDR) as client:
        assert client.get("/api/rooms").status_code == 400  # testserver 不在默认名单里
        assert client.get("/api/rooms", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_foreign_origin_rejected(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        bad = {"Origin": "http://evil.example"}
        assert client.post("/api/rooms", json={"name": "x"}, headers=bad).status_code == 403
        assert client.get("/api/rooms", headers=bad).status_code == 200  # GET 只读，放行
        ok = {"Origin": "http://testserver"}
        assert client.post("/api/rooms", json={"name": "y"}, headers=ok).status_code == 200
        with pytest.raises(WebSocketDisconnect) as e:
            with client.websocket_connect(f"/ws/rooms/{room['id']}", headers=bad) as ws:
                ws.receive_json()
        assert e.value.code == 1008
        with client.websocket_connect(f"/ws/rooms/{room['id']}", headers=ok):
            pass


def test_mutation_requires_studio_header(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        no = {"X-Studio": ""}
        assert client.post("/api/rooms", json={"name": "x"}, headers=no).status_code == 403
        assert client.put("/api/settings", json={}, headers=no).status_code == 403
        assert client.delete("/api/memory/codex/x", headers=no).status_code == 403
        assert client.get("/api/rooms", headers=no).status_code == 200


def test_input_validation(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        rid = room["id"]
        assert client.put(f"/api/rooms/{rid}/agents/codex", json={"model": 3}).status_code == 422
        assert client.put(f"/api/rooms/{rid}/agents/codex", json={"effort": ["x"]}).status_code == 422
        assert client.put(f"/api/rooms/{rid}/agents/codex", json={"model": None}).status_code == 200
        m = st.memory.add("codex", "user", "A", "r")
        assert client.put(f"/api/memory/codex/{m['id']}", json={"content": "  "}).status_code == 422
        assert st.memory.get("codex", m["id"])["content"] == "A"
        assert client.post(f"/api/rooms/{rid}/messages", json={"text": "x" * 20001}).status_code == 413
        assert client.post(f"/api/rooms/{rid}/messages", json={"text": "x" * 100 + " "}).status_code == 202


def test_models_endpoint_marks_last_used(tmp_path):
    reg = {}
    client, st = make_client(tmp_path, reg)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        client.get(f"/api/rooms/{room['id']}/models/claude")
        rt = st.room(room["id"])
        assert rt.last_used["claude"] > time.time() - 5


def test_room_status(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        assert client.get(f"/api/rooms/{room['id']}/status").json() == {"mode": "chat", "discussion": False, "coding": False, "busy": []}
        assert client.get("/api/rooms/999/status").status_code == 404


def test_conclusion_room_link(tmp_path):
    from studio.discussion import save_conclusion
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "架构"}).json()
        p = save_conclusion(st.paths.conclusions, "架构", "怎么拆", "两层", room_id=room["id"])
        (st.paths.conclusions / "old.md").write_text("# 旧问题\n\n旧", encoding="utf-8")
        items = {c["name"]: c for c in client.get("/api/conclusions").json()}
        assert items[p.name]["room_id"] == room["id"] and items[p.name]["title"] == "怎么拆"
        assert items["old.md"]["room_id"] is None and items["old.md"]["title"] == "旧问题"
        d = client.get(f"/api/conclusions/{p.name}").json()
        assert d["room_id"] == room["id"] and d["content"].startswith("# 怎么拆")


# ---------- 切换工作区 ----------

class _Factory:
    """记录创建过的 Studio，并统计每个的 shutdown 次数。"""

    def __init__(self, registry=None, fail_for=()):
        self.made: list[Studio] = []
        self.shutdowns: dict[int, int] = {}
        self.registry = registry
        self.fail_for = set(fail_for)

    def __call__(self, ws):
        if ws in self.fail_for:
            raise PermissionError("没有权限")
        st = Studio(ws, adapter_factory=fake_factory(lambda a, t: f"{a} 回复", self.registry))
        self.track(st)
        self.made.append(st)
        return st

    def track(self, st):
        orig = st.shutdown

        async def shutdown():
            self.shutdowns[id(st)] = self.shutdowns.get(id(st), 0) + 1
            await orig()
        st.shutdown = shutdown


def _two_ws(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    return a, b


def test_switch_workspace_keeps_hot_pool_and_shuts_all_on_exit(tmp_path, _isolated_recent):
    a, b = _two_ws(tmp_path)
    fac = _Factory()
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        old = fac.made[0]
        assert client.get("/api/workspaces").json() == {"current": str(a), "recent": [str(a)]}
        client.post("/api/rooms", json={"name": "旧室"})
        assert len(client.get("/api/rooms").json()) == 1
        res = client.post("/api/workspace", json={"path": str(b)})
        assert res.status_code == 200
        assert res.json() == {"current": str(b), "recent": [str(b), str(a)]}
        # 多项目热池：切换工作区时不杀旧项目，而是保留在池中
        assert fac.shutdowns.get(id(old)) is None and len(fac.made) == 2
        assert client.get("/api/rooms").json() == []
        assert client.get("/api/state").json()["workspace"] == str(b)
        assert app.state.studio is fac.made[1]
        room = client.post("/api/rooms", json={"name": "新室"}).json()
        client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@codex hi"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                          if m["author"] == "codex" and m["status"] == "done"])
        assert (b / ".studio" / "studio.db").is_file()
        # 切到同一个工作区：直接返回，不重建
        assert client.post("/api/workspace", json={"path": str(b) + "/"}).json()["current"] == str(b)
        assert len(fac.made) == 2
        # 切回旧工作区：直接复用热池中的原实例，无需重新构造
        client.post("/api/workspace", json={"path": str(a)})
        assert len(fac.made) == 2
        assert app.state.studio is old
        assert [r["name"] for r in client.get("/api/rooms").json()] == ["旧室"]
    # 应用退出时遍历全池，所有项目全部优雅关闭
    assert all(fac.shutdowns.get(id(s)) == 1 for s in fac.made)


def test_switch_to_missing_path_422_keeps_current(tmp_path, _isolated_recent):
    a, b = _two_ws(tmp_path)
    (tmp_path / "f.txt").write_text("x")
    fac = _Factory(fail_for={b})
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        old = fac.made[0]
        client.post("/api/rooms", json={"name": "r"})
        for bad in [{"path": str(tmp_path / "nope")}, {"path": str(tmp_path / "f.txt")},
                    {"path": ""}, {"path": 3}, {}]:
            assert client.post("/api/workspace", json=bad).status_code == 422
        r = client.post("/api/workspace", json={"path": str(b)})  # 新工作区打不开
        assert r.status_code == 422 and "没有权限" in r.json()["detail"]
        assert fac.shutdowns.get(id(old)) is None
        assert client.get("/api/state").json()["workspace"] == str(a)
        assert len(client.get("/api/rooms").json()) == 1
        assert client.get("/api/workspaces").json()["recent"] == [str(a)]


def test_workspace_endpoints_require_x_studio(tmp_path, _isolated_recent, monkeypatch):
    from studio import workspaces
    a, b = _two_ws(tmp_path)
    picked = []

    async def fake_pick():
        picked.append(1)
        return str(b)
    monkeypatch.setattr(workspaces, "pick_folder", fake_pick)
    fac = _Factory()
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        no = {"X-Studio": ""}
        assert client.post("/api/workspace", json={"path": str(b)}, headers=no).status_code == 403
        assert client.post("/api/workspace/pick", headers=no).status_code == 403
        assert client.post("/api/workspace", json={"path": str(b)},
                           headers={"Origin": "http://evil.example"}).status_code == 403
        assert picked == [] and len(fac.made) == 1
        assert client.post("/api/workspace/pick").json() == {"path": str(b)}
        assert client.get("/api/state").json()["workspace"] == str(a)  # pick 只返回路径，不切换


def test_switch_while_replying_keeps_background_turn_and_shuts_on_exit(tmp_path, _isolated_recent):
    import asyncio as _asyncio
    a, b = _two_ws(tmp_path)
    reg = {}
    fac = _Factory(registry=reg)
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        old = fac.made[0]
        room = client.post("/api/rooms", json={"name": "r"}).json()
        ad = old.room(room["id"]).adapter("codex")
        ad.hold = _asyncio.Event()  # 一直不放行：模拟 AI 正在回复
        client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@codex hi"})
        wait_for(lambda: client.get(f"/api/rooms/{room['id']}/status").json()["busy"] == ["codex"])
        tasks = list(old.tasks)
        assert tasks
        # 切去项目 B：旧项目正在回复的任务继续在后台运行，不被粗暴打断
        assert client.post("/api/workspace", json={"path": str(b)}).status_code == 200
        assert not all(t.done() for t in tasks)
        assert ad.running
        # /api/projects 能实时看到项目 A 正在后台回复
        projs = client.get("/api/projects").json()["projects"]
        proj_a = next(p for p in projs if p["path"] == str(a))
        assert proj_a["busy_count"] == 1 and proj_a["rooms"][0]["busy"] == ["codex"]
        # 同时项目 B 也能独立并行发消息
        room2 = client.post("/api/rooms", json={"name": "新"}).json()
        client.post(f"/api/rooms/{room2['id']}/messages", json={"text": "@codex hi"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{room2['id']}/messages").json()
                          if m["author"] == "codex" and m["status"] == "done"])
    # 退出工作室时，包括后台运行中的旧项目在内全部清光
    assert ad.closed >= 1 and not ad.running
    assert all(fac.shutdowns.get(id(s)) == 1 for s in fac.made)


def test_switch_closes_websockets_of_old_workspace(tmp_path, _isolated_recent):
    a, b = _two_ws(tmp_path)
    fac = _Factory()
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        with client.websocket_connect(f"/ws/rooms/{room['id']}") as ws:
            client.post("/api/workspace", json={"path": str(b)})
            assert ws.receive_json() == {"type": "workspace_changed", "workspace": str(b)}
            with pytest.raises(WebSocketDisconnect) as e:
                ws.receive_json()
            assert e.value.code == 1012
        # 重连后收的是新工作区的事件
        room2 = client.post("/api/rooms", json={"name": "新"}).json()
        with client.websocket_connect(f"/ws/rooms/{room2['id']}") as ws:
            client.post(f"/api/rooms/{room2['id']}/messages", json={"text": "@claude hi"})
            types = set()
            while "turn_end" not in types:
                types.add(ws.receive_json()["type"])


def test_concurrent_switches_are_serialized(tmp_path, _isolated_recent):
    import threading
    import time as _time
    dirs = [tmp_path / f"w{i}" for i in range(4)]
    for d in dirs:
        d.mkdir()
    state = {"now": 0, "max": 0}
    base = _Factory()

    def slow_factory(ws):
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        _time.sleep(0.06)
        st = base(ws)
        state["now"] -= 1
        return st

    app = create_app(dirs[0], allowed_hosts=TEST_HOSTS, studio_factory=slow_factory,
                     recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        codes = []
        ths = [threading.Thread(target=lambda d=d: codes.append(
            client.post("/api/workspace", json={"path": str(d)}).status_code)) for d in dirs[1:]]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        assert codes == [200, 200, 200]
        assert state["max"] == 1
        cur = app.state.studio
        assert client.get("/api/state").json()["workspace"] == str(cur.paths.workspace)
        assert len(base.made) == 4
    assert all(base.shutdowns.get(id(s)) == 1 for s in base.made)


def test_projects_lru_budget_prewarm_and_warm_phase(tmp_path, _isolated_recent):
    """验证默认 3 个常驻进程 LRU 回收、主理 AI 预热及热连接跳过「正在启动会话」。"""
    a, b = _two_ws(tmp_path)
    fac = _Factory()
    app = create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac, recent_file=_isolated_recent)
    with TestClient(app, headers=HDR) as client:
        # 校验默认配置：3 常驻 + 15 分钟休眠 + 预热开启
        cfg = client.get("/api/settings").json()
        assert cfg["max_resident_procs"] == 3
        assert cfg["idle_close_min"] == 15
        assert cfg["prewarm_lead"] is True

        r1 = client.post("/api/rooms", json={"name": "一室"}).json()["id"]
        # 1. 预热默认主理 AI（Claude）
        pw = client.post(f"/api/rooms/{r1}/prewarm", json={})
        assert pw.status_code == 200 and pw.json()["agent"] == "claude"
        wait_for(lambda: fac.made[0].room(r1).adapter("claude").running)

        # 2. 热连接直发消息：活动轨迹不再出现“正在启动会话”
        client.post(f"/api/rooms/{r1}/messages", json={"text": "热连接测试"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{r1}/messages").json()
                          if m["author"] == "claude" and m["status"] == "done"])
        reply = [m for m in client.get(f"/api/rooms/{r1}/messages").json() if m["author"] == "claude"][-1]
        phases = [x["text"] for x in (reply.get("meta", {}).get("activity") or [])]
        assert "正在启动会话" not in phases and "等待模型响应" in phases

        # 3. 继续拉起 codex、antigravity（共 3 个），再切到项目 B 启动第 4 个 -> LRU 回收最久未用的空闲进程，总数保持 <= 3
        client.post(f"/api/rooms/{r1}/messages", json={"text": "@codex hi"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{r1}/messages").json()
                          if m["author"] == "codex" and m["status"] == "done"])
        client.post(f"/api/rooms/{r1}/messages", json={"text": "@antigravity hi"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{r1}/messages").json()
                          if m["author"] == "antigravity" and m["status"] == "done"])
        assert fac.made[0].running_count() == 3

        client.post("/api/workspace", json={"path": str(b)})
        r2 = client.post("/api/rooms", json={"name": "二室"}).json()["id"]
        client.post(f"/api/rooms/{r2}/messages", json={"text": "跨项目触发 LRU"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{r2}/messages").json()
                          if m["author"] == "claude" and m["status"] == "done"])
        total_running = sum(s.running_count() for s in fac.made)
        assert total_running <= 3

        # 4. DELETE /api/projects 移除项目 A 并释放其进程
        rm = client.request("DELETE", "/api/projects", json={"path": str(a)})
        assert rm.status_code == 200
        assert fac.shutdowns.get(id(fac.made[0])) == 1


def test_startup_cleans_and_records_recent(tmp_path, _isolated_recent):
    from studio.workspaces import load_recent
    a, b = _two_ws(tmp_path)
    fac = _Factory()
    with TestClient(create_app(a, allowed_hosts=TEST_HOSTS, studio_factory=fac,
                               recent_file=_isolated_recent), headers=HDR):
        assert load_recent(_isolated_recent) == [str(a)]


def test_workspace_pick_is_serialized(tmp_path, monkeypatch):
    import threading

    import anyio

    from studio import workspaces
    started = threading.Event()
    release = threading.Event()

    async def slow_pick():
        started.set()
        while not release.is_set():
            await anyio.sleep(0.02)
        return "/picked"
    monkeypatch.setattr(workspaces, "pick_folder", slow_pick)
    client, st = make_client(tmp_path)
    with client:
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", client.post("/api/workspace/pick")))
        t.start()
        assert started.wait(5)
        t2 = threading.Thread(target=lambda: out.setdefault("second", client.post("/api/workspace/pick")))
        t2.start()
        t2.join(3)
        release.set()  # 没有 409 时第二个请求也会卡在选择框里：先放行，免得测试挂住
        t2.join(5)
        second = out["second"]
        assert second.status_code == 409 and second.json()["detail"]
        t.join(5)
        assert out["r"].json() == {"path": "/picked"}
        started.clear()
        release.set()
        assert client.post("/api/workspace/pick").json() == {"path": "/picked"}
