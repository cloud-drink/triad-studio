# 前后端接口（第一期）

前端只通过以下接口与后端交互，替换 UI 时只需遵守本文档。
后端地址默认 `http://127.0.0.1:8765`，静态前端（`web/`）挂在 `/`。
出错时返回 HTTP 错误码与 `{detail: "中文说明"}`：讨论室 / AI / 记忆 / 结论不存在为 404，删除讨论室时身份对不上为 409，参数不合法为 422（设置值、`model`/`effort` 不是字符串或 null、记忆内容为空），消息超过 20000 字为 413。

## 本机访问限制

服务只给本机网页用，以下请求一律拒绝：
- `Host` 不是 `127.0.0.1` / `localhost`（端口不限）：HTTP 400，WebSocket 以 1008 关闭；
- 带 `Origin` 且不等于 `http://<请求的 Host>`：非 GET 请求 403，WebSocket 以 1008 关闭；
- POST / PUT / PATCH / DELETE 没有请求头 `X-Studio: 1`：403。前端所有请求都要带上这个头。

## REST

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | `{workspace, processes:[{pid,label,started}], settings, agents:[{id,name}]}` |
| GET / POST | `/api/rooms` | 列出 / 新建（body `{name}`，空名为「新讨论室」）讨论室；讨论室对象 `{id,name,created}`。讨论室与消息的 id 永不复用（删掉的 id 不会再分配） |
| GET | `/api/rooms/{id}/delete-preview?name=&created=&workspace=&permanent=false` | 删除前的确认信息，不做任何改动，格式同下面的删除结果（`deleted:false`，`trash` 为回收站的大致路径，实际文件夹名按删除时的时间生成） |
| DELETE | `/api/rooms/{id}?name=&created=&workspace=&permanent=false` | 删除讨论室，见下方「删除讨论室」 |
| GET | `/api/rooms/{id}/messages?after=0` | 消息列表（`after` 为消息 id，只返回其后的） |
| POST | `/api/rooms/{id}/messages` | body `{text}`，202 立即返回 `{accepted:true}`，过程走 WebSocket |
| POST | `/api/rooms/{id}/stop` | 停止当前回复 / 讨论 |
| GET | `/api/rooms/{id}/status` | `{discussion, busy:[agent]}`：是否正在结构化讨论（讨论中发送的消息作为插话并入下一轮）、正在回复的 AI |
| GET | `/api/rooms/{id}/agents` | `[{id,name,model,effort,running,busy}]`（model/effort 为 null 表示默认） |
| PUT | `/api/rooms/{id}/agents/{agent}` | body `{model, effort}`（字符串或 null，null = 用设置里的默认）切换模型（下一条消息起生效），返回该 AI 的新信息 |
| GET | `/api/rooms/{id}/models/{agent}` | `{models:[{id,name,efforts}], cached, error?}`；会按需启动该 AI（最长等 120 秒），失败时返回上次缓存且 `cached:true` |
| GET / PUT | `/api/settings` | 读取 / 局部更新设置（只认已知键，返回完整设置） |
| POST | `/api/stop-all` | 结束全部 AI 进程，返回 `{ok, processes}` |
| GET | `/api/memory` | `{claude:[...], codex:[...], antigravity:[...]}` |
| GET | `/api/memory/trash` | 回收区（30 天后自动清理） |
| PUT / DELETE | `/api/memory/{agent}/{id}` | 修改（body `{content}`）/ 移入回收区 |
| POST | `/api/memory/{agent}/{id}/restore` | 从回收区恢复 |
| GET | `/api/conclusions` | `[{name,title,mtime,room_id}]`，新的在前；`room_id` 为产生该结论的讨论室（旧文件为 null） |
| GET | `/api/conclusions/{name}` | `{name, content, room_id}`（`content` 为 Markdown，已去掉首行的 `<!-- studio:room_id=N -->` 元信息） |
| GET | `/api/workspaces` | `{current, recent:[路径]}`：当前工作区与最近工作区（最新在前，最多 8 个，已不存在的文件夹不列出） |
| POST | `/api/workspace` | body `{path}` 切换工作区，返回 `{current, recent}`。路径不存在 / 不是文件夹 / 打不开为 422，当前工作区不受影响；与当前相同则直接返回。切换会取消旧工作区的所有回复、结束它的全部 AI 进程；多个切换请求排队执行 |
| POST | `/api/workspace/pick` | 弹出系统「选择文件夹」对话框，返回 `{path}`（用户取消为 `null`）；只返回路径，不切换。同一时间只能开一个，已有对话框打开时为 409 |

## 删除讨论室

`DELETE /api/rooms/{id}`（同样要带 `X-Studio: 1`；讨论室不存在或正在被删除为 404）。
预览和删除都必须带上前端以为的讨论室身份：`name`（讨论室名）、`created`（讨论室对象里的创建时间）、`workspace`（`/api/state` 返回的当前工作区路径）；缺任何一个或与服务端不一致（如工作区已切换、讨论室已不是原来那个）一律 409 `{detail}`，不做任何改动。

依次：
1. 停止该讨论室的回复与讨论（排队和进行中的都取消），关闭它的三个 AI 进程；
2. 清理三家 AI 自己保存的、该讨论室会话的聊天记录（只认数据库里记下的、或该讨论室正在运行的 AI 进程的会话 ID，ID 不合法则不处理并报 `error`；只动文件名与会话 ID 完全一致的条目）：
   - Claude：`<CLAUDE_CONFIG_DIR 或 ~/.claude>/projects/<工作区绝对路径，非 ASCII 字母数字都换成 ->/<会话ID>.jsonl` 及同名文件夹；
   - Codex：用一个临时的 `codex app-server`（关 MCP、关联网，不发提示词）调用 `thread/archive`（彻底删除时 `thread/delete`）；
   - Antigravity：`~/.gemini/antigravity-cli/{conversations,brain,annotations,implicit}/` 下的 `<会话ID>`、`<会话ID>.*`；
   - 会话 ID 数据库里还没存（如 AI 第一轮回复还没结束就删除）时，用正在运行的进程的会话 ID；
   - 只处理上面这些对话记录文件，各 CLI 自己的索引 / 输入历史（如 `~/.claude/history.jsonl`、`~/.codex/history.jsonl`）不修改；
3. 该讨论室的记忆（记忆带 `room_id` 的按它认；旧记忆没有 `room_id`，只在这个名字只有一个讨论室在用时才按名字认，否则不动并计入 `ambiguous_memories`）：只删 `project` / `reference` 类，默认移入记忆回收区；`user` / `feedback` 类是跨讨论室的偏好，两种删除方式都保留（计入 `kept_memories`）；
4. 删除该讨论室的消息、AI 会话状态和讨论室本身。结论文件（`.studio/conclusions/`）保留，只在结果里列出；
5. 向该讨论室的 WebSocket 推送 `{type:"room_deleted", room_id}`。

`permanent=false`（默认，可恢复）：Claude / Antigravity 的记录移到 `~/.ai-studio/trash/<YYYYmmdd-HHMMSS>-<工作区名>-<讨论室id>/<agent>/`（保留相对该 AI 记录根目录的子路径，Claude 为 `<项目目录>/<会话ID>.jsonl`），并写 `manifest.json`（每项的原路径 `from` 与现路径 `to`、Codex 状态、移入回收区的记忆）；恢复时把文件移回原处，Codex 会话在 Codex 里取消归档，记忆在记忆回收区恢复（30 天内）。
`permanent=true`：记录直接删除，Codex 用 `thread/delete`，记忆不进回收区，不建回收站文件夹和清单；无法恢复。

返回（预览同格式）：
```
{deleted, permanent, messages, memories, kept_memories, ambiguous_memories, trash: 路径或 null, conclusions: [文件名],
 agents: {claude|codex|antigravity: {status, detail}}}
```
`status`：`none`（该 AI 在此讨论室没有会话）、`moved`（已移入回收站，detail 为新路径）、`archived`（Codex 已归档）、`deleted`（已彻底删除）、`missing`（找不到记录）、`error`（ID 不合法或操作失败，detail 为原因；不影响其余步骤）；预览里另有 `exists`（找到了，detail 为路径列表）。

设置字段：`summarizer`（`claude`/`codex`/`antigravity`）、`discussion_rounds`、`max_ai_hops`、`turn_timeout_sec`、`idle_close_min`（正整数）、`random_mode`（`multi` 随机 1–3 位 / `single` 只随机 1 位）、`web_search`（布尔，只对 Claude / Codex 生效，Antigravity 没有联网开关）、`default_models` / `default_efforts`（`{agent: 字符串或 null}`，整体替换）。
设置改动对已在运行的 AI 也生效：联网开关、默认模型 / 强度在该 AI 下一次回复前应用（需要时按会话 ID 重启进程，上下文保留）。讨论室里单独选的模型优先于默认。

消息对象：`{id, room_id, author, kind, content, created}`
- `author`：`user` / `claude` / `codex` / `antigravity` / `system`
- `kind`：`chat`（对话）、`system`（提示：随机抽签、错误、暂停等）、`round`（讨论轮次分隔）、`memory`（content 为 JSON：`{action, agent, id, content}`，action 为 `add`/`update`/`delete`；`update` 另带 `old`（修改前的内容），用于撤销）

记忆对象：`{id, agent, type, room, room_id?, created, updated, content}`（`room_id` 为产生它的讨论室，旧记忆没有），`type` 为 `user`/`feedback`/`project`/`reference`，时间为 Unix 秒。

## WebSocket `/ws/rooms/{id}`

连上即开始收该讨论室的实时事件（建议先连 WebSocket 再拉历史消息，按消息 `id` 去重）。服务端推送 JSON：
- `{type:"message", message}`：新消息已落库
- `{type:"turn_start", agent}` / `{type:"turn_end", agent}`
- `{type:"delta", agent, text}`：流式文本片段（回合结束后以 `message` 事件给出完整、去掉记忆标记的内容）
- `{type:"tool", agent, text}`：AI 正在使用的只读工具
- `{type:"resync"}`：客户端处理太慢，服务端丢掉了积压的事件。客户端应清掉正在输出的气泡，用 `GET /api/rooms/{id}/messages?after=<已收到的最大消息 id>` 补拉消息（按 id 去重），并重新拉取 AI 状态（`/agents`、`/status`），之后照常接收新事件。

- `{type:"room_deleted", room_id}`：该讨论室已被删除，前端应离开它并刷新讨论室列表。
- `{type:"workspace_changed", workspace}`：工作区已切换，服务端随后以关闭码 1012 断开。

断线时客户端应每秒重连一次，连上后做与 `resync` 相同的补拉。
切换工作区后（`POST /api/workspace` 返回或收到 `workspace_changed`），讨论室、消息、记忆、结论、设置都属于新工作区：前端应整体重新加载（`/api/state`、`/api/rooms` 等），旧讨论室 id 不再有效，WebSocket 要重连到新工作区的讨论室。
