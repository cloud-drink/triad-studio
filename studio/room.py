from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from . import prompts
from .adapters import make_adapter
from .adapters.base import AgentAdapter
from .config import AGENTS, DISPLAY, Paths
from .hub import Hub
from .memory import MemoryStore, parse_tags
from .procman import ProcessManager
from .router import HopCounter, ai_mentions, plan_recipients
from .store import Store

DELTA_CHAR_BUDGET = 12000  # 一次增量里聊天消息的字数上限，超出时省略最早的
DELTA_MAX_ROWS = 300


class _Stopped(Exception):
    """回合还没发出输入就被停止。"""


FENCE_RE = re.compile(r"^\s*(```|~~~).*?^\s*\1[^\n]*$", re.S | re.M)


def mentionable(text: str) -> str:
    """去掉代码块和「>」引用行：里面的 @ 不算点名。"""
    text = FENCE_RE.sub("", text)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))


class Studio:
    """应用级服务：一个工作区一个实例。"""

    def __init__(self, workspace: Path, adapter_factory=make_adapter):
        self.paths = Paths(Path(workspace))
        self.paths.ensure()
        self.store = Store(self.paths.db)
        self.store.finish_stale_streaming()  # 上次退出时还在回复的行（崩溃、被强杀）
        self.memory = MemoryStore(self.paths.memory)
        self.procman = ProcessManager(self.paths.pids, self.paths.logs)
        self.factory = adapter_factory
        self.hub = Hub()
        self.rooms: dict[int, RoomRuntime] = {}
        self.tasks: set[asyncio.Task] = set()
        self.stop_gen = 0  # “全部停止”次数；排队中的消息据此放弃回复

    def room(self, room_id: int) -> RoomRuntime:
        if room_id not in self.rooms:
            if not self.store.get_room(room_id):
                raise KeyError(room_id)
            self.rooms[room_id] = RoomRuntime(self, room_id)
        return self.rooms[room_id]

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def stop_all(self) -> None:
        """“全部停止”：中断所有回合，并经各适配器自己的 close 结束进程（下次发消息按会话 ID 重启）。"""
        self.stop_gen += 1
        rooms = list(self.rooms.values())
        for r in rooms:
            await r.stop()
        await asyncio.gather(*(r.close() for r in rooms))
        await self.procman.shutdown_all()  # 兜底：不归任何适配器管的残留

    async def shutdown(self) -> None:
        tasks = list(self.tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for r in self.rooms.values():
            await r.close()
        await self.procman.shutdown_all()

    async def reap_idle(self) -> None:
        minutes = self.store.get_settings()["idle_close_min"]
        for r in self.rooms.values():
            await r.reap_idle(minutes)

    # 模型列表缓存（读取失败时兜底）
    def cached_models(self, agent: str) -> list[dict]:
        try:
            return json.loads(self.paths.models_cache.read_text()).get(agent, [])
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def cache_models(self, agent: str, models: list[dict]) -> None:
        try:
            data = json.loads(self.paths.models_cache.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        data[agent] = models
        self.paths.models_cache.write_text(json.dumps(data, ensure_ascii=False))


class RoomRuntime:
    def __init__(self, studio: Studio, room_id: int):
        self.s = studio
        self.id = room_id
        self.name = studio.store.get_room(room_id)["name"]
        self.adapters: dict[str, AgentAdapter] = {}
        self.last_used: dict[str, float] = {}
        self.active: set[str] = set()
        self.lock = asyncio.Lock()
        self.cancelled = False
        self.stop_gen = 0  # 每次“停止”+1；排队等锁的消息发现它变了就不再触发回复
        self.hops = HopCounter()
        self.discussion = None  # 进行中的 DiscussionState

    # 基础
    def settings(self) -> dict:
        return self.s.store.get_settings()

    def publish(self, **event) -> None:
        self.s.hub.publish(self.id, event)

    def post(self, author: str, kind: str, content: str, status: str = "done",
             meta: dict | None = None) -> dict:
        msg = self.s.store.add_message(self.id, author, kind, content, status=status, meta=meta)
        self.publish(type="message", message=msg)
        return msg

    def _finish_slot(self, slot_id: int, agent: str, clean: str, error: str | None,
                     stopped: bool, memory: list[dict] | None = None) -> None:
        """收尾预留行：有文本→正文（出错记 meta.error）；无文本→原位改为系统提示。"""
        meta: dict = {}
        if memory:
            meta["memory"] = memory
        if clean:
            if error:
                meta["error"] = error
            fields = {"content": clean}
        elif error or stopped:
            fields = {"kind": "system", "content": f"{DISPLAY[agent]}：{error or '已停止'}"}
        else:
            fields = {"kind": "system", "content": f"{DISPLAY[agent]} 没有回复"}
        msg = self.s.store.update_message(slot_id, status="done", meta=meta, **fields)
        self.publish(type="message_update", message=msg)

    def desired(self, agent: str) -> tuple[str | None, str | None, bool]:
        """该 AI 应使用的 (模型, 强度, 联网)：讨论室自己的选择优先，其次是设置里的默认。"""
        st = self.s.store.agent_state(self.id, agent)
        cfg = self.settings()
        return (st["model"] or cfg["default_models"].get(agent),
                st["effort"] or cfg["default_efforts"].get(agent),
                bool(cfg["web_search"]))

    def adapter(self, agent: str) -> AgentAdapter:
        if agent not in self.adapters:
            st = self.s.store.agent_state(self.id, agent)
            model, effort, web = self.desired(agent)
            self.adapters[agent] = self.s.factory(
                agent, self.s.procman, self.s.paths.workspace,
                session_id=st["session_id"], model=model, effort=effort, web=web)
        return self.adapters[agent]

    def _sync_settings(self, agent: str, adapter: AgentAdapter) -> None:
        """设置改动（联网、默认模型/强度）对已存在的适配器也生效：不同才应用，避免无谓重启。"""
        model, effort, web = self.desired(agent)
        if adapter.web != web:
            adapter.set_web(web)
        if (adapter.model, adapter.effort) != (model, effort):
            adapter.set_model(model, effort)

    def set_model(self, agent: str, model: str | None, effort: str | None) -> None:
        self.s.store.update_agent_state(self.id, agent, model=model, effort=effort)
        if agent in self.adapters:
            self.adapters[agent].set_model(*self.desired(agent)[:2])  # 清空时退回默认

    def agent_info(self) -> list[dict]:
        out = []
        for a in AGENTS:
            model, effort, _ = self.desired(a)
            out.append({"id": a, "name": DISPLAY[a], "model": model, "effort": effort,
                        "running": a in self.adapters and self.adapters[a].running,
                        "busy": a in self.active})
        return out

    def status(self) -> dict:
        return {"discussion": self.discussion is not None,
                "busy": [a for a in AGENTS if a in self.active]}

    # 一次 AI 回复
    def _gen(self) -> tuple[int, int]:
        return self.stop_gen, self.s.stop_gen

    def chat_delta(self, agent: str, after: int, upto: int | None = None) -> list[str]:
        """agent 没看过的聊天消息（after < id <= upto），按字数预算保留最新的。"""
        rows, total = self.s.store.recent_chats(self.id, after, upto, exclude_author=agent,
                                                limit=DELTA_MAX_ROWS)
        lines: list[str] = []
        used = 0
        for m in reversed(rows):
            label = "你" if m["author"] == "user" else DISPLAY.get(m["author"], m["author"])
            line = prompts.chat_line(label, m["content"])
            if lines and used + len(line) > DELTA_CHAR_BUDGET:
                break
            if len(line) > DELTA_CHAR_BUDGET:  # 单条就超预算：截断
                line = line[:DELTA_CHAR_BUDGET] + "…（已截断）"
            lines.append(line)
            used += len(line)
        lines.reverse()
        if total > len(lines):
            lines.insert(0, f"（更早的 {total - len(lines)} 条消息已省略）")
        return lines

    def memory_index(self) -> str:
        return prompts.memory_index([m for a in AGENTS for m in self.s.memory.list(a)])

    def build_input(self, agent: str, body: str | None, first: bool = False,
                    upto: int | None = None) -> str:
        """first=True：当作新会话的第一轮（如原会话无法恢复），重新带上开场说明。
        upto：增量只取到这条消息为止（讨论里同一轮的 AI 共用一个快照）。"""
        st = self.s.store.agent_state(self.id, agent)
        parts = []
        if first or not st["session_id"]:
            parts.append(prompts.preamble(agent, self.name, self.memory_index(),
                                          self.settings()["web_search"]))
        else:
            fresh = [m for m in self.s.memory.changes_since(st["mem_seen"]) if m.get("agent") != agent]
            if fresh:
                parts.append(prompts.new_memories(fresh))
        if body is None:
            parts.append(prompts.wrap_delta(agent, self.chat_delta(agent, st["last_seen"], upto)))
        else:
            # 讨论回合：先补上讨论开始前它没看过的群聊；讨论中的发言已经写在正文/插话里
            d, cap = self.discussion, upto
            if d is not None and d.start_id:
                cap = d.start_id if upto is None else min(upto, d.start_id)
            pending = self.chat_delta(agent, st["last_seen"], cap)
            if pending:
                parts.append(prompts.pending_chats(pending))
            parts.append(body)
        return "\n\n".join(parts)

    def _take_context_reset(self, agent: str, adapter: AgentAdapter) -> bool:
        """适配器换了新会话（原会话无法恢复）时提示用户并清掉标记。"""
        if not adapter.context_reset:
            return False
        adapter.context_reset = False
        self.post("system", "system",
                  f"{DISPLAY[agent]} 的上一段会话无法恢复，已开启新会话（之前的上下文已丢失）")
        return True

    async def run_turn(self, agent: str, body: str | None = None, upto: int | None = None) -> str | None:
        """让一个 AI 回复一次。返回去掉记忆标记后的回复文本；出错且无内容时返回 None。
        upto：本次输入只包含到这条消息（不给则取发送时的最新消息）。
        第一次 await 之前就预留消息行，所以并行回合里各行顺序 = 调用顺序，与谁先完成无关。"""
        slot = self.post(agent, "chat", "", status="streaming")["id"]
        self.active.add(agent)
        self.publish(type="turn_start", agent=agent, message_id=slot)
        chunks: list[str] = []
        error = None
        stopped = False
        sent_upto = None  # 输入真正发出后才记下；没发出去就不推进 last_seen
        finished = False  # 收到 done 事件
        gen = None
        adapter = None
        started_at = time.time()
        try:
            adapter = self.adapter(agent)
            self._sync_settings(agent, adapter)
            timeout = self.settings()["turn_timeout_sec"]
            # 先启动再组织输入：启动时若原会话恢复失败（context_reset），这一轮就要带开场说明
            try:
                await asyncio.wait_for(adapter.ensure_started(), timeout)
            except asyncio.TimeoutError:
                raise RuntimeError(f"启动超过 {timeout} 秒没有完成") from None
            first = self._take_context_reset(agent, adapter)
            snap = upto if upto is not None else self.s.store.last_message_id(self.id)
            # 别的 AI 还在回复的行不能被跳过：只看到它之前，等它完成后下一轮再送达
            fs = self.s.store.first_streaming_id(self.id, exclude=slot)
            if fs is not None:
                snap = min(snap, fs - 1)
            text = self.build_input(agent, body, first=first, upto=snap)
            if self.cancelled:  # 启动期间被停止：不发送，也不推进 last_seen
                raise _Stopped
            sent_upto = snap
            gen = adapter.send(text).__aiter__()
            while True:
                try:
                    ev = await asyncio.wait_for(gen.__anext__(), timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    error = f"超过 {timeout} 秒没有输出，已中断"
                    await adapter.interrupt()
                    await adapter.close()
                    break
                if ev.kind == "delta":
                    chunks.append(ev.text)
                    self.publish(type="delta", agent=agent, text=ev.text, message_id=slot)
                elif ev.kind == "tool":
                    self.publish(type="tool", agent=agent, text=ev.text, message_id=slot)
                elif ev.kind == "error":
                    error = ev.text
                    break
                elif ev.kind == "done":
                    finished = True
                    if not chunks and ev.text:
                        chunks.append(ev.text)
                    break
        except _Stopped:
            stopped = True
        except asyncio.CancelledError:  # 工作室关闭/切换：预留行也要收尾，不能停在 streaming
            self.active.discard(agent)
            self._finish_slot(slot, agent, parse_tags("".join(chunks))[0], "回复被中断", True)
            self.publish(type="turn_end", agent=agent)
            raise
        except Exception as e:  # 进程崩溃、断线等
            error = str(e) or type(e).__name__
            if adapter is not None:
                await adapter.close()
        finally:
            if gen is not None:  # 提前 break 时立即收尾生成器（让适配器的 finally 跑完）
                try:
                    await gen.aclose()
                except Exception:
                    pass
            self.active.discard(agent)
            self.last_used[agent] = time.time()
        if sent_upto is not None:
            # 回合中途换了新会话：新会话没见过开场说明，存 None 让下一轮重新带上
            reset_mid = self._take_context_reset(agent, adapter)
            seen = {"last_seen": sent_upto, "mem_seen": started_at} if finished or chunks else {}
            self.s.store.update_agent_state(
                self.id, agent, session_id=None if reset_mid else adapter.session_id, **seen)
        clean, ops = parse_tags("".join(chunks))
        memory = self.s.memory.apply(agent, ops, self.name)
        self._finish_slot(slot, agent, clean, error, stopped or self.cancelled, memory)
        self.publish(type="turn_end", agent=agent)
        return clean or None

    # 群聊
    async def handle_user(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        gen = self._gen()
        if self.discussion is not None:
            self.post("user", "chat", text)
            self.discussion.notes.append(text)
            return
        if text.startswith("/讨论"):
            from .discussion import DiscussionState, parse_command, run_discussion
            question, rounds = parse_command(text, self.settings()["discussion_rounds"])
            msg = self.post("user", "chat", text)
            if not question:
                self.post("system", "system", "用法：/讨论 你的问题 [轮数=3]")
                return
            # 等锁期间就算“讨论中”：这时发来的消息作为插话
            self.discussion = state = DiscussionState(question, rounds, start_id=msg["id"])
            try:
                async with self.lock:
                    if self._gen() != gen:  # 排队时被停止
                        return
                    self.cancelled = False
                    await run_discussion(self, question, rounds, state)
            finally:
                if self.discussion is state:
                    self.discussion = None
            return
        self.post("user", "chat", text)
        async with self.lock:
            if self._gen() != gen:  # 排队时被停止：消息已保存，下次增量会带上
                return
            self.cancelled = False
            self.hops.reset()
            cfg = self.settings()
            queue, randomized = plan_recipients(text, cfg["random_mode"])
            if randomized:
                self.post("system", "system", "随机选中：" + " → ".join(DISPLAY[a] for a in queue))
            user_picked = list(queue)
            paused = False
            while queue and not self.cancelled:
                agent = queue.pop(0)
                reply = await self.run_turn(agent)
                if not reply or self.cancelled or paused:
                    continue
                for nxt in ai_mentions(agent, mentionable(reply)):
                    if nxt in queue:
                        continue
                    if not self.hops.step(cfg["max_ai_hops"]):
                        self.post("system", "system",
                                  f"AI 之间已连续 @ {cfg['max_ai_hops']} 次，先暂停，等你发话")
                        # 只撤掉 AI 点名加进来的，用户自己 @ 的照常回复
                        queue[:] = [a for a in queue if a in user_picked]
                        paused = True
                        break
                    queue.append(nxt)

    # 控制
    async def stop(self) -> None:
        self.cancelled = True
        self.stop_gen += 1
        if self.discussion is not None:
            self.discussion.cancelled = True
        for a in list(self.active):
            await self.adapters[a].interrupt()

    async def reap_idle(self, minutes: float) -> None:
        now = time.time()
        for a, ad in list(self.adapters.items()):
            if ad.running and a not in self.active and now - self.last_used.get(a, 0) > minutes * 60:
                await ad.close()

    async def close(self) -> None:
        await asyncio.gather(*(ad.close() for ad in list(self.adapters.values())))
