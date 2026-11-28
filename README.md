<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="Triad Studio Logo" />

# Triad Studio

**Local-First Multi-AI Brainstorming & Collaborative Coding Studio**

Bring **Claude**, **Codex**, and **Antigravity** into a single local workspace to debate architecture, synthesize conclusions, and ship code together — powered directly by your existing CLI subscriptions, with **zero API keys** and **zero background daemons**.

<p>
  <strong>English</strong> &nbsp;|&nbsp; <a href="README_CN.md">简体中文</a>
</p>

<p>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" /></a>
  <a href="#architecture"><img src="https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLite-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI + SQLite" /></a>
  <a href="#native-macos-app"><img src="https://img.shields.io/badge/macOS-Native%20App%20(Swift)-18191C?style=flat-square&logo=apple&logoColor=white" alt="macOS Native App" /></a>
  <a href="#reliability--safety"><img src="https://img.shields.io/badge/Lifecycle-Zero%20Background%20Daemons-2E7D32?style=flat-square" alt="Zero Background Daemons" /></a>
  <a href="#testing"><img src="https://img.shields.io/badge/Tests-329%20Pytest%20Passing-4F46E5?style=flat-square" alt="Tests Passing" /></a>
</p>

<p>
  <a href="#why-triad-studio">Why Triad Studio</a> •
  <a href="#product-showcase">Showcase</a> •
  <a href="#collaborative-coding-modes">Coding Modes</a> •
  <a href="#unified-slash-commands">Slash Commands</a> •
  <a href="#architecture">Architecture</a> •
  <a href="#quick-start">Quick Start</a>
</p>

<br />

<img src="docs/screenshots/hero-dark.png" alt="Triad Studio Obsidian Dark Workspace" width="100%" />

<sub><em>Obsidian Dark Theme — Multi-AI discussion with live code blocks, structured comparison tables, real-time context &amp; cache telemetry, and active worktree status.</em></sub>

</div>

---

## Why Triad Studio?

Single-agent coding tools lock you into one model's blind spots, while cloud multi-agent wrappers demand separate API keys and opaque billing. **Triad Studio** takes a different approach:

| Capability | Triad Studio | Typical Multi-Agent Wrappers |
|---|---|---|
| **Authentication** | Reuses your signed-in **Claude / Codex / Antigravity** CLIs directly | Requires separate API keys & metered billing |
| **Collaboration** | Shared room with `@mentions`, agent-to-agent cross-talk & `/discuss` | Isolated chats with manual copy-pasting |
| **Parallel Coding** | Native `git worktree` isolation + read-only `git merge-tree` precheck | Direct writes to one tree or fragile temp copies |
| **Extensions Safety** | Unified Skills / Plugins / MCP catalog; global configs strictly read-only | Unscoped edits or leaked credentials |
| **Process Hygiene** | Process-group watchdog (`setsid`) guarantees zero orphan processes on crash | Lingering CLI / MCP daemons after exit |
| **Desktop Footprint** | ~1.1 MB native Swift + AppKit + WKWebView macOS app (or zero-build Web UI) | Heavy Electron runtime |

---

## Product Showcase

### 1. Multi-AI Discussion Room & Unified Command Palette

Orchestrate **Claude**, **Codex**, and **Antigravity** side by side with `@mentions`, automatic turn relay, persistent per-workspace memory, and 16+ unified slash commands across all three CLIs. Switch seamlessly among four **Obsidian Prism** themes (*Warm Gallery Light*, *Daylight Crystal*, *Matte Graphite*, *Obsidian Dark*).

<div align="center">
  <img src="docs/screenshots/chat-light.png" alt="Warm Light Theme and Unified Slash Commands" width="96%" />
  <br />
  <sub><em>Warm Gallery Light Theme — Live <code>/</code> command autocomplete, Codex context &amp; cache hit-rate inspector, and shared workspace memory.</em></sub>
</div>

<br />

### 2. Collaborative Coding & Terminal-Grade Diff Review

Launch structured multi-agent coding tasks without risking your working branch. Review every agent's output in a **collapsible, colorized unified diff viewer**, verify conflicts via read-only `git merge-tree`, and merge safely with automatic rollback if anything changes under the hood.

<div align="center">
  <img src="docs/screenshots/coding-diff.png" alt="Parallel Worktree Coding and Collapsible Diff Review" width="96%" />
  <br />
  <sub><em>Parallel Coding — Three isolated git worktrees (Claude, Codex, Antigravity) ready for file-by-file terminal diff review and safe merge.</em></sub>
</div>

<br />

### 3. Project-Scoped Extensions Center (Skills · Plugins · MCP)

Inspect every Skill, Plugin, and MCP server installed across **Claude Code**, **Codex CLI**, and **Antigravity** in one unified directory. Global configurations are locked as **strictly read-only** (enforced with HTTP 403, path-traversal guards, and automatic secret redaction), while project-level extensions can be created and edited safely inside the active workspace.

<div align="center">
  <img src="docs/screenshots/extensions.png" alt="Extensions Center with Project and Global Isolation" width="96%" />
  <br />
  <sub><em>Daylight Crystal Theme — Unified Extensions Center separating editable project extensions from read-only global configs.</em></sub>
</div>

---

## Collaborative Coding Modes

Triad Studio separates **brainstorming** from **execution** and supports three battle-tested collaboration topologies:

| Mode | Topology | Isolation | Best For |
|---|---|---|---|
| **Serial Pipeline** | Multi-role chain (`Plan → Code → Test → Review → Docs`) with per-agent permission overrides & review loops | Dedicated task `git worktree` (optional direct write) | End-to-end feature delivery with built-in peer review |
| **Lead Mode** | One lead agent delegates via `@mentions`, inspects member outputs, and delivers a consolidated report | Dedicated task `git worktree` | Complex tasks needing dynamic delegation & acceptance checks |
| **Parallel Coding** | Multiple agents work simultaneously on independent subtasks in separate branches | Per-agent `git worktree` branches + `git merge-tree` precheck | Multi-module changes, competing implementations, or fast fan-out |

### Context Slimming & Session Continuity
- **Smart Context Archival (`studio/context.py`)**: Oversized replies and large diffs are automatically condensed into structured file summaries with on-demand `.patch` archive pointers, preventing context window blowouts.
- **Task Session Reuse**: Agents reuse their native `session_id` across review/fix rounds within a task (with automatic full-context fallback on reset).
- **Exact Token & Cache Telemetry (`studio/usage.py`)**: Normalizes native CLI usage streams (fresh input, cache write, cache read hit rate, output tokens, and remaining context window) across all three providers and persists snapshots in SQLite.

---

## Unified Slash Commands

Triad Studio blends conventions from Claude Code, Codex CLI, and Antigravity into one consistent `/` command bar (both English and Chinese aliases supported):

| Command | Alias | Description |
|---|---|---|
| `/discuss <topic> [rounds=3]` | `/讨论` | Start a structured multi-round discussion and save conclusions to `.studio/conclusions/` |
| `/code <task> [rounds=2]` | `/写代码` | Launch a serial multi-role coding pipeline in an isolated worktree |
| `/lead <task> @agent [rounds=3]` | `/领导写代码` | Appoint a lead agent to plan, delegate via `@mentions`, and verify results |
| `/parallel <task>` | `/并行写代码` | Run multiple agents in parallel across isolated `git worktree` branches |
| `/plan <goal>` | `/规划` | Generate a read-only implementation plan before touching code |
| `/review [scope]` | `/审查` | Trigger a structured code review against current workspace diffs |
| `/diff` | `/差异` | Inspect current repository diff summary inside the chat |
| `/compact [@agent]` | `/压缩` | Summarize conversation history into a fresh session to reclaim context window |
| `/clear [@agent]` | `/清空` | Reset agent session state and context counters while keeping chat history |
| `/context` | `/上下文` | Display exact context window usage, cache hit rates, and remaining budget |
| `/perm <read-only\|edit\|full>` | `/权限` | Switch live workspace permission tier while preserving active sessions |
| `/skills` / `/skill <name>` | `/技能` | List discovered project/global skills or invoke a skill directly |
| `/memory` | `/记忆` | View shared workspace memory entries |
| `/status` / `/help` | `/状态` / `/帮助` | Show workspace status, Git baseline, active processes, or full command reference |

---

## Architecture

Triad Studio uses a zero-build frontend paired with an async FastAPI backend that speaks each AI CLI's **native persistent protocol** (`Claude stream-json`, `Codex app-server JSON-RPC`, and `Antigravity ACP JSON-RPC`).

```mermaid
flowchart TB
    subgraph UI["Client Layer"]
        Web["Zero-Build Web UI<br/>HTML / CSS / JS + Offline markdown-it"]
        Mac["Native macOS App<br/>Swift + AppKit + WKWebView (~1.1 MB)"]
    end

    subgraph Core["FastAPI + WebSocket Backend (studio/)"]
        API["REST API &amp; WebSocket Hub"]
        Room["Room Runtime &amp; @Router"]
        Disc["Structured Discussion &amp; Memory"]
        Code["Coding Engine<br/>Serial · Lead · Parallel"]
        Cmd["Slash Command &amp; Extensions Engine"]
        Telem["Usage Telemetry &amp; Context Slimmer"]
        DB[("SQLite Store<br/>.studio/studio.db")]
    end

    subgraph Runtime["Isolation &amp; Process Supervision"]
        WT["Git Worktree Manager<br/>merge-tree Precheck &amp; Recovery"]
        PM["ProcessManager + watchdog.py<br/>setsid Process-Group Isolation"]
    end

    subgraph CLIs["Persistent Native AI CLI Adapters"]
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

## Reliability & Safety

- **Zero Orphan Processes**: Every AI CLI and its child MCP servers run inside an isolated `setsid` process group supervised by `studio/watchdog.py`. On normal shutdown, desktop window close, or even `SIGKILL`, the entire process tree is terminated within seconds.
- **Single-Instance Workspace Lock**: Uses `flock` on `.studio/.instance.lock` to prevent concurrent instances from corrupting SQLite or Git state (returns HTTP `409` on workspace switch collision).
- **Crash-Safe Merge State Machine**: Tracks `ready → merging → merged` with optimistic `HEAD` SHA verification and startup recovery that preserves dirty crash worktrees while cleaning empty orphans.
- **Automatic Storage Hygiene**: Rotates `.studio/logs/` at 5 MB and prunes expired `.studio/context/` archives (14 days / 50 MB cap, protecting active tasks).
- **Clean Deletion & Recycle Bin**: Recoverable soft delete or permanent wipe across rooms, conclusions, and native CLI session files.

---

## Quick Start

### Prerequisites

- **Python 3.11+** (tested on Python 3.13)
- **Git** (for worktree-isolated collaborative coding)
- At least one supported local AI CLI signed in with your own subscription:
  - **Claude Code**: `claude`
  - **Codex CLI**: `codex` (auto-detected on macOS at `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`)
  - **Antigravity CLI**: `agy`

### 1. Clone & Install

```bash
git clone https://github.com/cloud-drink/triad-studio.git
cd triad-studio
pip install -r requirements.txt
```

### 2. Run the Studio (Web UI)

```bash
python -m studio --workspace /path/to/your/project
```

| Flag | Default | Description |
|---|---|---|
| `--workspace PATH` | Recent / `.` | Project directory where the three agents collaborate |
| `--port PORT` | `8765` | Local HTTP listen port (`0` auto-assigns an available port) |
| `--no-browser` | `false` | Start backend without opening a browser tab automatically |

Press `Ctrl+C` in the terminal to exit gracefully and terminate all spawned AI subprocesses.

### Native macOS App

Build a lightweight (~1.1 MB), dependency-free native macOS desktop app using Apple's built-in `swiftc` + `AppKit` + `WKWebView`:

```bash
# Build into dist/
python scripts/build_mac_app.py

# Or build and install directly to /Applications
python scripts/build_mac_app.py --install
```

Closing the app window or pressing `Cmd+Q` gracefully shuts down the Python backend and cleans up all child AI processes — no menu-bar daemon or login item is ever installed.

---

## Testing

All 329 automated unit and integration tests run offline against fake adapters without calling real AI CLIs or consuming quota:

```bash
pytest -q
```

To verify real end-to-end connectivity across your signed-in CLIs (uses minimal quota):

```bash
python scripts/smoke.py
```

---

<details>
<summary><strong>Project Structure</strong> (click to expand)</summary>

```text
triad-studio/
├── studio/                  # FastAPI backend, WebSocket hub & multi-agent runtime
│   ├── adapters/            # Persistent native adapters (Claude, Codex, Antigravity)
│   ├── procman.py           # Subprocess lifecycle & setsid process-group manager
│   ├── watchdog.py          # Orphan-proof parent monitor & process-tree cleanup
│   ├── room.py              # Discussion room runtime & workspace locking
│   ├── discussion.py        # Structured multi-round /discuss engine
│   ├── coding.py            # Serial, Lead & Parallel collaborative coding engine
│   ├── worktree.py          # Git worktree isolation, diff snapshots & merge-tree precheck
│   ├── commands.py          # Unified cross-CLI slash command engine
│   ├── extensions.py        # Skill / Plugin / MCP discovery & read-only global isolation
│   ├── usage.py             # Context window & token/cache telemetry normalization
│   ├── context.py           # Context slimming & large output/diff archival
│   ├── memory.py            # Per-workspace shared memory & conclusions
│   ├── records.py           # Native CLI session file locator & cleanup
│   ├── trash.py             # Recycle bin for rooms, conclusions & records
│   ├── store.py             # SQLite persistence layer
│   └── server.py            # REST API & WebSocket server
├── web/                     # Zero-build frontend (HTML/CSS/JS + offline markdown-it)
├── desktop/                 # Native macOS desktop shell (StudioApp.swift)
├── scripts/                 # macOS .app builder & real-CLI smoke checks
├── tests/                   # 329 pytest unit & integration tests
└── docs/                    # API reference, agent protocol notes, research & screenshots
```

</details>

## Documentation

- [API Reference](docs/api.md) — REST & WebSocket contract
- [Protocol Notes](docs/protocols.md) — Claude `stream-json`, Codex `app-server`, and Antigravity `ACP` details
- [Research Notes](docs/research.md) — Multi-agent local studio landscape survey
