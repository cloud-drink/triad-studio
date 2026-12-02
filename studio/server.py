from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import sys
import time
import traceback
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (
    bus as bus_mod,
    coding,
    commands,
    context,
    extensions,
    mcp_install,
    memory as memory_mod,
    quotas,
    trash,
    workspaces,
    worktree,
)
from .config import AGENTS, DISPLAY, PERMISSION_MODES, default_settings
from .discussion import conclusion_info, read_conclusion
from .room import RoomMismatch, Studio, WorkspaceLocked

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
MODELS_TIMEOUT = 120
SETTING_CHOICES = {
    "default_agent": AGENTS,
    "summarizer": AGENTS,
    "random_mode": ("multi", "single"),
    "permission_mode": PERMISSION_MODES,
}
DEFAULT_HOSTS = ("127.0.0.1", "localhost")
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
MAX_TEXT = 20000
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".avif": "image/avif", ".bmp": "image/bmp", ".svg": "image/svg+xml"}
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


async def _reaper(get_studios, enforce_budget) -> None:
    while True:
        await asyncio.sleep(30)
        with contextlib.suppress(Exception):
            for s in list(get_studios()):
                await s.reap_idle()
            await enforce_budget(reserve=0)


def _peek_cold_rooms(ws: Path) -> list[dict]:
    """只读探测未打开项目的讨论室列表（不创建 .studio、不抢占 .instance.lock）。"""
    db_path = ws / ".studio" / "studio.db"
    if not db_path.is_file():
        return []
    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT r.id, r.name, r.created, "
            "COALESCE(MAX(m.created), r.created) AS last_activity, "
            "COUNT(m.id) AS message_count "
            "FROM rooms r LEFT JOIN messages m ON m.room_id = r.id "
            "GROUP BY r.id ORDER BY last_activity DESC, r.id DESC"
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "name": str(r["name"] or ""),
                "created": float(r["created"] or 0),
                "last_activity": float(r["last_activity"] or r["created"] or 0),
                "message_count": int(r["message_count"] or 0),
                "busy": [],
            }
            for r in rows
        ]
    except Exception:
        return []
    finally:
        if con is not None:
            with contextlib.suppress(Exception):
                con.close()


async def _prepare(studio: Studio) -> None:
    """打开一个工作区时做的清理：上次崩溃残留的进程、过期的回收区记忆、worktree/分支核对恢复与过期上下文归档回收。"""
    studio.procman.cleanup_stale()
    studio.memory.purge_trash(30)
    await coding.reconcile_startup(studio)
    active_ids = {
        t["id"]
        for t in studio.store.list_coding_tasks()
        if t.get("status") in ("running", "awaiting_review")
    }
    context.prune_expired(studio.paths.context, active_task_ids=active_ids)
    if studio.store.get_settings().get("auto_split_rules", True):
        with contextlib.suppress(Exception):
            context.auto_split_oversized_rules(studio.paths.workspace, studio.paths.backups)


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


class _RevalidatingStatic(StaticFiles):
    """前端静态资源每次都向本地服务端校验（ETag 命中仅回 304），避免升级后浏览器 / WKWebView 继续用旧的 JS、CSS 与图标。"""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def _snippet(text: str, q: str, width: int = 60) -> str:
    """命中位置前后各取一段，供搜索结果预览。"""
    flat = " ".join((text or "").split())
    i = flat.lower().find((q or "").lower().strip())
    if i < 0:
        return flat[: width * 2]
    start = max(0, i - width)
    end = min(len(flat), i + len(q) + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


def create_app(workspace: Path, studio: Studio | None = None,
               allowed_hosts=DEFAULT_HOSTS, studio_factory=Studio,
               recent_file: Path | None = None, bus_sock: Path | None = None) -> FastAPI:
    """allowed_hosts：允许的 Host（不含端口）；测试里额外放行 testserver。
    studio_factory(workspace) 用于切换工作区时新建 Studio；recent_file 为 None 时用 workspaces.RECENT_FILE。

    当前 Studio 可以被替换（切换工作区），所以所有路由都在请求时通过 cur() 取当前的那个。"""
    init_studio = studio or studio_factory(workspace)
    init_key = Path(init_studio.paths.workspace).resolve()
    pool: dict[Path, Studio] = {init_key: init_studio}  # 多项目热驻留池：跨项目切换不杀进程，退出时统一清光
    holder = {"studio": init_studio}
    retiring: set[Studio] = set()  # 正在关闭的旧 Studio（服务退出时兜底再关一次）
    sockets: dict[asyncio.Queue, Studio] = {}  # WebSocket 订阅队列 → 它所属的 Studio
    switch_lock = asyncio.Lock()
    budget_lock = asyncio.Lock()
    picking = {"busy": False}  # 系统选择框同时只开一个

    def cur() -> Studio:
        return holder["studio"]

    def all_studios() -> list[Studio]:
        return list(pool.values())

    async def enforce_process_budget(*, reserve: int = 0, exclude: tuple[int, str] | None = None) -> None:
        """全局常驻进程上限控制（LRU）：超出 max_resident_procs 时仅回收最久未用的空闲进程，绝不打断正在回复的会话。"""
        async with budget_lock:
            try:
                limit = max(1, int(cur().store.get_settings().get("max_resident_procs") or 3))
            except Exception:
                limit = 3
            total = sum(s.running_count() for s in all_studios())
            if total + reserve <= limit:
                return
            candidates: list[tuple[float, Studio, object, str, object]] = []
            for s in all_studios():
                for ts, rm, ag, ad in s.idle_adapters():
                    if exclude is not None and s is cur() and (rm.id, ag) == exclude:
                        continue
                    candidates.append((ts, s, rm, ag, ad))
            candidates.sort(key=lambda x: x[0])
            for _, _, _, _, ad in candidates:
                if total + reserve <= limit:
                    break
                with contextlib.suppress(Exception):
                    await ad.close()
                total -= 1

    # 测试环境默认把 Unix Socket 放在测试临时目录内，绝不触碰本机 ~/.ai-studio/*.sock
    is_test = "testserver" in set(allowed_hosts)
    eff_sock = bus_sock
    if eff_sock is None:
        eff_sock = (Path(workspace) / ".studio" / "studio-bus.sock") if is_test else bus_mod.STUDIO_BUS_SOCK
    mirror_target = None if (is_test or bus_sock is not None) else bus_mod.DESKTOP_BUS_SOCK
    hist_file = None if (is_test or bus_sock is not None) else bus_mod.BUS_HISTORY_FILE
    def studio_for(ws: str | None) -> Studio | None:
        if not ws:
            return cur()
        try:
            key = Path(ws).expanduser().resolve()
        except (OSError, RuntimeError):
            return None
        return pool.get(key)

    bus = bus_mod.MessageBus(
        eff_sock,
        get_studio=cur,
        get_studio_for=studio_for,
        mirror_to=mirror_target,
        history_path=hist_file,
    )
    desktop_fallback_bus: bus_mod.MessageBus | None = None

    def _wire_studio(st: Studio) -> None:
        st.bus = bus
        st.before_adapter_start = lambda exclude=None: enforce_process_budget(reserve=1, exclude=exclude)

    _wire_studio(init_studio)

    def info() -> dict:
        return {"current": str(cur().paths.workspace), "recent": workspaces.load_recent(recent_file)}

    def _global_running_procs() -> list[dict]:
        out: list[dict] = []
        for s in all_studios():
            ws_name = Path(s.paths.workspace).name
            for p in s.procman.running():
                out.append({**p, "workspace": ws_name})
        return out

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal desktop_fallback_bus
        await bus.start()
        if not is_test and bus_sock is None:
            if not bus_mod.is_socket_alive(bus_mod.DESKTOP_BUS_SOCK):
                desktop_fallback_bus = bus_mod.MessageBus(
                    bus_mod.DESKTOP_BUS_SOCK,
                    history_path=bus_mod.BUS_HISTORY_FILE,
                    mailbox_path=bus_mod.DESKTOP_MAILBOX_FILE,
                )
                await desktop_fallback_bus.start()
        await _prepare(cur())
        _remember(cur().paths.workspace, recent_file)
        reaper = asyncio.create_task(_reaper(all_studios, enforce_process_budget))
        try:
            yield
        finally:
            reaper.cancel()
            if desktop_fallback_bus is not None:
                await desktop_fallback_bus.close()
                desktop_fallback_bus = None
            await bus.close()
            # 硬红线：退出时遍历所有已挂载项目池与 retiring，清光全部 AI 进程及子进程
            seen: set[int] = set()
            for st in [*all_studios(), *list(retiring)]:
                if id(st) not in seen:
                    seen.add(id(st))
                    with contextlib.suppress(Exception):
                        await st.shutdown()
            pool.clear()

    app = FastAPI(title="AI 脑力工作室", lifespan=lifespan)
    app.add_middleware(LocalGuard, allowed_hosts=allowed_hosts)
    app.state.studio = cur()
    app.state.bus = bus

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        print(f"[studio] 500 on {request.method} {request.url.path}: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)
        msg = str(exc).strip()
        detail = f"服务端内部错误（{type(exc).__name__}）" + (f"：{msg[:240]}" if msg else "")
        return JSONResponse({"detail": detail}, status_code=500)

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
                "processes": _global_running_procs(),
                "settings": s.store.get_settings(),
                "agents": [{"id": a, "name": DISPLAY[a]} for a in AGENTS]}

    @app.get("/api/rooms")
    def rooms():
        return cur().store.list_rooms()

    @app.post("/api/rooms")
    def create_room(payload: dict = Body(...)):
        s = cur()
        name = str(payload.get("name") or "").strip() or "新讨论室"
        nm_in = payload.get("native_memory")
        nm_cfg = None
        if isinstance(nm_in, dict) and nm_in.get("enabled"):
            items = memory_mod.discover_native_memories(s.paths.workspace)
            valid = {it["id"] for it in items}
            raw_ids = nm_in.get("item_ids")
            if isinstance(raw_ids, list):
                picked = [i for i in raw_ids if isinstance(i, str) and i in valid]
            else:
                picked = [it["id"] for it in items if it.get("matches_workspace")]
            nm_cfg = {"enabled": bool(picked), "item_ids": picked}
        return s.store.create_room(name, native_memory=nm_cfg)

    @app.get("/api/native-memory")
    def native_memory_discover():
        items = memory_mod.discover_native_memories(cur().paths.workspace)
        return {
            "items": items,
            "counts": memory_mod.summarize_native_memories(items),
            "read_only": True,
        }

    @app.get("/api/rooms/{room_id}/native-memory")
    def room_native_memory_get(room_id: int):
        return room_or_404(room_id).native_memory_state()

    @app.put("/api/rooms/{room_id}/native-memory")
    async def room_native_memory_put(room_id: int, payload: dict = Body(...)):
        s = cur()
        if "workspace" in payload and payload.get("workspace") is not None:
            check_workspace(s, str(payload.get("workspace")))
        room = room_or_404(room_id, s)
        enabled = bool(payload.get("enabled"))
        item_ids = payload.get("item_ids")
        if not isinstance(item_ids, list):
            item_ids = []
        return room.set_native_memory(enabled, item_ids)

    def check_workspace(s: Studio, workspace: str | None) -> None:
        """核对前端请求所指的工作区；已切换时直接返回 409。"""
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

    @app.patch("/api/rooms/{room_id}")
    async def rename_room(room_id: int, payload: dict = Body(...)):
        room = room_or_404(room_id)
        name = " ".join(str(payload.get("name") or "").split())[:60]
        if not name:
            raise HTTPException(422, "讨论室名称不能为空")
        return room.rename(name)

    @app.get("/api/rooms/{room_id}/export")
    def export_room(room_id: int):
        room = room_or_404(room_id)
        md = room.export_markdown()
        fname = quote(f"{room.name}.md")
        return Response(md, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})

    @app.get("/api/search")
    def search(q: str = "", room_id: int | None = None, limit: int = 50):
        return {"query": q, "results": [
            {"id": m["id"], "room_id": m["room_id"], "room_name": m["room_name"], "author": m["author"],
             "kind": m["kind"], "created": m["created"], "snippet": _snippet(m["content"], q)}
            for m in cur().store.search_messages(q, room_id=room_id, limit=limit)]}

    @app.get("/api/rooms/{room_id}/messages")
    async def messages(room_id: int, after: int = 0, before: int = 0, limit: int = 1000):
        return room_or_404(room_id).messages(after=after, before=before, limit=limit)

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
    async def put_settings(payload: dict = Body(...)):
        _check_settings(payload)
        updated = cur().store.update_settings(payload)
        if "max_resident_procs" in payload:
            await enforce_process_budget(reserve=0)
        return updated

    @app.post("/api/stop-all")
    async def stop_all():
        for s in all_studios():
            await s.stop_all()
        return {"ok": True, "processes": _global_running_procs()}

    @app.post("/api/rooms/{room_id}/prewarm")
    async def prewarm_room(room_id: int, payload: dict = Body(default={})):
        s = cur()
        room = room_or_404(room_id, s)
        cfg = s.store.get_settings()
        force = bool((payload or {}).get("force"))
        if not force and not cfg.get("prewarm_lead", True):
            return {"ok": True, "skipped": True, "reason": "prewarm_disabled"}
        req_agent = (payload or {}).get("agent")
        target = req_agent if req_agent in AGENTS else (
            cfg.get("default_agent") if cfg.get("default_agent") in AGENTS else "claude"
        )
        ad = room.adapter(target)
        if ad.running:
            room.last_used[target] = time.time()
            return {"ok": True, "agent": target, "running": True, "prewarmed": False}
        s.spawn(room.prewarm(target), room_id=room_id)
        return {"ok": True, "agent": target, "running": False, "starting": True}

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

    @app.get("/api/workspace/image")
    def workspace_image(request: Request, workspace: str, path: str = Query(max_length=4096)):
        if (request.headers.get("sec-fetch-site") != "same-origin" or
                request.headers.get("sec-fetch-dest") != "image"):
            raise HTTPException(403, "请在工作室内预览图片")
        s = cur()
        check_workspace(s, workspace)
        root = s.paths.workspace.resolve()
        try:
            image = (root / path).resolve(strict=True)
            relative = image.relative_to(root)
            media_type = IMAGE_TYPES.get(image.suffix.lower())
            if not media_type or any(part.startswith(".") for part in relative.parts) or not image.is_file():
                raise ValueError
        except (OSError, ValueError, RuntimeError):
            raise HTTPException(404, "工作区图片不存在") from None
        return FileResponse(image, media_type=media_type, headers={
            "Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        })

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

    # 第二期：协作写代码（串行写代码 / 并行 git worktree）
    @app.get("/api/coding/git")
    async def coding_git():
        return await worktree.git_info(cur().paths.workspace)

    @app.get("/api/workspace/diff")
    async def workspace_diff():
        """返回当前工作区的实时未提交代码改动（按文件列表与 Unified Diff 原文，供终端风格折叠查看）。"""
        ws = cur().paths.workspace
        git = await worktree.git_info(ws)
        if not git.get("is_git") or git.get("error"):
            return {
                "is_git": bool(git.get("is_git")),
                "branch": git.get("branch") or "",
                "head": git.get("head") or "",
                "error": git.get("error") or "当前目录不是 Git 仓库",
                "has_changes": False,
                "files": [],
                "diff_stat": "",
                "diff_text": "",
            }
        diff = await worktree.collect_diff(ws)
        return {
            "is_git": True,
            "branch": git.get("branch") or "",
            "head": git.get("head") or "",
            "error": None,
            "has_changes": bool(diff.get("has_changes")),
            "files": diff.get("files") or [],
            "diff_stat": diff.get("stat") or "",
            "diff_text": diff.get("diff") or "",
        }

    @app.get("/api/workspace/summary")
    async def workspace_summary():
        """右侧工作区 Inspector 面板的一次性轻量汇总（Git 分支/改动统计、近期结论、扩展计数）。"""
        s = cur()
        ws = s.paths.workspace
        git = await worktree.git_info(ws)
        changes = {"files": 0, "added": 0, "deleted": 0, "top_files": []}
        if git.get("is_git") and not git.get("error") and git.get("dirty"):
            try:
                diff = await worktree.collect_diff(ws)
                files = diff.get("files") or []
                changes = {
                    "files": len(files),
                    "added": sum(int(f.get("added") or 0) for f in files),
                    "deleted": sum(int(f.get("deleted") or 0) for f in files),
                    "top_files": [
                        {"path": f.get("path", ""), "status": f.get("status", "M"),
                         "added": int(f.get("added") or 0), "deleted": int(f.get("deleted") or 0)}
                        for f in files[:6]
                    ],
                }
            except Exception:
                pass
        concl_items = (conclusion_info(p) for p in s.paths.conclusions.glob("*.md"))
        recent_conclusions = sorted((c for c in concl_items if c), key=lambda c: c["mtime"], reverse=True)[:5]
        ext_counts = extensions.list_extensions(ws)["counts"]
        home = Path.home()
        try:
            parent_disp = "~/" + ws.parent.resolve().relative_to(home.resolve()).as_posix()
            if parent_disp == "~/":
                parent_disp = "~"
        except ValueError:
            parent_disp = str(ws.parent)
        return {
            "workspace": str(ws),
            "name": ws.name or str(ws),
            "parent": parent_disp,
            "git": git,
            "changes": changes,
            "conclusions": recent_conclusions,
            "extensions": ext_counts,
            "rules": context.inspect_rule_files(ws, s.paths.backups),
        }

    @app.get("/api/workspace/rules")
    def workspace_rules():
        s = cur()
        return {
            **context.inspect_rule_files(s.paths.workspace, s.paths.backups),
            "auto_split_rules": bool(s.store.get_settings().get("auto_split_rules", True)),
        }

    @app.post("/api/workspace/rules/split")
    def workspace_rules_split(payload: dict = Body(default={})):
        s = cur()
        if "workspace" in payload and payload.get("workspace") is not None:
            check_workspace(s, str(payload.get("workspace")))
        rel = payload.get("rel_path")
        force = bool(payload.get("force", False))
        if isinstance(rel, str) and rel.strip():
            res = context.split_rule_file(s.paths.workspace, s.paths.backups, rel.strip(), force=force)
            splits = [res] if res else []
        else:
            splits = context.auto_split_oversized_rules(s.paths.workspace, s.paths.backups)
        return {
            "splits": splits,
            "rules": context.inspect_rule_files(s.paths.workspace, s.paths.backups),
        }

    @app.post("/api/workspace/rules/restore")
    def workspace_rules_restore(payload: dict = Body(...)):
        s = cur()
        if "workspace" in payload and payload.get("workspace") is not None:
            check_workspace(s, str(payload.get("workspace")))
        bid = str(payload.get("backup_id") or "").strip()
        if not bid:
            raise HTTPException(422, "缺少 backup_id")
        try:
            res = context.restore_rule_backup(s.paths.workspace, s.paths.backups, bid)
        except KeyError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(403, str(e)) from None
        return {
            **res,
            "rules": context.inspect_rule_files(s.paths.workspace, s.paths.backups),
        }

    @app.get("/api/coding/tasks")
    def coding_tasks(room_id: int | None = None):
        return cur().store.list_coding_tasks(room_id=room_id)

    @app.get("/api/coding/tasks/{task_id}")
    async def coding_task_detail(task_id: str):
        s = cur()
        task = s.store.get_coding_task(task_id, include_diff=True)
        if not task:
            raise HTTPException(404, "协作写代码任务不存在")
        return await coding.enrich_task_detail(s, task)

    @app.post("/api/coding/tasks", status_code=202)
    async def create_coding_task(payload: dict = Body(...)):
        s = cur()
        check_workspace(s, payload.get("workspace"))
        room_id = payload.get("room_id")
        if not isinstance(room_id, int) or isinstance(room_id, bool):
            raise HTTPException(422, "room_id 必须是整数")
        room = room_or_404(room_id, s)
        mode = str(payload.get("mode") or "")
        prompt = str(payload.get("prompt") or "")
        if len(prompt.strip()) > MAX_TEXT:
            raise HTTPException(413, f"任务描述太长（上限 {MAX_TEXT} 字）")
        agents = payload.get("agents")
        if agents is not None and (not isinstance(agents, list) or not all(isinstance(a, str) for a in agents)):
            raise HTTPException(422, "agents 必须是 AI 名称列表")
        roles = payload.get("roles")
        if roles is not None and (not isinstance(roles, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in roles.items()
        )):
            raise HTTPException(422, "roles 必须是 {agent: role} 字典")
        agent_prompts = payload.get("agent_prompts")
        if agent_prompts is not None:
            if not isinstance(agent_prompts, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in agent_prompts.items()
            ):
                raise HTTPException(422, "agent_prompts 必须是 {agent: string} 字典")
            if any(len(v.strip()) > MAX_TEXT for v in agent_prompts.values()):
                raise HTTPException(413, f"单个 AI 的任务或提示词太长（上限 {MAX_TEXT} 字）")
        permissions = payload.get("permissions")
        if permissions is not None and (not isinstance(permissions, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in permissions.items()
        )):
            raise HTTPException(422, "permissions 必须是 {agent: permission} 字典")
        leader = payload.get("leader")
        if leader is not None and not isinstance(leader, str):
            raise HTTPException(422, "leader 必须是 AI 名称字符串")
        isolated = payload.get("isolated")
        if isolated is not None and not isinstance(isolated, bool):
            raise HTTPException(422, "isolated 必须是布尔值")
        rounds = payload.get("rounds", 3 if mode == "leader" else 2)
        if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 1 or rounds > 5:
            raise HTTPException(422, "rounds 必须是 1 到 5 的整数")
        try:
            return await coding.start_coding_task(
                room, mode, prompt, agents, rounds,
                roles=roles, agent_prompts=agent_prompts,
                permissions=permissions, leader=leader,
                isolated=isolated, announce_user=True,
            )
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        except worktree.GitError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/coding/tasks/{task_id}/candidates/{agent}/merge")
    async def coding_merge(task_id: str, agent: str, workspace: str | None = None,
                           payload: dict | None = Body(default=None)):
        s = cur()
        check_workspace(s, workspace)
        agent_or_404(agent)
        body = payload if isinstance(payload, dict) else {}
        expected_branch = _opt_str(body, "expected_branch") if "expected_branch" in body else None
        expected_base_head = _opt_str(body, "expected_base_head") if "expected_base_head" in body else None
        expected_candidate_sha = _opt_str(body, "expected_candidate_sha") if "expected_candidate_sha" in body else None
        try:
            return await coding.merge_candidate(
                s, task_id, agent,
                expected_branch=expected_branch,
                expected_base_head=expected_base_head,
                expected_candidate_sha=expected_candidate_sha,
            )
        except KeyError:
            raise HTTPException(404, "任务或候选分支不存在") from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        except worktree.GitError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/coding/tasks/{task_id}/candidates/{agent}/discard")
    async def coding_discard(task_id: str, agent: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        agent_or_404(agent)
        try:
            return await coding.discard_candidate(s, task_id, agent)
        except KeyError:
            raise HTTPException(404, "任务或候选分支不存在") from None

    @app.post("/api/coding/tasks/{task_id}/cleanup")
    async def coding_cleanup(task_id: str, workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        try:
            return await coding.cleanup_task(s, task_id)
        except KeyError:
            raise HTTPException(404, "任务不存在") from None

    @app.get("/api/commands")
    def list_commands():
        s = cur()
        ext = extensions.list_extensions(s.paths.workspace)
        skill_cmds = [
            {
                "name": f"/技能 {sk['name']}",
                "aliases": [f"/skill {sk['name']}"],
                "category": "项目技能" if sk["scope"] == "project" else "全局技能",
                "insert": f"/技能 {sk['name']} ",
                "hint": "@ai 任务",
                "desc": sk["description"][:64] or sk["title"],
                "scope": sk["scope"],
            }
            for sk in ext["skills"][:40]
        ]
        return {"builtin": commands.BUILTIN_COMMANDS, "skills": skill_cmds}

    @app.post("/api/rooms/{room_id}/reset")
    async def reset_room_sessions(room_id: int, payload: dict | None = Body(default=None)):
        room = room_or_404(room_id)
        body = payload if isinstance(payload, dict) else {}
        agents_list = body.get("agents")
        if agents_list is not None and (not isinstance(agents_list, list) or not all(isinstance(a, str) for a in agents_list)):
            raise HTTPException(422, "agents 必须是 AI 名称列表")
        async with room.lock:
            await room.reset_sessions(agents_list)
        return {"ok": True, "agents": room.agent_info()}

    # 扩展中心：Skill / Plugin / MCP 查看与严格项目级写入隔离
    @app.get("/api/extensions")
    def get_extensions():
        return extensions.list_extensions(cur().paths.workspace)

    @app.get("/api/extensions/detail")
    def get_extension_detail(kind: str, scope: str, provider: str, name: str):
        try:
            return extensions.get_extension_detail(
                cur().paths.workspace, kind=kind, scope=scope, provider=provider, name=name,
            )
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None
        except extensions.ExtensionNotFoundError as e:
            raise HTTPException(404, str(e)) from None

    @app.put("/api/extensions/skills/{name}")
    def put_project_skill(name: str, payload: dict = Body(...)):
        s = cur()
        check_workspace(s, payload.get("workspace"))
        try:
            return extensions.save_project_skill(
                s.paths.workspace,
                name=name,
                content=str(payload.get("content") or ""),
                provider=str(payload.get("provider") or "shared"),
                description=str(payload.get("description") or ""),
                scope=str(payload.get("scope") or "project"),
            )
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/extensions/skills/{name}")
    def del_project_skill(name: str, scope: str = "project", provider: str = "shared",
                          workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        try:
            return extensions.delete_project_skill(
                s.paths.workspace, name=name, provider=provider, scope=scope,
            )
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None
        except extensions.ExtensionNotFoundError as e:
            raise HTTPException(404, str(e)) from None

    @app.put("/api/extensions/plugins/{name}")
    def put_project_plugin(name: str, payload: dict = Body(...)):
        s = cur()
        check_workspace(s, payload.get("workspace"))
        try:
            return extensions.save_project_plugin(
                s.paths.workspace,
                name=name,
                provider=str(payload.get("provider") or "claude"),
                display_name=str(payload.get("displayName") or payload.get("display_name") or name),
                description=str(payload.get("description") or ""),
                version=str(payload.get("version") or "0.1.0"),
                enabled=bool(payload.get("enabled", True)),
                scope=str(payload.get("scope") or "project"),
            )
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/extensions/plugins/{name}")
    def del_project_plugin(name: str, scope: str = "project", provider: str = "claude",
                           workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        try:
            return extensions.delete_project_plugin(
                s.paths.workspace, name=name, provider=provider, scope=scope,
            )
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None
        except extensions.ExtensionNotFoundError as e:
            raise HTTPException(404, str(e)) from None

    @app.put("/api/extensions/mcps/{name}")
    def put_project_mcp(name: str, payload: dict = Body(...)):
        s = cur()
        check_workspace(s, payload.get("workspace"))
        raw_args = payload.get("args")
        if raw_args is not None and not isinstance(raw_args, list):
            raise HTTPException(422, "args 必须是字符串数组")
        raw_env = payload.get("env")
        if raw_env is not None and not isinstance(raw_env, dict):
            raise HTTPException(422, "env 必须是键值对对象")
        try:
            return extensions.save_project_mcp(
                s.paths.workspace,
                name=name,
                transport=str(payload.get("transport") or "stdio"),
                command=str(payload.get("command") or ""),
                args=raw_args,
                url=str(payload.get("url") or ""),
                env=raw_env,
                enabled=bool(payload.get("enabled", True)),
                scope=str(payload.get("scope") or "project"),
            )
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/extensions/mcps/{name}")
    def del_project_mcp(name: str, scope: str = "project", workspace: str | None = None):
        s = cur()
        check_workspace(s, workspace)
        try:
            return extensions.delete_project_mcp(s.paths.workspace, name=name, scope=scope)
        except extensions.ExtensionPermissionError as e:
            raise HTTPException(403, str(e)) from None
        except extensions.ExtensionValidationError as e:
            raise HTTPException(422, str(e)) from None
        except extensions.ExtensionNotFoundError as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/api/workspaces")
    def get_workspaces():
        return info()

    @app.get("/api/projects")
    def get_projects():
        """返回多项目树（Projects）：含当前与最近项目及其讨论室、最近活跃时间与后台运行态。"""
        cur_ws = Path(cur().paths.workspace).resolve()
        recent = workspaces.load_recent(recent_file)
        ordered_paths: list[Path] = []
        seen: set[Path] = set()
        for raw in [str(cur_ws), *recent]:
            try:
                p = Path(raw).expanduser().resolve()
            except (OSError, RuntimeError):
                continue
            if p not in seen and p.is_dir():
                seen.add(p)
                ordered_paths.append(p)
        projects: list[dict] = []
        for p in ordered_paths:
            pooled = pool.get(p)
            if pooled is not None and not pooled.closed:
                busy_map = pooled.busy_rooms()
                raw_rooms = pooled.store.list_rooms()
                rooms_out = [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "created": r.get("created") or 0,
                        "last_activity": r.get("last_activity") or r.get("created") or 0,
                        "message_count": r.get("message_count") or 0,
                        "busy": busy_map.get(r["id"], []),
                    }
                    for r in raw_rooms
                ]
                rooms_out.sort(key=lambda x: (x["last_activity"], x["id"]), reverse=True)
                projects.append({
                    "path": str(p),
                    "name": p.name or str(p),
                    "active": p == cur_ws,
                    "loaded": True,
                    "running_count": pooled.running_count(),
                    "busy_count": sum(len(v) for v in busy_map.values()),
                    "rooms": rooms_out,
                })
            else:
                projects.append({
                    "path": str(p),
                    "name": p.name or str(p),
                    "active": p == cur_ws,
                    "loaded": False,
                    "running_count": 0,
                    "busy_count": 0,
                    "rooms": _peek_cold_rooms(p),
                })
        return {"current": str(cur_ws), "projects": projects}

    @app.delete("/api/projects")
    async def remove_project(payload: dict = Body(...)):
        """从 Projects 列表中移除项目；若已在热池中则释放其进程与锁。"""
        raw = payload.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(422, "path 必须是文件夹路径")
        target = Path(raw.strip()).expanduser().resolve()
        async with switch_lock:
            cur_ws = Path(cur().paths.workspace).resolve()
            if target == cur_ws:
                # 若还有其他项目，先自动切过去再关当前项目
                others = [
                    Path(p).expanduser().resolve()
                    for p in workspaces.load_recent(recent_file)
                    if Path(p).expanduser().resolve() != cur_ws and Path(p).is_dir()
                ]
                if not others:
                    raise HTTPException(409, "不能移除唯一打开的当前项目")
                next_ws = others[0]
                if next_ws in pool and not pool[next_ws].closed:
                    nxt = pool[next_ws]
                else:
                    nxt = studio_factory(next_ws)
                    _wire_studio(nxt)
                    await _prepare(nxt)
                    pool[next_ws] = nxt
                old = cur()
                holder["studio"] = app.state.studio = nxt
                kick_sockets(old, str(next_ws))
            removed = pool.pop(target, None)
            if removed is not None:
                retiring.add(removed)
                try:
                    await removed.shutdown()
                finally:
                    retiring.discard(removed)
            with contextlib.suppress(OSError):
                workspaces.remove_recent(target, recent_file)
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
            # 热驻留池：目标已在池中直接复用，否则懒加载打开；旧项目保留在池中继续跑后台任务
            existing = pool.get(target)
            if existing is not None and not existing.closed:
                new = existing
            else:
                try:
                    new = studio_factory(target)
                    _wire_studio(new)
                    await _prepare(new)
                except WorkspaceLocked as e:
                    raise HTTPException(409, str(e)) from None
                except Exception as e:
                    raise HTTPException(422, f"无法打开工作区：{e}") from None
                pool[target] = new
            holder["studio"] = app.state.studio = new  # 从这一刻起新请求都走新工作区
            kick_sockets(old, str(target))
            _remember(target, recent_file)
            await enforce_process_budget(reserve=0)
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

    @app.get("/api/bus")
    def get_bus():
        return {
            "online": True,
            "sock": str(bus.sock_path),
            "desktop_peers": bus.desktop_peers(),
            "flights": bus.recent_flights(limit=40),
            "mcp_clients": mcp_install.desktop_mcp_status(),
        }

    @app.post("/api/bus/mcp-client")
    def toggle_bus_mcp_client(payload: dict = Body(...)):
        agent = agent_or_404(str(payload.get("agent") or ""))
        enabled = bool(payload.get("enabled"))
        try:
            clients = mcp_install.set_desktop_mcp(agent, enabled, sock_path=bus_mod.DESKTOP_BUS_SOCK)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(422, str(exc)) from None
        return {"ok": True, "mcp_clients": clients}

    @app.get("/api/quotas")
    def get_quotas():
        return quotas.collect_quotas()

    @app.post("/api/quotas/refresh")
    async def refresh_quotas():
        return await quotas.refresh_quotas_async()

    _SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache"}
    _PINNED_DOCS = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md", "README.md", "docs/progress.md")

    def _safe_ws_file(root: Path, rel: str) -> tuple[Path, str]:
        raw = (rel or "").strip().lstrip("/")
        if not raw or ".." in Path(raw).parts:
            raise HTTPException(400, "文件路径不合法")
        resolved_root = root.resolve()
        target = (resolved_root / raw).resolve()
        try:
            rel_posix = target.relative_to(resolved_root).as_posix()
        except ValueError:
            raise HTTPException(403, "禁止访问工作区外的文件") from None
        if ".git" in Path(rel_posix).parts:
            raise HTTPException(403, "禁止读写 .git 内部文件")
        return target, rel_posix

    @app.get("/api/workspace/files")
    def workspace_files(dir: str = ""):
        s = cur()
        root = s.paths.workspace.resolve()
        base = root
        rel_dir = ""
        if dir.strip():
            base, rel_dir = _safe_ws_file(root, dir)
            if not base.is_dir():
                raise HTTPException(404, "目录不存在")
        pinned: list[dict] = []
        if not rel_dir:
            seen_pin: set[str] = set()
            for rel in _PINNED_DOCS:
                p = root / rel
                if p.is_file() and rel not in seen_pin:
                    seen_pin.add(rel)
                    st = p.stat()
                    pinned.append({"path": rel, "name": p.name, "size": st.st_size, "kb": round(st.st_size / 1024, 1)})
            docs_dir = root / "docs"
            if docs_dir.is_dir():
                for p in sorted(docs_dir.glob("*-status.md")) + sorted(docs_dir.glob("*-history.md")):
                    rel = p.relative_to(root).as_posix()
                    if p.is_file() and rel not in seen_pin:
                        seen_pin.add(rel)
                        st = p.stat()
                        pinned.append({"path": rel, "name": rel, "size": st.st_size, "kb": round(st.st_size / 1024, 1)})
        entries: list[dict] = []
        try:
            children = sorted(base.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            children = []
        for child in children:
            name = child.name
            if name in _SKIP_DIRS or (name.startswith(".") and name not in (".claude", ".studio")):
                continue
            if name == ".studio" and rel_dir:
                continue
            try:
                rel = child.resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
            if child.is_dir():
                entries.append({"path": rel, "name": name, "kind": "dir"})
            elif child.is_file():
                try:
                    sz = child.stat().st_size
                except OSError:
                    sz = 0
                entries.append({"path": rel, "name": name, "kind": "file", "size": sz, "kb": round(sz / 1024, 1)})
            if len(entries) >= 160:
                break
        return {"dir": rel_dir, "pinned": pinned, "entries": entries}

    @app.get("/api/workspace/file")
    def workspace_file_read(path: str = Query(min_length=1, max_length=2048)):
        s = cur()
        target, rel = _safe_ws_file(s.paths.workspace, path)
        if not target.is_file():
            raise HTTPException(404, "文件不存在")
        raw = target.read_bytes()
        if b"\x00" in raw[:4096]:
            raise HTTPException(415, "二进制文件不支持文本预览")
        max_bytes = 256 * 1024
        truncated = len(raw) > max_bytes
        text = raw[:max_bytes].decode("utf-8", errors="replace")
        return {
            "path": rel,
            "name": target.name,
            "size": len(raw),
            "kb": round(len(raw) / 1024, 1),
            "truncated": truncated,
            "readonly": truncated,
            "content": text,
        }

    @app.put("/api/workspace/file")
    def workspace_file_write(payload: dict = Body(...)):
        s = cur()
        if "workspace" in payload and payload.get("workspace") is not None:
            check_workspace(s, str(payload.get("workspace")))
        rel_in = str(payload.get("path") or "")
        content = payload.get("content")
        if not isinstance(content, str):
            raise HTTPException(422, "content 必须是字符串")
        target, rel = _safe_ws_file(s.paths.workspace, rel_in)
        if not target.parent.exists():
            raise HTTPException(404, "目标目录不存在")
        data = content.encode("utf-8")
        if len(data) > 512 * 1024:
            raise HTTPException(413, "文件过大（在线编辑上限 512 KB）")
        tmp = target.with_name(f".{target.name}.studio-tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        return {
            "ok": True,
            "path": rel,
            "size": len(data),
            "kb": round(len(data) / 1024, 1),
            "rules": context.inspect_rule_files(s.paths.workspace, s.paths.backups),
        }

    @app.websocket("/ws/bus")
    async def ws_bus(websocket: WebSocket):
        q = bus.subscribe()
        try:
            await websocket.accept()
            await websocket.send_json({
                "type": "bus_init",
                "workspace": str(cur().paths.workspace),
                "desktop_peers": bus.desktop_peers(),
                "flights": bus.recent_flights(limit=25),
                "quotas": quotas.collect_quotas(),
            })
            async with anyio.create_task_group() as tg:
                async def pump():
                    while True:
                        ev = await q.get()
                        await websocket.send_json(ev)

                async def drain():
                    with contextlib.suppress(WebSocketDisconnect):
                        while True:
                            await websocket.receive_text()
                    tg.cancel_scope.cancel()

                tg.start_soon(pump)
                tg.start_soon(drain)
        except Exception:
            pass
        finally:
            bus.unsubscribe(q)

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
        app.mount("/", _RevalidatingStatic(directory=WEB_DIR, html=True), name="web")
    return app
