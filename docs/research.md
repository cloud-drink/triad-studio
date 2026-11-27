# 同类项目调研（2026-11-26）

目标：本地同时驱动 Claude / Codex / Antigravity，@ 路由消息，多 AI 自由讨论得出方案，并可串行/并行写代码。

## 参考项目

| 项目 | 可借鉴点 | 接入方式 | 技术栈 |
|---|---|---|---|
| [bcurts/agentchattr](https://github.com/bcurts/agentchattr) | 最接近：本地聊天室、@ 触发、agent 互相 @、跳数上限防死循环、Debate/Review 模板 | tmux 注入 + MCP 聊天工具 | Python FastAPI + 网页 UI，MIT |
| [GhoshSrinjoy/ChatRoom](https://github.com/GhoshSrinjoy/ChatRoom) | 接入方式最干净；`/loop consensus` 跑到全员 `[AGREE]`；每个 agent 一个 worktree，可选 Apply/保留分支/丢弃 | 各家原生协议：claude stream-json、`codex app-server`、`gemini --acp` | TS，VS Code 扩展 |
| [onevcat/argue](https://github.com/onevcat/argue) | 结构化辩论：提观点 → 多轮互评 → 投票收敛，有评分维度 | CLI/API/SDK provider | TS/Node，MIT |
| [blueman82/ai-counsel](https://github.com/blueman82/ai-counsel) | 多轮讨论 + 结构化投票 + 收敛检测提前结束 | CLI 子进程 | Python MCP server，MIT |
| [Roy6801/agent-huddle](https://github.com/Roy6801/agent-huddle) | 按角色 @（@builder）、任务认领/交接、每 agent 一个 worktree、轮次上限 | ACP（claude-agent-acp / codex-acp） | Node + React 网页 |
| [kirpajeet12/ai-room](https://github.com/kirpajeet12/ai-room) | 最简实现：每条消息无头调用一次 CLI，带最近对话；`/debate` | `execFile` 一次性调用 | Node 终端 |
| [stablyai/orca](https://github.com/stablyai/orca) | 桌面端多 agent + worktree 并行、diff 审阅 | 终端托管 | Electron，MIT |

## 关键结论

1. **三家桌面 App 都没有对外控制接口**，直接驱动它们只能做 GUI 自动化，很脆。同类项目全部走 CLI/协议层，再自己做 UI。
2. **接入层**：Claude 用 Agent SDK 或 `claude -p --output-format stream-json`；Codex 用 `codex app-server`；Antigravity 用 `agy`（无头参数待查官方文档，`agy -p` 未验证）。ACP 可以作为统一协议。
3. **讨论机制**：轮次 + 收敛判定（`[AGREE]` / 投票阈值）+ 跳数上限防死循环。讨论时用只读/plan 模式。
4. **并行写代码**：每个 agent 一个 git worktree + 分支，用户确认后合并。
