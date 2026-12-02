"""聊天室扩展：重命名、按首条消息自动命名、全局搜索、Markdown 导出。"""
from __future__ import annotations

from studio.room import auto_title
from tests.test_server import HDR, make_client, wait_for  # noqa: F401


def test_auto_title_rules():
    assert auto_title("帮我想想缓存层怎么选") == "帮我想想缓存层怎么选"
    assert auto_title("/讨论 x") == ""
    assert auto_title("@codex 看看登录模块的报错原因并修复一下好吗谢谢") .startswith("看看登录模块")
    assert auto_title("a" * 40).endswith("…")


def test_rename_autotitle_search_export(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={}).json()
        rid = room["id"]
        assert room["name"] == "新讨论室"
        client.post(f"/api/rooms/{rid}/messages", json={"text": "缓存层选型 Redis 还是 LRU"})
        wait_for(lambda: [m for m in client.get(f"/api/rooms/{rid}/messages").json()
                          if m["author"] == "claude" and m["status"] == "done"])
        assert client.get("/api/rooms").json()[0]["name"] == "缓存层选型 Redis 还是 LRU"
        # 手动改名后不再自动改
        r = client.patch(f"/api/rooms/{rid}", json={"name": "  架构 讨论 "})
        assert r.status_code == 200 and r.json()["name"] == "架构 讨论"
        assert client.patch(f"/api/rooms/{rid}", json={"name": " "}).status_code == 422
        assert client.patch("/api/rooms/999", json={"name": "x"}).status_code == 404
        # 搜索：大小写不敏感，带房间名和命中片段；% 不被当通配符
        res = client.get("/api/search", params={"q": "redis"}).json()["results"]
        assert res and res[0]["room_name"] == "架构 讨论" and "Redis" in res[0]["snippet"]
        assert client.get("/api/search", params={"q": "%"}).json()["results"] == []
        assert client.get("/api/search", params={"q": ""}).json()["results"] == []
        # 导出
        ex = client.get(f"/api/rooms/{rid}/export")
        assert ex.status_code == 200 and "attachment" in ex.headers["content-disposition"]
        assert ex.text.startswith("# 架构 讨论") and "### 你" in ex.text and "### Claude" in ex.text


def test_static_assets_revalidate(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        r = client.get("/assets/icons.svg")
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-cache"
        assert "icons.svg?v=2#" in client.get("/").text
        assert 'id="download"' in r.text
