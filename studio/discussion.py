from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import prompts
from .config import AGENTS, DISPLAY

VERDICT_RE = re.compile(r"\[(AGREE|DISAGREE)(?::\s*([^\]]*))?\]")
ROUNDS_RE = re.compile(r"\s*(?:轮数|rounds)\s*=\s*(\d+)\s*$")


@dataclass
class DiscussionState:
    question: str
    rounds: int
    notes: list[str] = field(default_factory=list)
    cancelled: bool = False
    start_id: int = 0  # “/讨论”这条消息的 id；之后的发言靠正文/插话传达，不再进群聊增量


def parse_verdict(text: str) -> tuple[str | None, str]:
    """只看最后 3 个非空行，避免正文里引用的 [AGREE] 被误判为表态。"""
    tail = "\n".join([ln for ln in (text or "").splitlines() if ln.strip()][-3:])
    found = list(VERDICT_RE.finditer(tail))
    if not found:
        return None, ""
    m = found[-1]
    return m.group(1).lower(), (m.group(2) or "").strip()


def parse_command(text: str, default_rounds: int) -> tuple[str, int]:
    body = text.strip()[len("/讨论"):].strip()
    rounds = default_rounds
    m = ROUNDS_RE.search(body)
    if m:
        rounds = max(1, min(10, int(m.group(1))))
        body = body[: m.start()].strip()
    return body, rounds


def _safe(name: str) -> str:
    return re.sub(r"[^\w一-鿿-]+", "_", name).strip("_") or "room"


CONCLUSION_META_RE = re.compile(r"^<!--\s*studio:room_id=(\d+)\s*-->\n?")


def save_conclusion(folder: Path, room_name: str, question: str, summary: str,
                    room_id: int | None = None) -> Path:
    """首行可带 <!-- studio:room_id=N -->，结论页据此回到原讨论室。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe(room_name)}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    head = f"<!-- studio:room_id={room_id} -->\n" if room_id is not None else ""
    path.write_text(f"{head}# {question}\n\n{summary.strip()}\n", encoding="utf-8")
    return path


def read_conclusion(text: str) -> tuple[int | None, str]:
    """拆出 (room_id, 正文)；旧文件没有元信息时 room_id 为 None。"""
    m = CONCLUSION_META_RE.match(text)
    if not m:
        return None, text
    return int(m.group(1)), text[m.end():]


def conclusion_info(p: Path) -> dict | None:
    """结论列表里的一项 {name, title, mtime, room_id}；读不了返回 None。"""
    try:
        room_id, text = read_conclusion(p.read_text(encoding="utf-8"))
        mtime = p.stat().st_mtime
    except (OSError, UnicodeDecodeError):
        return None
    first = text.splitlines()[0] if text.strip() else ""
    return {"name": p.name, "title": first.lstrip("# ").strip() or p.stem,
            "mtime": mtime, "room_id": room_id}


async def run_discussion(room, question: str, rounds: int,
                         state: DiscussionState | None = None) -> Path | None:
    state = state or DiscussionState(question, rounds, start_id=room.s.store.last_message_id(room.id))
    room.discussion = state
    latest: dict[str, str] = {}
    verdicts: dict[str, tuple] = {}
    absent: set[str] = set()
    try:
        room.post("system", "round", f"结构化讨论开始：{question}（最多 {rounds} 轮）")
        room.post("system", "round", "── 第 1 轮 · 独立提案 ──")
        upto = room.s.store.last_message_id(room.id)  # 同一轮共用快照，并行回复互不影响
        results = await asyncio.gather(
            *(room.run_turn(a, prompts.discussion_first(question), upto) for a in AGENTS))
        for a, r in zip(AGENTS, results):
            if r:
                latest[a] = r
            else:
                absent.add(a)

        for n in range(2, rounds + 1):
            active = [a for a in AGENTS if a in latest and a not in absent]
            if state.cancelled or len(active) < 2:
                break
            room.post("system", "round", f"── 第 {n} 轮 · 互评修改 ──")
            notes, state.notes = state.notes, []
            upto = room.s.store.last_message_id(room.id)
            results = await asyncio.gather(*(
                room.run_turn(a, prompts.discussion_round(
                    n, question, {o: latest[o] for o in active if o != a}, notes), upto)
                for a in active))
            for a, r in zip(active, results):
                if r:
                    latest[a] = r
                    verdicts[a] = parse_verdict(r)
                else:
                    absent.add(a)
            still = [a for a in active if a not in absent]
            agreed = [a for a in still if verdicts.get(a, (None,))[0] == "agree"]
            room.post("system", "round", f"第 {n} 轮：{len(agreed)}/{len(still)} 已同意")
            if still and len(agreed) == len(still):
                break

        if state.cancelled:
            room.post("system", "system", "讨论已停止。需要的话可以 @claude 整理已有内容。")
            return None
        if not latest:
            room.post("system", "system", "没有 AI 给出方案，讨论结束。")
            return None

        summarizer = room.settings()["summarizer"]
        if summarizer not in AGENTS:  # 设置里写了无效值时兜底
            summarizer = AGENTS[0]
        # 整理失败就换在场的其他 AI 接手
        candidates = [summarizer] + [a for a in AGENTS if a != summarizer and a in latest and a not in absent]
        notes, state.notes = state.notes, []  # 最后一轮或只有 1 轮时的插话
        prompt = prompts.summary_prompt(question, latest, verdicts, sorted(absent), notes)
        summary = None
        for i, summarizer in enumerate(candidates):
            if i:
                room.post("system", "system", f"改由 {DISPLAY[summarizer]} 整理结论")
            room.post("system", "round", f"── 整理结论（{DISPLAY[summarizer]}）──")
            summary = await room.run_turn(summarizer, prompt)
            if state.cancelled:
                room.post("system", "system", "讨论已停止，结论未保存")
                return None
            if summary:
                break
        if not summary:
            room.post("system", "system", "整理结论失败，结论未保存")
            return None
        path = save_conclusion(room.s.paths.conclusions, room.name, question, summary, room_id=room.id)
        m = room.s.memory.add(summarizer, "project", f"讨论结论：{question} → 见 .studio/conclusions/{path.name}",
                              room.name, room.id)
        room.post(summarizer, "memory", json.dumps(
            {"action": "add", "agent": summarizer, "id": m["id"], "content": m["content"]}, ensure_ascii=False))
        room.post("system", "system", f"结论已保存：{path.name}")
        return path
    finally:
        room.discussion = None
