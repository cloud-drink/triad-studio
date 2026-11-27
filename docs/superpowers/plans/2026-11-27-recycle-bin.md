# 回收站（讨论室 + 讨论结论）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 删除讨论室/结论可在界面「回收站」里恢复或彻底删除；删除讨论室时工作室自己的消息也进入回收站。

**Architecture:** 讨论室回收项沿用 `~/.ai-studio/trash/<stamp>-<ws>-<room>/`（manifest.json + 新增 messages.json）；结论回收项放 `.studio/conclusions/.trash/`。新增 `studio/trash.py` 负责列出/恢复/彻底删除，`server.py` 暴露接口，`web/` 新增回收站页面与结论删除按钮。

**Tech Stack:** Python 3.13 / FastAPI / SQLite / pytest；原生 JS。

**Spec（用户已确认，2026-11-27 对话）：**
- 普通删除：Claude/Antigravity 记录移入 trash，Codex 归档，工作室消息与会话状态写入 `messages.json`。
- 彻底删除两个入口：删除时勾「永久删除」（不经 trash，已实现）；回收站里「彻底删除」= 删除该 trash 文件夹 + Codex `thread/delete`。
- 恢复：文件搬回原位（目标已存在则不覆盖并报告冲突）；Codex `thread/unarchive`；消息与 agent_state 写回数据库，讨论室以原名重新出现（新 id，但会话 ID 不变，可接着聊）；该讨论室被删的记忆若仍在记忆回收区则一并恢复。
- 结论：结论页每条「删除」→ 移入 `.studio/conclusions/.trash/`（可恢复），确认框带「永久删除」选项。
- 回收站页面只显示当前工作区；回收站不自动清空；记忆回收区仍 30 天。

## Global Constraints

- Python `/opt/homebrew/anaconda3/envs/ai-using/bin/python`；不新增依赖。
- 测试只用 tmp 根目录（conftest 已隔离 HOME/CLAUDE_CONFIG_DIR/CODEX_HOME/recent.json，codex_thread_op 默认抛错）；不得调用真实 AI CLI、osascript 或删除真实数据。
- 所有改动接口受 LocalGuard（X-Studio / Origin / Host）保护；涉及讨论室/结论身份的操作需带校验参数，防止误操作。
- 文件操作沿用 `records.py` 的安全规则：只认 manifest 中记录且 resolve 后位于预期根目录下的路径；trash 项名称需校验（无 `/`、`..`）。
- 提交信息结尾空一行加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## Review Focus

1. 恢复时原位置已有同名文件（用户又用 CLI 开了同 ID 会话）→ 不覆盖、报告冲突，其余照常恢复。
2. manifest 被手改或损坏 → 恢复/彻底删除拒绝越界路径，不崩溃，给出错误。
3. 恢复后讨论室名称与现有讨论室重名 → 允许，但名称后加「（恢复）」以示区分。
4. 恢复中途失败（如 Codex unarchive 失败）→ 已完成的部分保留，返回逐项状态，回收项仍保留可重试（不重复插入消息）。
5. 彻底删除回收项时 Codex 失败 → 本地文件照删，返回 codex 状态 error。

---

### Task 1: 后端（trash.py + 删除时写 messages.json + 结论删除 + 接口）

**Files:** Create `studio/trash.py`；Modify `studio/room.py`（删除时导出消息、恢复时导入）、`studio/store.py`（导出/导入讨论室数据）、`studio/records.py`（恢复搬回、复用安全校验）、`studio/adapters/codex.py`（`thread_op` 支持 `unarchive`）、`studio/server.py`、`docs/api.md`；Tests `tests/test_trash.py`、`tests/test_room_delete.py`、`tests/test_server.py`。

**Interfaces（Produces）：**
- `Store.export_room(room_id) -> dict`（room、messages、agent_state）；`Store.import_room(data, name) -> dict`（新建 room，插入消息与 agent_state，返回新 room）。
- `Studio.delete_room` 普通模式额外写 `messages.json`。
- `trash.list_rooms(trash_root, workspace) -> list[dict]`：`{id, room_name, deleted_at, messages, agents:{agent:status}, memories}`（id = trash 文件夹名）。
- `Studio.restore_room(trash_id) -> dict`：`{room, files:{restored, conflicts, errors}, codex, memories_restored}`；成功后删除该 trash 文件夹（有冲突/错误则保留并在 manifest 里标记已导入，避免重复导入）。
- `Studio.purge_room_trash(trash_id) -> dict`：删除文件夹 + Codex `thread/delete`。
- 结论：`delete_conclusion(name, permanent=False)`、`list_conclusion_trash()`、`restore_conclusion(name)`、`purge_conclusion(name)`；同名恢复冲突时改名 `-恢复`。
- HTTP：`GET /api/trash` → `{rooms:[...], conclusions:[...]}`；`POST /api/trash/rooms/{trash_id}/restore`；`DELETE /api/trash/rooms/{trash_id}`；`DELETE /api/conclusions/{name}?permanent=`；`POST /api/trash/conclusions/{name}/restore`；`DELETE /api/trash/conclusions/{name}`。

- [ ] Step 1：写失败测试（覆盖 Spec 与 Review Focus 1–5、路径越界、只列当前工作区、结论删除/恢复/重名、彻底删除）。
- [ ] Step 2：运行确认失败。
- [ ] Step 3：实现。
- [ ] Step 4：全量测试通过；`pgrep -l -f studio/watchdog.py` 无输出；`~/.ai-studio` 未被测试写入。
- [ ] Step 5：Commit `feat: 回收站（讨论室与结论的恢复、彻底删除），删除讨论室时备份工作室消息`。

### Task 2: 前端（回收站页面 + 结论删除）

**Files:** `web/index.html`、`web/app.js`、`web/style.css`。

- [ ] 左栏新增「回收站」：两段列表（已删除的讨论室 / 已删除的结论），每条显示要点与「恢复」「彻底删除」（彻底删除需二次确认）；恢复后刷新讨论室列表并给出结果（含冲突/错误逐项显示）。
- [ ] 结论页每条「删除」：确认框 + 「永久删除（不可恢复）」勾选。
- [ ] 语义类名：`.trash-view`、`.trash-item`、`.trash-actions`。
- [ ] `node --check web/*.js`；Commit `feat: 回收站页面与结论删除`。

### Task 3: 文档

- [ ] `docs/api.md` 补回收站接口；AGENTS.md 进度记录追加一行。
