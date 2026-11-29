from __future__ import annotations

import itertools
import random
import re

from .config import AGENTS, ALIASES, ALL_WORDS

# @ 前面不能是字母数字（排除邮箱），后面取到非字母数字/汉字为止
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.])@([A-Za-z]+|全部)")

ALL_ORDERS: list[tuple[str, ...]] = [
    p for n in (1, 2, 3) for p in itertools.permutations(AGENTS, n)
]  # 3 + 6 + 6 = 15 种


def parse_mentions(text: str) -> list[str]:
    result: list[str] = []
    for m in MENTION_RE.finditer(text):
        word = m.group(1).lower() if m.group(1) != "全部" else "全部"
        if word in ALL_WORDS:
            return list(AGENTS)
        agent = ALIASES.get(word)
        if agent and agent not in result:
            result.append(agent)
    return result


def random_order(mode: str, rng: random.Random | None = None) -> list[str]:
    rng = rng or random.Random()
    if mode == "single":
        return [rng.choice(AGENTS)]
    return list(rng.choice(ALL_ORDERS))


def plan_recipients(
    text: str, mode: str = "claude", rng: random.Random | None = None
) -> tuple[list[str], bool]:
    """返回 (回复顺序, 是否随机抽签)。
    用户显式 @ 时按点名发送；否则若 mode 是具体 AI 名称（如默认的 claude），直接交由该主理 AI。"""
    mentioned = parse_mentions(text)
    if mentioned:
        return mentioned, False
    if mode in AGENTS:
        return [mode], False
    return random_order(mode, rng), True


def ai_mentions(author: str, text: str) -> list[str]:
    return [a for a in parse_mentions(text) if a != author]


class HopCounter:
    """AI 之间连续 @ 的次数；用户发言时 reset。"""

    def __init__(self) -> None:
        self.count = 0

    def reset(self) -> None:
        self.count = 0

    def step(self, limit: int) -> bool:
        if self.count >= limit:
            return False
        self.count += 1
        return True
