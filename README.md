# Triad Studio

A local-first multi-AI brainstorming and collaborative coding studio. Bring **Claude**, **Codex**, and **Antigravity** into the same workspace to debate ideas, reach structured conclusions, and write code together—powered directly by your existing CLI subscriptions with zero extra API keys and zero background daemons.

---

## Key Features

- **Multi-AI Discussion Room**
  - Address one, several, or all agents via `@claude`, `@codex`, `@antigravity` (`@agy` / `@gemini`), or let agents cross-mention and take turns.
  - Run structured multi-round discussions with `/discuss` (`/讨论`), automatically summarizing conclusions and persisting per-workspace shared memory.
  - Built-in recycle bin for rooms, conclusions, and native agent chat records (recoverable delete or permanent wipe).

- **Collaborative Coding (3 Modes)**
  - **Serial Pipeline**: Assign roles across agents (plan, implement, test, review, docs) with per-agent permission overrides and multi-step review loops, isolated inside a task `git worktree` by default.
  - **Lead Mode**: Appoint one lead agent to delegate tasks via `@mentions`, review member submissions, and report back to you.
  - **Parallel Coding**: Dispatch independent tasks to multiple agents simultaneously in isolated `git worktree` branches, inspect collapsible unified diffs per file, run read-only conflict pre-checks (`git merge-tree`), and safely merge with automatic rollback on conflict.

- **Unified CLI Experience & Extensions Center**
  - 16+ cross-agent slash commands (`/plan`, `/review`, `/diff`, `/compact`, `/clear`, `/context`, `/status`, `/perm`, `/memory`, `/skills`, `/help`, etc.) with live `@` and `/` autocomplete.
  - Real-time context window telemetry (input/output tokens, cache read/write hit rates, and context usage meters) persisted in SQLite.
  - Project-scoped **Extensions Center** to inspect Skills, Plugins, and MCP servers across all three CLIs (global configs strictly read-only with secret redaction; edits strictly scoped to the active project).

- **Obsidian Prism UI & Native macOS App**
  - Four crafted light/dark themes, live streaming tool-call activity inspection, offline Markdown rendering, and per-agent model & reasoning effort controls.
  - Lightweight native macOS desktop shell (`desktop/StudioApp.swift`, AppKit + WKWebView, zero third-party GUI dependencies).

- **Strict Process Lifecycle Guarantees**
  - Every AI CLI process runs inside an isolated process group supervised by `studio/watchdog.py`.
  - Whether exited normally, closed via desktop window, or killed unexpectedly (`SIGKILL`), all spawned AI and MCP subprocesses terminate cleanly with no lingering daemons.

---

## Requirements

- **Python** 3.11+ (tested on Python 3.13)
- **Git** (required for worktree-isolated collaborative coding)
- At least one of the following local AI CLIs signed in with your own subscription:
  - **Claude Code**: `claude`
  - **Codex CLI**: `codex` (or `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` on macOS)
  - **Antigravity CLI**: `agy`

---

## Quick Start

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

### 2. Launch the Studio (Web UI)

```bash
python -m studio --workspace /path/to/your/project
```

Options:
- `--workspace PATH`: Target project directory where the agents work (defaults to the most recent workspace or current directory).
- `--port PORT`: Local HTTP port (default `8765`, pass `0` for auto-assigned free port).
- `--no-browser`: Start the server without automatically opening a browser tab.

Press `Ctrl+C` in the terminal to stop the studio and cleanly terminate all spawned AI processes.

### 3. Build the Native macOS App (Optional)

Requires macOS with Xcode Command Line Tools (`swiftc`):

```bash
python scripts/build_mac_app.py
# Or build and install to /Applications:
python scripts/build_mac_app.py --install
```

---

## Testing

The test suite uses fake adapters and does not call real AI CLIs or consume quota:

```bash
pytest -q
```

To verify real CLI connectivity (consumes a small amount of quota):

```bash
python scripts/smoke.py
```

---

## Project Structure

```text
studio/                 FastAPI backend, WebSocket hub, & agent runtime
  adapters/             Persistent adapters for Claude, Codex, and Antigravity
  procman.py            Subprocess lifecycle manager & process-group isolation
  watchdog.py           Orphan-proof process watchdog (cleans up on crash/kill)
  room.py               Discussion room runtime & multi-agent orchestration
  discussion.py         Structured multi-round discussion engine
  coding.py             Serial, Lead, and Parallel collaborative coding engine
  worktree.py           Git worktree isolation, diff snapshots, & safe merges
  commands.py           Unified cross-CLI slash command engine
  extensions.py         Skill / Plugin / MCP discovery & project-level isolation
  usage.py              Context window & token/cache telemetry normalization
  context.py            Context slimming & large output/diff archival
  memory.py             Shared workspace memory & conclusions
  store.py              SQLite persistence
  server.py             REST API & WebSocket server
web/                    Zero-build frontend (HTML/CSS/JS + offline markdown-it)
desktop/                Native macOS desktop shell (Swift + AppKit + WKWebView)
scripts/                macOS app builder & real-CLI smoke tests
tests/                  Pytest unit and integration test suite
docs/                   API reference, protocol notes, & design docs
```

---

## Documentation

- [API Reference](docs/api.md)
- [Agent Protocol Notes](docs/protocols.md)
- [Research Notes](docs/research.md)
