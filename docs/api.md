# 前后端接口（第一期）

前端只通过以下接口与后端交互，替换 UI 时只需遵守本文档。
后端地址默认 `http://127.0.0.1:8765`，静态前端（`web/`）挂在 `/`。
出错时返回 HTTP 错误码与 `{detail: "中文说明"}`：讨论室 / AI / 记忆 / 结论 / 回收项不存在为 404，删除讨论室时身份对不上、改动类请求带的 `workspace` 与当前工作区不符、回收项正在处理为 409，回收项清单或消息备份损坏为 422，回收站操作中读写文件失败为 500（detail 为「文件操作失败：…」），参数不合法为 422（设置值、`model`/`effort` 不是字符串或 null、记忆内容为空），消息超过 20000 字为 413。

## 本机访问限制

服务只给本机网页用，以下请求一律拒绝：
- `Host` 不是 `127.0.0.1` / `localhost`（端口不限）：HTTP 400，WebSocket 以 1008 关闭；
- 带 `Origin` 且不等于 `http://<请求的 Host>`：非 GET 请求 403，WebSocket 以 1008 关闭；
- POST / PUT / PATCH / DELETE 没有请求头 `X-Studio: 1`：403。前端所有请求都要带上这个头。

## REST

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | `{workspace, processes:[{pid,label,started}], settings, agents:[{id,name}]}` |
| GET / POST | `/api/rooms` | 列出 / 新建（body `{name, native_memory?:{enabled, item_ids?}}`，空名为「新讨论室」）讨论室；讨论室对象 `{id,name,created,native_memory}`。讨论室与消息的 id 永不复用（删掉的 id 不会再分配） |
| GET | `/api/native-memory` | 只读扫描三家 CLI 原生记忆目录（Claude 本项目 `~/.claude/projects/<编码>/memory/`、Codex `~/.codex/memories/`、Antigravity `~/.gemini/antigravity/knowledge/`），返回 `{items, counts, read_only:true}`；绝不写入原生目录，不触碰项目 `AGENTS.md` / `CLAUDE.md` |
| GET / PUT | `/api/rooms/{id}/native-memory` | 读取或更新**当前讨论室**的原生记忆只读导入开关与勾选列表（PUT body `{enabled, item_ids, workspace?}`）；仅影响该讨论室上下文注入，绝不写回原生记忆目录 |
| GET | `/api/rooms/{id}/delete-preview?name=&created=&workspace=&permanent=false` | 删除前的确认信息，不做任何改动，格式同下面的删除结果（`deleted:false`，`trash` 为回收站的大致路径，实际文件夹名按删除时的时间生成） |
| DELETE | `/api/rooms/{id}?name=&created=&workspace=&permanent=false` | 删除讨论室，见下方「删除讨论室」 |
| PATCH | `/api/rooms/{id}` | body `{name}` 重命名讨论室（空名 422）；名为「新讨论室」的房间会在第一条非命令用户消息后自动按内容命名，并推送 `room_renamed` |
| GET | `/api/rooms/{id}/export` | 把讨论室完整导出为 Markdown 附件（对话、AI 间传话、模式切换、轮次与系统提示） |
| GET | `/api/search?q=&room_id=&limit=50` | 在全部（或指定）讨论室的对话 / 传话 / 模式卡片中做大小写不敏感子串搜索，返回 `{query, results:[{id, room_id, room_name, author, kind, created, snippet}]}`，新的在前 |
| GET | `/api/rooms/{id}/messages?after=0&before=0&limit=1000` | 消息列表；支持 `after` 增量补拉、`before`+`limit` 向上分页、`limit<1000` 首屏拉最新 N 条（按 id 升序返回），含进行中回复的执行活动快照 |
| GET | `/api/workspace/image?workspace=…&path=…` | 同源页面内预览当前工作区的图片，支持相对路径及工作区内绝对路径 |
| POST | `/api/rooms/{id}/messages` | body `{text}`，202 立即返回 `{accepted:true}`，过程走 WebSocket |
| POST | `/api/rooms/{id}/stop` | 停止当前回复 / 讨论 |
| GET | `/api/rooms/{id}/status` | `{mode, discussion, coding, busy:[agent]}`：`mode` 为 `chat` / `discussion` / `coding:<serial|leader|parallel>`；是否正在结构化讨论（讨论中发送的消息作为插话并入下一轮）、协作写代码、正在回复的 AI |
| GET | `/api/rooms/{id}/agents` | `[{id,name,model,effort,running,busy,usage}]`（`model`/`effort` 为 null 表示默认；`usage` 为归一化上下文窗口与 token 用量 `{used,limit,pct,remaining,level,input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,total_tokens,turns,source,updated}`） |
| POST | `/api/rooms/{id}/reset` | 可选 body `{agents?:[agent]}`；重置指定或全部 AI 的会话 ID 与上下文窗口计量（保留讨论室历史消息），返回 `{ok:true, agents:[...]}` |
| GET | `/api/commands` | `{builtin:[...], skills:[...]}`：返回全部内置 `/` 命令（含中英文别名与分类）以及当前工作区和全局动态发现的 Skill 快捷命令 |
| GET | `/api/extensions` | 发现并汇总项目级（`editable:true`）与全局级（`editable:false`，只读）Skill / Plugin / MCP，返回 `{workspace, skills, plugins, mcps, counts}`（MCP 敏感环境变量/请求头自动脱敏） |
| GET | `/api/extensions/detail?kind=&scope=&provider=&name=` | 读取单个 Skill / Plugin / MCP 详情与原文（MCP 敏感值脱敏） |
| PUT / DELETE | `/api/extensions/skills/{name}` | 仅限 `scope="project"`；在当前工作区 `.agents/skills` / `.claude/skills` / `.codex/skills` / `.gemini/skills` 内新增、编辑或删除项目 Skill（传 `scope="global"` 或符号链接越界一律返回 403） |
| PUT / DELETE | `/api/extensions/plugins/{name}` | 仅限 `scope="project"`；在当前工作区 `.claude/plugins` / `.codex/plugins` / `.gemini/plugins` 内新增、编辑或删除项目 Plugin 清单（全局一律 403） |
| PUT / DELETE | `/api/extensions/mcps/{name}` | 仅限 `scope="project"`；在当前工作区根目录 `.mcp.json` 中新增、编辑或删除项目 MCP（全局一律 403；二次编辑保持脱敏占位符 `••••` 时保留原密钥） |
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
| DELETE | `/api/conclusions/{name}?workspace=&permanent=false` | 删除结论，见下方「回收站」 |
| GET | `/api/trash` | `{rooms:[...], conclusions:[...]}`：当前工作区的回收站，见下方「回收站」 |
| POST | `/api/trash/rooms/{trash_id}/restore?workspace=` | 恢复讨论室回收项 |
| DELETE | `/api/trash/rooms/{trash_id}?workspace=` | 彻底删除讨论室回收项 |
| POST | `/api/trash/conclusions/{name}/restore?workspace=` | 恢复结论 |
| DELETE | `/api/trash/conclusions/{name}?workspace=` | 彻底删除回收站里的结论，返回 `{ok:true}` |
| GET | `/api/workspaces` | `{current, recent:[路径]}`：当前工作区与最近工作区（最新在前，最多 8 个，已不存在的文件夹不列出） |
| POST | `/api/workspace` | body `{path}` 切换工作区，返回 `{current, recent}`。路径不存在 / 不是文件夹 / 打不开为 422，当前工作区不受影响；与当前相同则直接返回。切换会取消旧工作区的所有回复、结束它的全部 AI 进程；多个切换请求排队执行 |
| POST | `/api/workspace/pick` | 弹出系统「选择文件夹」对话框，返回 `{path}`（用户取消为 `null`）；只返回路径，不切换。同一时间只能开一个，已有对话框打开时为 409 |
| GET | `/api/coding/git` | `{is_git, root, branch, head, dirty, error}`：检测当前工作区是否具备并行 git worktree 条件 |
| GET | `/api/workspace/summary` | `{workspace, name, parent, git, changes:{files,added,deleted,top_files}, conclusions:[...], extensions:{...}, rules:{files,over_limit,warn_files,backups,threshold_kb}}`：右侧工作区 Inspector 面板的一次性轻量汇总 |
| GET | `/api/workspace/rules` | 体检工作区自动加载规则文件（`AGENTS.md` / `CLAUDE.md` / `GEMINI.md`）体积与截断风险，返回 `{files, over_limit, warn_files, backups, threshold_kb, auto_split_rules}` |
| POST | `/api/workspace/rules/split` | 可选 body `{rel_path?, force?, workspace?}`；触发超 20KB 规则文件无损三层拆分（自动备份到 `.studio/backups/`） |
| POST | `/api/workspace/rules/restore` | body `{backup_id, workspace?}`；从 `.studio/backups/` 一键无损还原拆分前的原规则文件 |
| GET | `/api/workspace/diff` | `{is_git, branch, head, error, has_changes, files, diff_stat, diff_text}`：返回当前工作区实时未提交改动的按文件列表与 Unified Diff 原文（供终端风格可折叠查看） |
| GET | `/api/coding/tasks?room_id=` | 列出协作写代码任务（按时间倒序，含候选分支摘要） |
| GET | `/api/coding/tasks/{task_id}` | 协作写代码任务详情（含各候选分支的改动文件清单、`diff_stat`、`diff_text`、主仓库基线 `repo_branch`/`repo_head`/`repo_dirty` 及待合并分支的 `merge_preview` 只读冲突预检） |
| POST | `/api/coding/tasks` | body `{room_id, mode:"serial"\|"leader"\|"parallel", prompt, agents?, roles?, agent_prompts?:{agent:string}, permissions?:{agent:"read-only"\|"edit"\|"full"}, leader?, isolated?:bool, rounds?, workspace}`，202 立即返回任务对象并异步执行。`serial` / `leader` 在干净 Git 仓库默认走单任务隔离 Worktree（`isolated=false` 可切换为直写主工作区）；`parallel` 无需角色，通过 `agent_prompts` 为各 AI 分配独立 Worktree 任务（`prompt` 可留空） |
| POST | `/api/coding/tasks/{task_id}/candidates/{agent}/merge?workspace=` | 可选 body `{expected_branch?, expected_base_head?, expected_candidate_sha?}`；先强校验审阅版本并用 `git merge-tree` 只读预检冲突，再经 `merging` 状态安全合并到当前分支并清理 worktree（版本过期、主工作区脏或冲突均返回 409 且不改动主工作区） |
| POST | `/api/coding/tasks/{task_id}/candidates/{agent}/discard?workspace=` | 放弃并清理指定 AI 的并行 worktree 与临时分支 |
| POST | `/api/coding/tasks/{task_id}/cleanup?workspace=` | 清理任务下全部尚未合并的 worktree 与临时分支 |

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

`permanent=false`（默认，可恢复）：先把工作室自己的消息与各 AI 会话状态备份到 `~/.ai-studio/trash/<YYYYmmdd-HHMMSS>-<工作区名>-<讨论室id>/messages.json`（`{room, messages, agent_state}`，写不进去则整个删除不做），Claude / Antigravity 的记录移到同一文件夹的 `<agent>/` 下（保留相对该 AI 记录根目录的子路径，Claude 为 `<项目目录>/<会话ID>.jsonl`），并写 `manifest.json`（每项的原路径 `from` 与现路径 `to`、Codex 状态、各 AI 会话 ID `sessions`、移入回收区的记忆）。在「回收站」里恢复，见下方。
`permanent=true`：记录直接删除，Codex 用 `thread/delete`，记忆不进回收区，不建回收站文件夹和清单；无法恢复。

返回（预览同格式）：
```
{deleted, permanent, messages, memories, kept_memories, ambiguous_memories, trash: 路径或 null, conclusions: [文件名],
 agents: {claude|codex|antigravity: {status, detail}}}
```
`status`：`none`（该 AI 在此讨论室没有会话）、`moved`（已移入回收站，detail 为新路径）、`archived`（Codex 已归档）、`deleted`（已彻底删除）、`missing`（找不到记录）、`error`（ID 不合法或操作失败，detail 为原因；不影响其余步骤）；预览里另有 `exists`（找到了，detail 为路径列表）。

## 回收站

回收站只列当前工作区的项目，不自动清空（记忆回收区仍是 30 天）。所有改动类接口都要带 `workspace`（`/api/state` 返回的当前工作区路径），缺失或不符为 409，不做任何改动。

`GET /api/trash` 返回：
```
{rooms: [{id, room_name, room_id, deleted_at, messages, messages_backed_up, agents: {claude|codex|antigravity: 删除时的 status},
          memories, conclusions: [文件名], restored_room: 上次恢复了一半时已重建的讨论室 id 或 null,
          incomplete: 删除中途中断（崩溃 / 被强杀）留下的回收项}],
 conclusions: [{name, title, mtime, room_id, deleted_at}]}
```
- 讨论室回收项的 `id` 就是 `~/.ai-studio/trash/` 下的文件夹名（`trash_id`），最近删除的在前；清单损坏（含字段类型不对）或属于别的工作区的不列出。删除讨论室时先写一份临时清单、每搬一个文件更新一次，中途中断也能在这里看到并恢复已搬走的部分（`incomplete:true`；此时原讨论室可能还在，恢复出的会按重名规则加「（恢复）」）。`messages` 是删除时的消息条数；`messages_backed_up:false` 表示旧版本删除的、没有工作室消息备份。
- 结论回收项在 `.studio/conclusions/.trash/`，`deleted_at` 为移入时间。

`POST /api/trash/rooms/{trash_id}/restore` 依次：
1. 把清单 `moved` 里每项从 `to` 搬回 `from`：只认删除时按原样产生的条目：`to` 严格在 `<回收项>/<agent>/` 下，且相对它的子路径与 `from` 相对该 AI（Claude / Antigravity）记录根目录的子路径相同（Claude 为 `<项目目录>/<名>`，Antigravity 为 `conversations|brain|annotations|implicit/<名>`），名字是该 AI 的会话 ID（或 `<会话ID>.<扩展名>`）；其余记为错误不处理；原位置已有同名文件（如又用 CLI 开了同 ID 会话）不覆盖，记为冲突，其余照常；
2. Codex 删除时已归档的会话调用 `thread/unarchive`；旧清单里没有 Codex 会话 ID 的，`notes` 里提示恢复后 Codex 会开始新的对话；
3. 按 `messages.json` 重建讨论室（新 id；消息、会话 ID、模型设置原样写回，可接着聊）；与现有讨论室重名时名字后加「（恢复）」。旧回收项没有 `messages.json`：建一个同名的空讨论室，会话 ID 从记录文件名推出，结果 `notes` 里写明「工作室消息未备份」；
4. 该讨论室当时移入记忆回收区的记忆若还在则一并恢复（改记到新讨论室名下）。

全部成功才删除回收项文件夹；有冲突、错误或 Codex 失败时保留回收项（清单里记下已完成的步骤），可再次恢复重试，不会重复建讨论室、重复插入消息。
返回：
```
{room: 讨论室对象或 null, files: {restored: [原路径], conflicts: [{agent, path, detail}], errors: [{agent, path, detail}]},
 codex: {status: unarchived|none|error, detail}, messages: 写回的消息数, messages_backed_up,
 memories_restored, memories_missing, trash_kept: 回收项是否保留, notes: [中文提示]}
```
回收项不存在、名字不合法或不属于当前工作区为 404，清单 / 消息备份损坏为 422，同一回收项正在恢复或删除为 409（同时开着的多个工作室之间也互斥：回收站根目录下有 `.<trash_id>.lock` 文件锁）。备份里还在回复中的空消息写回为系统提示「（回复中断）」。

`DELETE /api/trash/rooms/{trash_id}`：彻底删除，删掉整个回收项文件夹，Codex 会话调用 `thread/delete`（已恢复过的讨论室的 Codex 会话不删；会话目前未归档——如已在 Codex 里取消归档或删除时归档失败——或本工作区还有讨论室在用这个会话 ID 时也不删，`codex.status` 为 `none`、`detail` 写明原因）；Codex 失败不影响删文件。返回 `{purged:true, codex:{status: deleted|none|error, detail}}`。记忆回收区里的记忆不受影响（30 天后自动清理）。

结论：
- `DELETE /api/conclusions/{name}?workspace=&permanent=false`：默认移入 `.studio/conclusions/.trash/`（回收站里已有同名时存为 `<名>-2.md` 等），`permanent=true` 直接删除。返回 `{name, permanent}`。
- `POST /api/trash/conclusions/{name}/restore`：搬回结论文件夹，同名已存在时改名 `<名>-恢复.md`（不覆盖），返回 `{name: 恢复后的文件名, renamed}`。
- `DELETE /api/trash/conclusions/{name}`：彻底删除，返回 `{ok:true}`。
- 名字只认结论文件夹（或其 `.trash/`）下直接的 `.md` 文件，不存在或不合法为 404。

设置字段：`summarizer`（`claude`/`codex`/`antigravity`）、`discussion_rounds`、`max_ai_hops`、`turn_timeout_sec`、`idle_close_min`（正整数）、`random_mode`（`multi` 随机 1–3 位 / `single` 只随机 1 位）、`permission_mode`（`read-only` 只读 / `edit` 修改 / `full` 完全权限，默认 `read-only`）、`web_search`（布尔，只对 Claude / Codex 生效，Antigravity 没有联网开关）、`default_models` / `default_efforts`（`{agent: 字符串或 null}`，整体替换）。
设置改动对已在运行的 AI 也生效：联网开关、权限级别、默认模型 / 强度在该 AI 下一次回复前应用（需要时按会话 ID 重启进程，上下文保留）。讨论室里单独选的模型优先于默认。

消息对象：`{id, room_id, author, kind, content, created, status, meta}`
- `author`：`user` / `claude` / `codex` / `antigravity` / `system`
- `kind`：`chat`（对话）、`system`（提示：随机抽签、错误、暂停等）、`round`（讨论轮次分隔）、`bus`（AI 间 `triad_bus` 飞递卡片，`meta.flight`）、`mode`（AI 在自由对话中自主切换协作模式的卡片，content 为议题/任务，`meta.mode = {kind: discussion|coding, coding_mode?, origin, agents, rounds, reason, status, task_id?, conclusion?}`，`status` 随讨论或写代码任务推进原位更新）、`memory`（content 为 JSON：`{action, agent, id, content}`，action 为 `add`/`update`/`delete`；`update` 另带 `old`（修改前的内容），用于撤销）
- `status` 为 `streaming` 或 `done`。完成后可在 `meta` 读取 `error`、`memory` 和 `activity`。活动按顺序保存，每项含 `kind`、`text`。`kind` 包含回复阶段（`phase`）、CLI 状态（`status`）、工具（`tool`）、CLI 提供的摘要（`summary`）和公开进度说明（`commentary`）。工具可附带 `tool_id`、`action`、`state`、`detail` 和递增的 `revision`。历史消息与实时快照使用同一结构。

记忆对象：`{id, agent, type, room, room_id?, created, updated, content}`（`room_id` 为产生它的讨论室，旧记忆没有），`type` 为 `user`/`feedback`/`project`/`reference`，时间为 Unix 秒。

## WebSocket `/ws/rooms/{id}`

连上即开始收该讨论室的实时事件（建议先连 WebSocket 再拉历史消息，按消息 `id` 去重）。服务端推送 JSON：
- `{type:"message", message}`：新消息已落库
- `{type:"message_update", message}`：回复结束，按相同 id 替换预留行，正文已去掉记忆标记
- `{type:"turn_start", agent, message_id}` / `{type:"turn_end", agent}`
- `{type:"delta", agent, message_id, text}`：正文流式片段
- `{type:"tool", agent, message_id, text}`：AI 使用的工具
- `{type:"activity", agent, message_id, index, kind, text, …}`：执行活动单项快照。按回复 id 和活动序号合并。工具项有 `revision` 时优先保留较新版本，其余项的 `text` 包含截至当前的累计文本。
- `{type:"resync"}`：服务端丢掉了积压事件。客户端从最近一条消息或最早的流式回复前补拉，按 id 合并正文和活动快照，并重新拉取 AI 状态（`/agents`、`/status`）。

- `{type:"room_renamed", room_id, name}`：讨论室被重命名（手动或首条消息自动命名）。
- `{type:"room_deleted", room_id}`：该讨论室已被删除，前端应离开它并刷新讨论室列表。
- `{type:"mode", mode, origin, message_id}`：某位 AI 通过 `triad_bus.start_discussion` / `start_coding` 把自由对话切换为结构化讨论或协作写代码；新模式在当前回合结束后自动开始。
- `{type:"coding_update", task}`：协作写代码任务状态或候选 worktree 分支发生变化，前端同步刷新侧栏徽章、右侧卡片与代码协作页。
- `{type:"usage", agent, usage}`：该 AI 在本轮回复完成或会话重置后的最新上下文窗口与 Token 计量（前端实时更新侧栏光学条与输入栏液位瓶）。
- `{type:"workspace_changed", workspace}`：工作区已切换，服务端随后以关闭码 1012 断开。

断线时客户端应每秒重连一次，连上后做与 `resync` 相同的补拉。
切换工作区后（`POST /api/workspace` 返回或收到 `workspace_changed`），讨论室、消息、记忆、结论、设置都属于新工作区：前端应整体重新加载（`/api/state`、`/api/rooms` 等），旧讨论室 id 不再有效，WebSocket 要重连到新工作区的讨论室。

## `triad_bus` MCP（studio 域）

工作室为讨论室内每位 AI 用 CLI 自身参数临时挂载（Claude `--mcp-config --strict-mcp-config`、Codex `-c mcp_servers.*` 并仅对该临时服务器免审批、Antigravity ACP `mcpServers` 且命名为 `triad_room` 以避开用户全局注册的桌面域 `triad_bus`），不改动用户的全局 CLI 配置。工具：
- `list_peers` / `send_message` / `read_message` / `read_conclusion`：同伴状态、精简派活传话、按需回看消息与结论。
- `start_discussion {question, agents?, rounds?, reason?}`：把自由对话切换为结构化讨论（可选参与者子集，至少 2 位）。
- `start_coding {task, mode?: serial|leader|parallel, agents?, leader?, agent_tasks?, rounds?, reason?}`：切换为协作写代码。
已在讨论或写代码中时切换会被拒绝。主理 AI（设置里的默认 AI）的开场说明会提示它在自由对话中自行判断何时委派或切换模式。
