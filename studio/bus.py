"""跨端 MCP 消息总线（studio CLI 域与 desktop 桌面域严格分域、互不串台）。

双 Socket 架构（支持独立的 macOS 桌面小组件，不随 AI 脑力工作室关闭而关闭）：
- desktop-bus.sock：承载外部桌面端 / 终端 CLI 之间互通（scope=desktop），由独立桌面小组件托管；
  若小组件未开而工作室开了，工作室也会兜底托管它。
- studio-bus.sock：承载 AI 脑力工作室讨论室内三家 CLI 互通（scope=studio），随工作室启停；
  工作室每次产生 CLI 传递事件时，会非阻塞镜像一份到 desktop-bus.sock，供桌面小组件实时监视两路消息。
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import socket as _socket
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .config import AGENTS, DISPLAY

STUDIO_HOME = Path.home() / ".ai-studio"
DESKTOP_BUS_SOCK = STUDIO_HOME / "desktop-bus.sock"
STUDIO_BUS_SOCK = STUDIO_HOME / "studio-bus.sock"
DEFAULT_BUS_SOCK = DESKTOP_BUS_SOCK  # 兼容旧引用
BUS_HISTORY_FILE = STUDIO_HOME / "bus_history.json"
DESKTOP_MAILBOX_FILE = STUDIO_HOME / "desktop_mailbox.json"

DESKTOP_PEER_TTL = 1800.0  # 外部桌面会话 30 分钟无活动自动过期
DESKTOP_INBOX_TTL = 86400.0  # 未领消息 24 小时后自动过期清理
MAX_INBOX_PER_KEY = 30  # 单信箱 / 单项目待收槽最多保留最新 30 条
MAX_FLIGHTS = 120
MAX_SUMMARY_LEN = 2000


def _norm_project(cwd: str) -> str:
    raw = (cwd or "").strip()
    if not raw:
        return ""
    try:
        p = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        p = Path(raw)
    # 根目录（如 "/"，某些桌面客户端默认 MCP 工作目录）不视为具体项目路径
    if p.parent == p:
        return ""
    return str(p)


def _pending_key(client: str, project_path: str) -> str:
    return f"{client}:pending:{project_path}" if project_path else f"{client}:pending"


def _is_pending_peer(peer_id: str | None) -> bool:
    return not peer_id or ":pending" in str(peer_id)


def _short(text: str, limit: int = 120) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _fingerprint(scope: str, sender: str, target: str, summary: str, refs: list[str], reply_to: str | None) -> str:
    payload = json.dumps([scope, sender, target, summary, refs, reply_to or ""], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _atomic_write_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def handle_desktop_file_rpc(
    req: dict[str, Any],
    *,
    mailbox_path: Path = DESKTOP_MAILBOX_FILE,
    history_path: Path = BUS_HISTORY_FILE,
) -> dict[str, Any]:
    """无后台常驻的桌面端文件信箱：AI 脑力工作室关闭时，外部桌面 Claude/Codex/Agy 仍可直接互通。"""
    bus = MessageBus(DESKTOP_BUS_SOCK, history_path=history_path, mailbox_path=mailbox_path)
    action = str(req.get("action") or "")
    return bus._run_desktop_action(action, req)


def is_socket_alive(sock_path: Path, timeout: float = 0.4) -> bool:
    """探测某个 Unix Domain Socket 当前是否有进程在监听。"""
    if not sock_path.exists():
        return False
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall(b'{"action":"ping","scope":"desktop"}\n')
        data = s.recv(1024)
        return b'"ok"' in data
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            s.close()


def send_socket_fire_and_forget(sock_path: Path, payload: dict[str, Any], timeout: float = 0.6) -> bool:
    """将一条事件轻量推送到另一个本机总线 Socket（如将工作室 CLI 传递镜像到桌面小组件），失败静默忽略。"""
    if not sock_path.exists():
        return False
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        s.recv(512)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            s.close()


class MessageBus:
    """跨端消息路由中心 + Unix Domain Socket 服务端。"""

    def __init__(
        self,
        sock_path: Path | None = None,
        *,
        get_studio: Callable[[], Any] | None = None,
        get_studio_for: Callable[[str | None], Any] | None = None,
        mirror_to: Path | None = None,
        history_path: Path | None = None,
        mailbox_path: Path | None = None,
    ) -> None:
        self.sock_path = sock_path or DESKTOP_BUS_SOCK
        self._get_studio = get_studio
        self._get_studio_for = get_studio_for
        self._mirror_to = mirror_to
        self._history_path = history_path
        self._mailbox_path = mailbox_path
        self._server: asyncio.AbstractServer | None = None
        self._flights: deque[dict[str, Any]] = deque(maxlen=MAX_FLIGHTS)
        self._flight_by_id: dict[str, dict[str, Any]] = {}
        self._receipts: dict[str, tuple[str, dict[str, Any]]] = {}  # request_id -> (fp, flight)
        # desktop 域：独立于工作室讨论室的外部 CLI 会话表与收件箱
        self._desktop_peers: dict[str, dict[str, Any]] = {}
        self._desktop_inbox: dict[str, list[dict[str, Any]]] = {}
        # 全局总线事件订阅（供前端 /ws/bus 使用）
        self._subs: set[asyncio.Queue] = set()
        self._load_history()
        if self._mailbox_path is not None:
            self._load_mailbox_locked()

    def _load_mailbox_state(self) -> None:
        if not self._mailbox_path or not self._mailbox_path.is_file():
            return
        try:
            state = json.loads(self._mailbox_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(state, dict):
            return
        if isinstance(state.get("peers"), dict):
            self._desktop_peers = state["peers"]
        if isinstance(state.get("inbox"), dict):
            self._desktop_inbox = state["inbox"]
        if isinstance(state.get("receipts"), dict):
            self._receipts = {
                k: (v[0], v[1]) for k, v in state["receipts"].items()
                if isinstance(v, list) and len(v) == 2
            }

    def _save_mailbox_state(self) -> None:
        if not self._mailbox_path:
            return
        new_state = {
            "peers": self._desktop_peers,
            "inbox": self._desktop_inbox,
            "receipts": {k: [v[0], v[1]] for k, v in list(self._receipts.items())[-120:]},
        }
        _atomic_write_json(self._mailbox_path, new_state)

    def _load_mailbox_locked(self) -> None:
        if not self._mailbox_path:
            return
        self._mailbox_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._mailbox_path.with_suffix(".lock")
        with open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load_mailbox_state()
                self._prune_desktop_peers()
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _run_desktop_action(self, action: str, req: dict[str, Any]) -> dict[str, Any]:
        """在共享文件信箱模式下持 flock 加载→执行→落盘，确保工作室开关期间与外部文件模式完全同步不丢消息。"""
        if not self._mailbox_path:
            return self._handle_desktop(action, req)
        self._mailbox_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._mailbox_path.with_suffix(".lock")
        with open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                self._load_mailbox_state()
                res = self._handle_desktop(action, req)
                self._save_mailbox_state()
                return res
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _load_history(self) -> None:
        if not self._history_path or not self._history_path.is_file():
            return
        try:
            items = json.loads(self._history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(items, list):
            return
        for f in items[-MAX_FLIGHTS:]:
            if isinstance(f, dict) and f.get("id"):
                self._flights.append(f)
                self._flight_by_id[f["id"]] = f

    def _save_history(self) -> None:
        if not self._history_path:
            return
        _atomic_write_json(self._history_path, list(self._flights)[-80:])

    def set_studio_getter(self, getter: Callable[[], Any]) -> None:
        self._get_studio = getter

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def _broadcast(self, event: dict[str, Any]) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)

    def _mirror_flight(self, flight: dict[str, Any]) -> None:
        if not self._mirror_to or self._mirror_to == self.sock_path:
            return
        # 避免阻塞事件循环：直接短超时投递或丢给后台线程
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(
                None,
                send_socket_fire_and_forget,
                self._mirror_to,
                {"action": "mirror_flight", "scope": "desktop", "flight": dict(flight)},
            )
        except RuntimeError:
            send_socket_fire_and_forget(
                self._mirror_to,
                {"action": "mirror_flight", "scope": "desktop", "flight": dict(flight)},
            )

    def _record_flight(self, flight: dict[str, Any], *, mirror: bool = True) -> dict[str, Any]:
        if len(self._flights) >= MAX_FLIGHTS:
            oldest = self._flights[0]
            if oldest["id"] != flight["id"]:
                self._flight_by_id.pop(oldest["id"], None)
        if flight["id"] not in self._flight_by_id:
            self._flights.append(flight)
        else:
            # 原位更新已有记录
            self._flight_by_id[flight["id"]].update(flight)
            flight = self._flight_by_id[flight["id"]]
        self._flight_by_id[flight["id"]] = flight
        self._save_history()
        self._broadcast({"type": "bus_flight", "flight": dict(flight)})
        if mirror:
            self._mirror_flight(flight)
        return flight

    def update_flight(self, flight_id: str, **fields: Any) -> dict[str, Any] | None:
        flight = self._flight_by_id.get(flight_id)
        if not flight:
            return None
        flight.update(fields)
        flight["updated"] = time.time()
        self._save_history()
        self._broadcast({"type": "bus_flight", "flight": dict(flight)})
        self._mirror_flight(flight)
        return flight

    def recent_flights(
        self,
        scope: str | None = None,
        room_id: int | None = None,
        limit: int = 40,
        *,
        peer_id: str | None = None,
        exclude_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        out = []
        for f in reversed(self._flights):
            if scope and f.get("scope") != scope:
                continue
            if room_id is not None and f.get("room_id") != room_id:
                continue
            if peer_id is not None and f.get("from_peer") != peer_id and f.get("to_peer") != peer_id:
                continue
            if exclude_ids and f.get("id") in exclude_ids:
                continue
            out.append(dict(f))
            if len(out) >= limit:
                break
        return out

    # ---- desktop 域会话管理 ----

    def _prune_desktop_peers(self) -> None:
        now = time.time()
        cutoff = now - DESKTOP_PEER_TTL
        stale = [pid for pid, info in self._desktop_peers.items() if info.get("last_seen", 0) < cutoff]
        for pid in stale:
            # 仅从在线会话表移除；未读信箱交由下方 24 小时 TTL 统一管理，绝不在 30 分钟时误删未读消息
            self._desktop_peers.pop(pid, None)
        # 兼容迁移旧版遗留的 "<client>:pending:/" 键至全局待收槽 "<client>:pending"（跳过已回复/已送达的旧项）
        for key in list(self._desktop_inbox.keys()):
            if key.endswith(":pending:/"):
                migrated = [
                    f for f in self._desktop_inbox.pop(key, [])
                    if isinstance(f, dict)
                    and (self._flight_by_id.get(f.get("id", ""), {}).get("status") not in ("delivered", "replied"))
                ]
                if migrated:
                    dst = key[:-2]  # 去掉末尾 ":/"
                    self._desktop_inbox.setdefault(dst, []).extend(migrated)
        # 清理所有信箱（含按项目待收槽）中超过 24 小时未领的消息，并截断至单箱上限
        msg_cutoff = now - DESKTOP_INBOX_TTL
        for key in list(self._desktop_inbox.keys()):
            items = [
                f for f in (self._desktop_inbox.get(key) or ())
                if isinstance(f, dict) and float(f.get("created") or 0) >= msg_cutoff
            ]
            if len(items) > MAX_INBOX_PER_KEY:
                items = items[-MAX_INBOX_PER_KEY:]
            if items:
                self._desktop_inbox[key] = items
            else:
                self._desktop_inbox.pop(key, None)

    def touch_desktop_peer(self, caller: dict[str, Any]) -> dict[str, Any]:
        self._prune_desktop_peers()
        peer_id = str(caller.get("peer_id") or "").strip()
        client = str(caller.get("client") or "unknown").lower()
        if not peer_id:
            peer_id = f"{client}:{caller.get('pid') or uuid.uuid4().hex[:8]}"
        now = time.time()
        existed = peer_id in self._desktop_peers
        info = self._desktop_peers.get(peer_id) or {"peer_id": peer_id, "created": now}
        cwd = _norm_project(str(caller.get("cwd") or ""))
        # 若客户端默认工作目录为根目录（norm 后为空），但此前显式传过项目目录，保留上次记录的项目路径
        if not cwd:
            cwd = _norm_project(str(info.get("cwd") or ""))
        proj = Path(cwd).name if cwd else ""
        label = DISPLAY.get(client, client.title())
        if proj:
            label = f"{label} · {proj}"
        info.update({
            "client": client,
            "label": label,
            "cwd": cwd,
            "project": proj,
            "last_seen": now,
            "unread": len(self._desktop_inbox.get(peer_id) or ()),
        })
        self._desktop_peers[peer_id] = info
        if not existed:
            self._broadcast({"type": "bus_peers", "desktop_peers": self.desktop_peers()})
        return info

    def desktop_peers(self) -> list[dict[str, Any]]:
        self._prune_desktop_peers()
        items = []
        for pid, info in self._desktop_peers.items():
            item = dict(info)
            item["unread"] = len(self._desktop_inbox.get(pid) or ())
            items.append(item)
        items.sort(key=lambda x: x.get("last_seen", 0), reverse=True)
        return items

    def _resolve_desktop_target(
        self,
        to: str,
        sender_id: str,
        *,
        reply_to: str | None = None,
    ) -> dict[str, Any] | None:
        """桌面端精确路由：仅命中显式 peer_id、或由 reply_to 自动锁定回原对方会话；
        若调用方显式指定了不同客户端名（如原消息来自 claude，但显式写 to='codex'），尊重显式 to 不劫持。
        泛指品牌名（如 to='codex'）返回 None，交由按项目隔离的待收槽让用户切到哪个会话就由哪个会话领走。"""
        self._prune_desktop_peers()
        raw = (to or "").strip()
        if raw and raw in self._desktop_peers and raw != sender_id:
            return self._desktop_peers[raw]
        low = raw.lower()
        alias = {"agy": "antigravity", "gemini": "antigravity"}.get(low, low)
        if reply_to:
            orig = self._flight_by_id.get(reply_to)
            if isinstance(orig, dict) and orig.get("scope") == "desktop":
                cand_id = orig.get("from_peer") if orig.get("from_peer") != sender_id else orig.get("to_peer")
                if cand_id and not _is_pending_peer(cand_id):
                    cand_client = str(cand_id).split(":", 1)[0].lower()
                    if cand_client not in AGENTS:
                        cand_client = str(
                            orig.get("from_agent") if orig.get("from_peer") == cand_id else orig.get("to_agent") or "claude"
                        ).lower()
                    # 仅当未指定 to、指定了该 peer_id、或指定了同品牌别名时，才用 reply_to 锁定
                    if not raw or raw == cand_id or (alias in AGENTS and alias == cand_client):
                        if cand_id in self._desktop_peers:
                            return self._desktop_peers[cand_id]
                        # 对方虽暂时不在活跃表但已有明确 peer_id：仍锁定回该会话专属信箱
                        return {
                            "peer_id": str(cand_id),
                            "client": cand_client,
                            "label": orig.get("from_label") if orig.get("from_peer") == cand_id else (orig.get("to_label") or str(cand_id)),
                        }
        return None

    # ---- 请求分发（Unix Socket & 进程内共用） ----

    async def handle_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        action = str(req.get("action") or "")
        scope = str(req.get("scope") or "desktop")

        if action == "ping":
            return {"ok": True, "scope": scope, "time": time.time()}

        if action == "mirror_flight":
            flight = req.get("flight")
            if isinstance(flight, dict) and flight.get("id"):
                self._record_flight(dict(flight), mirror=False)
                return {"ok": True}
            return {"ok": False, "error": "缺少 flight"}

        if action == "snapshot":
            return {
                "ok": True,
                "desktop_peers": self.desktop_peers(),
                "flights": self.recent_flights(limit=40),
            }

        if scope not in ("studio", "desktop"):
            return {"ok": False, "error": f"不支持的域：{scope}"}

        if scope == "desktop":
            return self._run_desktop_action(action, req)
        return await self._handle_studio(action, req)

    def _handle_desktop(self, action: str, req: dict[str, Any]) -> dict[str, Any]:
        caller = req.get("caller") if isinstance(req.get("caller"), dict) else {}
        me = self.touch_desktop_peer(caller)
        my_id = me["peer_id"]

        if action == "list_peers":
            others = [p for p in self.desktop_peers() if p["peer_id"] != my_id]
            return {"ok": True, "scope": "desktop", "self": me, "peers": others}

        if action == "send_message":
            to = str(req.get("to") or "").strip()
            if to == my_id:
                return {"ok": False, "error": "不能给自己发送消息"}
            summary = str(req.get("summary") or req.get("content") or "").strip()
            if not summary:
                return {"ok": False, "error": "消息内容 summary 不能为空"}
            if len(summary) > MAX_SUMMARY_LEN:
                summary = summary[:MAX_SUMMARY_LEN] + "…（已截断，请改用 refs 引用文件路径）"
            refs = [str(r).strip() for r in (req.get("refs") or []) if isinstance(r, str) and r.strip()][:10]
            reply_to = str(req.get("reply_to") or "").strip() or None
            request_id = str(req.get("request_id") or "").strip() or None

            target = self._resolve_desktop_target(to, my_id, reply_to=reply_to)
            if not target:
                low = to.lower()
                alias = {"agy": "antigravity", "gemini": "antigravity"}.get(low, low)
                if alias not in AGENTS:
                    return {"ok": False, "error": f"未找到在线的外部桌面会话：{to}（可先调用 list_peers 查看）"}
                sender_cwd = me.get("cwd") or ""
                sender_proj = me.get("project") or ""
                target_id = _pending_key(alias, sender_cwd)
                target_client = alias
                target_label = f"{DISPLAY[alias]} · {sender_proj}（待领）" if sender_proj else f"{DISPLAY[alias]}（桌面待领）"
            else:
                target_id = target["peer_id"]
                target_client = target["client"]
                target_label = target["label"]

            fp = _fingerprint("desktop", my_id, target_id, summary, refs, reply_to)
            if request_id and request_id in self._receipts:
                old_fp, old_flight = self._receipts[request_id]
                if old_fp != fp:
                    return {"ok": False, "error": "相同的 request_id 对应了不同的消息内容"}
                return {"ok": True, "duplicate": True, "flight": old_flight}

            fid = f"bus-{uuid.uuid4().hex[:10]}"
            now = time.time()
            flight = {
                "id": fid,
                "scope": "desktop",
                "room_id": None,
                "from_agent": me["client"],
                "to_agent": target_client,
                "from_peer": my_id,
                "to_peer": target_id,
                "from_label": me["label"],
                "to_label": target_label,
                "summary": summary,
                "preview": _short(summary, 96),
                "refs": refs,
                "reply_to": reply_to,
                "expect_reply": bool(req.get("expect_reply", True)),
                "status": "queued",
                "created": now,
                "updated": now,
            }
            if request_id:
                self._receipts[request_id] = (fp, flight)
            box = self._desktop_inbox.setdefault(target_id, [])
            box.append(flight)
            if len(box) > MAX_INBOX_PER_KEY:
                del box[:-MAX_INBOX_PER_KEY]
            if reply_to:
                self.update_flight(reply_to, status="replied")
            self._record_flight(flight)
            self._broadcast({"type": "bus_peers", "desktop_peers": self.desktop_peers()})
            return {"ok": True, "flight": flight}

        if action == "read_message":
            msg_id = str(req.get("msg_id") or "").strip()
            if msg_id:
                f = self._flight_by_id.get(msg_id)
                if not f or f.get("scope") != "desktop":
                    return {"ok": False, "error": f"消息不存在：{msg_id}"}
                return {"ok": True, "message": dict(f)}
            inbox = list(self._desktop_inbox.pop(my_id, []))
            my_cwd = me.get("cwd") or ""
            pending_keys: list[str] = []
            pending_projects: list[str] = []
            global_pending = f"{me['client']}:pending"
            if my_cwd:
                pending_keys.append(_pending_key(me["client"], my_cwd))
                pending_keys.append(global_pending)
            else:
                pending_keys.append(global_pending)
                # 客户端未继承项目目录（如根目录 "/"）且未传 cwd：
                # 若全机仅有 1 个项目的待收槽有未领消息则自动领走；若 >=2 个项目同时等待则提示传 cwd，绝不跨项目混领
                prefix = f"{me['client']}:pending:"
                proj_slots = [k for k, v in self._desktop_inbox.items() if k.startswith(prefix) and v]
                if len(proj_slots) == 1:
                    pending_keys.append(proj_slots[0])
                elif len(proj_slots) > 1:
                    pending_projects = [k[len(prefix):] for k in sorted(proj_slots)]
            claimed: list[dict[str, Any]] = []
            for pkey in pending_keys:
                if pkey in self._desktop_inbox:
                    claimed.extend(self._desktop_inbox.pop(pkey, []))
            for f in claimed:
                # 谁领走就记录实际接收会话 peer_id，后续 reply_to 自动锁定回该会话
                f["to_peer"] = my_id
                f["to_label"] = me["label"]
                f["status"] = "delivered"
                self.update_flight(f["id"], status="delivered", to_peer=my_id, to_label=me["label"])
            for f in inbox:
                f["status"] = "delivered"
                self.update_flight(f["id"], status="delivered")
            inbox.extend(claimed)
            self._broadcast({"type": "bus_peers", "desktop_peers": self.desktop_peers()})
            recent = int(req.get("recent") or 0)
            inbox_ids = {f["id"] for f in inbox if f.get("id")}
            hist = (
                self.recent_flights(scope="desktop", limit=min(20, recent), peer_id=my_id, exclude_ids=inbox_ids)
                if recent > 0
                else []
            )
            res: dict[str, Any] = {"ok": True, "inbox": inbox, "recent": hist}
            if pending_projects:
                res["pending_projects"] = pending_projects
                res["hint"] = "存在多个项目的待领消息，请传入 cwd 参数领取对应项目的消息"
            return res

        return {"ok": False, "error": f"desktop 域不支持操作：{action}"}

    async def _handle_studio(self, action: str, req: dict[str, Any]) -> dict[str, Any]:
        ws_raw = str(req.get("workspace") or "").strip() or None
        if self._get_studio_for is not None:
            studio = self._get_studio_for(ws_raw)
        else:
            studio = self._get_studio() if self._get_studio else None
        if studio is None:
            return {"ok": False, "error": "工作室实例未就绪或对应工作区未打开"}
        ws_resolved = str(Path(studio.paths.workspace).resolve())
        room_id = req.get("room_id")
        sender = str(req.get("agent") or "").strip().lower()
        if not isinstance(room_id, int) or sender not in AGENTS:
            return {"ok": False, "error": "缺少有效的 room_id 或 agent 身份"}
        try:
            room = studio.room(room_id)
        except KeyError:
            return {"ok": False, "error": f"讨论室 {room_id} 不存在"}

        if action == "list_peers":
            info = room.agent_info()
            peers = [
                {
                    "agent": a["id"],
                    "name": a["name"],
                    "busy": a["busy"],
                    "running": a["running"],
                    "model": a.get("model"),
                }
                for a in info
                if a["id"] != sender
            ]
            return {
                "ok": True,
                "scope": "studio",
                "room_id": room_id,
                "room_name": room.name,
                "self": sender,
                "peers": peers,
            }

        if action == "send_message":
            to_raw = str(req.get("to") or "").strip().lower()
            to_agent = {"agy": "antigravity", "gemini": "antigravity"}.get(to_raw, to_raw)
            if to_agent not in AGENTS or to_agent == sender:
                return {"ok": False, "error": f"目标必须是同讨论室的其他 AI（claude / codex / antigravity），不能是 {to_raw!r}"}
            summary = str(req.get("summary") or req.get("content") or "").strip()
            if not summary:
                return {"ok": False, "error": "消息内容 summary 不能为空"}
            if len(summary) > MAX_SUMMARY_LEN:
                summary = summary[:MAX_SUMMARY_LEN] + "…（已截断，请改用 refs 引用文件路径）"
            refs = [str(r).strip() for r in (req.get("refs") or []) if isinstance(r, str) and r.strip()][:10]
            reply_to = str(req.get("reply_to") or "").strip() or None
            expect_reply = bool(req.get("expect_reply", True))
            request_id = str(req.get("request_id") or "").strip() or None

            fp = _fingerprint(f"studio:{ws_resolved}:{room_id}", sender, to_agent, summary, refs, reply_to)
            if request_id and request_id in self._receipts:
                old_fp, old_flight = self._receipts[request_id]
                if old_fp != fp:
                    return {"ok": False, "error": "相同的 request_id 对应了不同的消息内容"}
                return {"ok": True, "duplicate": True, "flight": old_flight}

            limit = int(room.settings().get("max_ai_hops", 4))
            if getattr(room, "coding", None) is not None:
                limit = max(limit, 24)
            if not room.hops.step(limit):
                return {"ok": False, "error": f"本轮 AI 互发消息已达上限（{limit} 次），请先向用户汇报"}

            fid = f"bus-{uuid.uuid4().hex[:10]}"
            now = time.time()
            flight = {
                "id": fid,
                "scope": "studio",
                "room_id": room_id,
                "room_name": room.name,
                "workspace_name": studio.paths.workspace.name,
                "workspace_path": ws_resolved,
                "from_agent": sender,
                "to_agent": to_agent,
                "from_label": DISPLAY[sender],
                "to_label": DISPLAY[to_agent],
                "summary": summary,
                "preview": _short(summary, 96),
                "refs": refs,
                "reply_to": reply_to,
                "expect_reply": expect_reply,
                "status": "queued",
                "created": now,
                "updated": now,
            }
            if request_id:
                self._receipts[request_id] = (fp, flight)
            if reply_to:
                self.update_flight(reply_to, status="replied")
            self._record_flight(flight)
            room.enqueue_bus_flight(flight)
            return {"ok": True, "flight": flight}

        if action == "read_message":
            msg_id = req.get("msg_id")
            if msg_id is not None and str(msg_id).strip():
                sid = str(msg_id).strip()
                if sid.startswith("bus-"):
                    f = self._flight_by_id.get(sid)
                    if (
                        not f
                        or f.get("room_id") != room_id
                        or (f.get("workspace_path") and f.get("workspace_path") != ws_resolved)
                    ):
                        return {"ok": False, "error": f"跨端消息不存在：{sid}"}
                    return {"ok": True, "message": dict(f)}
                try:
                    mid = int(sid)
                except ValueError:
                    return {"ok": False, "error": f"无效的消息 ID：{sid}"}
                m = studio.store.get_message(mid)
                if not m or m.get("room_id") != room_id:
                    return {"ok": False, "error": f"消息 {mid} 不存在"}
                return {"ok": True, "message": {
                    "id": m["id"], "author": m["author"], "kind": m["kind"],
                    "content": m["content"], "created": m["created"],
                }}
            recent = max(1, min(15, int(req.get("recent") or 5)))
            rows = studio.store.messages(room_id, limit=recent)
            items = [
                {
                    "id": m["id"],
                    "author": m["author"],
                    "kind": m["kind"],
                    "preview": _short(m["content"], 260),
                    "length": len(m["content"] or ""),
                    "created": m["created"],
                }
                for m in rows
                if m.get("kind") in ("chat", "bus")
            ]
            return {"ok": True, "messages": items}

        if action in ("start_discussion", "start_coding"):
            kind = "discussion" if action == "start_discussion" else "coding"
            args = {k: req.get(k) for k in (
                "question", "task", "mode", "agents", "rounds", "leader", "agent_tasks", "reason")}
            return await room.request_mode(sender, kind, args)

        if action == "read_conclusion":
            from .discussion import conclusion_info, read_conclusion as _read_concl
            name = str(req.get("name") or "").strip()
            base = studio.paths.conclusions.resolve()
            if not name:
                items = [conclusion_info(p) for p in base.glob("*.md")]
                listed = sorted((c for c in items if c), key=lambda c: c["mtime"], reverse=True)[:20]
                return {"ok": True, "conclusions": listed}
            target = (base / name).resolve()
            if target.parent != base or target.suffix != ".md" or not target.is_file():
                return {"ok": False, "error": f"结论文件不存在：{name}"}
            rid, content = _read_concl(target.read_text(encoding="utf-8"))
            return {"ok": True, "name": target.name, "room_id": rid, "content": content}

        return {"ok": False, "error": f"studio 域不支持操作：{action}"}

    # ---- Unix Domain Socket 服务生命周期 ----

    async def start(self) -> None:
        if len(str(self.sock_path).encode("utf-8")) > 96:
            tag = hashlib.sha256(str(self.sock_path).encode("utf-8")).hexdigest()[:12]
            self.sock_path = Path("/tmp") / f"triad-bus-{tag}.sock"
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            if self.sock_path.exists() or self.sock_path.is_symlink():
                self.sock_path.unlink()
        self._server = await asyncio.start_unix_server(self._serve_client, path=str(self.sock_path))
        with contextlib.suppress(OSError):
            os.chmod(self.sock_path, 0o600)

    async def close(self) -> None:
        srv, self._server = self._server, None
        if srv is not None:
            srv.close()
            with contextlib.suppress(Exception):
                await srv.wait_closed()
        with contextlib.suppress(OSError):
            if self.sock_path.exists():
                self.sock_path.unlink()

    async def _serve_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=30)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                resp = {"ok": False, "error": f"非法 JSON 请求：{exc}"}
            else:
                if not isinstance(req, dict):
                    resp = {"ok": False, "error": "请求必须是 JSON 对象"}
                else:
                    try:
                        resp = await self.handle_rpc(req)
                    except Exception as exc:
                        resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
