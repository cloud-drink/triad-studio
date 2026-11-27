# 第一期验收反馈改进 设计（2026-11-27）

用户试用第一版后提出四点：工作区不能改、模型切换要点选、@ 和 / 要即时候选、消息位置要固定。本次只改逻辑与功能版界面，视觉由 Codex 后续优化。

## 方案取舍

- 工作区：A 同一时间只开一个（选中）；B 同时开多个（进程成倍、改动大，放弃）。
- 固定位置：后端在回复开始时预留消息行（选中）；只改前端（刷新后顺序仍按完成时间，放弃）。

## 1. 切换工作区

- 后端持有可替换的当前 Studio。
- `GET /api/workspaces` → `{current, recent}`；`POST /api/workspace {path}` → 校验是文件夹 → 旧 Studio `shutdown()`（结束全部 AI 进程）→ 新建 Studio + `cleanup_stale()` → 写入最近列表。
- `POST /api/workspace/pick` → 服务器执行 `osascript` 的 choose folder，返回路径；取消返回 null。
- 最近列表 `~/.ai-studio/recent.json`，最多 8 个，去重、最新在前。
- `python -m studio` 不带 `--workspace` 时，打开最近一个；没有则用当前目录。
- 前端：点顶栏工作区名弹菜单（选择文件夹… / 最近列表），确认「切换会结束当前所有 AI 进程」后切换并整体刷新。
- WebSocket 连接在切换后由前端重连到新工作区的讨论室。

## 2. 消息位置固定

- `messages` 表新增 `status`（`streaming` | `done`，旧数据视为 done）和 `meta`（JSON，默认 `{}`）。
- `run_turn` 在第一次 await 之前预留一行：`author=agent, kind=chat, content="", status=streaming`，并广播。并行讨论轮次中协程按 AGENTS 顺序开始，所以同轮顺序固定为 Claude → Codex → Antigravity。
- `delta`/`tool` 事件带 `message_id`；结束时更新该行内容并置 `done`，广播 `{type:"message_update", message}`。
- 无任何文本且出错：该行改为 `kind=system` 的错误提示（位置不变）。有部分文本又出错：`meta.error`。
- 记忆操作结果写入该行 `meta.memory`（列表），不再单独插 memory 行；讨论结论的记忆提示仍为单独一行。
- 增量上下文只取 `status=done` 的 chat；计算 `upto` 时若存在更早的 streaming 行，取最早 streaming 行 id − 1，避免别的 AI 回复被跳过。
- 前端：用户消息靠右，AI 靠左；流式内容直接写进预留行对应的元素。

## 3. 点选模型

- 点模型标签弹出下拉：「默认」+ 模型列表 + 推理强度按钮（该模型支持的强度），点选即 PUT 生效。
- 拉取模型时显示「加载中…」，失败显示缓存并标注。

## 4. @ 与 / 候选

- 光标前是行首或空白后的 `@` → 弹出 `@claude @codex @agy @全部`，随输入过滤。
- 输入框开头 `/` → 弹出命令列表（目前 `/讨论`，选中填入「/讨论 问题 轮数=3」）；命令列表由前端常量驱动，便于以后加命令。
- ↑↓ 选择，回车/Tab 确认，Esc 关闭；候选打开时回车不发送。

## 非目标

- 视觉设计（Codex 负责）；同时打开多个工作区；新的斜杠命令。

## 留给实现者

- 组件结构清晰、与样式解耦（类名语义化），方便 Codex 重做 UI。
- `docs/api.md` 同步更新；AGENTS.md 待办中的「@ 候选弹窗」完成后移入进度记录。
