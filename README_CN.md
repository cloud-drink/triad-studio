<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="Triad Studio Logo" />

# Triad Studio（AI 脑力工作室）

**本地优先的多 AI 脑力讨论与协作写代码工作室**

在同一个本地工作区里，让 **Claude**、**Codex** 和 **Antigravity** 自由 `@` 对话、深度辩论架构方案、沉淀共享记忆并协同落盘代码——**直接复用你本机已登录的 CLI 订阅，无需额外 API Key，零后台常驻**。

<p>
  <a href="README.md">English</a> &nbsp;|&nbsp; <strong>简体中文</strong>
</p>

<p>
  <a href="#快速开始"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" /></a>
  <a href="#系统架构"><img src="https://img.shields.io/badge/后端-FastAPI%20%2B%20SQLite-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI + SQLite" /></a>
  <a href="#原生-macos-桌面应用"><img src="https://img.shields.io/badge/macOS-原生%20App%20(Swift)-18191C?style=flat-square&logo=apple&logoColor=white" alt="macOS Native App" /></a>
  <a href="#安全与可靠性设计"><img src="https://img.shields.io/badge/生命周期-退出零残留-2E7D32?style=flat-square" alt="退出零残留" /></a>
  <a href="#测试验证"><img src="https://img.shields.io/badge/测试-329%20项%20Pytest%20通过-4F46E5?style=flat-square" alt="329 项测试通过" /></a>
</p>

<p>
  <a href="#为什么选择-triad-studio">核心优势</a> •
  <a href="#产品界面展示">界面展示</a> •
  <a href="#三模式协作写代码">协作写代码</a> •
  <a href="#统一斜杠命令">斜杠命令</a> •
  <a href="#系统架构">系统架构</a> •
  <a href="#快速开始">快速开始</a>
</p>

<br />

<img src="docs/screenshots/hero-dark.png" alt="Triad Studio 深空黑曜主题主界面" width="100%" />

<sub><em>深空黑曜主题（Obsidian）—— 三方 AI 架构讨论、代码块与对比表格渲染、实时上下文与缓存命中率遥测、以及活跃 Worktree 状态总览。</em></sub>

</div>

---

## 为什么选择 Triad Studio？

单一 AI 编码工具容易陷入模型盲区，而常见的多 Agent 封装往往需要额外申请 API Key、手工搬运上下文，或者在退出后留下大量孤儿进程。**Triad Studio** 从本地工程体验出发重新设计：

| 核心维度 | Triad Studio | 传统多模型封装工具 |
|---|---|---|
| **鉴权与成本** | 直接复用本机已登录的 **Claude / Codex / Antigravity** CLI 订阅 | 需分别配置 API Key 并按 Token 额外计费 |
| **多方讨论** | 同屏 `@` 精准点名、AI 互 `@` 接力辩论、`/讨论` 自动沉淀结论 | 多个窗口割裂对话，靠人工复制粘贴 |
| **并行写代码** | 原生 `git worktree` 文件隔离 + 只读 `git merge-tree` 冲突预检 | 同目录互相踩踏修改，缺乏安全合入校验 |
| **扩展中心隔离** | 统一浏览三家 Skill / Plugin / MCP；全局配置严格只读防误改 | 配置散落各处，容易误改全局环境或暴露密钥 |
| **进程洁癖** | 独立进程组（`setsid`）+ 看门狗，崩溃/强杀也保证子进程零残留 | 退出后残留大量 CLI 与 MCP 后台进程 |
| **桌面形态** | 约 1.1 MB 原生 Swift + AppKit + WKWebView macOS App（或免构建网页） | 臃肿的 Electron 运行时 |

---

## 产品界面展示

### 1. 多 AI 讨论室与统一命令面板

通过 `@claude`、`@codex`、`@antigravity`（别名 `@agy` / `@gemini`）自由调度单人或多人发言，支持按工作区持久化共享记忆与结论文档。内置 4 套 **Obsidian Prism** 质感主题（*暖白画册*、*白昼冷晶*、*哑光石墨*、*深空黑曜*），并融合三家 CLI 习惯提供 16+ 条即时候选 `/` 命令。

<div align="center">
  <img src="docs/screenshots/chat-light.png" alt="暖白画册主题与统一斜杠命令菜单" width="96%" />
  <br />
  <sub><em>暖白画册主题（Light）—— 实时 <code>/</code> 命令补全浮层、Codex 真实上下文与缓存命中率遥测面板、以及共享工作区记忆。</em></sub>
</div>

<br />

### 2. 三模式协作写代码与终端级 Diff 审阅

在独立 `git worktree` 中安全派发代码任务，不污染主分支。支持在**终端风格按文件可折叠 Unified Diff 视图**中逐行审阅各模型改动，合入前自动通过只读 `git merge-tree` 预检冲突并在异常时原子回滚。

<div align="center">
  <img src="docs/screenshots/coding-diff.png" alt="并行 Worktree 协作写代码与终端 Diff 审阅" width="96%" />
  <br />
  <sub><em>并行代码协作 —— Claude、Codex、Antigravity 三个独立 Worktree 分支并行落盘，支持彩色行号 Diff 审阅与一键安全合并。</em></sub>
</div>

<br />

### 3. 项目级权限隔离的扩展中心（Skills · Plugins · MCP）

一站式查看三家 CLI 下的全部 Skill、Plugin 与 MCP 服务。**全局目录严格只读保护**（后端强制 403 + 防路径穿越/符号链接越界 + 凭据自动脱敏），仅允许安全创建和编辑当前项目目录内的扩展配置。

<div align="center">
  <img src="docs/screenshots/extensions.png" alt="扩展中心项目与全局只读隔离目录" width="96%" />
  <br />
  <sub><em>白昼冷晶主题（Crystal）—— 清晰区分「本项目可编辑扩展」与「全局只读保护扩展」。</em></sub>
</div>

---

## 三模式协作写代码

Triad Studio 将「方案讨论」与「代码落盘」解耦，内置三种面向真实研发场景的协作编排模式：

| 模式 | 协作拓扑 | 隔离策略 | 适用场景 |
|---|---|---|---|
| **串行多角色流水线** | 自由分配角色（`规划 → 编写 → 测试 → 评审 → 文档`），支持逐 AI 权限覆盖与多轮审改闭环 | 默认独立任务 `git worktree`（可选直写） | 需要严格评审闭环的端到端功能开发 |
| **领导统筹模式** | 指定 1 位总负责人通过 `@` 动态派活给成员，成员完成后 `@老大` 汇报并由老大验收总结 | 默认独立任务 `git worktree` | 需求复杂、需要动态拆解与统一把关的任务 |
| **并行独立分支** | 为多个模型直接分配独立子任务，在各自 Worktree 分支同时编码与自测 | 按模型独立 `git worktree` 分支 + `git merge-tree` 预检 | 多模块并行开发、多方案对比择优 |

### 上下文瘦身与精准遥测
- **超长上下文自动瘦身（`studio/context.py`）**：大 Diff 自动转为文件清单与按需 `.patch` 归档指针，超长回复保留头尾结论并折叠冗余代码块，防止上下文爆炸。
- **任务内会话续聊**：同一任务的多轮评审与修改自动复用各 AI 的原生 `session_id`（上下文重置时自动回退完整上下文）。
- **三家真实 Token 与缓存统计（`studio/usage.py`）**：归一化采集并持久化新增输入、缓存写入、缓存读取命中率、输出 Token 与剩余窗口额度。

---

## 统一斜杠命令

融合 Claude Code、Codex CLI 与 Antigravity 的使用习惯，所有核心命令均支持中英文双别名：

| 命令 | 英文别名 | 功能说明 |
|---|---|---|
| `/讨论 <议题> [轮数=3]` | `/discuss` | 发起多轮结构化三方讨论并自动沉淀结论到 `.studio/conclusions/` |
| `/写代码 <任务> [轮数=2]` | `/code` | 在隔离 Worktree 中启动串行多角色协作写代码流水线 |
| `/领导写代码 <任务> @老大 [轮数=3]` | `/lead` | 指定 1 位负责人统筹派活、验收并汇总汇报 |
| `/并行写代码 <任务>` | `/parallel` | 为多模型创建独立 `git worktree` 并行开发并审阅合并 |
| `/规划 <目标>` | `/plan` | 只读分析代码库并产出分步实施计划 |
| `/审查 [范围]` | `/review` | 对当前工作区变更发起结构化代码评审 |
| `/差异` | `/diff` | 在对话流中查看当前仓库 Diff 概览 |
| `/压缩 [@ai]` | `/compact` | 提炼历史对话摘要并开启新会话，释放上下文窗口额度 |
| `/清空 [@ai]` | `/clear` | 重置 AI 会话状态与窗口计数（保留页面聊天记录） |
| `/上下文` | `/context` | 查看三家 AI 当前上下文窗口占用、缓存命中率与剩余额度 |
| `/权限 <只读\|修改\|完全>` | `/perm` | 实时切换对话权限级别（自动保留已有会话上下文） |
| `/技能` / `/skill <名称>` | `/skills` | 浏览已发现的项目/全局 Skill 或直接调用指定 Skill |
| `/记忆` | `/memory` | 查看当前工作区的三方共享记忆 |
| `/状态` / `/帮助` | `/status` / `/help` | 查看工作区状态、Git 基线、活跃进程或完整命令列表 |

---

## 系统架构

前端采用零构建原生 HTML/CSS/JS（内置离线 `markdown-it`），后端基于 FastAPI + WebSocket 驱动三家 AI CLI 的**原生长连接协议**（`Claude stream-json`、`Codex app-server JSON-RPC`、`Antigravity ACP JSON-RPC`）：

```mermaid
flowchart TB
    subgraph UI["客户端界面"]
        Web["免构建 Web UI<br/>HTML / CSS / JS + 离线 markdown-it"]
        Mac["macOS 原生桌面 App<br/>Swift + AppKit + WKWebView (~1.1 MB)"]
    end

    subgraph Core["FastAPI + WebSocket 后端 (studio/)"]
        API["REST API 与 WebSocket 推送中心"]
        Room["讨论室运行时与 @ 路由"]
        Disc["结构化讨论与共享记忆"]
        Code["三模式协作写代码引擎<br/>串行 · 领导 · 并行"]
        Cmd["统一斜杠命令与扩展中心"]
        Telem["上下文遥测与大文本瘦身归档"]
        DB[("SQLite 持久化<br/>.studio/studio.db")]
    end

    subgraph Runtime["隔离与进程托管层"]
        WT["Git Worktree 管理器<br/>merge-tree 只读预检与崩溃自愈"]
        PM["ProcessManager + watchdog.py<br/>setsid 独立进程组看门狗"]
    end

    subgraph CLIs["三家 AI 原生长连接适配器"]
        C["Claude CLI<br/>stream-json"]
        X["Codex CLI<br/>app-server JSON-RPC"]
        A["Antigravity CLI<br/>ACP JSON-RPC"]
    end

    Web & Mac <--> API
    API --> Room & Disc & Code & Cmd & Telem
    Room & Code & Telem --> DB
    Code --> WT
    Room & Code --> PM
    PM --> C & X & A
```

---

## 安全与可靠性设计

- **进程零残留保证**：所有 AI CLI 及它们拉起的 MCP 子进程均运行在独立 `setsid` 进程组中，由 `studio/watchdog.py` 高频监测父进程存活；无论是正常退出、关闭桌面窗口还是遭遇 `SIGKILL` 强杀，整棵子进程树都会自动清光。
- **工作区防双开锁**：通过 `.studio/.instance.lock` 的 `flock` 文件锁防止同一工作区被多实例同时写入（切工作区冲突返回 `409`）。
- **崩溃可恢复的合并状态机**：`ready → merging → merged` 状态持久化 + `HEAD` SHA 乐观并发校验；重启核对时自动清理无改动的孤儿分支，同时完整保留含未合入代码的崩溃 Worktree。
- **自动存储维护**：`.studio/logs/` 满 5 MB 自动轮转，`.studio/context/` 归档自动按 14 天 / 50 MB 上限回收（保护活跃任务）。
- **回收站与记录联动**：删除讨论室或结论支持移入回收站恢复，或彻底删除并联动清理三家 CLI 本地的对应会话记录。

---

## 快速开始

### 环境要求

- **Python 3.11+**（已在 Python 3.13 验证通过）
- **Git**（用于 Worktree 隔离协作写代码）
- 本机已使用个人订阅登录以下至少一个 AI CLI：
  - **Claude Code**：`claude`
  - **Codex CLI**：`codex`（macOS 自动兼容 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`）
  - **Antigravity CLI**：`agy`

### 1. 克隆并安装依赖

```bash
git clone https://github.com/cloud-drink/triad-studio.git
cd triad-studio
pip install -r requirements.txt
```

### 2. 启动工作室（网页版）

```bash
python -m studio --workspace /path/to/your/project
```

常用启动参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--workspace PATH` | 最近工作区 / 当前目录 | 指定三位 AI 协作的目标项目路径 |
| `--port PORT` | `8765` | 本地监听端口（传 `0` 自动分配空闲端口） |
| `--no-browser` | `false` | 仅启动服务，不自动弹出浏览器窗口 |

在终端按 `Ctrl+C` 即可优雅退出并清理所有 AI 子进程。

### 原生 macOS 桌面应用

基于 macOS 自带 `swiftc` + `AppKit` + `WKWebView` 编译（零第三方 GUI 依赖，产物体积约 1.1 MB）：

```bash
# 编译到 dist/AI 脑力工作室.app
python scripts/build_mac_app.py

# 编译并直接安装到 /Applications
python scripts/build_mac_app.py --install
```

关闭桌面窗口或按 `Cmd+Q` 会自动优雅退出后端并清光全部 AI 子进程，不做后台常驻或开机自启。

---

## 测试验证

全量 329 项单元测试与集成测试均使用离线模拟适配器，不调用真实 AI、不消耗额度：

```bash
pytest -q
```

如需验证本机三家真实 CLI 连通性（会消耗极少量额度）：

```bash
python scripts/smoke.py
```

---

<details>
<summary><strong>目录结构总览</strong>（点击展开）</summary>

```text
triad-studio/
├── studio/                  # FastAPI 后端、WebSocket 与多 AI 运行时
│   ├── adapters/            # Claude / Codex / Antigravity 原生长连接适配器
│   ├── procman.py           # 进程管理与独立进程组隔离
│   ├── watchdog.py          # 孤儿进程看门狗（崩溃/强杀自动清理）
│   ├── room.py              # 讨论室运行时与工作区实例锁
│   ├── discussion.py        # 结构化多轮 /讨论 引擎
│   ├── coding.py            # 串行 / 领导 / 并行协作写代码引擎
│   ├── worktree.py          # Git Worktree 隔离、快照 Diff 与 merge-tree 预检
│   ├── commands.py          # 融合三家 CLI 的统一斜杠命令引擎
│   ├── extensions.py        # Skill / Plugin / MCP 发现与项目级写入隔离
│   ├── usage.py             # 上下文窗口与 Token / 缓存遥测归一化
│   ├── context.py           # 超长回复与大 Diff 上下文瘦身归档
│   ├── memory.py            # 工作区共享记忆与结论管理
│   ├── records.py           # 三家原生聊天记录定位与清理
│   ├── trash.py             # 讨论室与结论回收站
│   ├── store.py             # SQLite 持久化层
│   └── server.py            # REST API 与 WebSocket 服务
├── web/                     # 零构建前端（HTML/CSS/JS + 离线 markdown-it）
├── desktop/                 # macOS 原生桌面壳（StudioApp.swift）
├── scripts/                 # macOS .app 打包脚本与真实 CLI 连通测试
├── tests/                   # 329 项 pytest 单元测试与集成测试
└── docs/                    # 接口文档、协议笔记、调研资料与产品截图
```

</details>

## 更多文档

- [前后端接口文档](docs/api.md) — REST 与 WebSocket 协议规范
- [三家 CLI 协议笔记](docs/protocols.md) — `stream-json`、`app-server` 与 `ACP` 接入细节
- [同类项目调研](docs/research.md) — 本地多 Agent 协作工具调研笔记
