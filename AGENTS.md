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
  - `room.py`：讨论室运行时；`discussion.py`：结构化讨论；`commands.py`：融合三家 CLI 习惯的 `/` 命令引擎；`usage.py`：三家上下文窗口限额与 Token 用量归一化；`extensions.py`：Skill / Plugin / MCP 发现与项目级写入隔离；`coding.py` + `worktree.py`：第二期串行/领导/并行协作写代码与 git worktree 隔离合并；`context.py`：超长回复/大 Diff 上下文瘦身与按需归档指针；`memory.py`：记忆；`store.py`：SQLite
  - `records.py`：按会话 ID 定位三家 AI 自己的聊天记录（删除讨论室时移入回收站或彻底删除）
  - `trash.py`：回收站（讨论室与结论的恢复、彻底删除）
  - `server.py`：FastAPI 接口与 WebSocket；`workspaces.py`：最近工作区列表与系统选文件夹
- `web/`：工作室前端（接口见 `docs/api.md`）；`coding.js` 提供第二期协作写代码面板与终端风格按文件可折叠 Diff 审阅合并，`extensions.js` 提供项目/全局权限隔离的通栏目录扩展中心与玻璃详情抽屉，`model-menu.js` 提供模型与推理档位菜单，`assets/` 存放本地图标，`markdown.js` 和 `vendor/` 提供离线 Markdown 渲染（markdown-it 15.0.3）
- `desktop/`：macOS 原生桌面壳（`StudioApp.swift`，AppKit + WKWebView，无第三方 GUI 依赖，关窗即清光全部 AI 子进程）；构建脚本见 `scripts/build_mac_app.py`（产物 `dist/AI 脑力工作室.app` / `/Applications/AI 脑力工作室.app`）
- `tests/`：pytest（不调用真实 AI）；`scripts/smoke.py`：真实连通测试（耗少量额度）
- `docs/`：调研、设计、计划、协议笔记、接口文档

## 待办

- [ ] 后续可选增强：`coding.py`/`worktree.py` 进一步去重重构、结论页一键转写代码入口、前端错误日志查看器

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
| 2026-11-27 | 一期 UI 优化 | 按第二版视觉稿完成三栏讨论室、三家 AI 图标、按钮、讨论进度和窄屏布局；通过模拟 AI 的浏览器验收 | Codex |
| 2026-11-27 | 讨论室界面与实时活动 | 完成浅深配色、交互动效、回复和结论 Markdown、复制及可回看的流式活动；验收桌面、手机和减少动态模式 | Codex |
| 2026-11-27 | Antigravity 权限回退 | 权限被拒且原轮无正文提前结束时，在同一会话补一次纯文字请求；模拟 ACP 和真实 agy 均验证 | Codex |
| 2026-11-27 | Prism 界面与思考流程 | 按暖白画册和深空黑曜调整配色、下拉与滚动条；思考流程从准备会话开始显示，已验收长列表、窄屏与刷新恢复 | Codex |
| 2026-11-27 | 设置数值与草稿提及 | 设置数值框统一为可直接输入的步进控件；草稿首尾及选区支持补 @，保留原有文字与换行 | Codex |
| 2026-11-27 | 输入栏模型选择 | 新增向上展开的三家模型菜单与推理滑杆，支持 Antigravity 同族档位和单一 @ 对象定位，已通过桌面与窄屏验收 | Codex |
| 2026-11-27 | 推理滑杆交互 | 鼠标与触屏连续拖动、松手吸附并保存最近档位；加入蓝紫流光、滑块放大与减少动态效果支持 | Codex |
| 2026-11-27 | 执行活动与图片预览 | 三家工具详情和状态实时更新并可回看；支持工作区 Markdown 图片与按需加载的外链图片 | Codex |
| 2026-11-27 | Atelier Prism 视觉升级 | 全面升级浅/深双主题玻璃视觉、手动主题切换、悬浮 Toast、欢迎起手卡片及全套微组件（顶栏胶囊、参与者双行卡片、结论/记忆/回收站/分组设置与对话框），已通过桌面与窄屏浏览器验收 | Gemini |
| 2026-11-27 | 高级画廊配色与第二期协作写代码 | 重构浅/深主题为暖石灰岩徽墨与哑光石墨暖钛（去除 AI 蓝紫渐变感）；完成三家适配器受控写权限、串行写代码（编写→审查→修改闭环）、并行写代码（独立 git worktree 隔离 + Unified Diff 审阅 + 安全确认合并与冲突自动回滚），通过全量 pytest 与浏览器端到端验收 | Gemini |
| 2026-11-27 | 对话自由权限与多角色协作分工 | 对话模式新增顶栏/设置三级权限自由切换（只读 / 修改 / 完全，自动保留会话上下文生效）；协作写代码升级为自由多角色分工（方案规划 / 代码编写 / 测试验证 / 代码评审 / 文档整理）与快捷模板，支持串行多阶段闭环与并行 Worktree + 统一规划/跨分支总评审，通过 310 项 pytest 与浏览器实测 | Gemini |
| 2026-11-27 | 协作写代码三模式重构 | 理顺串并行逻辑：串行多角色流水线新增每 AI 权限覆盖与额外提示需求；串行新增「领导模式」（1 位总负责人 `@` 派活统筹 → 成员落地后 `@老大` 汇报 → 老大验收复核并向用户总汇报，含 `/领导写代码` 命令）；并行模式去角色化，改为直接按模型分配独立 Worktree 任务并逐个合并；通过全量 pytest（311 项）与桌面/移动端浏览器验收 | Gemini |
| 2026-11-27 | 上下文瘦身与任务内续聊 | 新增 `studio/context.py` 与工作区无提交树快照增量 Diff（`worktree.snapshot_tree`）；实现大 Diff 转文件清单+`.patch` 归档指针、超长回复折叠代码块保留头尾结论、同任务内复用 AI `session_id` 续聊（含 `context_reset` 自动回退完整上下文）及群聊超长消息归档清理；通过超长上下文压力测试与全量 pytest（315 项） | Gemini |
| 2026-11-27 | 阶段 1（P0）可靠性加固 | 完成阶段 0 分模块提交；实现工作区 `flock` 实例锁（`.studio/.instance.lock`，拒双开与切工作区 409）、启动核对清理（清无改动残留与未入库孤儿 worktree/分支，保留含改动崩溃 worktree）、串行/领导模式默认单任务 Worktree 隔离与可选直写、合并版本强校验 + `git merge-tree` 只读冲突预检 + `merging` 崩溃恢复状态机、看门脚本启动前 3 秒 `0.15s` 高频扫描与快速 `setsid` 脱离进程组三场景故障回归；全量 pytest 320 项通过 | Gemini |
| 2026-11-27 | 多 CLI 命令、扩展隔离与 Obsidian Prism 界面 | 融合三家 CLI 新增 16 条中英文 `/` 命令（`/compact` `/clear` `/context` `/status` `/perm` `/diff` `/review` `/plan` `/memory` `/skills` `/skill` `/help` 等）与动态项目 Skill 补全；新增扩展中心统一查看三家项目/全局 Skill、Plugin、MCP（全局严格只读 403 + 防路径穿越/符号链接越界 + 敏感凭据脱敏，仅允许修改本项目扩展）；实现三家真实上下文窗口限额与 Token 用量采集/估算与 SQLite 持久化；参考 Obsidian Prism 升级 4 主题（暖白画册/白昼冷晶/哑光石墨/深空黑曜）、输入栏上下文液位瓶与遥测浮层及右侧卡片光学计量条；通过 325 项 pytest 与桌面/移动端浏览器端到端验收 | Gemini |
| 2026-11-27 | 三项收尾优化、三家真实 CLI 验收与 macOS 原生桌面打包 | 完成 `.studio/logs/` 5MB 日志轮转与 `.studio/context/` 14 天/50MB 过期自动回收（保护活跃任务）、写代码任务内同配置 AI 进程复用与临时会话 ID 落库及删房清理、长会话 `before/limit` 向上分页与 WebSocket `onopen` 握手后补拉；新增原生 Swift + AppKit + WKWebView 桌面壳（`desktop/StudioApp.swift` 与 `scripts/build_mac_app.py`），编译安装 1.1MB 原生 arm64 `/Applications/AI 脑力工作室.app`（自带 `.icns` 图标、Finder PATH 注入、关窗优雅清理全部 AI 进程无常驻）；通过 329 项全量 pytest、三家真实 CLI 连通与精确 usage 验收及 `.app` 启动/退出零残留实测 | Gemini |
| 2026-11-28 | 缓存用量口径校准与按讨论室原生记忆只读导入 | 修复三家 CLI 上下文/缓存统计偏差（Claude `message_delta` 输出与前端缓存写入展示、Codex 思考 token 去重、Antigravity ACP 互斥输入口径）；新增按讨论室手动选择的外部原生记忆只读导入（扫描 Claude 项目记忆、Codex 记忆分段与 Antigravity 知识，绝不回写原生目录、不触碰项目 `AGENTS.md`/`CLAUDE.md`，含右侧面板抽屉与新建讨论室勾选），全量 pytest 通过 | Gemini |
| 2026-11-28 | 记忆条对齐、三列布局、协作 UI 与规则超 20KB 自动无损拆分 | 对齐消息流记忆提示条并新增顶栏「三列并排 / 流式单列」双布局；重构协作写代码任务列表（状态筛选 + 细线面板）与 Top Layer `popover` 自定义玻璃下拉框；Claude 只读去 `plan` 改 `dontAsk`、Antigravity 按真实 ACP 模式改用 `default`/`accept-edits`/`auto` 消除每轮 ~800 token 计划指令注入；新增记忆作者轻量 `id` 回执及规则文件超 20KB 自动无损三层拆分（`.studio/backups/` 备份与右侧面板一键还原） | Gemini |
