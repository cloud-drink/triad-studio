# AGENTS.md — 协作开发约定

本文件是本项目所有 AI（Claude / Codex / Gemini 等）协作开发的**统一约定 + 进度记录表**。
任何 AI 开始工作前先读本文件，完成模块后在「进度记录」中追加一条。

---

## 1. 项目概况

- 项目名称：AI 脑力工作室
- 项目目标：本地 AI 工作室，在同一工作空间里通过 @ 给 Claude / Codex / Antigravity 发消息；核心是让三个 AI 自由讨论得出方案，也能协作写代码（串行/并行，并行要做文件隔离）。
- 技术栈：Python（其余待定）
- 调研资料：`docs/research.md`
- **硬性要求**：
  - 工作室退出（含崩溃、被强杀）时，必须结束它启动的所有 AI 进程及其子进程（MCP、后台命令等），不允许残留。
  - 不做后台常驻或开机自启。

## 2. 环境约定

- Python 解释器：`/opt/homebrew/anaconda3/envs/ai-using/bin/python`（Python 3.13）
- 安装包：`/opt/homebrew/anaconda3/envs/ai-using/bin/pip install <包名>`
- 不要使用系统 Python 或其他 conda 环境。
- AI CLI（均已用用户本人订阅登录，不用 API Key）：
  - Claude：`claude`（`/opt/homebrew/bin/claude`）
  - Codex：`/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`（不在 PATH）
  - Antigravity：`agy`（`~/.local/bin/agy`）
- **依赖安装规则**：
  - 小包（预计 < 100MB，含依赖）可直接安装，装完把包名补到 `requirements.txt`。
  - 大包（≥ 100MB，如 torch、tensorflow、大型模型文件等）**必须先向用户汇报**（包名、大约体积、用途），得到同意后再装。

## 3. 代码约定

- **复用优先**：写新代码前先查看已有模块，能扩展/复用就不新建；避免功能重复、文件堆叠。
- 通用逻辑抽到公共模块，不在多处复制粘贴。
- 不再使用的代码直接删除，不留废弃副本（如 `xxx_v2.py`、`xxx_old.py`）。
- 新增目录或核心模块时，在下方「目录结构」中简要更新一行。

## 4. 进度记录规则

- **只记录进度**：每完成一个具体模块/功能记一条，不记琐碎改动（改错字、调格式、小 bug 修复等不记）。
- 每条一到两行，格式：`日期 | 模块 | 完成内容 | 记录者`
- 未完成或待办事项写在「待办」中，完成后移到「进度记录」。

---

## 目录结构

- `studio/`：后端（入口 `python -m studio --workspace <路径>`）
  - `adapters/`：三家 AI 长连接适配器（统一接口 `AgentAdapter`）
  - `procman.py` + `watchdog.py`：AI 进程管理，退出/崩溃必清理
  - `room.py`：讨论室运行时；`discussion.py`：结构化讨论；`memory.py`：记忆；`store.py`：SQLite
  - `records.py`：按会话 ID 定位三家 AI 自己的聊天记录（删除讨论室时移入回收站或彻底删除）
  - `trash.py`：回收站（讨论室与结论的恢复、彻底删除）
  - `server.py`：FastAPI 接口与 WebSocket；`workspaces.py`：最近工作区列表与系统选文件夹
- `web/`：功能版前端（接口见 `docs/api.md`，后续由 GPT 重做 UI）
- `tests/`：pytest（不调用真实 AI）；`scripts/smoke.py`：真实连通测试（耗少量额度）
- `docs/`：调研、设计、计划、协议笔记、接口文档

## 待办

- [ ] 由 Codex 进行 UI 优化（只改 `web/`，接口以 `docs/api.md` 为准；类名说明见 `docs/superpowers/plans/2026-11-27-phase1-feedback.md` Task 3）
- [ ] 第二期协作写代码 / 第三期桌面打包 / 第四期增强功能

## 进度记录

| 日期 | 模块 | 完成内容 | 记录者 |
|------|------|----------|--------|
| 2026-11-26 | 协作约定 | 创建 AGENTS.md | Claude |
| 2026-11-26 | 调研 | GitHub 同类项目调研，见 docs/research.md | Claude |
| 2026-11-26 | 设计 | 第一期讨论室设计文档定稿 | Claude |
| 2026-11-27 | 第一期讨论室 | 适配器、群聊、/讨论、记忆、进程管理、功能版前端完成（待端到端验收） | Claude |
| 2026-11-27 | 删除讨论室 | DELETE /api/rooms/{id}（可恢复 / permanent 彻底删除）与删除预览，清理记忆与三家聊天记录 | Claude |
| 2026-11-27 | 验收反馈改进 | 用户试用验收通过；消息固定位置与左右布局、界面切换工作区、模型下拉、@ 和 / 即时候选 | Claude |
| 2026-11-27 | 回收站 | 讨论室与结论的删除/恢复/彻底删除；真实 AI 验证三家记录删除、恢复后可续聊、彻底删除后无残留 | Claude |
