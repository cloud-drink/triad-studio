from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from .config import AGENTS, DISPLAY, default_settings
from .room import Studio

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
MODELS_TIMEOUT = 120
SETTING_CHOICES = {"summarizer": AGENTS, "random_mode": ("multi", "single")}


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


def create_app(workspace: Path, studio: Studio | None = None) -> FastAPI:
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
        studio.spawn(room.handle_user(str(payload.get("text") or "")))
        return {"accepted": True}

    @app.post("/api/rooms/{room_id}/stop")
    async def stop(room_id: int):
        await room_or_404(room_id).stop()
        return {"ok": True}

    @app.get("/api/rooms/{room_id}/agents")
    def agents(room_id: int):
        return room_or_404(room_id).agent_info()

    @app.put("/api/rooms/{room_id}/agents/{agent}")
    def set_agent(room_id: int, agent: str, payload: dict = Body(...)):
        room = room_or_404(room_id)
        agent_or_404(agent)
        room.set_model(agent, payload.get("model") or None, payload.get("effort") or None)
        return next(a for a in room.agent_info() if a["id"] == agent)

    @app.get("/api/rooms/{room_id}/models/{agent}")
    async def models(room_id: int, agent: str):
        room = room_or_404(room_id)
        agent_or_404(agent)
        try:
            found = await asyncio.wait_for(room.adapter(agent).list_models(), MODELS_TIMEOUT)
            ms = [m.to_dict() for m in found]
        except Exception as e:
            return {"models": studio.cached_models(agent), "cached": True,
                    "error": str(e) or type(e).__name__}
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
        m = studio.memory.update(agent_or_404(agent), mid, str(payload.get("content") or ""))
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
                text = p.read_text(encoding="utf-8")
                mtime = p.stat().st_mtime
            except OSError:
                continue
            first = text.splitlines()[0] if text.strip() else ""
            out.append({"name": p.name, "title": first.lstrip("# ").strip() or p.stem, "mtime": mtime})
        return sorted(out, key=lambda c: c["mtime"], reverse=True)

    @app.get("/api/conclusions/{name}")
    def conclusion(name: str):
        base = studio.paths.conclusions.resolve()
        p = (base / name).resolve()
        if p.parent != base or p.suffix != ".md" or not p.is_file():
            raise HTTPException(404, "结论不存在")
        return {"name": p.name, "content": p.read_text(encoding="utf-8")}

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
