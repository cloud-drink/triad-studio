# 三家 AI CLI 协议笔记

本文记录工作室（`studio/`）与 Claude / Codex / Antigravity 三个 CLI 的实际通信方式，以代码为准：`studio/adapters/{base,jsonrpc,claude,codex,antigravity}.py`、`studio/procman.py`、`studio/config.py`。

## 0. 公共部分

**统一事件**（`AgentEvent`）：`delta`（正文增量）、`tool`（工具开始或后续更新，可附工具 ID、操作、状态和详情）、`status`（分析或回退阶段）、`summary`（CLI 提供的可读摘要增量）、`commentary`（公开进度说明）、`done`、`error`。一个回合以 `done` 或 `error` 结束。

**进程启动**（`ProcessManager.spawn`）
- 实际命令为 `python -I studio/watchdog.py <工作室PID> <cli> ...`，看门脚本领头，`start_new_session=True` 独立进程组；stderr 写 `logs/<label>.log`；stdout 的 StreamReader limit 为 32MB。
- 工作室退出/崩溃时看门脚本负责 TERM 整组，3 秒后 KILL 全部后代；`terminate()` 同样先 TERM 再 KILL；启动时 `cleanup_stale()` 按 `pids.json` 清上次残留。
- 子进程 cwd 为工作区。

**环境变量剥离**（`config.STRIP_ENV`，确保走用户订阅而非 API 计费）

| 类别 | 变量 |
|---|---|
| API Key / Token | `ANTHROPIC_API_KEY` `ANTHROPIC_AUTH_TOKEN` `OPENAI_API_KEY` `GEMINI_API_KEY` `GOOGLE_API_KEY` `CODEX_API_KEY` |
| 改走其他服务端 | `ANTHROPIC_BASE_URL` `OPENAI_BASE_URL` `CLAUDE_CODE_USE_BEDROCK` `CLAUDE_CODE_USE_VERTEX` |
| 嵌套会话标记 | `CLAUDECODE` `CLAUDE_CODE_ENTRYPOINT` |

**适配器公共行为**（`AgentAdapter`）
- `ensure_started()` 加锁启动；`set_model()` 默认标记 `_restart`，下一条消息前按会话 ID 重启（Codex 覆盖为不重启，Antigravity 覆盖为会话内 `set_model`）。
- `list_models()`：已有列表直接返回；否则仅在进程没跑时启动。
- 会话恢复失败：`context_reset = True`，由调用方提示用户“上下文已重置”。Claude 靠 `retry_fresh_session`（带 `--resume` 启动时进程直接退出 -> `ConnectionError` -> 去掉会话 ID 重试一次）；Codex/Antigravity 在 `start()` 内自行回退。
- `read_json_line`：忽略非 JSON 行与超长行；`JsonRpcConnection`（Codex/Antigravity 用）为每行一条 JSON-RPC 2.0：`request()`（默认超时 60s）、`notify()`、服务端通知进 `notifications` 队列、服务端请求交给 `on_request`（返回 None 则回 -32601）、进程退出时放入 `{"method":"__closed__"}` 并让所有挂起请求抛 `ConnectionError`；`drain()` 在新回合前丢弃旧通知。

## 1. Claude

**协议**：`claude -p` 的 stream-json 双向流（每行一条 JSON，非 JSON-RPC）。

**启动命令与原因**

| 参数 | 目的 |
|---|---|
| `-p --input-format stream-json --output-format stream-json --verbose --include-partial-messages` | 长连接流式；partial 才有 `text_delta` |
| `--permission-mode dontAsk` | 只读（配合白/黑名单自动放行只读、硬拒写操作，且不注入 Plan Mode 提示） |
| `--allowedTools Read,Glob,Grep[,WebSearch,WebFetch]` | 只读白名单；联网开关 `web` 决定后两项 |
| `--disallowedTools Edit,Write,NotebookEdit,Bash` | 明确禁写与命令 |
| `--setting-sources project,local` | 不加载用户级插件/钩子（省上下文）；项目规则 CLAUDE.md 照常 |
| `--strict-mcp-config` | 不加载用户/项目 MCP（其工具不受白名单约束） |
| `--model X` / `--effort X` / `--resume <sid>` | 有值才加 |

- 记忆关闭：env `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`（经 `spawn` 的 env_extra 传入）。

**握手**：写 `{"type":"control_request","request_id":"init","request":{"subtype":"initialize"}}`；读到 `type=control_response` 即完成（超时 90s），模型列表在 `response.response.models`。握手期间任何消息里的 `session_id` 都会记录（`_capture`）。

**发消息**：`{"type":"user","message":{"role":"user","content":"<text>"}}`。

**事件翻译**

| 来源消息 | 事件 |
|---|---|
| `stream_event` / `content_block_delta` / `delta.type=text_delta` -> `delta.text` | `delta` |
| `stream_event` / `content_block_start` / `content_block.type` 为 `tool_use` 或 `server_tool_use` -> `content_block.name` | `tool` |
| 完整 `assistant` 工具调用及 `tool_result`（含网页工具结果） | `tool`，按工具 ID 补充参数或完成状态 |
| `content_block_start` 的 `content_block.type` 为 `thinking` 或 `redacted_thinking` | `status`（“正在分析”） |
| `type=result`，`subtype=success` 且非 `is_error` -> `result` | `done`（带完整文本） |
| `type=result` 其他 -> `result` 或 `subtype` | `error` |

**中断**：`control_request`，`request_id="interrupt"`，`subtype="interrupt"`；仅在回合中发送并置 `_interrupted`，此后收到的 `error` 统一改写为“已中断”。

**模型列表字段**：`value`（ID）、`displayName`、`supportedEffortLevels`。

**会话**：`session_id` 来自任意消息；重启用 `--resume`；会话不存在时进程直接退出，走 `retry_fresh_session` 回退并置 `context_reset`。

## 2. Codex

**协议**：`codex app-server`，JSON-RPC 2.0 over stdio。

**启动命令**：`codex app-server -c features.memories=false -c web_search="live"|"disabled"` + 逐个关闭 MCP 的 `-c` 参数。

**只读**：`thread/start`/`thread/resume` 参数 `sandbox:"read-only"`、`approvalPolicy:"never"`；服务端若仍发含 `pproval` 的请求，一律回 `{"decision":"decline"}`。

**记忆关闭**：`-c features.memories=false`。

**MCP 关闭**（MCP 不受只读沙箱约束，必须关）
1. `codex mcp list --json` 取全部服务器（含插件带的），保留 `enabled` 的。
2. 读 `$CODEX_HOME/config.toml`（默认 `~/.codex`）；读不了则拒绝启动。
3. 用户自配的：`-c mcp_servers.<名>.enabled=false`。
4. 其余视为插件带的：对每个插件键各写 `-c plugins.<插件>.mcp_servers.<名>.enabled=false`（对不提供它的插件无害）。
5. 名称/插件键只允许 `[A-Za-z0-9_@-]`（`-c` 点分路径不支持带引号的键），否则拒绝启动。
6. 带上这些 flags 再跑一次 `codex mcp list --json` 复核，仍有启用的就拒绝启动。
- `-c mcp_servers={}` 是合并而非替换，无效，不使用。

**握手**：`initialize`（`clientInfo: ai-studio/0.1`）-> notify `initialized` -> `thread/resume`（有会话 ID 时）或 `thread/start` -> `model/list`。线程 ID 取 `result.thread.id`。

**发消息**：`turn/start`，参数 `threadId`、`input:[{"type":"text","text":...}]` 和 `summary:"auto"`，可选 `model`、`effort`（每回合都可指定，所以换模型不用重启）；返回 `result.turn.id` 即 turnId。

**事件翻译**（先用 `belongs()` 按 `threadId`/`turnId` 过滤别的回合的迟到通知）

| 通知 | 事件 |
|---|---|
| `item/agentMessage/delta` -> `params.delta` | 通常为 `delta`；明确标为 `commentary` 的消息走公开进度说明 |
| `item/started`，`item.type=reasoning` | `status`（“正在分析”） |
| `item/reasoning/summaryTextDelta` -> `params.delta` | `summary` |
| `item/started` 与 `item/completed` 的命令、文件变更、网页搜索、工具调用等 | `tool`，按项目 ID 补充命令、退出码、文件或状态 |
| `turn/completed`，`turn.status=failed` -> `turn.error.message` | `error` |
| `turn/completed`，`status=interrupted` | `error`（“已中断”） |
| `turn/completed` 其他 | `done` |
| `error`（`willRetry` 为真则忽略） -> `error.message` | `error` |
| `__closed__` | `error`（进程已退出） |

**中断**：`turn/interrupt {threadId, turnId}`（超时 10s）；若 turnId 还没拿到就先挂起 `_interrupt_pending`，拿到后立即补发。

**模型列表字段**：`model/list` 的 `data[]`：`id`、`displayName`、`supportedReasoningEfforts[].reasoningEffort`；跳过 `hidden`。

**会话与回退**：有 `session_id` 先 `thread/resume`（带同样的 cwd/sandbox/approvalPolicy/model）；抛 `JsonRpcError` 则 `thread/start` 新建并置 `context_reset`。

## 3. Antigravity

**协议**：`agy acp`，ACP（Agent Client Protocol），JSON-RPC 2.0 over stdio。命令行无其他参数。

**握手**：`initialize {protocolVersion:1, clientCapabilities:{fs:{readTextFile:false,writeTextFile:false}, terminal:false}}`；结果 `agentCapabilities.loadSession` 决定能否恢复会话。然后 `session/load`（有会话 ID 且支持，超时 180s）或 `session/new`（参数 `{cwd, mcpServers:[]}`），结果 `sessionId`；`session/load` 回放的历史通知用 `drain()` 丢掉；再按权限 `session/set_mode`（只读 `default` / 修改 `accept-edits` / 完全 `auto`）；若指定了模型再 `session/set_model {sessionId, modelId}`。

**只读**：`default` 模式（写文件与执行命令前一律询问，避免 `plan` 每轮重复注入 ~800 token 计划指令）+ `session/request_permission` 一律选 `kind` 以 `reject` 开头的选项（没有则 `cancelled`）+ 声明无 fs / terminal 客户端能力。

**发消息**：`session/prompt {sessionId, prompt:[{"type":"text","text":...}]}`（无独立超时，沿用工作室回合超时）；请求返回后先消费此前的通知，再处理结果。换模型：下一条消息前 `session/set_model`，失败则退回上一个生效的模型并在下一轮报一次“切换模型失败”。

**事件翻译**

| 来源 | 事件 |
|---|---|
| `session/update`，`sessionUpdate=agent_message_chunk` 且 `content.type=text` -> `content.text` | `delta` |
| `sessionUpdate=tool_call` 或 `tool_call_update` | `tool`，按 `toolCallId` 更新标题、位置和执行状态 |
| `sessionUpdate=agent_thought_chunk` | `status`（“正在分析”） |
| `session/request_permission` 被工作室拒绝 | `status`（“工具权限已拒绝”） |
| 用户停止或 `session/prompt` 返回 `stopReason=cancelled` 且无需回退 | `error`（“已中断”） |
| `session/prompt` 正常完成 | `done` |
| `session/prompt` 抛错 / `__closed__` | `error` |

**中断**：通知 `session/cancel {sessionId}`。

**权限拒绝后的补答**：若本轮拒绝了工具权限，而且 CLI 在未产生正文的情况下正常结束或以取消、权限错误结束，工作室会在同一会话追加一次纯文字请求，沿用原来的消息行。已经产生正文时保留它。用户主动停止、明确拒绝继续或连接失败时直接收尾。

**模型列表字段**：`session/new|load` 结果的 `models.availableModels[]`：`modelId`、`name`；推理强度编码在模型 ID 里（如 `-high`），所以 efforts 为空。

**会话与回退**：`session/load` 抛 `JsonRpcError` 或不支持 `loadSession` 时 `session/new` 并置 `context_reset`。

**MCP 关闭**：`agy acp` 没有关闭用户级 MCP 的参数；`mcpServers:[]` 只是不额外添加。**记忆关闭**：无对应开关，见下节遗留项。

## 4. 实测结论（2026-11-27 smoke）

- 三家均通过 `scripts/smoke.py`：模型列表正常；回复“收到”；第二轮能复述“42”（上下文保持）；结束后无残留进程。
- 模型示例：
  - Claude：default / opus（Opus 5.5）/ sonnet / fable / haiku ...
  - Codex：gpt-6.2-sol、gpt-6.2-astra、gpt-6.1-terra ...
  - Antigravity：gemini-4-neon-high / xhigh / medium / low、gemini-4-carbon-* ...
- **Codex 缺陷（已修）**：插件自带的 MCP 服务器（如插件 `unified-computer-use@openai-bundled` 提供的 `cua_repl`）无法用 `-c mcp_servers.<名>.enabled=false` 关闭（Codex 报 “invalid transport”）。必须用不带引号的 `-c plugins.<插件>.mcp_servers.<名>.enabled=false`；带引号的插件键无效；给不匹配插件多写的 flag 无害；`-c mcp_servers={}` 是合并而非替换，无效。适配器用第二次 `codex mcp list --json` 复核，仍有启用的就拒绝启动。该检查使启动增加约 6 秒。

### 已知遗留项

- **Antigravity 无法在 ACP 模式关闭 MCP**：用户级配置 `~/.gemini/config/mcp_config.json` 里的服务器可能被加载。只读性依赖 plan 模式 + 拒绝权限请求 + 不提供 fs/terminal 客户端能力。
- **Antigravity 知识库（Knowledge Items）关闭开关未知**，目前该库为空。
- **Claude 流中没有回合 ID**：被放弃的回合若迟到一个 `result`，可能被误当作下一回合的结束。缓解：回合超时时关闭该进程。
