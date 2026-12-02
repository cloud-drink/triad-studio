# 开发进度与待办（AI 脑力工作室）

本文件承载本项目的**详细目录索引、待办事项与历史进度记录**；核心开发约定与红线见根目录 [`AGENTS.md`](../AGENTS.md)。

**记录规则**：
- 只记录完成的具体模块/功能，不记琐碎改动（改错字、调格式、小 bug 修复等不记）。
- 每条一到两行，格式：`日期 | 模块 | 完成内容 | 记录者`。
- 未完成或待办事项写在下方「待办」中，完成后移到「进度记录」末尾。

---

## 目录结构明细

- `studio/`：后端（入口 `python -m studio --workspace <路径>`）
  - `adapters/`：三家 AI 长连接适配器（统一接口 `AgentAdapter`）
  - `procman.py` + `watchdog.py`：AI 进程管理，退出/崩溃必清理
  - `room.py`：讨论室运行时；`discussion.py`：结构化讨论；`commands.py`：融合三家 CLI 习惯的 `/` 命令引擎；`bus.py` + `mcp_bus.py` + `mcp_install.py`：跨端 `triad_bus` MCP 消息总线（`studio` 与 `desktop` 严格分域、无常驻文件信箱与桌面端一键注册）；`quotas.py`：三家零 Token 配额与活动采集；`usage.py`：三家上下文窗口限额与 Token 用量归一化；`extensions.py`：Skill / Plugin / MCP 发现与项目级写入隔离；`coding.py` + `worktree.py`：第二期串行/领导/并行协作写代码与 git worktree 隔离合并；`context.py`：超长回复/大 Diff 上下文瘦身、按需归档指针及规则文件超 20KB 自动无损拆分；`memory.py`：按讨论室只读原生记忆发现；`store.py`：SQLite
  - `records.py`：按会话 ID 定位三家 AI 自己的聊天记录（删除讨论室时移入回收站或彻底删除）
  - `trash.py`：回收站（讨论室与结论的恢复、彻底删除）
  - `server.py`：FastAPI 接口与 WebSocket；`workspaces.py`：最近工作区列表与系统选文件夹
- `web/`：工作室前端（接口见 `docs/api.md`）；`workbench.js` 提供右侧 `状态 / 改动 / 文件` 三 Tab、工作区文档预览编辑、左下角配额条、外部桌面会话与 `A ✈ B` 总线飞递卡片，`coding.js` 提供第二期协作写代码面板与终端风格按文件可折叠 Diff 审阅合并，`extensions.js` 提供项目/全局权限隔离的通栏目录扩展中心与玻璃详情抽屉，`model-menu.js` 提供模型与推理档位菜单，`dropdown.js` 提供 Top Layer `popover` 玻璃下拉菜单，`glass.css` 是液态玻璃材质层（`data-material="glass"` 默认开启 / `solid` 实色，四主题共用；背景极光仅在 AI 回复时流动），`assets/` 存放本地图标，`markdown.js` 和 `vendor/` 提供离线 Markdown 渲染（markdown-it 15.0.3）
- `desktop/`：macOS 原生桌面壳（`StudioApp.swift`，AppKit + WKWebView，无第三方 GUI 依赖，关窗即清光全部 AI 子进程）；应用图标源稿 `AppIcon.svg`「三棱光核」与 1024 透明底主图 `AppIcon.png`；构建脚本见 `scripts/build_mac_app.py`（产物 `dist/AI 脑力工作室.app` / `/Applications/AI 脑力工作室.app`）
- `tests/`：pytest（不调用真实 AI）；`scripts/smoke.py`：真实连通测试（耗少量额度）
- `docs/`：调研（`research.md`）、协议笔记（`protocols.md`）、接口文档（`api.md`）、进度与待办（`progress.md`）

## 待办

- [ ] 后续可选增强：`coding.py`/`worktree.py` 进一步去重重构、结论页一键转写代码入口、前端错误日志查看器

## 整体审查（2026-12-02，自由对话自动调度迭代）

| 领域 | 现状 | 验证方式 |
|------|------|----------|
| MCP 完整性 | `triad_bus` studio 域 6 个工具（list_peers / send_message / read_message / read_conclusion / start_discussion / start_coding）+ initialize instructions；三家均经 CLI 自身参数临时挂载：Claude `--strict-mcp-config` 白名单、Codex `-c` 覆盖且仅对该临时服务器免审批、Antigravity 以 `triad_room` 命名避开用户全局同名桌面域；desktop 域保持隔离 | pytest + 三家真实 CLI 各自调用成功 |
| 自由对话自动调度 | 无需 @ / 命令，主理 AI 借工具调用自主直答、派活、发起讨论或协作写代码；切换在本轮结束后排队开始，进行中拒绝重复切换 | Claude/Codex/Antigravity 三家作主理真实验证 |
| 协作机制 | 讨论支持参与者子集；派活要求回复时提示目标 `send_message`+`reply_to` 回传，主理汇总；写代码沿用串行/领导/并行编排 | 真实端到端：讨论出结论、派活回传汇总、串行写代码到待合并 |
| 聊天室功能 | 重命名 + 首条消息自动命名、⌘K 跨室搜索与定位高亮、Markdown 导出、按房间草稿 | pytest + 浏览器 |
| 存储机制 | SQLite（WAL + RLock + busy_timeout）；模式卡片状态按 task_id 查库同步，启动与回收站恢复时收尾残留状态；草稿 localStorage 随删房清理；静态资源 `no-cache` + sprite 版本参数 | pytest（含重启场景）+ 浏览器缓存实测 |
| 工作台 UI 与动画 | 模式切换卡片（入场、成员依次加入、进行中光扫）、飞递航道状态动画、参与者面板交接纸飞机与召集高亮、顶栏模式徽标；尊重减少动态效果 | 桌面 / 浅色 / 375px 手机视图逐项截图验收 |
| 不触碰原 AI 环境 | 所有挂载仅存在于工作室启动的子进程参数中；真实验证使用临时工作区与独立 socket，结束即清理 | 代码审查 + 验证后检查 |
| 独立代码审查 | 独立子代理审查整个分支后修复：同一回合重复/并发切换模式被同时受理（新增 `pending_mode` 同步占位）、写代码任务排队等锁时被取消停在「进行中」、主理发起讨论后队列里其他 AI 仍继续普通回合、Antigravity 适配器改写用户原话（改为只追加说明）、权限自动放行按子串误放行执行/编辑类工具、讨论室未加载时卡片状态不同步 | 新增回归测试 + Antigravity 真实 CLI 复验 |
| 全部页面 | 聊天 / 代码协作 / 扩展中心 / 讨论结论 / 回收站 / 设置 六个视图在 375px 与 1440px 下逐页截图，无横向溢出、无控制台错误；导出按钮仅在聊天视图显示 | 无头 Chrome 逐页检查 |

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
| 2026-11-28 | 修复多线程并发读写 SQLite 导致的 500 `Internal Server Error` | 为 `Store` 补齐 `threading.RLock` + `WAL` + `busy_timeout=5000`，为 `Studio.room()` 加并发初始化锁，将调用 `hub.publish` 的 `PUT /api/rooms/{id}/native-memory` 改为 `async def`，并增加兜底 500 异常明细与 stderr 日志（338 tests 全通过） | Gemini |
| 2026-11-29 | 跨端 MCP 消息总线、方案 C 精简记忆、工作台三栏升级与 macOS 悬浮 HUD | 新增 `studio/bus.py` / `studio/mcp_bus.py` / `studio/mcp_install.py`（`triad_bus` MCP，严格隔离 `studio` 讨论室域与 `desktop` 外部桌面域，随工作室启停零残留）；日常默认固定主理 AI（默认 Claude，设置可改），取消暴力全量互注与 `@` 自动接力（保留 `/讨论` 全量互评），按方案 C 彻底移除自建 `<memory>` 注入与记忆面板；新增 `studio/quotas.py` 零 Token 配额与工作区文件预览/编辑接口；升级前端三栏（右侧 `状态 / 改动 / 文件` 三 Tab 直达 `AGENTS.md`、左下角配额条、外部桌面会话区、聊天流 `A ✈ B` 飞递卡片、设置页零原生 `<select>` 与外部 MCP 一键注册）；在 `desktop/StudioApp.swift` + `web/hud.html` 落地原生毛玻璃悬浮 HUD 小组件并重装 `/Applications/AI 脑力工作室.app`（339 tests 全通过 + 浏览器 E2E 零报错验收） | Gemini |
| 2026-11-29 | 清理原生 macOS 桌面小组件并保留无常驻桌面端信箱 | 按用户需求彻底移除 `AIBusWidgetExtension.swift`、WidgetKit 扩展打包/注册与快照推送逻辑，重装纯净版 `/Applications/AI 脑力工作室.app` 并清理系统插件注册与沙箱容器；保留 `triad_bus` MCP 双域消息总线与无常驻桌面端文件信箱（`handle_desktop_file_rpc`） | Gemini |
| 2026-11-29 | 多项目热池（Projects 树）、三家动态 SVG、微深边框、活动打勾与桌面端同项目待收槽 | 后端将单工作区升级为多项目热驻留池（`pool` + `GET/DELETE /api/projects` + `POST /api/rooms/{id}/prewarm`），默认全局 3 个常驻进程（LRU 仅回收最久未用空闲进程，绝不打断后台回复）+ 15 分钟空闲休眠 + 进房自动预热主理 AI（设置页可修改），热连接直发跳过“正在启动会话”，退出应用遍历全池清光全部子进程；桌面端 MCP 总线升级为按项目隔离待收槽（`to="codex"` 投进本项目池，用户切到同项目任意会话即可领走且跨项目不串台）+ `reply_to` 自动锁定两两专属会话信箱；前端左侧重构为可折叠 `Projects` 多项目树，AI 回复去除彩色竖条改用方案 A 微深中性边框，三家升级为矢量动态 SVG 徽标，思考与活动面板升级为转圈 Spinner + 阶段完成对勾（343 tests 全通过 + 浏览器多主题验收零报错） | Gemini |
| 2026-11-29 | 跨端 MCP 协同精修三家品牌动态 SVG 与桌面信箱防溢出 | 与外部 Codex 通过 `triad_bus` 桌面端总线完成设计交接与落地：在 `web/app.js` + `web/style.css` 接入透明底三家高精矢量 SVG（Claude 橙黄渐变 12 瓣星芒拆合、Codex ChatGPT Blossom 浅黑深白六瓣展开扣合、Antigravity 标准 Gemini 四色高光扫过，每实例独立 SVG ID、支持四主题与 `prefers-reduced-motion`），并补齐桌面信箱 24 小时过期清理与单箱 30 条上限（浏览器四主题+实时流式验收零报错） | Gemini |
| 2026-12-01 | 协作写代码升级为 `triad_bus` 消息传递 + 中途插话提建议，修复 Claude 预热误报与桌面总线 5 项缺陷 | `run_coding_turn` 全量挂载工作室内 `triad_bus` MCP，领导模式与串行流水线改为总负责人/成员通过 `triad_bus.send_message` 精简消息 + `refs` 派活回传（保留旧 `@` 兼容兜底）并实时渲染飞递卡片；支持协作写代码进行中用户随时发消息插话自动带入下一协作节点（含前端输入框实时提示）；另修复 Claude 预热未落盘 session 误报、桌面域 `cwd="/"` 待领、开关工作室信箱脑裂、30m 误删未读箱及多项目总线路由 | Gemini |
| 2026-12-02 | 自由对话自动调度与协作动画 | 用户无需 @ 或命令：主理 AI 借 CLI 自身工具调用，经 `triad_bus` 新增的 `start_discussion` / `start_coding` 自主把自由对话切换为结构化讨论（支持参与者子集）或串行/领导/并行协作写代码，回合结束后自动开始；新增 `kind="mode"` 模式切换卡片（状态随讨论/写代码任务持久同步、查看结论/打开协作面板）、顶栏模式徽标、飞递卡片纸飞机航道状态动画、参与者面板交接飞行与召集高亮；MCP initialize 补 server instructions，修复未定义的 `--accent-soft` 与旧状态测试；全量 pytest 358 项通过并经模拟 AI 浏览器验收 | Claude |
| 2026-12-02 | 聊天室扩展与协作回传 | 新增讨论室重命名（双击左侧房间名/顶栏标题）与首条消息自动命名、⌘K 全局消息搜索（跨讨论室、键盘导航、跳转高亮）、Markdown 导出、按工作区+讨论室持久化输入草稿；委派消息在需要回复时提示目标 AI 用 `send_message`+`reply_to` 回传给发起方汇总；真实 Claude CLI 验证会在自由对话中自主调用 `start_discussion` | Claude |
| 2026-12-02 | 三家真实 CLI 自动调度验收 | 真实验证 Claude / Codex / Antigravity 分别作主理时都会自主调用 `start_discussion`，并端到端跑通 Claude 自动发起串行写代码（Codex 隔离 worktree 编写 → Claude 评审 → 等待合并，卡片状态同步）；修复 Codex 对临时 `triad_bus` 工具调用的审批拦截（仅对该临时服务器 `default_tools_approval_mode="approve"`）与 Antigravity 被用户全局同名桌面域 `triad_bus` 覆盖（讨论室挂载改名 `triad_room`，提示词在适配器边界翻译） | Claude |
| 2026-12-02 | 三家主理完整流程验收 | 真实 CLI 完整跑通：Codex 主理自主发起讨论→三方提案→Claude 整理并保存结论（卡片 done + 结论链接）；Antigravity 主理派活 Codex→Codex 实测后按回传提示 `send_message` 回复→Antigravity 汇总给用户 | Claude |
| 2026-12-02 | 存储与工作台整体审查 | 模式卡片的写代码状态改为按 `task_id` 查库同步（去掉内存映射，重启后依然有效），启动与回收站恢复时自动收尾停在「进行中」的卡片（讨论→已停止、写代码→对齐任务真实状态）；删除讨论室同步清除浏览器草稿；前端静态资源统一 `Cache-Control: no-cache`（ETag 304），避免升级后浏览器 / WKWebView 继续使用旧 JS、CSS 与图标；浅色主题下新组件验收通过 | Claude |
| 2026-12-02 | 图标缓存与窄屏验收 | 图标 sprite 引用加版本参数 `icons.svg?v=2#…`（旧版启发式缓存会让新图标空白；以后改 sprite 时同步递增版本号），窄屏下模式卡片标题不拆词、成员单独一行；桌面 / 浅色 / 375px 手机三种视图验收通过，无横向溢出 | Claude |
| 2026-12-02 | 窄屏顶栏 | 手机宽度下顶栏控制收成一行（可横向轻扫），「全部停止」仅保留图标并补 aria-label | Claude |
| 2026-12-02 | 独立审查修复与逐页验收 | 按独立子代理审查修复模式切换并发竞态、排队取消状态、讨论发起后的回合队列、Antigravity 提示改写与权限误放行、未加载讨论室的卡片同步；六个视图手机/桌面逐页无头截图验收，补空 favicon 消除 404，导出按钮限聊天视图；pytest 365 项通过 | Claude |
| 2026-12-02 | 液态玻璃材质 | 参考 obsidian-prism（GPL-3.0，只借鉴技术思路、未复制代码）新增 `web/glass.css`：背景三家主题色极光 + 侧栏/右栏/顶栏/输入框/浮层真实背景模糊（`blur(22px) saturate(165%)`、镜面顶光、外缘高光、底部内阴影），消息与设置卡片只用半透明 + 高光不叠模糊以保滚动性能，指针悬停的卡片与聚焦输入框点亮跟随指针的棱镜光缘，运行中的模式卡片光缘旋转；极光只在 AI 回复时流动（`data-ai-busy`），主题菜单新增「材质：液态玻璃 / 实色」并持久化，系统降低透明度 / 减少动态效果时自动回退；修复深空黑曜在玻璃模式下被深色规则覆盖；四主题 × 六视图（桌面 1440 / 手机 375）无头截图验收、无溢出无报错，pytest 365 项通过 | Claude |
| 2026-12-02 | 应用图标「三棱光核」 | 原创融合三家意象的新 App 图标（Claude 橙色星芒叶、Codex 珍珠钢墨叶、Gemini 蓝紫粉叶旋转交汇于四角星光核，外圈六边形与十二道放射线，深空三色极光底，与液态玻璃界面同一语言）；源稿 `desktop/AppIcon.svg` + 主图 `desktop/AppIcon.png`，`build_mac_app.py` 改为用系统 `sips` + `iconutil` 由主图生成 `.icns`（删除旧的 Swift 绘制气泡代码），`--render-icon` 可用无头 Chrome 从源稿重新渲染；已重新打包安装并核对系统读取的 16–1024 各尺寸 | Claude |
| 2026-12-02 | 清理重复应用与总线小组件 | 启动台出现两个「AI 脑力工作室」是因为 `dist/` 里的打包产物也被系统登记；`build_mac_app.py --install` 改为移动产物到 /Applications 并注销 dist 路径的登记；删除遗留的 `dist/AI 总线小组件.app` 并注销登记，代码注释去掉小组件相关描述（桌面域镜像逻辑保留，仍服务外部桌面端） | Claude |
