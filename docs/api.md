# 前后端接口（第一期）

前端只通过以下接口与后端交互，替换 UI 时只需遵守本文档。
后端地址默认 `http://127.0.0.1:8765`，静态前端（`web/`）挂在 `/`。
出错时返回 HTTP 错误码与 `{detail: "中文说明"}`：讨论室 / AI / 记忆 / 结论不存在为 404，设置值不合法为 422。

## REST

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | `{workspace, processes:[{pid,label,started}], settings, agents:[{id,name}]}` |
| GET / POST | `/api/rooms` | 列出 / 新建（body `{name}`，空名为「新讨论室」）讨论室；讨论室对象 `{id,name,created}` |
| GET | `/api/rooms/{id}/messages?after=0` | 消息列表（`after` 为消息 id，只返回其后的） |
| POST | `/api/rooms/{id}/messages` | body `{text}`，202 立即返回 `{accepted:true}`，过程走 WebSocket |
| POST | `/api/rooms/{id}/stop` | 停止当前回复 / 讨论 |
| GET | `/api/rooms/{id}/agents` | `[{id,name,model,effort,running,busy}]`（model/effort 为 null 表示默认） |
| PUT | `/api/rooms/{id}/agents/{agent}` | body `{model, effort}` 切换模型（下一条消息起生效），返回该 AI 的新信息 |
| GET | `/api/rooms/{id}/models/{agent}` | `{models:[{id,name,efforts}], cached, error?}`；会按需启动该 AI（最长等 120 秒），失败时返回上次缓存且 `cached:true` |
| GET / PUT | `/api/settings` | 读取 / 局部更新设置（只认已知键，返回完整设置） |
| POST | `/api/stop-all` | 结束全部 AI 进程，返回 `{ok, processes}` |
| GET | `/api/memory` | `{claude:[...], codex:[...], antigravity:[...]}` |
| GET | `/api/memory/trash` | 回收区（30 天后自动清理） |
| PUT / DELETE | `/api/memory/{agent}/{id}` | 修改（body `{content}`）/ 移入回收区 |
| POST | `/api/memory/{agent}/{id}/restore` | 从回收区恢复 |
| GET | `/api/conclusions` | `[{name,title,mtime}]`，新的在前 |
| GET | `/api/conclusions/{name}` | `{name, content}`（Markdown） |

设置字段：`summarizer`（`claude`/`codex`/`antigravity`）、`discussion_rounds`、`max_ai_hops`、`turn_timeout_sec`、`idle_close_min`（正整数）、`random_mode`（`multi` 随机 1–3 位 / `single` 只随机 1 位）、`web_search`（布尔）、`default_models` / `default_efforts`（`{agent: 字符串或 null}`）。

消息对象：`{id, room_id, author, kind, content, created}`
- `author`：`user` / `claude` / `codex` / `antigravity` / `system`
- `kind`：`chat`（对话）、`system`（提示：随机抽签、错误、暂停等）、`round`（讨论轮次分隔）、`memory`（content 为 JSON：`{action, agent, id, content}`，action 为 `add`/`update`/`delete`）

记忆对象：`{id, agent, type, room, created, updated, content}`，`type` 为 `user`/`feedback`/`project`/`reference`，时间为 Unix 秒。

## WebSocket `/ws/rooms/{id}`

连上即开始收该讨论室的实时事件（建议先连 WebSocket 再拉历史消息，按消息 `id` 去重）。服务端推送 JSON：
- `{type:"message", message}`：新消息已落库
- `{type:"turn_start", agent}` / `{type:"turn_end", agent}`
- `{type:"delta", agent, text}`：流式文本片段（回合结束后以 `message` 事件给出完整、去掉记忆标记的内容）
- `{type:"tool", agent, text}`：AI 正在使用的只读工具
