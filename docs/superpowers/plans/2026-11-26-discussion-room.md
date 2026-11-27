# 第一期：讨论室 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 本地网页版「AI 脑力工作室」：同一工作区里通过 @ 与 Claude / Codex / Antigravity 群聊，支持 `/讨论` 结构化讨论、三方共享记忆、模型切换，退出时所有 AI 进程必定结束。

**Architecture:** Python FastAPI 后端 + 静态网页前端（REST + WebSocket）。三家 AI 各一个适配器，走各自原生长连接协议（Claude stream-json / Codex app-server JSON-RPC / Antigravity ACP JSON-RPC），对上暴露统一 `AgentAdapter` 接口。所有 AI 进程都经 `ProcessManager` 通过看门脚本启动在独立进程组里。

**Tech Stack:** Python 3.13（`/opt/homebrew/anaconda3/envs/ai-using`），FastAPI、uvicorn、SQLite（标准库）、pytest + pytest-asyncio、httpx（测试用）；前端原生 HTML/JS，无构建工具。

**设计文档:** `docs/superpowers/specs/2026-11-26-discussion-room-design.md`

**约定:**
- 所有命令在项目根目录 `/Users/yehaowei/my-project/ai脑力工作室` 运行，`PY=/opt/homebrew/anaconda3/envs/ai-using/bin/python`。
- 依赖（fastapi、uvicorn、httpx、pytest、pytest-asyncio）环境里已装好，无需安装。
- 内部统一用 agent key：`claude` / `codex` / `antigravity`；`@agy`、`@gemini` 是 `antigravity` 的别名。

---

## 文件结构

```
studio/
  __init__.py
  __main__.py            入口：python -m studio --workspace PATH
  config.py              常量、CLI 路径、默认设置、工作区路径
  types.py               AgentEvent / ModelInfo 数据类
  store.py               SQLite：讨论室、消息、各 AI 会话状态、设置
  router.py              @ 解析、随机抽签、AI 互 @ 跳数计数
  memory.py              记忆读写、<memory> 标记解析、回收区
  prompts.py             下发给 AI 的提示词模板
  watchdog.py            独立小脚本：在进程组里运行 AI，工作室死了就杀整组
  procman.py             进程管理：启动、停止、残留清理
  adapters/
    __init__.py          make_adapter 工厂
    base.py              AgentAdapter 抽象类 + JSON 行读写工具
    jsonrpc.py           JSON-RPC over stdio 连接（Codex/Antigravity 共用）
    claude.py            Claude stream-json 适配器
    codex.py             Codex app-server 适配器
    antigravity.py       Antigravity ACP 适配器
  hub.py                 WebSocket 事件分发
  room.py                Studio（应用服务）+ RoomRuntime（单个讨论室运行时、群聊流程）
  discussion.py          结构化讨论引擎
  server.py              FastAPI 路由
web/
  index.html  style.css  app.js
docs/api.md              前后端接口文档（供后续 GPT 重做 UI）
scripts/smoke.py         真实连通测试（手动运行，消耗少量额度）
tests/
  conftest.py  fakes.py
  fixtures/fake_rpc_agent.py  fixtures/crash_parent.py
  test_router.py test_store.py test_memory.py test_procman.py test_jsonrpc.py
  test_translate.py test_room.py test_discussion.py test_server.py
pytest.ini  requirements.txt  .gitignore
```

---

### Task 0: 初始化仓库与测试配置

> 执行前先征得用户同意执行 `git init`（用户此前说过同意后再初始化）。若用户不同意，跳过本计划中所有 `git` 步骤。

**Files:**
- Create: `.gitignore`, `pytest.ini`, `requirements.txt`, `studio/__init__.py`, `studio/adapters/__init__.py`（Task 9 再填内容）, `tests/__init__.py`

- [ ] **Step 1: 初始化 git**

```bash
git init && git branch -m main
```

- [ ] **Step 2: 写入基础文件**

`.gitignore`:
```
__pycache__/
.pytest_cache/
.studio/
*.pyc
```

`pytest.ini`:
```ini
[pytest]
testpaths = tests
asyncio_mode = auto
asyncio_default_fixture_loop_scope = function
```

`requirements.txt`:
```
fastapi
uvicorn
httpx
pytest
pytest-asyncio
```

`studio/__init__.py`:
```python
"""AI 脑力工作室：本地多 AI 讨论室。"""
```

`studio/adapters/__init__.py`、`tests/__init__.py`：空文件。

- [ ] **Step 3: 确认 pytest 可运行**

Run: `$PY -m pytest -q`
Expected: `no tests ran`（退出码 5 属正常）

- [ ] **Step 4: Commit**

```bash
git add .gitignore pytest.ini requirements.txt studio tests AGENTS.md docs
git commit -m "chore: 初始化项目骨架与文档"
```

---

### Task 1: 配置与基础类型

**Files:**
- Create: `studio/config.py`, `studio/types.py`

- [ ] **Step 1: 写 `studio/config.py`**

```python
from __future__ import annotations

import copy
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

AGENTS: tuple[str, ...] = ("claude", "codex", "antigravity")
DISPLAY = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}
ALIASES = {
    "claude": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "gemini": "antigravity",
}
ALL_WORDS = ("全部", "all")

# 启动 AI 进程前要清掉的环境变量，确保走用户本人订阅而不是 API 计费
STRIP_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
)


def _find(name: str, fallbacks: list[str]) -> str:
    found = shutil.which(name)
    if found:
        return found
    for f in fallbacks:
        p = os.path.expanduser(f)
        if os.path.exists(p):
            return p
    return name


CLI_PATHS = {
    "claude": _find("claude", ["/opt/homebrew/bin/claude"]),
    "codex": _find("codex", ["/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"]),
    "antigravity": _find("agy", ["~/.local/bin/agy"]),
}

DEFAULT_SETTINGS: dict = {
    "summarizer": "claude",
    "discussion_rounds": 3,
    "max_ai_hops": 4,
    "random_mode": "multi",  # multi：随机 1-3 个；single：只随机 1 个
    "web_search": True,
    "turn_timeout_sec": 300,
    "idle_close_min": 15,
    "default_models": {"claude": None, "codex": None, "antigravity": None},
    "default_efforts": {"claude": None, "codex": None, "antigravity": None},
}


def default_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS)


@dataclass
class Paths:
    workspace: Path

    @property
    def root(self) -> Path:
        return self.workspace / ".studio"

    @property
    def db(self) -> Path:
        return self.root / "studio.db"

    @property
    def memory(self) -> Path:
        return self.root / "memory"

    @property
    def conclusions(self) -> Path:
        return self.root / "conclusions"

    @property
    def pids(self) -> Path:
        return self.root / "pids.json"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def models_cache(self) -> Path:
        return self.root / "models.json"

    def ensure(self) -> None:
        for p in (self.root, self.memory, self.conclusions, self.logs):
            p.mkdir(parents=True, exist_ok=True)
```

- [ ] **Step 2: 写 `studio/types.py`**

```python
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class AgentEvent:
    """适配器吐出的统一事件。kind: delta | tool | done | error"""

    kind: str
    text: str = ""


@dataclass
class ModelInfo:
    id: str
    name: str
    efforts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
```

- [ ] **Step 3: 确认可导入**

Run: `$PY -c "import studio.config, studio.types; print(studio.config.CLI_PATHS)"`
Expected: 打印三个 CLI 的绝对路径

- [ ] **Step 4: Commit**

```bash
git add studio/config.py studio/types.py
git commit -m "feat: 配置常量与基础类型"
```

---

### Task 2: 路由器（@ 解析、随机抽签、跳数）

**Files:**
- Create: `studio/router.py`
- Test: `tests/test_router.py`

- [ ] **Step 1: 写失败测试 `tests/test_router.py`**

```python
import random

from studio.router import HopCounter, ai_mentions, parse_mentions, plan_recipients, random_order


def test_parse_single_and_alias():
    assert parse_mentions("@claude 你好") == ["claude"]
    assert parse_mentions("@agy 看看") == ["antigravity"]
    assert parse_mentions("@Gemini 看看") == ["antigravity"]


def test_parse_multiple_keeps_order_and_dedupes():
    assert parse_mentions("@codex 先说 @claude 再说 @codex") == ["codex", "claude"]


def test_parse_all():
    assert parse_mentions("@全部 讨论一下") == ["claude", "codex", "antigravity"]
    assert parse_mentions("@all hi") == ["claude", "codex", "antigravity"]


def test_parse_ignores_email_and_unknown():
    assert parse_mentions("发到 a@claude.com 吧 @bob") == []


def test_plan_with_mentions_is_not_random():
    agents, randomized = plan_recipients("@codex hi", "multi")
    assert agents == ["codex"] and randomized is False


def test_random_multi_covers_15_orders():
    rng = random.Random(0)
    seen = {tuple(random_order("multi", rng)) for _ in range(3000)}
    assert len(seen) == 15
    assert all(1 <= len(s) <= 3 and len(set(s)) == len(s) for s in seen)


def test_random_single():
    rng = random.Random(1)
    for _ in range(50):
        assert len(random_order("single", rng)) == 1


def test_plan_without_mentions_is_random():
    agents, randomized = plan_recipients("大家好", "multi", random.Random(2))
    assert randomized is True and 1 <= len(agents) <= 3


def test_ai_mentions_excludes_self():
    assert ai_mentions("claude", "@claude @codex 你怎么看") == ["codex"]


def test_hop_counter():
    h = HopCounter()
    assert [h.step(2), h.step(2), h.step(2)] == [True, True, False]
    h.reset()
    assert h.step(2) is True
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_router.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'studio.router'`

- [ ] **Step 3: 写 `studio/router.py`**

```python
from __future__ import annotations

import itertools
import random
import re

from .config import AGENTS, ALIASES, ALL_WORDS

# @ 前面不能是字母数字（排除邮箱），后面取到非字母数字/汉字为止
MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z]+|全部)")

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
    text: str, mode: str, rng: random.Random | None = None
) -> tuple[list[str], bool]:
    """返回 (回复顺序, 是否随机抽签)。"""
    mentioned = parse_mentions(text)
    if mentioned:
        return mentioned, False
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
```

- [ ] **Step 4: 运行确认通过**

Run: `$PY -m pytest tests/test_router.py -q`
Expected: `10 passed`

- [ ] **Step 5: Commit**

```bash
git add studio/router.py tests/test_router.py
git commit -m "feat: @ 路由、随机抽签与跳数计数"
```

---

### Task 3: SQLite 存储

**Files:**
- Create: `studio/store.py`
- Test: `tests/test_store.py`

- [ ] **Step 1: 写失败测试 `tests/test_store.py`**

```python
from studio.store import Store


def test_rooms_and_messages(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("架构设计")
    assert s.get_room(r["id"])["name"] == "架构设计"
    assert [x["name"] for x in s.list_rooms()] == ["架构设计"]
    m1 = s.add_message(r["id"], "user", "chat", "你好")
    m2 = s.add_message(r["id"], "claude", "chat", "嗨")
    assert s.last_message_id(r["id"]) == m2["id"]
    assert [m["content"] for m in s.messages(r["id"], after=m1["id"])] == ["嗨"]


def test_agent_state_defaults_and_update(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    r = s.create_room("x")
    st = s.agent_state(r["id"], "codex")
    assert st == {"session_id": None, "last_seen": 0, "model": None, "effort": None, "mem_seen": 0.0}
    s.update_agent_state(r["id"], "codex", session_id="t1", last_seen=5)
    s.update_agent_state(r["id"], "codex", model="gpt-6.2-sol")
    st = s.agent_state(r["id"], "codex")
    assert st["session_id"] == "t1" and st["last_seen"] == 5 and st["model"] == "gpt-6.2-sol"


def test_settings_merge_defaults(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    assert s.get_settings()["discussion_rounds"] == 3
    s.update_settings({"discussion_rounds": 5, "unknown_key": 1})
    got = s.get_settings()
    assert got["discussion_rounds"] == 5 and "unknown_key" not in got
    assert Store(tmp_path / "db.sqlite").get_settings()["discussion_rounds"] == 5
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_store.py -q`
Expected: FAIL，`No module named 'studio.store'`

- [ ] **Step 3: 写 `studio/store.py`**

```python
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .config import default_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, author TEXT NOT NULL,
  kind TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
CREATE TABLE IF NOT EXISTS agent_state(
  room_id INTEGER NOT NULL, agent TEXT NOT NULL, session_id TEXT,
  last_seen INTEGER NOT NULL DEFAULT 0, model TEXT, effort TEXT,
  mem_seen REAL NOT NULL DEFAULT 0, PRIMARY KEY(room_id, agent));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

STATE_FIELDS = ("session_id", "last_seen", "model", "effort", "mem_seen")


class Store:
    """所有方法都在事件循环线程里同步调用；SQLite 操作很快，不另开线程。"""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    # 讨论室
    def create_room(self, name: str) -> dict:
        cur = self.db.execute(
            "INSERT INTO rooms(name, created) VALUES(?, ?)", (name, time.time())
        )
        self.db.commit()
        return self.get_room(cur.lastrowid)

    def get_room(self, room_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        return dict(row) if row else None

    def list_rooms(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM rooms ORDER BY id")]

    # 消息
    def add_message(self, room_id: int, author: str, kind: str, content: str) -> dict:
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO messages(room_id, author, kind, content, created) VALUES(?,?,?,?,?)",
            (room_id, author, kind, content, now),
        )
        self.db.commit()
        return {"id": cur.lastrowid, "room_id": room_id, "author": author,
                "kind": kind, "content": content, "created": now}

    def messages(self, room_id: int, after: int = 0, limit: int = 1000) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM messages WHERE room_id=? AND id>? ORDER BY id LIMIT ?",
            (room_id, after, limit),
        )
        return [dict(r) for r in rows]

    def last_message_id(self, room_id: int) -> int:
        row = self.db.execute(
            "SELECT COALESCE(MAX(id), 0) FROM messages WHERE room_id=?", (room_id,)
        ).fetchone()
        return int(row[0])

    # 各 AI 在各讨论室的会话状态
    def agent_state(self, room_id: int, agent: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM agent_state WHERE room_id=? AND agent=?", (room_id, agent)
        ).fetchone()
        if not row:
            return {"session_id": None, "last_seen": 0, "model": None,
                    "effort": None, "mem_seen": 0.0}
        return {k: row[k] for k in STATE_FIELDS}

    def update_agent_state(self, room_id: int, agent: str, **fields) -> None:
        state = self.agent_state(room_id, agent)
        state.update({k: v for k, v in fields.items() if k in STATE_FIELDS})
        self.db.execute(
            "INSERT OR REPLACE INTO agent_state(room_id, agent, session_id, last_seen, model, effort, mem_seen)"
            " VALUES(?,?,?,?,?,?,?)",
            (room_id, agent, state["session_id"], state["last_seen"], state["model"],
             state["effort"], state["mem_seen"]),
        )
        self.db.commit()

    # 设置
    def get_settings(self) -> dict:
        settings = default_settings()
        for row in self.db.execute("SELECT key, value FROM settings"):
            if row["key"] in settings:
                settings[row["key"]] = json.loads(row["value"])
        return settings

    def update_settings(self, patch: dict) -> dict:
        allowed = default_settings()
        for k, v in patch.items():
            if k in allowed:
                self.db.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
        self.db.commit()
        return self.get_settings()
```

- [ ] **Step 4: 运行确认通过**

Run: `$PY -m pytest tests/test_store.py -q`
Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add studio/store.py tests/test_store.py
git commit -m "feat: SQLite 存储（讨论室/消息/会话状态/设置）"
```

---

### Task 4: 记忆模块

**Files:**
- Create: `studio/memory.py`
- Test: `tests/test_memory.py`

- [ ] **Step 1: 写失败测试 `tests/test_memory.py`**

```python
import os
import time

from studio.memory import MemoryStore, parse_tags


def test_parse_tags_add_update_delete():
    text = ('好的。<memory type="feedback">用户偏好 FastAPI</memory>\n'
            '<memory id="m1">改后的内容</memory><memory id="m2" action="delete"></memory>')
    clean, ops = parse_tags(text)
    assert clean == "好的。"
    assert [(o.action, o.type, o.id, o.content) for o in ops] == [
        ("add", "feedback", None, "用户偏好 FastAPI"),
        ("update", None, "m1", "改后的内容"),
        ("delete", None, "m2", ""),
    ]


def test_parse_tags_bad_type_defaults_to_project():
    _, ops = parse_tags('<memory type="xx">a</memory>')
    assert ops[0].type == "project"


def test_add_list_index(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("codex", "user", "用户喜欢简洁回答", "架构设计")
    assert ms.list("codex")[0]["content"] == "用户喜欢简洁回答"
    assert ms.list("codex")[0]["room"] == "架构设计"
    idx = ms.index_text()
    assert f"[Codex] {m['id']} (user) 用户喜欢简洁回答" in idx
    assert (tmp_path / "codex" / "MEMORY.md").read_text().count(m["id"]) == 1


def test_update_delete_restore(tmp_path):
    ms = MemoryStore(tmp_path)
    m = ms.add("claude", "project", "旧", "r")
    assert ms.update("claude", m["id"], "新")["content"] == "新"
    assert ms.update("codex", m["id"], "越权") is None  # 不能改别人的
    assert ms.delete("claude", m["id"]) is True
    assert ms.list("claude") == []
    assert ms.trash_list()[0]["id"] == m["id"]
    assert ms.restore("claude", m["id"]) is True
    assert ms.list("claude")[0]["content"] == "新"


def test_apply_ops(tmp_path):
    ms = MemoryStore(tmp_path)
    _, ops = parse_tags('<memory type="user">A</memory>')
    res = ms.apply("antigravity", ops, "r")
    assert res[0]["action"] == "add" and res[0]["agent"] == "antigravity"
    _, ops = parse_tags(f'<memory id="{res[0]["id"]}" action="delete"></memory>')
    assert ms.apply("antigravity", ops, "r")[0]["action"] == "delete"
    _, ops = parse_tags('<memory id="nope">x</memory>')
    assert ms.apply("antigravity", ops, "r") == []


def test_changes_since_and_purge(tmp_path):
    ms = MemoryStore(tmp_path)
    t0 = time.time()
    ms.add("claude", "user", "新记忆", "r")
    assert [m["content"] for m in ms.changes_since(t0 - 1)] == ["新记忆"]
    assert ms.changes_since(time.time() + 1) == []
    m = ms.add("claude", "user", "将过期", "r")
    ms.delete("claude", m["id"])
    old = time.time() - 40 * 86400
    for f in (tmp_path / ".trash").iterdir():
        os.utime(f, (old, old))
    ms.purge_trash(30)
    assert ms.trash_list() == []
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_memory.py -q`
Expected: FAIL，`No module named 'studio.memory'`

- [ ] **Step 3: 写 `studio/memory.py`**

```python
from __future__ import annotations

import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import AGENTS, DISPLAY

TYPES = ("user", "feedback", "project", "reference")
TAG_RE = re.compile(r"<memory\b([^>]*)>(.*?)</memory>", re.S)
ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


@dataclass
class MemoryOp:
    action: str  # add | update | delete
    type: str | None
    id: str | None
    content: str


def parse_tags(text: str) -> tuple[str, list[MemoryOp]]:
    """把 AI 回复里的 <memory> 标记剥离出来，返回 (干净文本, 操作列表)。"""
    ops: list[MemoryOp] = []

    def repl(m: re.Match) -> str:
        attrs = dict(ATTR_RE.findall(m.group(1)))
        content = m.group(2).strip()
        mid = attrs.get("id")
        if mid and (attrs.get("action") == "delete" or not content):
            ops.append(MemoryOp("delete", None, mid, ""))
        elif mid:
            ops.append(MemoryOp("update", None, mid, content))
        elif content:
            mtype = attrs.get("type") if attrs.get("type") in TYPES else "project"
            ops.append(MemoryOp("add", mtype, None, content))
        return ""

    clean = TAG_RE.sub(repl, text).strip()
    return clean, ops


def _summary(content: str) -> str:
    line = content.strip().splitlines()[0] if content.strip() else ""
    return line[:80]


class MemoryStore:
    """目录结构：<root>/<agent>/MEMORY.md + <id>.md；<root>/.trash/<agent>__<id>.md"""

    def __init__(self, root: Path):
        self.root = root
        self.trash = root / ".trash"
        for a in AGENTS:
            (root / a).mkdir(parents=True, exist_ok=True)
        self.trash.mkdir(parents=True, exist_ok=True)

    # 文件读写
    @staticmethod
    def _write(path: Path, meta: dict, content: str) -> None:
        head = "\n".join(f"{k}: {v}" for k, v in meta.items())
        path.write_text(f"---\n{head}\n---\n{content.strip()}\n", encoding="utf-8")

    @staticmethod
    def _read(path: Path) -> dict:
        raw = path.read_text(encoding="utf-8")
        _, head, body = raw.split("---\n", 2)
        meta = dict(line.split(": ", 1) for line in head.strip().splitlines() if ": " in line)
        meta["content"] = body.strip()
        meta["created"] = float(meta.get("created", 0))
        meta["updated"] = float(meta.get("updated", meta["created"]))
        return meta

    def _path(self, agent: str, mid: str) -> Path:
        return self.root / agent / f"{mid}.md"

    def _reindex(self, agent: str) -> None:
        lines = [f"- {m['id']} ({m['type']}) {_summary(m['content'])}" for m in self.list(agent)]
        (self.root / agent / "MEMORY.md").write_text(
            f"# {DISPLAY[agent]} 的记忆\n\n" + "\n".join(lines) + "\n", encoding="utf-8"
        )

    # 增删改查
    def add(self, agent: str, mtype: str, content: str, room: str) -> dict:
        now = time.time()
        mid = time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
        meta = {"id": mid, "agent": agent, "type": mtype, "room": room,
                "created": now, "updated": now}
        self._write(self._path(agent, mid), meta, content)
        self._reindex(agent)
        return {**meta, "content": content.strip()}

    def get(self, agent: str, mid: str) -> dict | None:
        p = self._path(agent, mid)
        return self._read(p) if p.exists() else None

    def update(self, agent: str, mid: str, content: str) -> dict | None:
        m = self.get(agent, mid)
        if not m:
            return None
        m["content"] = content.strip()
        m["updated"] = time.time()
        body = m.pop("content")
        self._write(self._path(agent, mid), m, body)
        self._reindex(agent)
        return {**m, "content": body}

    def delete(self, agent: str, mid: str) -> bool:
        p = self._path(agent, mid)
        if not p.exists():
            return False
        shutil.move(str(p), str(self.trash / f"{agent}__{mid}.md"))
        self._reindex(agent)
        return True

    def restore(self, agent: str, mid: str) -> bool:
        t = self.trash / f"{agent}__{mid}.md"
        if not t.exists():
            return False
        shutil.move(str(t), str(self._path(agent, mid)))
        self._reindex(agent)
        return True

    def list(self, agent: str) -> list[dict]:
        items = [self._read(p) for p in (self.root / agent).glob("*.md") if p.name != "MEMORY.md"]
        return sorted(items, key=lambda m: m["created"])

    def trash_list(self) -> list[dict]:
        return sorted((self._read(p) for p in self.trash.glob("*.md")), key=lambda m: m["created"])

    def purge_trash(self, days: int = 30) -> None:
        cutoff = time.time() - days * 86400
        for p in self.trash.glob("*.md"):
            if p.stat().st_mtime < cutoff:
                p.unlink()

    def index_text(self) -> str:
        lines = []
        for a in AGENTS:
            for m in self.list(a):
                lines.append(f"[{DISPLAY[a]}] {m['id']} ({m['type']}) {_summary(m['content'])}")
        return "\n".join(lines)

    def changes_since(self, ts: float) -> list[dict]:
        out = [m for a in AGENTS for m in self.list(a) if m["updated"] > ts]
        return sorted(out, key=lambda m: m["updated"])

    def apply(self, agent: str, ops: list[MemoryOp], room: str) -> list[dict]:
        """执行 AI 的记忆操作，只能改自己的。返回成功的操作（用于聊天提示）。"""
        results = []
        for op in ops:
            if op.action == "add":
                m = self.add(agent, op.type or "project", op.content, room)
                results.append({"action": "add", "agent": agent, "id": m["id"], "content": m["content"]})
            elif op.action == "update" and self.update(agent, op.id, op.content):
                results.append({"action": "update", "agent": agent, "id": op.id, "content": op.content})
            elif op.action == "delete":
                old = self.get(agent, op.id)
                if old and self.delete(agent, op.id):
                    results.append({"action": "delete", "agent": agent, "id": op.id, "content": old["content"]})
        return results
```

- [ ] **Step 4: 运行确认通过**

Run: `$PY -m pytest tests/test_memory.py -q`
Expected: `6 passed`

- [ ] **Step 5: Commit**

```bash
git add studio/memory.py tests/test_memory.py
git commit -m "feat: 三方记忆存储、标记解析与回收区"
```

---

### Task 5: 进程管理与看门脚本

**Files:**
- Create: `studio/watchdog.py`, `studio/procman.py`, `tests/fixtures/__init__.py`（空）, `tests/fixtures/crash_parent.py`
- Test: `tests/test_procman.py`

- [ ] **Step 1: 写失败测试 `tests/test_procman.py`**

```python
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from studio.procman import WATCHDOG, ProcessManager

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_dead(pgid: int, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not group_alive(pgid):
            return True
        time.sleep(0.1)
    return False


async def test_spawn_and_terminate(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(["sleep", "60"], tmp_path, label="sleep")
    assert group_alive(proc.pid)
    assert str(proc.pid) in json.loads((tmp_path / "pids.json").read_text())
    assert len(pm.running()) == 1
    await pm.terminate(proc)
    assert wait_dead(proc.pid)
    assert pm.running() == []
    assert json.loads((tmp_path / "pids.json").read_text()) == {}


async def test_spawn_strips_api_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-leak")
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn(
        [sys.executable, "-c", "import os;print(os.environ.get('ANTHROPIC_API_KEY','none'), os.environ.get('X_EXTRA'))"],
        tmp_path, {"X_EXTRA": "1"}, label="env",
    )
    out = (await proc.stdout.read()).decode().strip()
    assert out == "none 1"
    await pm.terminate(proc)


async def test_shutdown_all(tmp_path):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    p1 = await pm.spawn(["sleep", "60"], tmp_path, label="a")
    p2 = await pm.spawn(["sleep", "60"], tmp_path, label="b")
    await pm.shutdown_all()
    assert wait_dead(p1.pid) and wait_dead(p2.pid)


def test_parent_crash_kills_group(tmp_path):
    child = subprocess.Popen(
        [sys.executable, str(FIXTURES / "crash_parent.py"), str(ROOT), str(tmp_path)],
        stdout=subprocess.PIPE, text=True,
    )
    pgid = int(child.stdout.readline().strip())
    child.wait(timeout=10)
    assert wait_dead(pgid), "工作室崩溃后，看门脚本应在几秒内杀掉整组"


def test_cleanup_stale(tmp_path):
    wd = subprocess.Popen(
        [sys.executable, "-I", str(WATCHDOG), str(os.getpid()), "sleep", "60"],
        start_new_session=True,
    )
    (tmp_path / "pids.json").write_text(json.dumps(
        {str(wd.pid): {"label": "old"}, str(os.getpid()): {"label": "not-ours"}}
    ))
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    assert pm.cleanup_stale() == 1  # 只杀看门脚本，绝不误杀别的进程
    wd.wait(timeout=5)
    assert wait_dead(wd.pid)
    assert json.loads((tmp_path / "pids.json").read_text()) == {}
```

- [ ] **Step 2: 写测试夹具 `tests/fixtures/crash_parent.py`**

```python
"""模拟工作室崩溃：启动一个 AI 进程后用 SIGKILL 自杀。"""
import asyncio
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from studio.procman import ProcessManager  # noqa: E402

work = Path(sys.argv[2])


async def main() -> None:
    pm = ProcessManager(work / "pids.json", work / "logs")
    proc = await pm.spawn(["sleep", "60"], work, label="sleep")
    print(proc.pid, flush=True)
    await asyncio.sleep(0.5)
    os.kill(os.getpid(), signal.SIGKILL)


asyncio.run(main())
```

- [ ] **Step 3: 运行确认失败**

Run: `$PY -m pytest tests/test_procman.py -q`
Expected: FAIL，`No module named 'studio.procman'`

- [ ] **Step 4: 写 `studio/watchdog.py`**（独立脚本，不导入 studio 包）

```python
"""看门脚本：python -I watchdog.py <工作室PID> <命令...>

自己是进程组组长（由 ProcessManager 以 start_new_session 启动），
子进程继承本进程的 stdin/stdout/stderr 与进程组。
- 工作室退出/崩溃（父进程变了）→ 杀掉整组
- 收到 SIGTERM/SIGINT → 先 TERM 整组，3 秒后 KILL 整组
- 子进程自己退出 → 清理组内残留后退出
"""
import os
import signal
import subprocess
import sys
import time


def kill_group(child: subprocess.Popen, grace: float = 3.0) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        os.killpg(0, signal.SIGTERM)
    except ProcessLookupError:
        pass
    end = time.time() + grace
    while time.time() < end and child.poll() is None:
        time.sleep(0.1)
    try:
        os.killpg(0, signal.SIGKILL)  # 也会结束本脚本
    except ProcessLookupError:
        pass


def main() -> None:
    parent = int(sys.argv[1])
    child = subprocess.Popen(sys.argv[2:])

    def on_signal(signum, frame):
        kill_group(child)
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    while True:
        try:
            code = child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if os.getppid() != parent:
                kill_group(child)
                sys.exit(0)
            continue
        kill_group(child, grace=0.5)
        sys.exit(code)


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: 写 `studio/procman.py`**

```python
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import STRIP_ENV

WATCHDOG = Path(__file__).with_name("watchdog.py")


class ProcessManager:
    """唯一启动 AI 进程的地方。每个进程 = 看门脚本领头的独立进程组。"""

    def __init__(self, pids_file: Path, logs_dir: Path):
        self.pids_file = pids_file
        self.logs_dir = logs_dir
        self.procs: dict[int, tuple[asyncio.subprocess.Process, str, float]] = {}
        logs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def clean_env(extra: dict | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
        env.update(extra or {})
        return env

    async def spawn(self, cmd: list[str], cwd: Path, env_extra: dict | None = None,
                    label: str = "agent") -> asyncio.subprocess.Process:
        log = open(self.logs_dir / f"{label}.log", "ab")
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(WATCHDOG), str(os.getpid()), *cmd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
                cwd=str(cwd), env=self.clean_env(env_extra), start_new_session=True,
                limit=32 * 1024 * 1024,
            )
        finally:
            log.close()
        self.procs[proc.pid] = (proc, label, time.time())
        self._save()
        return proc

    async def terminate(self, proc: asyncio.subprocess.Process, grace: float = 3.0) -> None:
        pgid = proc.pid
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), grace + 1)
        except asyncio.TimeoutError:
            pass
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if proc.returncode is None:
            await proc.wait()
        self.procs.pop(pgid, None)
        self._save()

    async def shutdown_all(self) -> None:
        await asyncio.gather(*(self.terminate(p) for p, _, _ in list(self.procs.values())))

    def running(self) -> list[dict]:
        return [
            {"pid": pid, "label": label, "started": started}
            for pid, (proc, label, started) in self.procs.items()
            if proc.returncode is None
        ]

    def _save(self) -> None:
        data = {str(pid): {"label": label, "started": started}
                for pid, (_, label, started) in self.procs.items()}
        self.pids_file.parent.mkdir(parents=True, exist_ok=True)
        self.pids_file.write_text(json.dumps(data, ensure_ascii=False))

    @staticmethod
    def _is_our_watchdog(pid: int) -> bool:
        try:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return False
        return str(WATCHDOG) in out

    def cleanup_stale(self) -> int:
        """启动时清理上次残留：只杀命令行里确实是本项目看门脚本的进程组。"""
        if not self.pids_file.exists():
            return 0
        try:
            data = json.loads(self.pids_file.read_text() or "{}")
        except json.JSONDecodeError:
            data = {}
        killed = 0
        for pid_s in data:
            pid = int(pid_s)
            if self._is_our_watchdog(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                    killed += 1
                except ProcessLookupError:
                    pass
        self.pids_file.write_text("{}")
        return killed
```

- [ ] **Step 6: 运行确认通过**

Run: `$PY -m pytest tests/test_procman.py -q`
Expected: `5 passed`

- [ ] **Step 7: Commit**

```bash
git add studio/watchdog.py studio/procman.py tests/test_procman.py tests/fixtures
git commit -m "feat: 进程管理与看门脚本，保证退出/崩溃时结束全部 AI 进程"
```

---

### Task 6: 适配器基类与 JSON-RPC 连接

**Files:**
- Create: `studio/adapters/base.py`, `studio/adapters/jsonrpc.py`, `tests/fixtures/fake_rpc_agent.py`
- Test: `tests/test_jsonrpc.py`

- [ ] **Step 1: 写测试夹具 `tests/fixtures/fake_rpc_agent.py`**

```python
"""假的 JSON-RPC agent，用于测试 JsonRpcConnection。"""
import json
import sys


def out(obj):
    print(json.dumps(obj), flush=True)


for line in sys.stdin:
    msg = json.loads(line)
    method, mid = msg.get("method"), msg.get("id")
    if method == "echo":
        out({"jsonrpc": "2.0", "id": mid, "result": msg["params"]})
    elif method == "notify_me":
        out({"jsonrpc": "2.0", "method": "hello", "params": {"n": 1}})
        out({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "ask_client":
        out({"jsonrpc": "2.0", "id": "srv1", "method": "please", "params": {"q": 1}})
        out({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif mid == "srv1" and "method" not in msg:
        out({"jsonrpc": "2.0", "method": "client_answered", "params": {"result": msg.get("result"), "error": msg.get("error")}})
    elif method == "fail":
        out({"jsonrpc": "2.0", "id": mid, "error": {"code": -1, "message": "boom"}})
    elif method == "exit":
        sys.exit(0)
```

- [ ] **Step 2: 写失败测试 `tests/test_jsonrpc.py`**

```python
import sys
from pathlib import Path

import pytest

from studio.adapters.jsonrpc import JsonRpcConnection, JsonRpcError
from studio.procman import ProcessManager

FAKE = Path(__file__).parent / "fixtures" / "fake_rpc_agent.py"


async def make(tmp_path, on_request=None):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn([sys.executable, str(FAKE)], tmp_path, label="fake")
    return pm, proc, JsonRpcConnection(proc, on_request)


async def test_request_and_notification(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    assert await rpc.request("echo", {"a": 1}) == {"a": 1}
    await rpc.request("notify_me", {})
    note = await rpc.notifications.get()
    assert note["method"] == "hello" and note["params"] == {"n": 1}
    await pm.terminate(proc)


async def test_error_response(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    with pytest.raises(JsonRpcError, match="boom"):
        await rpc.request("fail", {})
    await pm.terminate(proc)


async def test_server_request_answered(tmp_path):
    async def handler(method, params):
        return {"ok": method} if method == "please" else None

    pm, proc, rpc = await make(tmp_path, handler)
    await rpc.request("ask_client", {})
    note = await rpc.notifications.get()
    assert note["method"] == "client_answered" and note["params"]["result"] == {"ok": "please"}
    await pm.terminate(proc)


async def test_unknown_server_request_gets_error(tmp_path):
    pm, proc, rpc = await make(tmp_path, None)
    await rpc.request("ask_client", {})
    note = await rpc.notifications.get()
    assert note["params"]["error"]["code"] == -32601
    await pm.terminate(proc)


async def test_process_exit_fails_pending_and_signals_closed(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    await rpc.notify("exit")
    note = await rpc.notifications.get()
    assert note["method"] == "__closed__"
    with pytest.raises(ConnectionError):
        await rpc.request("echo", {}, timeout=2)
    await pm.terminate(proc)
```

- [ ] **Step 3: 运行确认失败**

Run: `$PY -m pytest tests/test_jsonrpc.py -q`
Expected: FAIL，`No module named 'studio.adapters.jsonrpc'`

- [ ] **Step 4: 写 `studio/adapters/base.py`**

```python
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from pathlib import Path

from ..types import AgentEvent, ModelInfo


async def read_json_lines(stream) -> AsyncIterator[dict]:
    """逐行读取 JSON；非 JSON 行忽略。流结束时迭代结束。"""
    while True:
        line = await stream.readline()
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


async def write_json(proc, obj: dict) -> None:
    proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    await proc.stdin.drain()


class AgentAdapter(ABC):
    """三家 AI 的统一接口。一个实例 = 一个讨论室里的一个 AI 长连接。"""

    name: str = ""

    def __init__(self, procman, workspace: Path, *, session_id: str | None = None,
                 model: str | None = None, effort: str | None = None, web: bool = True):
        self.procman = procman
        self.workspace = workspace
        self.session_id = session_id
        self.model = model
        self.effort = effort
        self.web = web
        self.proc = None
        self._models: list[ModelInfo] = []
        self._restart = False

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def ensure_started(self) -> None:
        if self._restart and self.running:
            await self.close()
        self._restart = False
        if not self.running:
            await self.start()

    def set_model(self, model: str | None, effort: str | None) -> None:
        """默认做法：记下来，下一条消息前按会话 ID 重启进程。"""
        self.model, self.effort = model, effort
        self._restart = True

    async def list_models(self) -> list[ModelInfo]:
        await self.ensure_started()
        return self._models

    async def close(self) -> None:
        if self.proc is not None:
            await self.procman.terminate(self.proc)
            self.proc = None

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    def send(self, text: str) -> AsyncIterator[AgentEvent]: ...

    @abstractmethod
    async def interrupt(self) -> None: ...
```

- [ ] **Step 5: 写 `studio/adapters/jsonrpc.py`**

```python
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from .base import read_json_lines, write_json

RequestHandler = Callable[[str, dict], Awaitable[dict | None]]


class JsonRpcError(Exception):
    def __init__(self, error: dict):
        self.error = error
        super().__init__(error.get("message", str(error)))


class JsonRpcConnection:
    """JSON-RPC 2.0 over stdio（每行一条）。

    - request()：发请求等结果
    - notifications：服务端通知队列；进程退出时放入 {"method": "__closed__"}
    - on_request：处理服务端发来的请求（如权限申请），返回 None 表示不支持
    """

    def __init__(self, proc, on_request: RequestHandler | None = None):
        self.proc = proc
        self.notifications: asyncio.Queue = asyncio.Queue()
        self._on_request = on_request
        self._pending: dict = {}
        self._next = 0
        self._closed = False
        self._task = asyncio.create_task(self._reader())

    async def _reader(self) -> None:
        try:
            async for msg in read_json_lines(self.proc.stdout):
                if "method" in msg and "id" in msg:
                    asyncio.create_task(self._answer(msg))
                elif "method" in msg:
                    await self.notifications.put(msg)
                elif "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(JsonRpcError(msg["error"] or {}))
                        else:
                            fut.set_result(msg.get("result"))
        finally:
            self._closed = True
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("AI 进程已退出"))
            self._pending.clear()
            await self.notifications.put({"method": "__closed__", "params": {}})

    async def _answer(self, msg: dict) -> None:
        result = None
        if self._on_request:
            try:
                result = await self._on_request(msg["method"], msg.get("params") or {})
            except Exception as e:  # 处理器出错也要回复，避免对方一直等
                await self._send({"jsonrpc": "2.0", "id": msg["id"],
                                  "error": {"code": -32603, "message": str(e)}})
                return
        if result is None:
            await self._send({"jsonrpc": "2.0", "id": msg["id"],
                              "error": {"code": -32601, "message": "method not supported"}})
        else:
            await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    async def _send(self, obj: dict) -> None:
        if self._closed:
            raise ConnectionError("AI 进程已退出")
        try:
            await write_json(self.proc, obj)
        except (BrokenPipeError, ConnectionResetError) as e:
            raise ConnectionError("AI 进程已退出") from e

    async def request(self, method: str, params: dict | None = None,
                      timeout: float | None = 60) -> dict:
        self._next += 1
        mid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        await self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        if timeout is None:
            return await fut
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def drain(self) -> None:
        """丢弃队列里旧的通知（新一轮开始前调用）。"""
        while not self.notifications.empty():
            msg = self.notifications.get_nowait()
            if msg.get("method") == "__closed__":
                self.notifications.put_nowait(msg)
                return
```

- [ ] **Step 6: 运行确认通过**

Run: `$PY -m pytest tests/test_jsonrpc.py -q`
Expected: `5 passed`

- [ ] **Step 7: Commit**

```bash
git add studio/adapters/base.py studio/adapters/jsonrpc.py tests/test_jsonrpc.py tests/fixtures/fake_rpc_agent.py
git commit -m "feat: 适配器基类与 JSON-RPC stdio 连接"
```

---

### Task 7: 三家协议的事件转换函数（纯函数）

先把「协议消息 → 统一事件 / 模型列表」写成纯函数并测试，Task 8 再把它们接到进程上。

**Files:**
- Create: `studio/adapters/claude.py`, `studio/adapters/codex.py`, `studio/adapters/antigravity.py`（本任务只写模块级函数）
- Test: `tests/test_translate.py`

- [ ] **Step 1: 写失败测试 `tests/test_translate.py`**（样本字段取自 2026-11-26 实测握手）

```python
from studio.adapters import antigravity, claude, codex


# Claude stream-json
def test_claude_models():
    raw = [{"value": "opus", "displayName": "Opus 5.5", "supportedEffortLevels": ["low", "max"]},
           {"value": "claude-haiku-4-5", "displayName": "Haiku 4.5", "supportedEffortLevels": None}]
    ms = claude.parse_models(raw)
    assert [(m.id, m.name, m.efforts) for m in ms] == [
        ("opus", "Opus 5.5", ["low", "max"]), ("claude-haiku-4-5", "Haiku 4.5", [])]


def test_claude_translate():
    delta = {"type": "stream_event", "event": {"type": "content_block_delta",
             "delta": {"type": "text_delta", "text": "你好"}}}
    tool = {"type": "stream_event", "event": {"type": "content_block_start",
            "content_block": {"type": "tool_use", "name": "Read"}}}
    ok = {"type": "result", "subtype": "success", "is_error": False, "result": "完整", "session_id": "s"}
    bad = {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "额度已用完"}
    assert claude.translate(delta).kind == "delta" and claude.translate(delta).text == "你好"
    assert claude.translate(tool).kind == "tool" and claude.translate(tool).text == "Read"
    assert claude.translate(ok).kind == "done" and claude.translate(ok).text == "完整"
    assert claude.translate(bad).kind == "error" and "额度" in claude.translate(bad).text
    assert claude.translate({"type": "system", "subtype": "init"}) is None


# Codex app-server
def test_codex_models_skip_hidden():
    data = [{"id": "gpt-6.2-sol", "displayName": "GPT-6.2-Sol", "hidden": False,
             "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "max"}]},
            {"id": "secret", "displayName": "x", "hidden": True, "supportedReasoningEfforts": []}]
    ms = codex.parse_models(data)
    assert [(m.id, m.name, m.efforts) for m in ms] == [("gpt-6.2-sol", "GPT-6.2-Sol", ["low", "max"])]


def test_codex_translate():
    t = codex.translate
    assert t({"method": "item/agentMessage/delta", "params": {"delta": "hi"}}).text == "hi"
    assert t({"method": "item/started", "params": {"item": {"type": "webSearch"}}}).kind == "tool"
    assert t({"method": "item/started", "params": {"item": {"type": "agentMessage"}}}) is None
    assert t({"method": "turn/completed", "params": {"turn": {"status": "completed"}}}).kind == "done"
    failed = t({"method": "turn/completed", "params": {"turn": {"status": "failed", "error": {"message": "额度不足"}}}})
    assert failed.kind == "error" and failed.text == "额度不足"
    assert t({"method": "turn/completed", "params": {"turn": {"status": "interrupted"}}}).kind == "error"
    assert t({"method": "error", "params": {"error": {"message": "x"}, "willRetry": True}}) is None
    assert t({"method": "error", "params": {"error": {"message": "x"}, "willRetry": False}}).kind == "error"
    assert t({"method": "__closed__", "params": {}}).kind == "error"


# Antigravity ACP
def test_acp_models():
    ms = antigravity.parse_models([{"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"}])
    assert [(m.id, m.name, m.efforts) for m in ms] == [("gemini-4-neon-high", "Gemini 4 Neon (High)", [])]


def test_acp_translate():
    t = antigravity.translate
    chunk = {"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "嗨"}}}}
    tool = {"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "title": "读取文件"}}}
    other = {"method": "session/update", "params": {"update": {"sessionUpdate": "usage_update"}}}
    assert t(chunk).kind == "delta" and t(chunk).text == "嗨"
    assert t(tool).kind == "tool" and t(tool).text == "读取文件"
    assert t(other) is None
    assert t({"method": "__closed__", "params": {}}).kind == "error"


def test_acp_permission_rejects():
    opts = [{"optionId": "a", "kind": "allow_once"}, {"optionId": "r", "kind": "reject_once"}]
    assert antigravity.permission_answer(opts) == {"outcome": {"outcome": "selected", "optionId": "r"}}
    assert antigravity.permission_answer([]) == {"outcome": {"outcome": "cancelled"}}
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_translate.py -q`
Expected: FAIL，`ImportError`

- [ ] **Step 3: 写 `studio/adapters/claude.py`（本任务只含函数部分）**

```python
from __future__ import annotations

from ..types import AgentEvent, ModelInfo


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["value"], m.get("displayName") or m["value"],
                      list(m.get("supportedEffortLevels") or []))
            for m in raw if m.get("value")]


def translate(msg: dict) -> AgentEvent | None:
    t = msg.get("type")
    if t == "stream_event":
        ev = msg.get("event") or {}
        if ev.get("type") == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta":
                return AgentEvent("delta", delta.get("text", ""))
        if ev.get("type") == "content_block_start":
            block = ev.get("content_block") or {}
            if block.get("type") in ("tool_use", "server_tool_use"):
                return AgentEvent("tool", block.get("name", ""))
        return None
    if t == "result":
        if msg.get("is_error") or msg.get("subtype") != "success":
            return AgentEvent("error", str(msg.get("result") or msg.get("subtype") or "未知错误"))
        return AgentEvent("done", msg.get("result") or "")
    return None
```

- [ ] **Step 4: 写 `studio/adapters/codex.py`（本任务只含函数部分）**

```python
from __future__ import annotations

from ..types import AgentEvent, ModelInfo

TOOL_ITEMS = ("commandExecution", "webSearch", "mcpToolCall", "fileChange")


def parse_models(data: list[dict]) -> list[ModelInfo]:
    return [ModelInfo(m["id"], m.get("displayName") or m["id"],
                      [e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or []])
            for m in data if not m.get("hidden")]


def translate(note: dict) -> AgentEvent | None:
    method = note.get("method")
    p = note.get("params") or {}
    if method == "item/agentMessage/delta":
        return AgentEvent("delta", p.get("delta", ""))
    if method == "item/started":
        item = p.get("item") or {}
        if item.get("type") in TOOL_ITEMS:
            return AgentEvent("tool", item.get("type"))
        return None
    if method == "turn/completed":
        turn = p.get("turn") or {}
        status = turn.get("status")
        if status == "failed":
            return AgentEvent("error", (turn.get("error") or {}).get("message") or "Codex 回合失败")
        if status == "interrupted":
            return AgentEvent("error", "已中断")
        return AgentEvent("done", "")
    if method == "error":
        if p.get("willRetry"):
            return None
        return AgentEvent("error", (p.get("error") or {}).get("message") or "Codex 出错")
    if method == "__closed__":
        return AgentEvent("error", "Codex 进程已退出")
    return None
```

- [ ] **Step 5: 写 `studio/adapters/antigravity.py`（本任务只含函数部分）**

```python
from __future__ import annotations

from ..types import AgentEvent, ModelInfo


def parse_models(raw: list[dict]) -> list[ModelInfo]:
    # Antigravity 的推理强度编码在模型 ID 里（如 -high），因此 efforts 为空
    return [ModelInfo(m["modelId"], m.get("name") or m["modelId"], []) for m in raw if m.get("modelId")]


def translate(note: dict) -> AgentEvent | None:
    method = note.get("method")
    if method == "__closed__":
        return AgentEvent("error", "Antigravity 进程已退出")
    if method != "session/update":
        return None
    u = (note.get("params") or {}).get("update") or {}
    kind = u.get("sessionUpdate")
    if kind == "agent_message_chunk":
        content = u.get("content") or {}
        if content.get("type") == "text":
            return AgentEvent("delta", content.get("text", ""))
    if kind == "tool_call":
        return AgentEvent("tool", u.get("title", ""))
    return None


def permission_answer(options: list[dict]) -> dict:
    """只读模式：一律拒绝权限申请。"""
    for o in options:
        if str(o.get("kind", "")).startswith("reject"):
            return {"outcome": {"outcome": "selected", "optionId": o["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}
```

- [ ] **Step 6: 运行确认通过**

Run: `$PY -m pytest tests/test_translate.py -q`
Expected: `7 passed`

- [ ] **Step 7: Commit**

```bash
git add studio/adapters/claude.py studio/adapters/codex.py studio/adapters/antigravity.py tests/test_translate.py
git commit -m "feat: 三家协议消息到统一事件的转换"
```

---

### Task 8: 三个适配器类与工厂

**Files:**
- Modify: `studio/adapters/claude.py`, `studio/adapters/codex.py`, `studio/adapters/antigravity.py`（在文件末尾追加类）
- Modify: `studio/adapters/__init__.py`
- Test: `tests/test_translate.py`（追加命令行构造测试）

- [ ] **Step 1: 在 `tests/test_translate.py` 末尾追加失败测试**

```python
from pathlib import Path

from studio.adapters import make_adapter


def test_claude_cmd_readonly_and_resume():
    a = make_adapter("claude", None, Path("/w"), session_id="s1", model="opus", effort="high", web=False)
    cmd = a.build_cmd()
    assert cmd[cmd.index("--permission-mode") + 1] == "plan"
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Glob,Grep"
    assert "Bash" in cmd[cmd.index("--disallowedTools") + 1]
    assert cmd[cmd.index("--resume") + 1] == "s1"
    assert cmd[cmd.index("--model") + 1] == "opus" and cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--setting-sources") + 1] == "project,local"
    web = make_adapter("claude", None, Path("/w"), web=True).build_cmd()
    assert "WebSearch" in web[web.index("--allowedTools") + 1]
    assert "--resume" not in web


def test_codex_cmd_disables_memory():
    cmd = make_adapter("codex", None, Path("/w"), web=True).build_cmd()
    assert cmd[1] == "app-server"
    assert "features.memories=false" in cmd and 'web_search="live"' in cmd
    assert 'web_search="disabled"' in make_adapter("codex", None, Path("/w"), web=False).build_cmd()


def test_antigravity_cmd():
    assert make_adapter("antigravity", None, Path("/w")).build_cmd()[1:] == ["acp"]
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_translate.py -q`
Expected: FAIL，`ImportError: cannot import name 'make_adapter'`

- [ ] **Step 3: 在 `studio/adapters/claude.py` 顶部 import 补充并在末尾追加类**

文件顶部 import 改为：
```python
from __future__ import annotations

import asyncio

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter, read_json_lines, write_json
```

文件末尾追加：
```python
class ClaudeAdapter(AgentAdapter):
    name = "claude"

    def build_cmd(self) -> list[str]:
        tools = ["Read", "Glob", "Grep"] + (["WebSearch", "WebFetch"] if self.web else [])
        cmd = [CLI_PATHS["claude"], "-p",
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages",
               "--permission-mode", "plan",
               "--allowedTools", ",".join(tools),
               "--disallowedTools", "Edit,Write,NotebookEdit,Bash",
               # 不加载用户级插件和钩子，减少上下文消耗；项目规则（CLAUDE.md）照常生效
               "--setting-sources", "project,local"]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        if self.session_id:
            cmd += ["--resume", self.session_id]
        return cmd

    async def start(self) -> None:
        self.proc = await self.procman.spawn(
            self.build_cmd(), self.workspace, {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}, label="claude")
        self._lines = read_json_lines(self.proc.stdout).__aiter__()
        await write_json(self.proc, {"type": "control_request", "request_id": "init",
                                     "request": {"subtype": "initialize"}})
        while True:
            msg = await asyncio.wait_for(self._next(), 90)
            self._capture(msg)
            if msg.get("type") == "control_response":
                resp = (msg.get("response") or {}).get("response") or {}
                self._models = parse_models(resp.get("models") or [])
                return

    async def _next(self) -> dict:
        try:
            return await self._lines.__anext__()
        except StopAsyncIteration:
            raise ConnectionError("Claude 进程已退出") from None

    def _capture(self, msg: dict) -> None:
        if msg.get("session_id"):
            self.session_id = msg["session_id"]

    async def send(self, text: str):
        await self.ensure_started()
        await write_json(self.proc, {"type": "user",
                                     "message": {"role": "user", "content": text}})
        while True:
            msg = await self._next()
            self._capture(msg)
            ev = translate(msg)
            if ev:
                yield ev
                if ev.kind in ("done", "error"):
                    return

    async def interrupt(self) -> None:
        if self.running:
            await write_json(self.proc, {"type": "control_request", "request_id": "interrupt",
                                         "request": {"subtype": "interrupt"}})
```

- [ ] **Step 4: 在 `studio/adapters/codex.py` 顶部 import 补充并在末尾追加类**

文件顶部 import 改为：
```python
from __future__ import annotations

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError
```

文件末尾追加：
```python
class CodexAdapter(AgentAdapter):
    name = "codex"

    def build_cmd(self) -> list[str]:
        return [CLI_PATHS["codex"], "app-server",
                "-c", "features.memories=false",
                "-c", f'web_search="{"live" if self.web else "disabled"}"']

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if "pproval" in method:  # 各类 *Approval 请求：只读模式一律拒绝
            return {"decision": "decline"}
        return None

    async def start(self) -> None:
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="codex")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._turn_id: str | None = None
        await self.rpc.request("initialize", {"clientInfo": {"name": "ai-studio", "version": "0.1"}})
        await self.rpc.notify("initialized")
        params = {"cwd": str(self.workspace), "sandbox": "read-only", "approvalPolicy": "never"}
        if self.model:
            params["model"] = self.model
        res = None
        if self.session_id:
            try:
                res = await self.rpc.request("thread/resume", {**params, "threadId": self.session_id})
            except JsonRpcError:
                res = None
        if res is None:
            res = await self.rpc.request("thread/start", params)
        self.session_id = res["thread"]["id"]
        lst = await self.rpc.request("model/list", {})
        self._models = parse_models((lst or {}).get("data") or [])

    def set_model(self, model: str | None, effort: str | None) -> None:
        # Codex 每个回合都能指定模型与强度，不用重启
        self.model, self.effort = model, effort

    async def send(self, text: str):
        await self.ensure_started()
        self.rpc.drain()
        params = {"threadId": self.session_id, "input": [{"type": "text", "text": text}]}
        if self.model:
            params["model"] = self.model
        if self.effort:
            params["effort"] = self.effort
        res = await self.rpc.request("turn/start", params)
        self._turn_id = (res.get("turn") or {}).get("id")
        while True:
            ev = translate(await self.rpc.notifications.get())
            if ev:
                yield ev
                if ev.kind in ("done", "error"):
                    self._turn_id = None
                    return

    async def interrupt(self) -> None:
        if self.running and self._turn_id:
            try:
                await self.rpc.request("turn/interrupt",
                                       {"threadId": self.session_id, "turnId": self._turn_id}, timeout=10)
            except Exception:
                pass
```

- [ ] **Step 5: 在 `studio/adapters/antigravity.py` 顶部 import 补充并在末尾追加类**

文件顶部 import 改为：
```python
from __future__ import annotations

import asyncio

from ..config import CLI_PATHS
from ..types import AgentEvent, ModelInfo
from .base import AgentAdapter
from .jsonrpc import JsonRpcConnection, JsonRpcError
```

文件末尾追加：
```python
class AntigravityAdapter(AgentAdapter):
    name = "antigravity"

    def build_cmd(self) -> list[str]:
        return [CLI_PATHS["antigravity"], "acp"]

    async def _on_request(self, method: str, params: dict) -> dict | None:
        if method == "session/request_permission":
            return permission_answer(params.get("options") or [])
        return None

    async def start(self) -> None:
        self.proc = await self.procman.spawn(self.build_cmd(), self.workspace, None, label="antigravity")
        self.rpc = JsonRpcConnection(self.proc, self._on_request)
        self._model_dirty = False
        init = await self.rpc.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False}})
        can_load = bool((init.get("agentCapabilities") or {}).get("loadSession"))
        base = {"cwd": str(self.workspace), "mcpServers": []}
        res = None
        if self.session_id and can_load:
            try:
                res = await self.rpc.request("session/load", {**base, "sessionId": self.session_id},
                                             timeout=180)
            except JsonRpcError:
                res = None
        if res is None:
            res = await self.rpc.request("session/new", base)
            self.session_id = res["sessionId"]
        self._models = parse_models(((res or {}).get("models") or {}).get("availableModels") or [])
        self.rpc.drain()  # 丢掉 session/load 回放的历史
        await self.rpc.request("session/set_mode", {"sessionId": self.session_id, "modeId": "plan"})
        if self.model:
            await self.rpc.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})

    def set_model(self, model: str | None, effort: str | None) -> None:
        self.model, self.effort = model, effort
        self._model_dirty = True

    async def send(self, text: str):
        await self.ensure_started()
        if getattr(self, "_model_dirty", False) and self.model:
            await self.rpc.request("session/set_model", {"sessionId": self.session_id, "modelId": self.model})
            self._model_dirty = False
        self.rpc.drain()
        req = asyncio.create_task(self.rpc.request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=None))
        try:
            while True:
                get = asyncio.create_task(self.rpc.notifications.get())
                done, _ = await asyncio.wait({req, get}, return_when=asyncio.FIRST_COMPLETED)
                if get in done:
                    ev = translate(get.result())
                    if ev:
                        yield ev
                        if ev.kind == "error":
                            return
                else:
                    get.cancel()
                if req in done:
                    while not self.rpc.notifications.empty():
                        ev = translate(self.rpc.notifications.get_nowait())
                        if ev and ev.kind in ("delta", "tool"):
                            yield ev
                    try:
                        res = req.result()
                    except Exception as e:
                        yield AgentEvent("error", str(e))
                        return
                    if (res or {}).get("stopReason") == "cancelled":
                        yield AgentEvent("error", "已中断")
                    else:
                        yield AgentEvent("done", "")
                    return
        finally:
            if not req.done():
                req.cancel()

    async def interrupt(self) -> None:
        if self.running and self.session_id:
            try:
                await self.rpc.notify("session/cancel", {"sessionId": self.session_id})
            except Exception:
                pass
```

- [ ] **Step 6: 写 `studio/adapters/__init__.py`**

```python
from __future__ import annotations

from pathlib import Path

from .antigravity import AntigravityAdapter
from .base import AgentAdapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter

ADAPTERS: dict[str, type[AgentAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "antigravity": AntigravityAdapter,
}


def make_adapter(agent: str, procman, workspace: Path, **kwargs) -> AgentAdapter:
    return ADAPTERS[agent](procman, workspace, **kwargs)
```

- [ ] **Step 7: 运行确认通过**

Run: `$PY -m pytest tests/test_translate.py -q`
Expected: `10 passed`

- [ ] **Step 8: Commit**

```bash
git add studio/adapters tests/test_translate.py
git commit -m "feat: Claude/Codex/Antigravity 长连接适配器"
```

---

### Task 9: 真实连通测试脚本（手动运行）

> 运行会消耗三家各一条短消息的额度。执行前告知用户，得到同意再运行；用户网络需处于平时使用的环境。

**Files:**
- Create: `scripts/smoke.py`

- [ ] **Step 1: 写 `scripts/smoke.py`**

```python
"""真实连通测试：python scripts/smoke.py [claude codex antigravity]

每家：启动 → 打印模型列表前 5 个 → 发一条短消息 → 打印回复 → 再发一条验证记得上文 → 关闭。
最后确认没有残留进程。
"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.adapters import make_adapter  # noqa: E402
from studio.procman import ProcessManager  # noqa: E402


async def run_turn(adapter, text: str) -> str:
    out = []
    async for ev in adapter.send(text):
        if ev.kind == "delta":
            out.append(ev.text)
        elif ev.kind == "tool":
            print(f"    [工具] {ev.text}")
        elif ev.kind == "error":
            return f"<错误> {ev.text}"
        elif ev.kind == "done" and not out:
            out.append(ev.text)
    return "".join(out).strip()


async def check(agent: str, work: Path, pm: ProcessManager) -> None:
    print(f"== {agent}")
    a = make_adapter(agent, pm, work, web=False)
    models = await asyncio.wait_for(a.list_models(), 120)
    print("  模型:", [m.id for m in models[:5]])
    r1 = await asyncio.wait_for(run_turn(a, "请只回复两个字：收到。并记住数字 42。"), 300)
    print("  回复1:", r1[:200])
    r2 = await asyncio.wait_for(run_turn(a, "我刚才让你记住的数字是多少？只回复数字。"), 300)
    print("  回复2:", r2[:200], "| 会话:", a.session_id)
    await a.close()


async def main() -> None:
    agents = sys.argv[1:] or ["claude", "codex", "antigravity"]
    work = Path(tempfile.mkdtemp(prefix="studio-smoke-"))
    pm = ProcessManager(work / "pids.json", work / "logs")
    try:
        for agent in agents:
            try:
                await check(agent, work, pm)
            except Exception as e:
                print(f"  失败: {type(e).__name__}: {e}  （日志：{work / 'logs' / (agent + '.log')}）")
    finally:
        await pm.shutdown_all()
    print("残留进程:", pm.running() or "无")


asyncio.run(main())
```

- [ ] **Step 2: 征得用户同意后运行**

Run: `$PY scripts/smoke.py`
Expected: 三家各打印模型列表、`回复1` 含「收到」、`回复2` 为 `42`，最后 `残留进程: 无`。
若某家失败：查看打印出的日志文件，对照 `docs/superpowers/specs/...` 第 7 节「待实测确认」修正对应适配器，再重跑该家（如 `$PY scripts/smoke.py antigravity`）。修正后回到 Task 7/8 的测试确认仍通过。

- [ ] **Step 3: 把实测结论写入 `docs/protocols.md`**

内容包含三家：启动命令、握手步骤、发消息/流式事件/结束事件字段、中断方式、模型列表字段、会话恢复方式、只读方式、记忆关闭方式，以及 smoke 中发现并修正的差异。

- [ ] **Step 4: Commit**

```bash
git add scripts/smoke.py docs/protocols.md studio/adapters
git commit -m "test: 三家真实连通测试与协议笔记"
```

---

### Task 10: 提示词模板与事件分发

**Files:**
- Create: `studio/prompts.py`, `studio/hub.py`
- Test: `tests/test_room.py`（Task 11 一起测）

- [ ] **Step 1: 写 `studio/prompts.py`**

```python
from __future__ import annotations

from .config import AGENTS, DISPLAY


def preamble(agent: str, room_name: str, memory_index: str, web: bool) -> str:
    others = "、".join(DISPLAY[a] for a in AGENTS if a != agent)
    web_txt = "、联网搜索" if web else ""
    return f"""你是「AI 脑力工作室」讨论室「{room_name}」里的 {DISPLAY[agent]}。讨论室里有用户和另外两位 AI：{others}。

规则：
1. 消息以「[发言人] 内容」给出，[你] 表示用户。
2. 你只有只读权限：可以读取和搜索工作区文件{web_txt}，不能修改文件或运行会改动东西的命令。
3. 想让另一位 AI 接话时，在回复里写 @claude、@codex 或 @agy；不需要时不要 @。
4. 用中文回复，简洁直接。

记忆：
- 工作区共享记忆，三位 AI 各记各的、互相可见。需要细节时读取 .studio/memory/<作者小写>/<id>.md。
- 学到值得长期记住的事（用户偏好、用户的纠正、项目背景、参考资料）时，在回复末尾写：
  <memory type="user|feedback|project|reference">内容</memory>
- 更新自己的旧记忆：<memory id="旧id">新内容</memory>；删除：<memory id="旧id" action="delete"></memory>。只能改自己的。
- 先看索引避免重复；不记代码或 git 里已有的内容；不记只和当前对话有关的事。

当前记忆索引（[作者] id (类型) 摘要）：
{memory_index or "（暂无）"}"""


def new_memories(items: list[dict]) -> str:
    lines = [f"[{DISPLAY.get(m.get('agent', ''), m.get('agent', ''))}] {m['id']} ({m['type']}) {m['content'][:80]}"
             for m in items]
    return "新增或更新的记忆：\n" + "\n".join(lines)


def wrap_delta(agent: str, lines: list[str]) -> str:
    if not lines:
        return f"（讨论室里没有新消息）请以 {DISPLAY[agent]} 的身份继续。"
    return ("以下是你上次发言后讨论室里的新消息：\n\n" + "\n\n".join(lines)
            + f"\n\n请以 {DISPLAY[agent]} 的身份回复。")


def discussion_first(question: str) -> str:
    return (f"【结构化讨论 · 第 1 轮】问题：{question}\n"
            "请独立给出你的方案（不要参考其他 AI 的回答），条理清晰，控制在 400 字左右。")


def discussion_round(n: int, question: str, others: dict[str, str], notes: list[str]) -> str:
    parts = [f"【结构化讨论 · 第 {n} 轮】问题：{question}", "其他 AI 的最新方案："]
    parts += [f"[{DISPLAY[a]}]\n{text}" for a, text in others.items()]
    if notes:
        parts.append("用户插话：\n" + "\n".join(f"- {x}" for x in notes))
    parts.append("请：1) 指出他们方案的问题或可取之处；2) 给出你修改后的完整方案。\n"
                 "最后一行必须是 [AGREE]（认为大家方向已一致，可以收敛）或 [DISAGREE: 简短理由]。")
    return "\n\n".join(parts)


def summary_prompt(question: str, finals: dict[str, str], verdicts: dict[str, tuple],
                   absent: list[str]) -> str:
    parts = [f"【结构化讨论 · 整理结论】问题：{question}", "各方最终方案："]
    parts += [f"[{DISPLAY[a]}]\n{t}" for a, t in finals.items()]
    stance = []
    for a in finals:
        v, reason = verdicts.get(a, (None, ""))
        stance.append(f"{DISPLAY[a]}：" + {"agree": "同意", "disagree": f"不同意（{reason}）"}.get(v, "未表态"))
    parts.append("各方立场：\n" + "\n".join(stance))
    if absent:
        parts.append("缺席：" + "、".join(DISPLAY[a] for a in absent))
    parts.append("请整理成最终方案文档（Markdown），包含：## 结论、## 共识、## 各方观点、"
                 "## 未解决的分歧、## 下一步。不要输出 [AGREE] 或 [DISAGREE]。")
    return "\n\n".join(parts)
```

- [ ] **Step 2: 写 `studio/hub.py`**

```python
from __future__ import annotations

import asyncio


class Hub:
    """按讨论室分发实时事件给 WebSocket 订阅者。"""

    def __init__(self) -> None:
        self._subs: dict[int, set[asyncio.Queue]] = {}

    def subscribe(self, room_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self._subs.setdefault(room_id, set()).add(q)
        return q

    def unsubscribe(self, room_id: int, q: asyncio.Queue) -> None:
        self._subs.get(room_id, set()).discard(q)

    def publish(self, room_id: int, event: dict) -> None:
        for q in list(self._subs.get(room_id, ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass
```

- [ ] **Step 3: 确认可导入**

Run: `$PY -c "import studio.prompts, studio.hub; print(studio.prompts.discussion_first('x'))"`
Expected: 打印第 1 轮提示词

- [ ] **Step 4: Commit**

```bash
git add studio/prompts.py studio/hub.py
git commit -m "feat: 提示词模板与事件分发"
```

---

### Task 11: 讨论室运行时（群聊流程）

**Files:**
- Create: `studio/room.py`, `tests/fakes.py`, `tests/conftest.py`
- Test: `tests/test_room.py`

- [ ] **Step 1: 写 `tests/fakes.py`**

```python
from __future__ import annotations

from collections.abc import Callable

from studio.adapters.base import AgentAdapter
from studio.types import AgentEvent, ModelInfo

Script = Callable[[str, str], str | Exception]


class FakeAdapter(AgentAdapter):
    """不启动进程；回复由 script(agent, 收到的文本) 决定，返回 Exception 则模拟出错。"""

    def __init__(self, agent: str, script: Script, procman, workspace, **kw):
        super().__init__(procman, workspace, **kw)
        self.name = agent
        self.script = script
        self.inputs: list[str] = []
        self._up = False
        self.interrupted = 0
        self.closed = 0
        self._models = [ModelInfo(f"{agent}-m1", f"{agent} 模型1", ["low", "high"])]

    @property
    def running(self) -> bool:
        return self._up

    async def start(self) -> None:
        self._up = True
        self.session_id = self.session_id or f"fake-{self.name}"

    async def send(self, text: str):
        await self.ensure_started()
        self.inputs.append(text)
        reply = self.script(self.name, text)
        if isinstance(reply, Exception):
            yield AgentEvent("error", str(reply))
            return
        for i in range(0, len(reply), 5):
            yield AgentEvent("delta", reply[i:i + 5])
        yield AgentEvent("done", reply)

    async def interrupt(self) -> None:
        self.interrupted += 1

    async def close(self) -> None:
        self._up = False
        self.closed += 1


def fake_factory(script: Script, registry: dict | None = None):
    def factory(agent, procman, workspace, **kw):
        ad = FakeAdapter(agent, script, procman, workspace, **kw)
        if registry is not None:
            registry.setdefault(agent, []).append(ad)
        return ad
    return factory
```

- [ ] **Step 2: 写 `tests/conftest.py`**

```python
import pytest

from studio.room import Studio
from tests.fakes import fake_factory


@pytest.fixture
def make_studio(tmp_path):
    def _make(script, registry=None):
        return Studio(tmp_path, adapter_factory=fake_factory(script, registry))
    return _make
```

- [ ] **Step 3: 写失败测试 `tests/test_room.py`**

```python
import json


def chats(studio, room_id):
    return [(m["author"], m["content"]) for m in studio.store.messages(room_id) if m["kind"] == "chat"]


async def test_mention_routes_to_one_agent(make_studio):
    reg = {}
    st = make_studio(lambda a, t: f"{a} 收到", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex 你好")
    assert chats(st, room.id) == [("user", "@codex 你好"), ("codex", "codex 收到")]
    assert "claude" not in reg


async def test_first_turn_has_preamble_later_only_delta(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("@claude 第一句")
    await room.handle_user("@codex 插一句")
    await room.handle_user("@claude 第二句")
    first, second = reg["claude"][0].inputs
    assert "讨论室「架构」" in first and "[你] @claude 第一句" in first
    assert "讨论室「架构」" not in second
    assert "[你] @codex 插一句" in second and "[Codex] 好" in second and "第一句" not in second


async def test_sequential_relay_sees_previous(make_studio):
    reg = {}
    st = make_studio(lambda a, t: f"{a} 的观点", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude @codex 说说")
    assert "[Claude] claude 的观点" in reg["codex"][0].inputs[0]


async def test_random_draw_posts_notice(make_studio):
    st = make_studio(lambda a, t: "嗯")
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("大家好")
    notes = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "system"]
    assert notes and notes[0].startswith("随机选中：")


async def test_ai_mention_chain_and_hop_limit(make_studio):
    def script(agent, text):
        nxt = {"claude": "@codex", "codex": "@claude"}.get(agent, "")
        return f"{agent} 说 {nxt}"
    st = make_studio(script)
    st.store.update_settings({"max_ai_hops": 3})
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude 开始")
    authors = [a for a, _ in chats(st, room.id)][1:]
    assert authors == ["claude", "codex", "claude", "codex"]  # 首个 + 3 次接力
    assert any("暂停" in m["content"] for m in st.store.messages(room.id) if m["kind"] == "system")


async def test_memory_tag_is_stripped_and_saved(make_studio):
    st = make_studio(lambda a, t: '好的<memory type="user">用户喜欢简洁</memory>')
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex 记一下")
    assert chats(st, room.id)[-1] == ("codex", "好的")
    assert st.memory.list("codex")[0]["content"] == "用户喜欢简洁"
    mem = [json.loads(m["content"]) for m in st.store.messages(room.id) if m["kind"] == "memory"]
    assert mem[0]["action"] == "add" and mem[0]["agent"] == "codex"


async def test_new_memory_from_other_agent_is_announced(make_studio):
    reg = {}
    def script(agent, text):
        return '<memory type="user">偏好A</memory>好' if agent == "codex" else "嗯"
    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude 先打个招呼")
    await room.handle_user("@codex 记一下")
    await room.handle_user("@claude 继续")
    assert "偏好A" in reg["claude"][0].inputs[1]


async def test_error_is_reported_and_session_saved(make_studio):
    st = make_studio(lambda a, t: RuntimeError("额度已用完"))
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude hi")
    sys_msgs = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "system"]
    assert any("Claude" in s and "额度已用完" in s for s in sys_msgs)


async def test_set_model_persists_and_applies(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex hi")
    room.set_model("codex", "codex-m1", "high")
    assert reg["codex"][0].model == "codex-m1" and reg["codex"][0].effort == "high"
    assert st.store.agent_state(room.id, "codex")["model"] == "codex-m1"


async def test_reap_idle_closes(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex hi")
    room.last_used["codex"] = 0
    await room.reap_idle(15)
    assert reg["codex"][0].closed == 1
```

- [ ] **Step 4: 运行确认失败**

Run: `$PY -m pytest tests/test_room.py -q`
Expected: FAIL，`No module named 'studio.room'`

- [ ] **Step 5: 写 `studio/room.py`**

```python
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
        for r in self.rooms.values():
            await r.stop()
        await self.procman.shutdown_all()
        for r in self.rooms.values():
            for ad in r.adapters.values():
                ad.proc = None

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
    def build_input(self, agent: str, body: str | None) -> str:
        st = self.s.store.agent_state(self.id, agent)
        parts = []
        if not st["session_id"]:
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

    async def run_turn(self, agent: str, body: str | None = None) -> str | None:
        """让一个 AI 回复一次。返回去掉记忆标记后的回复文本；出错且无内容时返回 None。"""
        adapter = self.adapter(agent)
        text = self.build_input(agent, body)
        upto = self.s.store.last_message_id(self.id)
        started_at = time.time()
        timeout = self.settings()["turn_timeout_sec"]
        self.active.add(agent)
        self.publish(type="turn_start", agent=agent)
        chunks: list[str] = []
        error = None
        try:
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
            self.active.discard(agent)
            self.last_used[agent] = time.time()
        self.s.store.update_agent_state(self.id, agent, session_id=adapter.session_id,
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
        for a, ad in self.adapters.items():
            if ad.running and a not in self.active and now - self.last_used.get(a, now) > minutes * 60:
                await ad.close()

    async def close(self) -> None:
        for ad in self.adapters.values():
            await ad.close()
```

- [ ] **Step 6: 运行确认通过**

Run: `$PY -m pytest tests/test_room.py -q`
Expected: `10 passed`

- [ ] **Step 7: Commit**

```bash
git add studio/room.py tests/fakes.py tests/conftest.py tests/test_room.py
git commit -m "feat: 讨论室运行时（@ 路由、接力、增量上下文、记忆、出错处理）"
```

---

### Task 12: 结构化讨论引擎

**Files:**
- Create: `studio/discussion.py`
- Test: `tests/test_discussion.py`

- [ ] **Step 1: 写失败测试 `tests/test_discussion.py`**

```python
from studio.discussion import parse_command, parse_verdict


def test_parse_verdict_takes_last():
    assert parse_verdict("前面 [DISAGREE: 太慢]\n后来改了 [AGREE]") == ("agree", "")
    assert parse_verdict("不行 [DISAGREE: 成本高]") == ("disagree", "成本高")
    assert parse_verdict("没表态") == (None, "")


def test_parse_command():
    assert parse_command("/讨论 登录怎么拆", 3) == ("登录怎么拆", 3)
    assert parse_command("/讨论 登录怎么拆 轮数=5", 3) == ("登录怎么拆", 5)
    assert parse_command("/讨论", 3) == ("", 3)


async def test_full_discussion_converges(make_studio):
    reg = {}

    def script(agent, text):
        if "整理结论" in text:
            return "## 结论\n用两层结构"
        if "第 1 轮" in text:
            return f"{agent} 初稿"
        return f"{agent} 修改稿\n[AGREE]"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("/讨论 登录怎么拆")
    # 第 1 轮互相看不到
    assert "初稿" not in reg["codex"][0].inputs[0]
    # 第 2 轮能看到另外两个
    assert "[Claude]\nclaude 初稿" in reg["codex"][0].inputs[1]
    files = list(st.paths.conclusions.glob("*.md"))
    assert len(files) == 1 and "用两层结构" in files[0].read_text()
    assert any("讨论结论" in m["content"] for m in st.memory.list("claude"))
    rounds = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "round"]
    assert any("第 2 轮" in r for r in rounds) and not any("第 3 轮" in r for r in rounds)
    assert room.discussion is None


async def test_discussion_stops_at_round_limit_and_reports_absent(make_studio):
    def script(agent, text):
        if agent == "antigravity" and "第 1 轮" not in text and "整理结论" not in text:
            return RuntimeError("掉线")
        if "整理结论" in text:
            assert "缺席：Antigravity" in text
            return "## 结论\nok"
        return f"{agent} 意见 [DISAGREE: 不同意]"

    st = make_studio(script)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("/讨论 选型 轮数=3")
    rounds = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "round"]
    assert any("第 3 轮" in r for r in rounds)
    assert len(list(st.paths.conclusions.glob("*.md"))) == 1


async def test_user_interjection_goes_to_next_round(make_studio):
    reg = {}
    holder = {}

    def script(agent, text):
        if "第 1 轮" in text and agent == "claude":
            holder["room"].discussion.notes.append("别忘了安全")
        if "整理结论" in text:
            return "## 结论"
        return f"{agent} [AGREE]"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    holder["room"] = room
    await room.handle_user("/讨论 话题")
    assert "别忘了安全" in reg["codex"][0].inputs[1]
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_discussion.py -q`
Expected: FAIL，`No module named 'studio.discussion'`

- [ ] **Step 3: 写 `studio/discussion.py`**

```python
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
```

- [ ] **Step 4: 运行确认通过**

Run: `$PY -m pytest tests/test_discussion.py tests/test_room.py -q`
Expected: 全部 passed（15 个）

- [ ] **Step 5: Commit**

```bash
git add studio/discussion.py tests/test_discussion.py
git commit -m "feat: 结构化讨论（独立提案、互评、AGREE 收敛、整理结论）"
```

---

### Task 13: FastAPI 接口与入口

**Files:**
- Create: `studio/server.py`, `studio/__main__.py`, `web/index.html`（本任务先放占位页，Task 14 替换）
- Test: `tests/test_server.py`

- [ ] **Step 1: 写失败测试 `tests/test_server.py`**

```python
import time

from fastapi.testclient import TestClient

from studio.room import Studio
from studio.server import create_app
from tests.fakes import fake_factory


def wait_for(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timeout")


def make_client(tmp_path):
    st = Studio(tmp_path, adapter_factory=fake_factory(lambda a, t: f"{a} 回复"))
    return TestClient(create_app(tmp_path, st)), st


def test_rooms_messages_flow(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "架构"}).json()
        assert client.get("/api/rooms").json()[0]["name"] == "架构"
        assert client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@codex hi"}).status_code == 202
        msgs = wait_for(lambda: [m for m in client.get(f"/api/rooms/{room['id']}/messages").json()
                                 if m["author"] == "codex"])
        assert msgs[0]["content"] == "codex 回复"


def test_websocket_receives_events(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        with client.websocket_connect(f"/ws/rooms/{room['id']}") as ws:
            client.post(f"/api/rooms/{room['id']}/messages", json={"text": "@claude hi"})
            types = set()
            while "turn_end" not in types:
                types.add(ws.receive_json()["type"])
            assert {"message", "turn_start", "delta", "turn_end"} <= types


def test_agents_models_and_settings(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        room = client.post("/api/rooms", json={"name": "r"}).json()
        agents = client.get(f"/api/rooms/{room['id']}/agents").json()
        assert [a["id"] for a in agents] == ["claude", "codex", "antigravity"]
        models = client.get(f"/api/rooms/{room['id']}/models/codex").json()
        assert models["models"][0]["id"] == "codex-m1" and models["cached"] is False
        r = client.put(f"/api/rooms/{room['id']}/agents/codex", json={"model": "codex-m1", "effort": "high"})
        assert r.json()["model"] == "codex-m1"
        assert client.put("/api/settings", json={"discussion_rounds": 4}).json()["discussion_rounds"] == 4
        state = client.get("/api/state").json()
        assert state["workspace"] == str(tmp_path) and "processes" in state


def test_memory_endpoints(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        m = st.memory.add("codex", "user", "偏好A", "r")
        assert client.get("/api/memory").json()["codex"][0]["content"] == "偏好A"
        client.put(f"/api/memory/codex/{m['id']}", json={"content": "偏好B"})
        assert st.memory.get("codex", m["id"])["content"] == "偏好B"
        client.delete(f"/api/memory/codex/{m['id']}")
        assert client.get("/api/memory/trash").json()[0]["id"] == m["id"]
        client.post(f"/api/memory/codex/{m['id']}/restore")
        assert st.memory.get("codex", m["id"]) is not None


def test_conclusions_and_unknown_room(tmp_path):
    client, st = make_client(tmp_path)
    with client:
        (st.paths.conclusions / "r-1.md").write_text("# 问题\n\n结论", encoding="utf-8")
        assert client.get("/api/conclusions").json()[0]["name"] == "r-1.md"
        assert "结论" in client.get("/api/conclusions/r-1.md").json()["content"]
        assert client.get("/api/conclusions/..%2Fstudio.db").status_code == 404
        assert client.get("/api/rooms/999/messages").status_code == 404
```

- [ ] **Step 2: 运行确认失败**

Run: `$PY -m pytest tests/test_server.py -q`
Expected: FAIL，`No module named 'studio.server'`

- [ ] **Step 3: 写 `studio/server.py`**

```python
from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, WebSocket
from fastapi.staticfiles import StaticFiles

from .config import AGENTS, DISPLAY
from .room import Studio

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


async def _reaper(studio: Studio) -> None:
    while True:
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            await studio.reap_idle()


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
        room.set_model(agent_or_404(agent), payload.get("model") or None, payload.get("effort") or None)
        return next(a for a in room.agent_info() if a["id"] == agent)

    @app.get("/api/rooms/{room_id}/models/{agent}")
    async def models(room_id: int, agent: str):
        room = room_or_404(room_id)
        agent_or_404(agent)
        try:
            ms = [m.to_dict() for m in await asyncio.wait_for(room.adapter(agent).list_models(), 120)]
            if ms:
                studio.cache_models(agent, ms)
                return {"models": ms, "cached": False}
        except Exception as e:
            return {"models": studio.cached_models(agent), "cached": True, "error": str(e)}
        return {"models": studio.cached_models(agent), "cached": True}

    @app.get("/api/settings")
    def get_settings():
        return studio.store.get_settings()

    @app.put("/api/settings")
    def put_settings(payload: dict = Body(...)):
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
        files = sorted(studio.paths.conclusions.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        return [{"name": p.name, "title": p.read_text(encoding="utf-8").splitlines()[0].lstrip("# "),
                 "mtime": p.stat().st_mtime} for p in files]

    @app.get("/api/conclusions/{name}")
    def conclusion(name: str):
        p = (studio.paths.conclusions / name).resolve()
        if p.parent != studio.paths.conclusions.resolve() or not p.exists():
            raise HTTPException(404, "结论不存在")
        return {"name": p.name, "content": p.read_text(encoding="utf-8")}

    @app.websocket("/ws/rooms/{room_id}")
    async def ws(websocket: WebSocket, room_id: int):
        await websocket.accept()
        q = studio.hub.subscribe(room_id)
        try:
            while True:
                await websocket.send_json(await q.get())
        except Exception:
            pass
        finally:
            studio.hub.unsubscribe(room_id, q)

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
```

- [ ] **Step 4: 写 `studio/__main__.py`**

```python
from __future__ import annotations

import argparse
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .server import create_app


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="studio", description="AI 脑力工作室")
    p.add_argument("--workspace", default=".", help="工作区文件夹（三个 AI 在这里工作）")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    app = create_app(workspace)
    url = f"http://127.0.0.1:{args.port}"
    print(f"AI 脑力工作室：{url}  工作区：{workspace}  （Ctrl+C 退出，所有 AI 进程会一并结束）")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: 写占位 `web/index.html`**

```html
<!doctype html><meta charset="utf-8"><title>AI 脑力工作室</title><p>前端见 Task 14</p>
```

- [ ] **Step 6: 运行确认通过**

Run: `$PY -m pytest -q`
Expected: 全部 passed

- [ ] **Step 7: Commit**

```bash
git add studio/server.py studio/__main__.py web/index.html tests/test_server.py
git commit -m "feat: FastAPI 接口、WebSocket 与启动入口"
```

---

### Task 14: 功能版网页前端

> 只求结构清晰、能用；视觉后续由 GPT 重做。所有数据都通过 `docs/api.md` 描述的接口获取。

**Files:**
- Create/Replace: `web/index.html`, `web/style.css`, `web/app.js`

- [ ] **Step 1: 写 `web/index.html`**

```html
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AI 脑力工作室</title>
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <header id="topbar">
    <span id="workspace"></span>
    <span class="spacer"></span>
    <span id="procs" class="pill">运行中 0</span>
    <span class="pill">只读</span>
    <label class="pill"><input type="checkbox" id="web-toggle"> 联网</label>
    <button id="stop-all">全部停止</button>
  </header>
  <div id="layout">
    <nav id="sidebar">
      <div class="label">讨论室</div>
      <ul id="rooms"></ul>
      <button id="new-room">+ 新建讨论室</button>
      <hr>
      <button class="nav" data-view="memory">记忆面板</button>
      <button class="nav" data-view="conclusions">讨论结论</button>
      <button class="nav" data-view="settings">设置</button>
    </nav>
    <main>
      <section id="view-chat" class="view">
        <div id="agents-bar"></div>
        <div id="messages"></div>
        <form id="composer">
          <input id="input" autocomplete="off" placeholder="@claude @codex @agy @全部，或直接发言随机分配；/讨论 问题 轮数=3">
          <button type="submit">发送</button>
          <button type="button" id="stop">停止</button>
        </form>
        <div id="hint" class="muted"></div>
      </section>
      <section id="view-memory" class="view hidden"></section>
      <section id="view-conclusions" class="view hidden"></section>
      <section id="view-settings" class="view hidden"></section>
    </main>
  </div>
  <script src="app.js"></script>
</body>
</html>
```

- [ ] **Step 2: 写 `web/style.css`**

```css
:root { --bg:#fafaf7; --panel:#fff; --line:#e5e3dc; --muted:#8a877f; --text:#222;
  --claude:#d85a30; --codex:#1d9e75; --antigravity:#7f77dd; }
@media (prefers-color-scheme: dark) { :root { --bg:#1c1c1a; --panel:#262624; --line:#3a3936; --muted:#9a978f; --text:#eee; } }
* { box-sizing:border-box; }
body { margin:0; font:14px/1.6 -apple-system, "PingFang SC", sans-serif; background:var(--bg); color:var(--text); height:100vh; display:flex; flex-direction:column; }
#topbar { display:flex; gap:8px; align-items:center; padding:8px 14px; border-bottom:1px solid var(--line); background:var(--panel); }
.spacer { flex:1; } .pill { border:1px solid var(--line); border-radius:12px; padding:1px 10px; font-size:12px; }
#layout { flex:1; display:flex; min-height:0; }
#sidebar { width:180px; border-right:1px solid var(--line); padding:10px; display:flex; flex-direction:column; gap:4px; }
#sidebar ul { list-style:none; margin:0; padding:0; } #sidebar li { padding:5px 8px; border-radius:6px; cursor:pointer; }
#sidebar li.active { background:var(--line); font-weight:600; } .label,.muted { color:var(--muted); font-size:12px; }
main { flex:1; display:flex; min-width:0; } .view { flex:1; display:flex; flex-direction:column; padding:12px 16px; overflow:auto; } .hidden { display:none; }
#agents-bar { display:flex; gap:8px; margin-bottom:8px; flex-wrap:wrap; }
.chip { border:1px solid var(--line); border-radius:6px; padding:3px 8px; cursor:pointer; font-size:12px; background:var(--panel); }
.chip.busy { border-color:currentColor; }
#messages { flex:1; overflow:auto; display:flex; flex-direction:column; gap:10px; padding-bottom:8px; }
.msg { border-left:3px solid var(--line); padding-left:10px; white-space:pre-wrap; }
.msg .who { font-weight:600; } .msg.claude { border-color:var(--claude); } .msg.codex { border-color:var(--codex); } .msg.antigravity { border-color:var(--antigravity); }
.msg.claude .who { color:var(--claude); } .msg.codex .who { color:var(--codex); } .msg.antigravity .who { color:var(--antigravity); }
.sys { text-align:center; color:var(--muted); font-size:12px; } .round { text-align:center; color:var(--muted); font-size:12px; font-weight:600; }
.mem { background:var(--panel); border:1px solid var(--line); border-radius:6px; padding:4px 10px; font-size:12px; display:flex; justify-content:space-between; }
.tool { color:var(--muted); font-size:12px; }
#composer { display:flex; gap:6px; } #composer input { flex:1; padding:8px; border:1px solid var(--line); border-radius:6px; background:var(--panel); color:var(--text); }
button { border:1px solid var(--line); background:var(--panel); color:var(--text); border-radius:6px; padding:5px 10px; cursor:pointer; }
.cols { display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:12px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:8px 10px; margin-bottom:8px; white-space:pre-wrap; }
.row { display:flex; gap:8px; align-items:center; margin:6px 0; } .row label { width:160px; }
pre { white-space:pre-wrap; background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:12px; }
```

- [ ] **Step 3: 写 `web/app.js`**

```javascript
const NAMES = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", user: "你", system: "系统" };
const $ = (s) => document.querySelector(s);
let currentRoom = null, ws = null, live = {};

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

// 顶栏
async function refreshState() {
  const s = await api("/api/state");
  $("#workspace").textContent = "工作区：" + s.workspace;
  $("#procs").textContent = "运行中 " + s.processes.length;
  $("#web-toggle").checked = !!s.settings.web_search;
}
$("#web-toggle").onchange = (e) => api("/api/settings", { method: "PUT", body: { web_search: e.target.checked } });
$("#stop-all").onclick = async () => { await api("/api/stop-all", { method: "POST" }); refreshState(); };
setInterval(refreshState, 5000);

// 讨论室
async function loadRooms() {
  const rooms = await api("/api/rooms");
  const ul = $("#rooms"); ul.innerHTML = "";
  rooms.forEach((r) => {
    const li = el("li", r.id === currentRoom ? "active" : "", "# " + r.name);
    li.onclick = () => openRoom(r.id);
    ul.appendChild(li);
  });
  if (!currentRoom && rooms.length) openRoom(rooms[0].id);
}
$("#new-room").onclick = async () => {
  const name = prompt("讨论室名称", "新讨论室"); if (!name) return;
  const r = await api("/api/rooms", { method: "POST", body: { name } });
  await loadRooms(); openRoom(r.id);
};

async function openRoom(id) {
  currentRoom = id; live = {}; showView("chat"); loadRooms();
  $("#messages").innerHTML = "";
  (await api(`/api/rooms/${id}/messages`)).forEach(renderMessage);
  loadAgents();
  if (ws) ws.close();
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/rooms/${id}`);
  ws.onmessage = (e) => onEvent(JSON.parse(e.data));
}

// 模型标签
async function loadAgents() {
  const agents = await api(`/api/rooms/${currentRoom}/agents`);
  const bar = $("#agents-bar"); bar.innerHTML = "";
  agents.forEach((a) => {
    const c = el("span", "chip" + (a.busy ? " busy" : ""), `${a.name} · ${a.model || "默认模型"}${a.effort ? " · " + a.effort : ""}`);
    c.style.color = `var(--${a.id})`;
    c.onclick = () => pickModel(a);
    bar.appendChild(c);
  });
}
async function pickModel(a) {
  const res = await api(`/api/rooms/${currentRoom}/models/${a.id}`);
  const list = res.models.map((m, i) => `${i + 1}. ${m.name} (${m.id})`).join("\n");
  const pick = prompt(`${a.name} 可选模型${res.cached ? "（缓存）" : ""}：\n${list}\n\n输入序号或模型 ID（留空=默认）`, "");
  if (pick === null) return;
  const m = /^\d+$/.test(pick) ? res.models[+pick - 1] : res.models.find((x) => x.id === pick) || (pick ? { id: pick, efforts: [] } : null);
  let effort = null;
  if (m && m.efforts && m.efforts.length) effort = prompt(`推理强度（${m.efforts.join(" / ")}，留空=默认）`, "") || null;
  await api(`/api/rooms/${currentRoom}/agents/${a.id}`, { method: "PUT", body: { model: m ? m.id : null, effort } });
  loadAgents();
}

// 消息渲染
function renderMessage(m) {
  const box = $("#messages");
  if (m.kind === "chat") {
    const d = el("div", "msg " + m.author);
    d.appendChild(el("div", "who", NAMES[m.author] || m.author));
    d.appendChild(el("div", "", m.content));
    box.appendChild(d);
  } else if (m.kind === "memory") {
    const r = JSON.parse(m.content);
    const verb = { add: "记住了", update: "更新了记忆", delete: "删除了记忆" }[r.action];
    const d = el("div", "mem"); d.appendChild(el("span", "", `${NAMES[r.agent]} ${verb}：${r.content}`));
    if (r.action !== "delete") {
      const u = el("a", "", "撤销"); u.href = "#";
      u.onclick = async (e) => { e.preventDefault(); await api(`/api/memory/${r.agent}/${r.id}`, { method: "DELETE" }); u.textContent = "已撤销"; };
      d.appendChild(u);
    }
    box.appendChild(d);
  } else {
    box.appendChild(el("div", m.kind === "round" ? "round" : "sys", m.content));
  }
  box.scrollTop = box.scrollHeight;
}

function onEvent(ev) {
  const box = $("#messages");
  if (ev.type === "message") {
    if (live[ev.message.author]) { live[ev.message.author].remove(); delete live[ev.message.author]; }
    renderMessage(ev.message);
  } else if (ev.type === "turn_start") {
    const d = el("div", "msg " + ev.agent);
    d.appendChild(el("div", "who", NAMES[ev.agent] + " · 正在输出…"));
    d.appendChild(el("div", "body", ""));
    live[ev.agent] = d; box.appendChild(d); loadAgents();
  } else if (ev.type === "delta" && live[ev.agent]) {
    live[ev.agent].querySelector(".body").textContent += ev.text; box.scrollTop = box.scrollHeight;
  } else if (ev.type === "tool" && live[ev.agent]) {
    live[ev.agent].appendChild(el("div", "tool", "[工具] " + ev.text));
  } else if (ev.type === "turn_end") {
    if (live[ev.agent]) { live[ev.agent].remove(); delete live[ev.agent]; }
    loadAgents(); refreshState();
  }
}

// 输入
$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#input").value.trim(); if (!text || !currentRoom) return;
  $("#input").value = ""; updateHint();
  await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text } });
};
$("#stop").onclick = () => currentRoom && api(`/api/rooms/${currentRoom}/stop`, { method: "POST" });
function updateHint() {
  const t = $("#input").value;
  const m = [...t.matchAll(/(?<![\w.])@([A-Za-z]+|全部)/g)].map((x) => x[1].toLowerCase());
  const map = { claude: "Claude", codex: "Codex", agy: "Antigravity", gemini: "Antigravity", antigravity: "Antigravity" };
  let to = m.includes("全部") || m.includes("all") ? "全部" : [...new Set(m.map((x) => map[x]).filter(Boolean))].join("、");
  if (t.startsWith("/讨论")) to = "结构化讨论（三方）";
  $("#hint").textContent = "将发给：" + (to || "随机 1–3 位");
}
$("#input").oninput = updateHint;

// 其他页面
function showView(name) {
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + name).classList.remove("hidden");
  if (name === "memory") renderMemory();
  if (name === "conclusions") renderConclusions();
  if (name === "settings") renderSettings();
}
document.querySelectorAll(".nav").forEach((b) => (b.onclick = () => showView(b.dataset.view)));

async function renderMemory() {
  const v = $("#view-memory"); v.innerHTML = "<h3>记忆面板</h3>";
  const data = await api("/api/memory");
  const cols = el("div", "cols");
  Object.entries(data).forEach(([agent, items]) => {
    const col = el("div"); col.appendChild(el("h4", "", NAMES[agent]));
    items.forEach((m) => {
      const c = el("div", "card", `${m.content}\n`);
      c.appendChild(el("div", "muted", `${m.type} · ${m.room} · ${new Date(m.created * 1000).toLocaleString()}`));
      const edit = el("button", "", "修改"); edit.onclick = async () => {
        const t = prompt("修改记忆", m.content); if (t === null) return;
        await api(`/api/memory/${agent}/${m.id}`, { method: "PUT", body: { content: t } }); renderMemory(); };
      const del = el("button", "", "删除"); del.onclick = async () => { await api(`/api/memory/${agent}/${m.id}`, { method: "DELETE" }); renderMemory(); };
      c.append(edit, del); col.appendChild(c);
    });
    cols.appendChild(col);
  });
  v.appendChild(cols);
  v.appendChild(el("h4", "", "回收区（30 天后自动清理）"));
  (await api("/api/memory/trash")).forEach((m) => {
    const c = el("div", "card", `[${NAMES[m.agent]}] ${m.content}`);
    const r = el("button", "", "恢复"); r.onclick = async () => { await api(`/api/memory/${m.agent}/${m.id}/restore`, { method: "POST" }); renderMemory(); };
    c.appendChild(r); v.appendChild(c);
  });
}

async function renderConclusions() {
  const v = $("#view-conclusions"); v.innerHTML = "<h3>讨论结论</h3>";
  const list = await api("/api/conclusions");
  if (!list.length) v.appendChild(el("p", "muted", "还没有结论。在讨论室发送 /讨论 你的问题 开始。"));
  list.forEach((c) => {
    const b = el("div", "card", `${c.title}\n`); b.appendChild(el("span", "muted", `${c.name} · ${new Date(c.mtime * 1000).toLocaleString()}`));
    b.style.cursor = "pointer";
    b.onclick = async () => { const d = await api(`/api/conclusions/${encodeURIComponent(c.name)}`); v.innerHTML = "<h3>讨论结论</h3>"; v.appendChild(el("pre", "", d.content)); };
    v.appendChild(b);
  });
}

async function renderSettings() {
  const v = $("#view-settings"); v.innerHTML = "<h3>设置</h3>";
  const s = await api("/api/settings");
  const fields = [
    ["summarizer", "整理结论的 AI", "select", ["claude", "codex", "antigravity"]],
    ["discussion_rounds", "讨论轮数上限", "number"],
    ["max_ai_hops", "AI 互相 @ 上限", "number"],
    ["random_mode", "随机分配", "select", ["multi", "single"]],
    ["turn_timeout_sec", "单次回复超时（秒）", "number"],
    ["idle_close_min", "闲置自动关闭（分钟）", "number"],
  ];
  fields.forEach(([key, label, type, opts]) => {
    const row = el("div", "row"); row.appendChild(el("label", "", label));
    let input;
    if (type === "select") { input = el("select"); opts.forEach((o) => { const op = el("option", "", NAMES[o] || ({ multi: "随机 1–3 位", single: "只随机 1 位" })[o]); op.value = o; input.appendChild(op); }); }
    else { input = el("input"); input.type = "number"; }
    input.value = s[key];
    input.onchange = () => api("/api/settings", { method: "PUT", body: { [key]: type === "number" ? +input.value : input.value } });
    row.appendChild(input); v.appendChild(row);
  });
}

refreshState(); loadRooms(); updateHint();
```

- [ ] **Step 4: 手动验证（用假数据之外的真实启动）**

Run: `$PY -m studio --workspace "/Users/yehaowei/my-project/ai脑力工作室" --no-browser`
然后用内置浏览器打开 `http://127.0.0.1:8765`：新建讨论室 → 页面正常渲染、三个模型标签显示、设置页可保存、记忆面板与结论页可打开（此步不发消息，不耗额度）。`Ctrl+C` 退出后运行 `pgrep -fl watchdog.py`，Expected: 无输出。

- [ ] **Step 5: Commit**

```bash
git add web
git commit -m "feat: 功能版网页前端（群聊、模型切换、记忆面板、结论、设置）"
```

---

### Task 15: 接口文档、目录结构与进度记录

**Files:**
- Create: `docs/api.md`
- Modify: `AGENTS.md`（目录结构、待办、进度记录）

- [ ] **Step 1: 写 `docs/api.md`**

````markdown
# 前后端接口（第一期）

前端只通过以下接口与后端交互，替换 UI 时只需遵守本文档。

## REST

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | `{workspace, processes:[{pid,label,started}], settings, agents:[{id,name}]}` |
| GET / POST | `/api/rooms` | 列出 / 新建（body `{name}`）讨论室 |
| GET | `/api/rooms/{id}/messages?after=0` | 消息列表 |
| POST | `/api/rooms/{id}/messages` | body `{text}`，202 立即返回，过程走 WebSocket |
| POST | `/api/rooms/{id}/stop` | 停止当前回复 / 讨论 |
| GET | `/api/rooms/{id}/agents` | `[{id,name,model,effort,running,busy}]` |
| PUT | `/api/rooms/{id}/agents/{agent}` | body `{model, effort}` 切换模型（下一条消息起生效） |
| GET | `/api/rooms/{id}/models/{agent}` | `{models:[{id,name,efforts}], cached, error?}` |
| GET / PUT | `/api/settings` | 读取 / 局部更新设置 |
| POST | `/api/stop-all` | 结束全部 AI 进程 |
| GET | `/api/memory` | `{claude:[...], codex:[...], antigravity:[...]}` |
| GET | `/api/memory/trash` | 回收区 |
| PUT / DELETE | `/api/memory/{agent}/{id}` | 修改（body `{content}`）/ 移入回收区 |
| POST | `/api/memory/{agent}/{id}/restore` | 从回收区恢复 |
| GET | `/api/conclusions` | `[{name,title,mtime}]` |
| GET | `/api/conclusions/{name}` | `{name, content}` |

消息对象：`{id, room_id, author, kind, content, created}`
- `author`：`user` / `claude` / `codex` / `antigravity` / `system`
- `kind`：`chat`（对话）、`system`（提示：随机抽签、错误、暂停等）、`round`（讨论轮次分隔）、`memory`（content 为 JSON：`{action, agent, id, content}`）

## WebSocket `/ws/rooms/{id}`

服务端推送 JSON：
- `{type:"message", message}`：新消息已落库
- `{type:"turn_start", agent}` / `{type:"turn_end", agent}`
- `{type:"delta", agent, text}`：流式文本片段
- `{type:"tool", agent, text}`：AI 正在使用的只读工具
````

- [ ] **Step 2: 更新 `AGENTS.md`**

把「目录结构」段替换为：
```markdown
## 目录结构

- `studio/`：后端（入口 `python -m studio --workspace <路径>`）
  - `adapters/`：三家 AI 长连接适配器（统一接口 `AgentAdapter`）
  - `procman.py` + `watchdog.py`：AI 进程管理，退出/崩溃必清理
  - `room.py`：讨论室运行时；`discussion.py`：结构化讨论；`memory.py`：记忆；`store.py`：SQLite
- `web/`：功能版前端（接口见 `docs/api.md`，后续由 GPT 重做 UI）
- `tests/`：pytest（不调用真实 AI）；`scripts/smoke.py`：真实连通测试（耗少量额度）
- `docs/`：调研、设计、计划、协议笔记、接口文档
```
「待办」中把第一期一项改为已完成并移入「进度记录」，新增一行：
```markdown
| 2026-11-26 | 第一期讨论室 | 适配器、群聊、/讨论、记忆、进程管理、功能版前端完成 | Claude |
```

- [ ] **Step 3: 全量测试**

Run: `$PY -m pytest -q`
Expected: 全部 passed

- [ ] **Step 4: Commit**

```bash
git add docs/api.md AGENTS.md
git commit -m "docs: 接口文档与进度记录"
```

---

### Task 16: 端到端验收（真实 AI，征得同意后进行）

- [ ] **Step 1:** 启动 `$PY -m studio --workspace "/Users/yehaowei/my-project/ai脑力工作室"`，在网页里依次验证（每项消息尽量短，节省额度）：
  1. `@codex 用一句话介绍你自己` → 只有 Codex 回复，流式显示
  2. `@claude 你觉得 Codex 说得对吗` → Claude 回复中引用 Codex 的话（验证增量上下文）
  3. 不带 @ 发一句 → 出现「随机选中：…」并按顺序接力
  4. `@claude 记住：我喜欢简洁的回答` → 出现「Claude 记住了」提示，记忆面板 Claude 栏可见；点撤销后进入回收区
  5. 点 Codex 模型标签切换模型 → 下一条 `@codex` 回复正常
  6. `/讨论 这个工作室第二期写代码功能怎么设计 轮数=2` → 两轮 + 整理结论，结论页可见文件
  7. 讨论中点「停止」→ 立即中断
- [ ] **Step 2:** `Ctrl+C` 退出，运行 `pgrep -fl "watchdog.py|app-server|agy acp|stream-json"`，Expected: 无输出。
- [ ] **Step 3:** 再启动后用 `kill -9 <工作室PID>` 模拟崩溃，等 3 秒运行同一条 `pgrep`，Expected: 无输出。
- [ ] **Step 4:** 把验收中发现的问题逐条修复（修复时遵循 superpowers:systematic-debugging），全部通过后 Commit：

```bash
git add -A && git commit -m "fix: 端到端验收问题修复"
```
