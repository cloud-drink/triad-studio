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


def parse_verdict(text: str) -> tuple[str | None, str]:
    found = list(VERDICT_RE.finditer(text or ""))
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


def save_conclusion(folder: Path, room_name: str, question: str, summary: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe(room_name)}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(f"# {question}\n\n{summary.strip()}\n", encoding="utf-8")
    return path


async def run_discussion(room, question: str, rounds: int) -> Path | None:
    state = DiscussionState(question, rounds)
    room.discussion = state
    latest: dict[str, str] = {}
    verdicts: dict[str, tuple] = {}
    absent: set[str] = set()
    try:
        room.post("system", "round", f"结构化讨论开始：{question}（最多 {rounds} 轮）")
        room.post("system", "round", "── 第 1 轮 · 独立提案 ──")
        results = await asyncio.gather(
            *(room.run_turn(a, prompts.discussion_first(question)) for a in AGENTS))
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
            results = await asyncio.gather(*(
                room.run_turn(a, prompts.discussion_round(
                    n, question, {o: latest[o] for o in active if o != a}, notes))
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
        room.post("system", "round", f"── 整理结论（{DISPLAY[summarizer]}）──")
        summary = await room.run_turn(
            summarizer, prompts.summary_prompt(question, latest, verdicts, sorted(absent)))
        if not summary:
            return None
        path = save_conclusion(room.s.paths.conclusions, room.name, question, summary)
        m = room.s.memory.add(summarizer, "project", f"讨论结论：{question} → 见 .studio/conclusions/{path.name}",
                              room.name)
        room.post(summarizer, "memory", json.dumps(
            {"action": "add", "agent": summarizer, "id": m["id"], "content": m["content"]}, ensure_ascii=False))
        room.post("system", "system", f"结论已保存：{path.name}")
        return path
    finally:
        room.discussion = None
