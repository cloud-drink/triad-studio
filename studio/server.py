from __future__ import annotations

import asyncio
import contextlib
import time
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import AGENTS, DISPLAY, default_settings
from .discussion import read_conclusion
from .room import Studio

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
MODELS_TIMEOUT = 120
SETTING_CHOICES = {"summarizer": AGENTS, "random_mode": ("multi", "single")}
DEFAULT_HOSTS = ("127.0.0.1", "localhost")
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
MAX_TEXT = 20000


def _hostname(host: str) -> str:
    """去掉端口：127.0.0.1:8765 → 127.0.0.1；[::1]:80 → [::1]。"""
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    name, _, port = host.rpartition(":")
    return name if name and port.isdigit() else host


class LocalGuard:
    """只服务本机网页，挡住别的网站借浏览器打过来的请求（DNS 重绑定、跨站提交）：
    1. Host 必须在名单里（默认 127.0.0.1 / localhost，端口不限），否则 HTTP 400 / WebSocket 1008；
    2. 带 Origin 时必须与本页同源（http://<Host>），否则非 GET 请求 403、WebSocket 1008；
    3. 改动类请求（POST/PUT/PATCH/DELETE）必须带 X-Studio: 1，否则 403（跨站表单带不了自定义头）。"""

    def __init__(self, app, allowed_hosts):
        self.app = app
        self.allowed = set(allowed_hosts)

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        origin = headers.get("origin")
        if _hostname(host) not in self.allowed:
            return await self._deny(kind, scope, receive, send, 400, "Host 不被允许")
        foreign = origin is not None and origin != f"http://{host}"
        if kind == "websocket":
            if foreign:
                return await self._deny(kind, scope, receive, send, 403, "来源不被允许")
        elif scope["method"] in MUTATING:
            if foreign:
                return await self._deny(kind, scope, receive, send, 403, "来源不被允许")
            if headers.get("x-studio") != "1":
                return await self._deny(kind, scope, receive, send, 403, "缺少 X-Studio 请求头")
        await self.app(scope, receive, send)

    @staticmethod
    async def _deny(kind, scope, receive, send, status, detail):
        if kind == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1008, "reason": ""})
            return
        await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


async def _reaper(studio: Studio) -> None:
    while True:
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            await studio.reap_idle()


def _check_settings(patch: dict) -> None:
    """只校验类型和取值范围，未知键交给 store 忽略。"""
    defaults = default_settings()
    for k, v in patch.items():
        if k not in defaults:
            continue
        d = defaults[k]
        if k in SETTING_CHOICES:
            ok = v in SETTING_CHOICES[k]
        elif isinstance(d, bool):
            ok = isinstance(v, bool)
        elif isinstance(d, int):
            ok = isinstance(v, int) and not isinstance(v, bool) and v > 0
        elif isinstance(d, dict):
            ok = isinstance(v, dict) and set(v) <= set(AGENTS) and all(
                x is None or isinstance(x, str) for x in v.values())
        else:
            ok = True
        if not ok:
            raise HTTPException(422, f"设置 {k} 的值不合法：{v!r}")


def _opt_str(payload: dict, key: str) -> str | None:
    v = payload.get(key)
    if v is not None and not isinstance(v, str):
        raise HTTPException(422, f"{key} 必须是字符串或 null")
    return v or None


def create_app(workspace: Path, studio: Studio | None = None,
               allowed_hosts=DEFAULT_HOSTS) -> FastAPI:
    """allowed_hosts：允许的 Host（不含端口）；测试里额外放行 testserver。"""
    studio = studio or Studio(workspace)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        studio.procman.cleanup_stale()
        studio.memory.purge_trash(30)
        reaper = asyncio.create_task(_reaper(studio))
        try:
            yield
        finally:
            reaper.cancel()
            await studio.shutdown()

    app = FastAPI(title="AI 脑力工作室", lifespan=lifespan)
    app.add_middleware(LocalGuard, allowed_hosts=allowed_hosts)
    app.state.studio = studio

    def room_or_404(room_id: int):
        try:
            return studio.room(room_id)
        except KeyError:
            raise HTTPException(404, "讨论室不存在") from None

    def agent_or_404(agent: str) -> str:
        if agent not in AGENTS:
            raise HTTPException(404, "未知 AI")
        return agent

    @app.get("/api/state")
    def state():
        return {"workspace": str(studio.paths.workspace),
                "processes": studio.procman.running(),
                "settings": studio.store.get_settings(),
                "agents": [{"id": a, "name": DISPLAY[a]} for a in AGENTS]}

    @app.get("/api/rooms")
    def rooms():
        return studio.store.list_rooms()

    @app.post("/api/rooms")
    def create_room(payload: dict = Body(...)):
        name = str(payload.get("name") or "").strip() or "新讨论室"
        return studio.store.create_room(name)

    @app.get("/api/rooms/{room_id}/messages")
    def messages(room_id: int, after: int = 0):
        room_or_404(room_id)
        return studio.store.messages(room_id, after=after)

    @app.post("/api/rooms/{room_id}/messages", status_code=202)
    async def send(room_id: int, payload: dict = Body(...)):
        room = room_or_404(room_id)
        text = str(payload.get("text") or "")
        if len(text.strip()) > MAX_TEXT:
            raise HTTPException(413, f"消息太长（上限 {MAX_TEXT} 字）")
        studio.spawn(room.handle_user(text))
        return {"accepted": True}

    @app.post("/api/rooms/{room_id}/stop")
    async def stop(room_id: int):
        await room_or_404(room_id).stop()
        return {"ok": True}

    @app.get("/api/rooms/{room_id}/status")
    def room_status(room_id: int):
        return room_or_404(room_id).status()

    @app.get("/api/rooms/{room_id}/agents")
    def agents(room_id: int):
        return room_or_404(room_id).agent_info()

    @app.put("/api/rooms/{room_id}/agents/{agent}")
    def set_agent(room_id: int, agent: str, payload: dict = Body(...)):
        room = room_or_404(room_id)
        agent_or_404(agent)
        room.set_model(agent, _opt_str(payload, "model"), _opt_str(payload, "effort"))
        return next(a for a in room.agent_info() if a["id"] == agent)

    @app.get("/api/rooms/{room_id}/models/{agent}")
    async def models(room_id: int, agent: str):
        room = room_or_404(room_id)
        agent_or_404(agent)
        try:
            found = await asyncio.wait_for(room.adapter(agent).list_models(), MODELS_TIMEOUT)
            ms = [m.to_dict() for m in found]
        except Exception as e:
            room.last_used[agent] = time.time()
            return {"models": studio.cached_models(agent), "cached": True,
                    "error": str(e) or type(e).__name__}
        room.last_used[agent] = time.time()  # 为看模型而启动的进程也按闲置时间回收
        if ms:
            studio.cache_models(agent, ms)
            return {"models": ms, "cached": False}
        return {"models": studio.cached_models(agent), "cached": True}

    @app.get("/api/settings")
    def get_settings():
        return studio.store.get_settings()

    @app.put("/api/settings")
    def put_settings(payload: dict = Body(...)):
        _check_settings(payload)
        return studio.store.update_settings(payload)

    @app.post("/api/stop-all")
    async def stop_all():
        await studio.stop_all()
        return {"ok": True, "processes": studio.procman.running()}

    @app.get("/api/memory")
    def memory():
        return {a: studio.memory.list(a) for a in AGENTS}

    @app.get("/api/memory/trash")
    def memory_trash():
        return studio.memory.trash_list()

    @app.put("/api/memory/{agent}/{mid}")
    def memory_update(agent: str, mid: str, payload: dict = Body(...)):
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(422, "记忆内容不能为空")
        m = studio.memory.update(agent_or_404(agent), mid, content)
        if not m:
            raise HTTPException(404, "记忆不存在")
        return m

    @app.delete("/api/memory/{agent}/{mid}")
    def memory_delete(agent: str, mid: str):
        if not studio.memory.delete(agent_or_404(agent), mid):
            raise HTTPException(404, "记忆不存在")
        return {"ok": True}

    @app.post("/api/memory/{agent}/{mid}/restore")
    def memory_restore(agent: str, mid: str):
        if not studio.memory.restore(agent_or_404(agent), mid):
            raise HTTPException(404, "回收区里没有这条记忆")
        return {"ok": True}

    @app.get("/api/conclusions")
    def conclusions():
        out = []
        for p in studio.paths.conclusions.glob("*.md"):
            try:
                room_id, text = read_conclusion(p.read_text(encoding="utf-8"))
                mtime = p.stat().st_mtime
            except (OSError, UnicodeDecodeError):
                continue
            first = text.splitlines()[0] if text.strip() else ""
            out.append({"name": p.name, "title": first.lstrip("# ").strip() or p.stem,
                        "mtime": mtime, "room_id": room_id})
        return sorted(out, key=lambda c: c["mtime"], reverse=True)

    @app.get("/api/conclusions/{name}")
    def conclusion(name: str):
        base = studio.paths.conclusions.resolve()
        p = (base / name).resolve()
        if p.parent != base or p.suffix != ".md" or not p.is_file():
            raise HTTPException(404, "结论不存在")
        room_id, content = read_conclusion(p.read_text(encoding="utf-8"))
        return {"name": p.name, "content": content, "room_id": room_id}

    @app.websocket("/ws/rooms/{room_id}")
    async def ws(websocket: WebSocket, room_id: int):
        q = studio.hub.subscribe(room_id)  # 先订阅再握手，连上之后的事件一个不漏
        try:
            await websocket.accept()
            async with anyio.create_task_group() as tg:
                async def pump():
                    while True:
                        await websocket.send_json(await q.get())

                async def drain():  # 读客户端消息只为及时发现断开，断开后结束推送
                    with contextlib.suppress(WebSocketDisconnect):
                        while True:
                            await websocket.receive_text()
                    tg.cancel_scope.cancel()

                tg.start_soon(pump)
                tg.start_soon(drain)
        except Exception:
            pass  # 发送失败 = 客户端已断开
        finally:
            studio.hub.unsubscribe(room_id, q)

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
