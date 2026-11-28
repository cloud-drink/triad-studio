# AGENTS.md — 协作开发核心约定

本文件只保留本项目所有 AI（Claude / Codex / Gemini 等）必须遵守的**静态核心约定与硬性红线**（保持精简、极少改动，以保护多端前缀缓存）。

**进度、待办与详细模块索引统一维护在 [`docs/progress.md`](docs/progress.md)**：
- 需要了解历史进度、待办或模块明细时，按需读取 `docs/progress.md`；
- 完成具体模块/功能后，将进度追加到 `docs/progress.md`（**不要往本文件追加日志**）；
- 前后端接口见 `docs/api.md`，三家 CLI 协议笔记见 `docs/protocols.md`。

---

## 1. 项目概况与硬性红线

- **项目名称**：AI 脑力工作室（本地多 AI 协作讨论与写代码工作台，Python 后端 + 原生 Web 前端 + macOS AppKit/WKWebView 桌面壳）
- **硬性要求**：
  - 工作室退出（含崩溃、被强杀）时，必须结束它启动的所有 AI 进程及其子进程（MCP、后台命令等），不允许残留。
  - 不做后台常驻或开机自启。

## 2. 环境约定

- Python 解释器：`/opt/homebrew/anaconda3/envs/ai-using/bin/python`（Python 3.13）
- 安装包：`/opt/homebrew/anaconda3/envs/ai-using/bin/pip install <包名>`（不要使用系统 Python 或其他 conda 环境）
- AI CLI（均已用用户本人订阅登录，不用 API Key）：
  - Claude：`claude`（`/opt/homebrew/bin/claude`）
  - Codex：`/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`（不在 PATH）
  - Antigravity：`agy`（`~/.local/bin/agy`）
- **依赖安装规则**：
  - 安装任何 Python 包前遵循用户全局规则（先向用户确认）；新增依赖后同步补到 `requirements.txt`。

## 3. 代码约定

- **复用优先**：写新代码前先查看已有模块，能扩展/复用就不新建；避免功能重复、文件堆叠。
- 通用逻辑抽到公共模块，不在多处复制粘贴。
- 不再使用的代码直接删除，不留废弃副本（如 `xxx_v2.py`、`xxx_old.py`）。
- 新增目录或核心模块时，更新 `docs/progress.md` 中的「目录结构明细」。

## 4. 顶层目录速览

- `studio/`：Python 后端（入口 `python -m studio --workspace <路径>`）
- `web/`：工作室前端静态资源（接口见 `docs/api.md`）
- `desktop/`：macOS 原生桌面壳（构建脚本 `scripts/build_mac_app.py`）
- `tests/`：pytest 自动化测试（不调用真实 AI）；`scripts/smoke.py`：真实三家连通测试
- `docs/`：文档与进度记录（`progress.md` / `api.md` / `protocols.md` / `research.md`）
