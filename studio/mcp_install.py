"""跨端消息总线 MCP（triad_bus）的配置生成与外部桌面端一键注册/卸载。

- 工作室内：生成临时 mcp-config JSON / CLI flags，仅作用于工作室启动的子 CLI（scope=studio）；
- 外部桌面端：按用户点击才写入/移除各家全局 MCP 配置（scope=desktop），绝不擅自修改用户配置。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from .bus import DESKTOP_BUS_SOCK, STUDIO_BUS_SOCK
from .config import AGENTS, CLI_PATHS, DISPLAY

MCP_SERVER_NAME = "triad_bus"
# Antigravity 的 ACP 无法屏蔽用户级 MCP：若用户已在全局注册桌面域 triad_bus，同名会盖掉工作室临时挂载的讨论室总线，
# 因此给 Antigravity 的讨论室挂载换一个独立名字（提示词在适配器边界翻译）。
AGY_STUDIO_SERVER_NAME = "triad_room"
STUDIO_MCP_TOOLS = (
    f"mcp__{MCP_SERVER_NAME}__list_peers",
    f"mcp__{MCP_SERVER_NAME}__send_message",
    f"mcp__{MCP_SERVER_NAME}__read_message",
    f"mcp__{MCP_SERVER_NAME}__read_conclusion",
    f"mcp__{MCP_SERVER_NAME}__start_discussion",
    f"mcp__{MCP_SERVER_NAME}__start_coding",
)
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def bus_command(
    *,
    scope: str,
    sock_path: Path | None = None,
    room_id: int | None = None,
    agent: str = "",
    workspace: Path | str | None = None,
) -> tuple[str, list[str], dict[str, str]]:
    """返回启动 triad_bus stdio MCP 服务的 (command, args, env)。"""
    python_exe = sys.executable
    eff_sock = sock_path or (STUDIO_BUS_SOCK if scope == "studio" else DESKTOP_BUS_SOCK)
    args = ["-u", "-m", "studio.mcp_bus", "--scope", scope, "--sock", str(eff_sock)]
    if room_id is not None:
        args += ["--room", str(room_id)]
    if agent:
        args += ["--agent", agent]
    if workspace:
        args += ["--workspace", str(Path(workspace).expanduser().resolve())]
    env = {"PYTHONPATH": str(PROJECT_ROOT)}
    return python_exe, args, env


def write_claude_bus_config(
    target_dir: Path,
    *,
    sock_path: Path,
    room_id: int,
    agent: str = "claude",
    workspace: Path | str | None = None,
) -> Path:
    """为工作室内 Claude 写入专属 mcp-config JSON（配合 --strict-mcp-config 只放行 triad_bus）。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    cmd, args, env = bus_command(
        scope="studio", sock_path=sock_path, room_id=room_id, agent=agent, workspace=workspace
    )
    cfg = {
        "mcpServers": {
            MCP_SERVER_NAME: {
                "command": cmd,
                "args": args,
                "env": env,
            }
        }
    }
    path = target_dir / f"mcp-bus-room-{room_id}-{agent}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def codex_bus_flags(
    *,
    sock_path: Path,
    room_id: int,
    agent: str = "codex",
    workspace: Path | str | None = None,
) -> list[str]:
    """生成给 codex app-server 挂载 triad_bus 的 -c 参数（TOML 字面量）。"""
    cmd, args, env = bus_command(
        scope="studio", sock_path=sock_path, room_id=room_id, agent=agent, workspace=workspace
    )
    args_toml = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    env_toml = "{" + ", ".join(f"{json.dumps(k)} = {json.dumps(v)}" for k, v in env.items()) + "}"
    return [
        "-c", f"mcp_servers.{MCP_SERVER_NAME}.command={json.dumps(cmd)}",
        "-c", f"mcp_servers.{MCP_SERVER_NAME}.args={args_toml}",
        "-c", f"mcp_servers.{MCP_SERVER_NAME}.env={env_toml}",
        "-c", f"mcp_servers.{MCP_SERVER_NAME}.enabled=true",
        # 仅对这个临时挂载的工作室内部总线免审批（codex 默认会对 MCP 工具调用发起审批，而 app-server 无人应答）
        "-c", f'mcp_servers.{MCP_SERVER_NAME}.default_tools_approval_mode="approve"',
    ]


def agy_bus_server(
    *,
    sock_path: Path,
    room_id: int,
    agent: str = "antigravity",
    workspace: Path | str | None = None,
) -> dict[str, Any]:
    """生成传给 agy acp session/new|load 的 mcpServers 条目。"""
    cmd, args, env = bus_command(
        scope="studio", sock_path=sock_path, room_id=room_id, agent=agent, workspace=workspace
    )
    return {
        "name": AGY_STUDIO_SERVER_NAME,
        "command": cmd,
        "args": args,
        "env": [{"name": k, "value": v} for k, v in env.items()],
    }


# ---- 外部桌面端 / 终端 CLI 一键注册与状态检查（严格 scope=desktop） ----

def _claude_json_path() -> Path:
    return Path.home() / ".claude.json"


def _codex_toml_path() -> Path:
    codex_home = os.environ.get("CODEX_HOME")
    return (Path(codex_home).expanduser() if codex_home else Path.home() / ".codex") / "config.toml"


def _agy_mcp_path() -> Path:
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def desktop_mcp_status() -> dict[str, Any]:
    """检查外部 Claude / Codex / Antigravity 是否已注册 triad_bus（desktop 域）。"""
    out: dict[str, Any] = {}
    # Claude
    c_cfg = _read_json(_claude_json_path())
    c_srv = (c_cfg.get("mcpServers") or {}).get(MCP_SERVER_NAME)
    out["claude"] = {
        "agent": "claude",
        "name": DISPLAY["claude"],
        "installed": isinstance(c_srv, dict),
        "config_path": str(_claude_json_path()),
        "scope": "desktop",
    }
    # Codex
    cx_installed = False
    cx_path = _codex_toml_path()
    if cx_path.is_file():
        try:
            cx_data = tomllib.loads(cx_path.read_text(encoding="utf-8"))
            cx_installed = isinstance((cx_data.get("mcp_servers") or {}).get(MCP_SERVER_NAME), dict)
        except (OSError, tomllib.TOMLDecodeError):
            pass
    out["codex"] = {
        "agent": "codex",
        "name": DISPLAY["codex"],
        "installed": cx_installed,
        "config_path": str(cx_path),
        "scope": "desktop",
    }
    # Antigravity
    a_cfg = _read_json(_agy_mcp_path())
    a_srv = (a_cfg.get("mcpServers") or {}).get(MCP_SERVER_NAME)
    out["antigravity"] = {
        "agent": "antigravity",
        "name": DISPLAY["antigravity"],
        "installed": isinstance(a_srv, dict),
        "config_path": str(_agy_mcp_path()),
        "scope": "desktop",
    }
    return out


def set_desktop_mcp(agent: str, enabled: bool, sock_path: Path = DESKTOP_BUS_SOCK) -> dict[str, Any]:
    """为指定外部桌面端 CLI 注册或移除 triad_bus（仅限 desktop 域，不触碰工作室内隔离）。"""
    if agent not in AGENTS:
        raise ValueError(f"未知客户端：{agent}")
    cmd, args, env = bus_command(scope="desktop", sock_path=sock_path, agent=agent)

    if agent == "claude":
        path = _claude_json_path()
        data = _read_json(path)
        servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
        if enabled:
            servers[MCP_SERVER_NAME] = {"type": "stdio", "command": cmd, "args": args, "env": env}
        else:
            servers.pop(MCP_SERVER_NAME, None)
        data["mcpServers"] = servers
        _write_json_atomic(path, data)
    elif agent == "antigravity":
        path = _agy_mcp_path()
        data = _read_json(path)
        servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
        if enabled:
            servers[MCP_SERVER_NAME] = {"command": cmd, "args": args, "env": env}
        else:
            servers.pop(MCP_SERVER_NAME, None)
        data["mcpServers"] = servers
        _write_json_atomic(path, data)
    elif agent == "codex":
        cli = CLI_PATHS["codex"]
        if enabled:
            # 先移除旧同名条目再添加，保证幂等更新
            subprocess.run([cli, "mcp", "remove", MCP_SERVER_NAME], capture_output=True, timeout=20, check=False)
            res = subprocess.run(
                [cli, "mcp", "add", MCP_SERVER_NAME, "--env", f"PYTHONPATH={PROJECT_ROOT}", "--", cmd, *args],
                capture_output=True, text=True, timeout=20, check=False,
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "codex mcp add 失败")
        else:
            subprocess.run([cli, "mcp", "remove", MCP_SERVER_NAME], capture_output=True, timeout=20, check=False)

    return desktop_mcp_status()
