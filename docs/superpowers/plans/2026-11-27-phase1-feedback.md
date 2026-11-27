# 第一期验收反馈改进 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 消息位置固定、界面内切换工作区、模型点选、@ 与 / 即时候选。

**Architecture:** 后端在回复开始时预留消息行（`status=streaming`），结束时原位更新；服务器持有可替换的当前 `Studio`，切换工作区时关闭旧的再建新的；前端组件化实现下拉与候选，样式留给 Codex。

**Tech Stack:** Python 3.13 / FastAPI / SQLite / pytest；原生 HTML+JS。

**Spec:** `docs/superpowers/specs/2026-11-27-phase1-feedback-design.md`（另参考第一期设计 `docs/superpowers/specs/2026-11-26-discussion-room-design.md`、`docs/api.md`）

## Global Constraints

- Python：`/opt/homebrew/anaconda3/envs/ai-using/bin/python`（下称 `$PY`），不新增依赖。
- 测试不得调用真实 AI CLI（用 `tests/fakes.py` 的 FakeAdapter）。
- 硬性要求不变：切换工作区/退出时，旧工作区启动的 AI 进程必须全部结束。
- 本地防护（Host/Origin/`X-Studio: 1`）对新接口同样生效。
- 提交信息结尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`，`git add` 写明路径。

## Review Focus

1. 并行讨论轮次里，三条预留行顺序必须是 Claude → Codex → Antigravity，与谁先完成无关。
2. 有 streaming 行存在时，另一个 AI 的增量上下文不能把它跳过（完成后仍要送达）。
3. 回复中途出错 / 被停止 / 超时：预留行必须收尾（done 或转为错误提示），不能永远停在 streaming；服务器重启后遗留的 streaming 行要被收尾。
4. 切换工作区时有 AI 正在回复：旧进程全部结束、旧任务取消，新工作区正常可用；切换到不存在的路径返回 422 且不影响当前工作区。
5. 候选列表打开时按回车只选中不发送；中文输入法组字（composition）期间不触发候选/发送。

---

### Task 1: 消息预留行与原位更新（后端）

**Files:**
- Modify: `studio/store.py`、`studio/room.py`、`studio/discussion.py`（结论记忆提示保持单独一行，确认不受影响即可）
- Test: `tests/test_store.py`、`tests/test_room.py`、`tests/test_discussion.py`

**Interfaces:**
- Produces（Store）：
  - `messages` 表新增列 `status TEXT NOT NULL DEFAULT 'done'`、`meta TEXT NOT NULL DEFAULT '{}'`（对已有库用 `ALTER TABLE` 迁移）。消息 dict 增加 `status: str`、`meta: dict`。
  - `add_message(room_id, author, kind, content, status="done", meta=None) -> dict`
  - `update_message(message_id, *, content=None, kind=None, status=None, meta=None) -> dict`
  - `delete_message`不需要。
  - `recent_chats(...)` 只返回 `status='done'`。
  - `first_streaming_id(room_id) -> int | None`
  - `finish_stale_streaming() -> int`：启动时把遗留 streaming 行收尾（有内容→done；无内容→kind=system, content="（回复中断）", done），返回条数。
- Produces（RoomRuntime）：
  - `run_turn` 在任何 await 之前调用 `self.post(agent, "chat", "", status="streaming")` 预留行；`post(...)` 增加 `status`、`meta` 参数。
  - 事件：`delta`/`tool` 增加 `message_id`；结束广播 `{"type": "message_update", "message": <dict>}`。`turn_start` 增加 `message_id`。
  - 结束规则：有文本 → content=clean, done，出错则 `meta.error=错误文本`；无文本且出错/被停止 → kind=system, content=f"{DISPLAY[agent]}：{错误}", done；无文本无错误 → kind=system, content=f"{DISPLAY[agent]} 没有回复", done。
  - 记忆操作结果写入该行 `meta.memory: list[dict]`（原来逐条 post 的 memory 行去掉）。
  - 计算 `upto` 时：`fs = store.first_streaming_id(room)`，若 `fs` 存在且不是本轮自己的预留行，则 `upto = min(upto, fs - 1)`。
- Consumes：现有 `run_turn(agent, body=None, upto=None)`、`chat_delta`、`Studio.__init__`（在其中调用 `store.finish_stale_streaming()`）。

- [ ] **Step 1: 写失败测试**
  - `test_store.py::test_add_and_update_message_status_meta`：add 默认 status done、meta {}；update 后字段变化；`recent_chats` 不含 streaming 行。
  - `test_store.py::test_migrates_old_db_without_status`：先用旧 SCHEMA（无 status/meta 列）建库插一条，再 `Store(path)`，读出 status=="done"、meta=={}。
  - `test_store.py::test_finish_stale_streaming`：两条 streaming（一条有内容一条无），调用后返回 2，内容为空的那条 kind=="system"。
  - `test_room.py::test_parallel_slots_keep_agent_order`：讨论第 1 轮中让 FakeAdapter 的 Antigravity 先完成、Claude 最后完成（用 `hold`/延迟属性），断言该轮三条 chat 行按 id 排序作者为 `["claude","codex","antigravity"]`。
  - `test_room.py::test_reply_updates_reserved_row_in_place`：`@codex hi` 后 codex 只有一行，id 等于 `turn_start` 事件里的 `message_id`，且收到 `message_update`。
  - `test_room.py::test_error_without_text_becomes_system_in_place`、`test_error_with_text_sets_meta_error`。
  - `test_room.py::test_memory_ops_go_to_meta`：回复带 `<memory type="user">X</memory>`，该行 `meta.memory[0]["action"]=="add"`，不存在 kind=="memory" 的行。
  - `test_room.py::test_streaming_row_not_skipped_by_other_agent`：A 的预留行处于 streaming 时 B 跑一轮；A 完成后 B 下一轮输入里包含 A 的回复。
  - `test_room.py::test_stop_finishes_reserved_row`：停止后该行 status=="done"。

- [ ] **Step 2: 运行确认失败** — `$PY -m pytest tests/test_store.py tests/test_room.py -q`，Expected：上述新测试 FAIL。

- [ ] **Step 3: 实现** Store 迁移与新方法；RoomRuntime 预留/收尾逻辑；调整受影响的旧测试断言（例如原来检查 kind=="memory" 行的测试改为检查 meta.memory），不得删减其覆盖意图。

- [ ] **Step 4: 运行全部测试** — `$PY -m pytest -q`，Expected：全部 passed。

- [ ] **Step 5: Commit** — `fix: 回复开始即预留消息位置，完成后原位更新`

---

### Task 2: 切换工作区（后端）

**Files:**
- Create: `studio/workspaces.py`
- Modify: `studio/server.py`、`studio/__main__.py`
- Test: `tests/test_workspaces.py`、`tests/test_server.py`

**Interfaces:**
- Produces（`studio/workspaces.py`）：
  - `RECENT_FILE = Path.home() / ".ai-studio" / "recent.json"`
  - `load_recent(path: Path = RECENT_FILE) -> list[str]`（文件不存在/损坏 → `[]`；过滤掉已不存在的文件夹）
  - `add_recent(ws: Path, path: Path = RECENT_FILE, limit: int = 8) -> list[str]`（去重、最新在前、原子写入）
  - `async pick_folder() -> str | None`：用 `asyncio.create_subprocess_exec("osascript", "-e", 'POSIX path of (choose folder with prompt "选择工作区")')`，返回码非 0（用户取消）→ None；去掉结尾换行与末尾 `/`。
- Produces（server）：`create_app(workspace, studio=None, allowed_hosts=..., studio_factory=Studio, recent_file=RECENT_FILE)`；内部用可替换的当前 Studio（如 `holder = {"studio": ...}` + `cur()`），所有已有路由改为每次取当前 Studio。
  - `GET /api/workspaces` → `{"current": str, "recent": [str]}`
  - `POST /api/workspace` body `{"path": str}` → 路径不存在或不是文件夹 → 422（当前工作区不受影响）；与当前相同 → 直接返回；否则 `await old.shutdown()` → `studio_factory(new)` → `cleanup_stale()` + `purge_trash(30)` → `add_recent` → 返回 `{"current": ..., "recent": [...]}`。切换期间加锁，并发切换串行化。
  - `POST /api/workspace/pick` → `{"path": str | None}`（只返回路径，不切换）。
  - 启动时也 `add_recent(workspace)`。
- Produces（`__main__`）：`--workspace` 默认 None；为 None 时取 `load_recent()[0]`，没有则当前目录。

- [ ] **Step 1: 写失败测试**
  - `test_workspaces.py`：`test_recent_roundtrip_dedupe_limit`（加 10 个，保留 8 个、最新在前、重复项提前）、`test_recent_ignores_missing_dirs_and_corrupt_file`、`test_pick_folder_cancel_returns_none`（monkeypatch `asyncio.create_subprocess_exec` 返回码 1）、`test_pick_folder_strips_trailing_slash`。
  - `test_server.py::test_switch_workspace_shuts_down_old_and_serves_new`：两个 tmp 文件夹，用 fake studio_factory；在旧工作区建讨论室 → 切换 → `/api/rooms` 为空、`/api/state.workspace` 为新路径、旧 Studio 的 `shutdown` 被调用过。
  - `test_server.py::test_switch_to_missing_path_422_keeps_current`。
  - `test_server.py::test_workspace_endpoints_require_x_studio`（POST 无头 → 403）。

- [ ] **Step 2: 运行确认失败** — `$PY -m pytest tests/test_workspaces.py tests/test_server.py -q`

- [ ] **Step 3: 实现** 上述接口；`docs/api.md` 增加三个接口说明，并注明切换后前端需重新加载讨论室与重连 WebSocket。

- [ ] **Step 4: 运行全部测试** — `$PY -m pytest -q`，Expected：全部 passed；`pgrep -fl watchdog.py` 无输出。

- [ ] **Step 5: Commit** — `feat: 界面内切换工作区与最近工作区列表`

---

### Task 3: 前端交互（消息布局、工作区菜单、模型下拉、@ / 候选）

**Files:**
- Modify: `web/index.html`、`web/style.css`、`web/app.js`
- 视需要拆出：`web/autocomplete.js`（候选组件）、`web/dropdown.js`（通用下拉），在 index.html 中按顺序引入。

**Interfaces:**
- Consumes：Task 1 的 `turn_start.message_id`、`delta.message_id`、`message_update`、消息的 `status`/`meta`；Task 2 的三个工作区接口；已有 `/models`、`/agents/{agent}` PUT。
- 语义化类名（供 Codex 改样式）：`.msg.mine`（用户，靠右）、`.msg.ai`、`.msg[data-agent]`、`.msg.streaming`、`.msg-meta`、`.dropdown`、`.dropdown-item`、`.ac-popup`、`.ac-item.active`、`.ws-menu`。

- [ ] **Step 1: 消息渲染**：按消息 id 渲染元素（`data-id`）；`message`（含 streaming 行）新建元素，`delta` 按 `message_id` 追加文本，`message_update` 原位替换内容与 meta（`meta.error` 显示在气泡下方；`meta.memory` 在气泡下逐条显示「X 记住了/更新了/删除了：…」及撤销/恢复按钮，沿用现有撤销逻辑）。删除旧的 `live[agent]` 机制。用户消息加 `.mine` 靠右。重连/resync 的追赶逻辑需同时处理已存在元素的更新（重新拉取后对已有 id 原位刷新）。

- [ ] **Step 2: 工作区菜单**：点顶栏工作区名弹出 `.ws-menu`：「选择文件夹…」（调 `/api/workspace/pick`，拿到路径后进入确认）+ 最近列表；确认文案「切换会结束当前所有 AI 进程，确定切换到 <路径>？」；切换成功后关闭 WebSocket、清空状态、重新加载讨论室列表。失败显示后端 detail。

- [ ] **Step 3: 模型下拉**：点模型标签弹出 `.dropdown`：先显示「加载中…」，返回后列出「默认」+ 模型（显示 name，悬停显示 id）；选中模型后下方显示该模型的推理强度按钮（含「默认」）；点选立即 PUT 并刷新标签；`cached:true` 时标注「（缓存）」；点外部或 Esc 关闭。移除所有 `prompt()` 选模型逻辑。

- [ ] **Step 4: @ 与 / 候选**（`web/autocomplete.js`）：
  - 触发：光标前为行首或空白后的 `@` + 已输入前缀 → 候选 `claude / codex / agy / 全部`（显示「@claude Claude」等）按前缀过滤；输入框去掉前导空白后以 `/` 开头且光标在第一个词内 → 命令候选，命令表为常量 `COMMANDS = [{name:"/讨论", insert:"/讨论 ", hint:"问题 轮数=3", desc:"三方结构化讨论"}]`。
  - 键盘：↑↓ 移动、回车/Tab 选中（插入并补一个空格，`/讨论` 插入后选中「问题」占位便于直接输入）、Esc 关闭；候选打开时回车不发送。`compositionstart/compositionend` 期间不处理键盘与候选。
  - 鼠标点击候选同样插入；失焦关闭。

- [ ] **Step 5: 自检** — `node --check web/*.js`；启动服务器（不发消息、不调 `/models`）用内置浏览器或 curl 确认页面与静态资源 200。

- [ ] **Step 6: Commit** — `feat: 消息固定位置与左右布局、工作区菜单、模型下拉、@ 和 / 即时候选`

---

### Task 4: 文档与进度

**Files:** `docs/api.md`（Task 1 的事件与消息字段）、`AGENTS.md`

- [ ] **Step 1**：`docs/api.md` 补充消息 `status`/`meta`、`turn_start.message_id`、`delta.message_id`、`message_update` 事件，删去旧 memory 行说明中已不适用的部分（结论记忆行仍存在）。
- [ ] **Step 2**：AGENTS.md：待办中删除「输入框 @ 候选弹窗」；新增待办「由 Codex 进行 UI 优化」若不存在；进度记录追加 `| 2026-11-27 | 验收反馈改进 | 消息固定位置、切换工作区、模型下拉、@ 和 / 候选 | Claude |`；目录结构补 `workspaces.py` 一行。
- [ ] **Step 3**：`$PY -m pytest -q` 全部通过后 Commit — `docs: 验收反馈改进的接口文档与进度记录`
