from __future__ import annotations

import asyncio
import json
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


class Studio:
    """应用级服务：一个工作区一个实例。"""

    def __init__(self, workspace: Path, adapter_factory=make_adapter):
        self.paths = Paths(Path(workspace))
        self.paths.ensure()
        self.store = Store(self.paths.db)
        self.memory = MemoryStore(self.paths.memory)
        self.procman = ProcessManager(self.paths.pids, self.paths.logs)
        self.factory = adapter_factory
        self.hub = Hub()
        self.rooms: dict[int, RoomRuntime] = {}
        self.tasks: set[asyncio.Task] = set()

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
        rooms = list(self.rooms.values())
        for r in rooms:
            await r.stop()
        await asyncio.gather(*(r.close() for r in rooms))
        await self.procman.shutdown_all()  # 兜底：不归任何适配器管的残留

    async def shutdown(self) -> None:
        for t in list(self.tasks):
            t.cancel()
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
        self.hops = HopCounter()
        self.discussion = None  # 进行中的 DiscussionState

    # 基础
    def settings(self) -> dict:
        return self.s.store.get_settings()

    def publish(self, **event) -> None:
        self.s.hub.publish(self.id, event)

    def post(self, author: str, kind: str, content: str) -> dict:
        msg = self.s.store.add_message(self.id, author, kind, content)
        self.publish(type="message", message=msg)
        return msg

    def adapter(self, agent: str) -> AgentAdapter:
        if agent not in self.adapters:
            st = self.s.store.agent_state(self.id, agent)
            cfg = self.settings()
            self.adapters[agent] = self.s.factory(
                agent, self.s.procman, self.s.paths.workspace,
                session_id=st["session_id"],
                model=st["model"] or cfg["default_models"].get(agent),
                effort=st["effort"] or cfg["default_efforts"].get(agent),
                web=cfg["web_search"])
        return self.adapters[agent]

    def set_model(self, agent: str, model: str | None, effort: str | None) -> None:
        self.s.store.update_agent_state(self.id, agent, model=model, effort=effort)
        if agent in self.adapters:
            self.adapters[agent].set_model(model, effort)

    def agent_info(self) -> list[dict]:
        cfg = self.settings()
        out = []
        for a in AGENTS:
            st = self.s.store.agent_state(self.id, a)
            out.append({"id": a, "name": DISPLAY[a],
                        "model": st["model"] or cfg["default_models"].get(a),
                        "effort": st["effort"] or cfg["default_efforts"].get(a),
                        "running": a in self.adapters and self.adapters[a].running,
                        "busy": a in self.active})
        return out

    # 一次 AI 回复
    def build_input(self, agent: str, body: str | None, first: bool = False) -> str:
        """first=True：当作新会话的第一轮（如原会话无法恢复），重新带上开场说明。"""
        st = self.s.store.agent_state(self.id, agent)
        parts = []
        if first or not st["session_id"]:
            parts.append(prompts.preamble(agent, self.name, self.s.memory.index_text(),
                                          self.settings()["web_search"]))
        else:
            fresh = [m for m in self.s.memory.changes_since(st["mem_seen"]) if m.get("agent") != agent]
            if fresh:
                parts.append(prompts.new_memories(fresh))
        if body is None:
            lines = [f"[{'你' if m['author'] == 'user' else DISPLAY.get(m['author'], m['author'])}] {m['content']}"
                     for m in self.s.store.messages(self.id, after=st["last_seen"])
                     if m["kind"] == "chat" and m["author"] != agent]
            parts.append(prompts.wrap_delta(agent, lines))
        else:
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

    async def run_turn(self, agent: str, body: str | None = None) -> str | None:
        """让一个 AI 回复一次。返回去掉记忆标记后的回复文本；出错且无内容时返回 None。"""
        adapter = self.adapter(agent)
        started_at = time.time()
        timeout = self.settings()["turn_timeout_sec"]
        self.active.add(agent)
        self.publish(type="turn_start", agent=agent)
        chunks: list[str] = []
        error = None
        upto = None  # 输入真正发出后才记下；没发出去就不推进 last_seen
        gen = None
        try:
            # 先启动再组织输入：启动时若原会话恢复失败（context_reset），这一轮就要带开场说明
            try:
                await asyncio.wait_for(adapter.ensure_started(), timeout)
            except asyncio.TimeoutError:
                raise RuntimeError(f"启动超过 {timeout} 秒没有完成") from None
            first = self._take_context_reset(agent, adapter)
            text = self.build_input(agent, body, first=first)
            upto = self.s.store.last_message_id(self.id)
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
                    self.publish(type="delta", agent=agent, text=ev.text)
                elif ev.kind == "tool":
                    self.publish(type="tool", agent=agent, text=ev.text)
                elif ev.kind == "error":
                    error = ev.text
                    break
                elif ev.kind == "done":
                    if not chunks and ev.text:
                        chunks.append(ev.text)
                    break
        except Exception as e:  # 进程崩溃、断线等
            error = str(e) or type(e).__name__
            await adapter.close()
        finally:
            if gen is not None:  # 提前 break 时立即收尾生成器（让适配器的 finally 跑完）
                try:
                    await gen.aclose()
                except Exception:
                    pass
            self.active.discard(agent)
            self.last_used[agent] = time.time()
        if upto is not None:
            # 回合中途换了新会话：新会话没见过开场说明，存 None 让下一轮重新带上
            reset_mid = self._take_context_reset(agent, adapter)
            self.s.store.update_agent_state(
                self.id, agent, session_id=None if reset_mid else adapter.session_id,
                last_seen=upto, mem_seen=started_at)
        clean, ops = parse_tags("".join(chunks))
        if clean:
            self.post(agent, "chat", clean)
        for r in self.s.memory.apply(agent, ops, self.name):
            self.post(agent, "memory", json.dumps(r, ensure_ascii=False))
        if error:
            self.post("system", "system", f"{DISPLAY[agent]}：{error}")
        self.publish(type="turn_end", agent=agent)
        return clean or None

    # 群聊
    async def handle_user(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if self.discussion is not None:
            self.post("user", "chat", text)
            self.discussion.notes.append(text)
            return
        if text.startswith("/讨论"):
            from .discussion import parse_command, run_discussion
            question, rounds = parse_command(text, self.settings()["discussion_rounds"])
            self.post("user", "chat", text)
            if not question:
                self.post("system", "system", "用法：/讨论 你的问题 [轮数=3]")
                return
            async with self.lock:
                self.cancelled = False
                await run_discussion(self, question, rounds)
            return
        self.post("user", "chat", text)
        async with self.lock:
            self.cancelled = False
            self.hops.reset()
            cfg = self.settings()
            queue, randomized = plan_recipients(text, cfg["random_mode"])
            if randomized:
                self.post("system", "system", "随机选中：" + " → ".join(DISPLAY[a] for a in queue))
            while queue and not self.cancelled:
                agent = queue.pop(0)
                reply = await self.run_turn(agent)
                if not reply or self.cancelled:
                    continue
                for nxt in ai_mentions(agent, reply):
                    if nxt in queue:
                        continue
                    if not self.hops.step(cfg["max_ai_hops"]):
                        self.post("system", "system",
                                  f"AI 之间已连续 @ {cfg['max_ai_hops']} 次，先暂停，等你发话")
                        queue.clear()
                        break
                    queue.append(nxt)

    # 控制
    async def stop(self) -> None:
        self.cancelled = True
        if self.discussion is not None:
            self.discussion.cancelled = True
        for a in list(self.active):
            await self.adapters[a].interrupt()

    async def reap_idle(self, minutes: float) -> None:
        now = time.time()
        for a, ad in list(self.adapters.items()):
            if ad.running and a not in self.active and now - self.last_used.get(a, now) > minutes * 60:
                await ad.close()

    async def close(self) -> None:
        await asyncio.gather(*(ad.close() for ad in list(self.adapters.values())))
