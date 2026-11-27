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

from . import trash, workspaces
from .config import AGENTS, DISPLAY, default_settings
from .discussion import conclusion_info, read_conclusion
from .room import RoomMismatch, Studio

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
MODELS_TIMEOUT = 120
SETTING_CHOICES = {"summarizer": AGENTS, "random_mode": ("multi", "single")}
DEFAULT_HOSTS = ("127.0.0.1", "localhost")
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
MAX_TEXT = 20000
WS_SWITCHED = 1012  # 切换工作区后关闭旧连接用的 WebSocket 关闭码（Service Restart）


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


async def _reaper(cur) -> None:
    while True:
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            await cur().reap_idle()  # 每次取当前工作区，切换后自动跟上


def _prepare(studio: Studio) -> None:
    """打开一个工作区时做的清理：上次崩溃残留的进程、过期的回收区记忆。"""
    studio.procman.cleanup_stale()
    studio.memory.purge_trash(30)


def _remember(ws: Path, recent_file: Path | None) -> list[str]:
    """写入最近工作区；写不进去（权限等）不影响使用。"""
    try:
        return workspaces.add_recent(ws, recent_file)
    except OSError:
        return workspaces.load_recent(recent_file)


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
               allowed_hosts=DEFAULT_HOSTS, studio_factory=Studio,
               recent_file: Path | None = None) -> FastAPI:
    """allowed_hosts：允许的 Host（不含端口）；测试里额外放行 testserver。
    studio_factory(workspace) 用于切换工作区时新建 Studio；recent_file 为 None 时用 workspaces.RECENT_FILE。

    当前 Studio 可以被替换（切换工作区），所以所有路由都在请求时通过 cur() 取当前的那个。"""
    holder = {"studio": studio or studio_factory(workspace)}
    retiring: set[Studio] = set()  # 正在关闭的旧 Studio（服务退出时兜底再关一次）
    sockets: dict[asyncio.Queue, Studio] = {}  # WebSocket 订阅队列 → 它所属的 Studio
    switch_lock = asyncio.Lock()
    picking = {"busy": False}  # 系统选择框同时只开一个

    def cur() -> Studio:
        return holder["studio"]

    def info() -> dict:
        return {"current": str(cur().paths.workspace), "recent": workspaces.load_recent(recent_file)}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        _prepare(cur())
        _remember(cur().paths.workspace, recent_file)
        reaper = asyncio.create_task(_reaper(cur))
        try:
            yield
        finally:
            reaper.cancel()
            await cur().shutdown()
            for old in list(retiring):
                await old.shutdown()

    app = FastAPI(title="AI 脑力工作室", lifespan=lifespan)
    app.add_middleware(LocalGuard, allowed_hosts=allowed_hosts)
    app.state.studio = cur()

    def room_or_404(room_id: int, s: Studio | None = None):
        try:
            return (s or cur()).room(room_id)
        except KeyError:
            raise HTTPException(404, "讨论室不存在") from None

    def kick_sockets(old: Studio, new_ws: str) -> None:
        """让连在旧工作区的 WebSocket 收到 workspace_changed 后关闭，前端据此重连。"""
        for q, s in list(sockets.items()):
            if s is not old:
                continue
            while not q.empty():
                q.get_nowait()
            q.put_nowait({"type": "workspace_changed", "workspace": new_ws})

    def agent_or_404(agent: str) -> str:
        if agent not in AGENTS:
            raise HTTPException(404, "未知 AI")
        return agent

    @app.get("/api/state")
    def state():
        s = cur()
        return {"workspace": str(s.paths.workspace),
                "processes": s.procman.running(),
                "settings": s.store.get_settings(),
                "agents": [{"id": a, "name": DISPLAY[a]} for a in AGENTS]}

    @app.get("/api/rooms")
    def rooms():
        return cur().store.list_rooms()

    @app.post("/api/rooms")
    def create_room(payload: dict = Body(...)):
        name = str(payload.get("name") or "").strip() or "新讨论室"
        return cur().store.create_room(name)

    def check_workspace(s: Studio, workspace: str | None) -> None:
        """改动类操作要带上前端以为的工作区；不对（已切换）直接 409。"""
        if workspace is None or not workspaces.same_path(workspace, s.paths.workspace):
            raise HTTPException(409, "工作区已切换，请刷新后再操作")

    def room_identity(s: Studio, name: str | None, created: float | None,
                      workspace: str | None) -> dict:
        """删除 / 预览要带上前端以为的讨论室（名字、创建时间）和工作区；工作区不对直接 409。"""
        check_workspace(s, workspace)
        return {"name": name, "created": created}

    @app.get("/api/rooms/{room_id}/delete-preview")
    def delete_preview(room_id: int, permanent: bool = False, name: str | None = None,
                       created: float | None = None, workspace: str | None = None):
        s = cur()
        try:
            return s.delete_preview(room_id, permanent, room_identity(s, name, created, workspace))
        except KeyError:
            raise HTTPException(404, "讨论室不存在") from None
        except RoomMismatch:
            raise HTTPException(409, "讨论室已变化（名字或创建时间对不上），请刷新后再删除") from None

    @app.delete("/api/rooms/{room_id}")
    async def delete_room(room_id: int, permanent: bool = False, name: str | None = None,
                          created: float | None = None, workspace: str | None = None):
        s = cur()
        try:
            return await s.delete_room(room_id, permanent, room_identity(s, name, created, workspace))
        except KeyError:
            raise HTTPException(404, "讨论室不存在") from None
        except RoomMismatch:
            raise HTTPException(409, "讨论室已变化（名字或创建时间对不上），请刷新后再删除") from None

    @app.get("/api/rooms/{room_id}/messages")
    def messages(room_id: int, after: int = 0):
        room_or_404(room_id)
        return cur().store.messages(room_id, after=after)

    @app.post("/api/rooms/{room_id}/messages", status_code=202)
    async def send(room_id: int, payload: dict = Body(...)):
        s = cur()
        room = room_or_404(room_id, s)
        text = str(payload.get("text") or "")
        if len(text.strip()) > MAX_TEXT:
            raise HTTPException(413, f"消息太长（上限 {MAX_TEXT} 字）")
        s.spawn(room.handle_user(text), room_id=room_id)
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
        studio = cur()
        room = room_or_404(room_id, studio)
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
        return cur().store.get_settings()

    @app.put("/api/settings")
    def put_settings(payload: dict = Body(...)):
        _check_settings(payload)
        return cur().store.update_settings(payload)

    @app.post("/api/stop-all")
    async def stop_all():
        s = cur()
        await s.stop_all()
        return {"ok": True, "processes": s.procman.running()}

    @app.get("/api/memory")
    def memory():
        return {a: cur().memory.list(a) for a in AGENTS}

    @app.get("/api/memory/trash")
    def memory_trash():
        return cur().memory.trash_list()

    @app.put("/api/memory/{agent}/{mid}")
    def memory_update(agent: str, mid: str, payload: dict = Body(...)):
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(422, "记忆内容不能为空")
        m = cur().memory.update(agent_or_404(agent), mid, content)
        if not m:
            raise HTTPException(404, "记忆不存在")
        return m

    @app.delete("/api/memory/{agent}/{mid}")
    def memory_delete(agent: str, mid: str):
        if not cur().memory.delete(agent_or_404(agent), mid):
            raise HTTPException(404, "记忆不存在")
        return {"ok": True}

    @app.post("/api/memory/{agent}/{mid}/restore")
    def memory_restore(agent: str, mid: str):
        if not cur().memory.restore(agent_or_404(agent), mid):
            raise HTTPException(404, "回收区里没有这条记忆")
        return {"ok": True}

    @app.get("/api/conclusions")
    def conclusions():
        items = (conclusion_info(p) for p in cur().paths.conclusions.glob("*.md"))
        return sorted((c for c in items if c), key=lambda c: c["mtime"], reverse=True)

    @app.get("/api/conclusions/{name}")
    def conclusion(name: str):
        base = cur().paths.conclusions.resolve()
        p = (base / name).resolve()
        if p.parent != base or p.suffix != ".md" or not p.is_file():
            raise HTTPException(404, "结论不存在")
        room_id, content = read_conclusion(p.read_text(encoding="utf-8"))
        return {"name": p.name, "content": content, "room_id": room_id}

    @app.delete("/api/conclusions/{name}")
    def conclusion_delete(name: str, permanent: bool = False, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        try:
            return trash.delete_conclusion(s.paths.conclusions, name, permanent)
        except KeyError:
            raise HTTPException(404, "结论不存在") from None

    # 回收站
    @contextlib.contextmanager
    def trash_errors():
        try:
            yield
        except KeyError:
            raise HTTPException(404, "回收站里没有这一项") from None
        except trash.TrashBusy:
            raise HTTPException(409, "这一项正在恢复或删除，请稍后再试") from None
        except trash.TrashError as e:
            raise HTTPException(422, str(e)) from None
        except OSError as e:
            raise HTTPException(500, f"文件操作失败：{e}") from None

    @app.get("/api/trash")
    def trash_list():
        s = cur()
        return {"rooms": s.list_trash(), "conclusions": trash.list_conclusion_trash(s.paths.conclusions)}

    @app.post("/api/trash/rooms/{trash_id}/restore")
    async def trash_restore_room(trash_id: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        with trash_errors():
            return await s.restore_room(trash_id)

    @app.delete("/api/trash/rooms/{trash_id}")
    async def trash_purge_room(trash_id: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        with trash_errors():
            return await s.purge_room_trash(trash_id)

    @app.post("/api/trash/conclusions/{name}/restore")
    def trash_restore_conclusion(name: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        with trash_errors():
            return trash.restore_conclusion(s.paths.conclusions, name)

    @app.delete("/api/trash/conclusions/{name}")
    def trash_purge_conclusion(name: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        with trash_errors():
            trash.purge_conclusion(s.paths.conclusions, name)
        return {"ok": True}

    @app.get("/api/workspaces")
    def get_workspaces():
        return info()

    @app.post("/api/workspace")
    async def switch_workspace(payload: dict = Body(...)):
        raw = payload.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(422, "path 必须是文件夹路径")
        target = Path(raw.strip()).expanduser()
        try:
            target = target.resolve()
            ok = target.is_dir()
        except (OSError, RuntimeError):
            ok = False
        if not ok:
            raise HTTPException(422, f"工作区不存在或不是文件夹：{raw}")
        async with switch_lock:  # 并发切换排队执行
            old = cur()
            if target == Path(old.paths.workspace).resolve():
                return info()
            # 先建好新的再关旧的：新工作区打不开时当前工作区原样保留
            try:
                new = studio_factory(target)
                _prepare(new)
            except Exception as e:
                raise HTTPException(422, f"无法打开工作区：{e}") from None
            holder["studio"] = app.state.studio = new  # 从这一刻起新请求都走新工作区
            retiring.add(old)
            try:
                kick_sockets(old, str(target))
                await old.shutdown()  # 取消旧任务、结束旧工作区的全部 AI 进程
            finally:
                retiring.discard(old)
            _remember(target, recent_file)
            return info()

    @app.post("/api/workspace/pick")
    async def pick_workspace():
        if picking["busy"]:
            raise HTTPException(409, "已经打开了一个选择文件夹的窗口")
        picking["busy"] = True
        try:
            return {"path": await workspaces.pick_folder()}
        except OSError as e:
            raise HTTPException(500, f"无法打开文件夹选择框：{e}") from None
        finally:
            picking["busy"] = False

    @app.websocket("/ws/rooms/{room_id}")
    async def ws(websocket: WebSocket, room_id: int):
        studio = cur()
        q = studio.hub.subscribe(room_id)  # 先订阅再握手，连上之后的事件一个不漏
        sockets[q] = studio
        try:
            await websocket.accept()
            async with anyio.create_task_group() as tg:
                async def pump():
                    while True:
                        ev = await q.get()
                        await websocket.send_json(ev)
                        if ev.get("type") == "workspace_changed":
                            await websocket.close(code=WS_SWITCHED)
                            tg.cancel_scope.cancel()
                            return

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
            sockets.pop(q, None)
            studio.hub.unsubscribe(room_id, q)

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
