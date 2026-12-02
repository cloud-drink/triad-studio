"""triad_bus：零外部依赖的 stdio MCP 中继服务器。

用法：
- 工作室内：python -m studio.mcp_bus --scope studio --room 1 --agent claude --sock ~/.ai-studio/bus.sock
- 外部桌面端：python -m studio.mcp_bus --scope desktop --agent claude --sock ~/.ai-studio/bus.sock

工作机制：
- 仅做 MCP JSON-RPC 2.0 (stdio) <-> 本地 Unix Domain Socket 的薄转发，不拉起任何后台守护进程；
- 工作室未运行时返回清晰提示，绝不崩溃或阻塞客户端。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "triad_bus", "version": "1.0.0"}
DESKTOP_SOCK = Path.home() / ".ai-studio" / "desktop-bus.sock"
STUDIO_SOCK = Path.home() / ".ai-studio" / "studio-bus.sock"


SCOPE_INSTRUCTIONS = {
    "studio": (
        "AI 脑力工作室讨论室内部协作总线。send_message 给同伴发精简要点（大段内容用 refs 给路径）；"
        "read_message / read_conclusion 按需回看；start_discussion / start_coding 由你自主把自由对话"
        "切换为结构化讨论或多人协作写代码，切换后简短告知用户并结束本轮。"
    ),
    "desktop": (
        "本机外部桌面/终端 AI 会话之间的协作总线（与工作室讨论室隔离）。"
        "read_message 拉取未读，send_message 回复（带 reply_to 锁定原会话）。"
    ),
}


def _tools_for(scope: str) -> list[dict[str, Any]]:
    if scope == "studio":
        return [
            {
                "name": "list_peers",
                "description": "查看当前讨论室里另外两位 AI 同伴的在线与忙碌状态（不含外部桌面会话）。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "send_message",
                "description": (
                    "主动向同讨论室的另一位 AI 发送一条精简协作消息。由你自行提炼要点发送，无需复制全文；"
                    "大段代码或产物请把路径填进 refs，让对方按需读取。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "to": {
                            "type": "string",
                            "enum": ["claude", "codex", "antigravity"],
                            "description": "接收消息的同伴 ID（claude / codex / antigravity）。",
                        },
                        "summary": {
                            "type": "string",
                            "description": "精炼的消息正文（建议 1-5 句话，说清结论、请求或需要核对的具体点）。",
                        },
                        "refs": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选：关联的工作区文件路径（如 scripts/run.py:40-90），供对方按需读取。",
                        },
                        "reply_to": {
                            "type": "string",
                            "description": "可选：回复某条收到的跨端消息 ID（如 bus-xxxxxxxxxx）。",
                        },
                        "expect_reply": {
                            "type": "boolean",
                            "description": "可选：是否期望对方回复，默认 true。",
                        },
                        "request_id": {
                            "type": "string",
                            "description": "可选：幂等请求 ID，防止重复投递。",
                        },
                    },
                    "required": ["to", "summary"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "read_message",
                "description": "按需查看讨论室最近几条消息摘要，或按 msg_id 读取某条完整消息原文。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "msg_id": {"type": "string", "description": "可选：消息 ID（数字或 bus-xxx）；省略则返回最近消息摘要。"},
                        "recent": {"type": "integer", "description": "可选：返回最近几条消息摘要（1-15，默认 5）。"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "start_discussion",
                "description": (
                    "把当前自由对话切换为「结构化讨论」：多位 AI 先独立提案、再多轮互评，最后整理结论存档。"
                    "适合开放性、需要多方观点权衡的问题（方案选型、架构取舍、设计评审等）。"
                    "调用后请用一两句话告诉用户已发起讨论并结束本轮；讨论会在你本轮结束后自动开始。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "讨论议题（提炼用户诉求，写清目标与约束）。"},
                        "agents": {
                            "type": "array",
                            "items": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
                            "description": "可选：参与的 AI（至少 2 位），默认三位全员。",
                        },
                        "rounds": {"type": "integer", "description": "可选：最多轮数 1-5，默认按设置。"},
                        "reason": {"type": "string", "description": "可选：一句话说明为何切换到讨论（展示给用户）。"},
                    },
                    "required": ["question"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "start_coding",
                "description": (
                    "把当前自由对话切换为「协作写代码」：由工作室编排多位 AI 分工改代码并审阅合并。"
                    "mode=serial 串行流水线（编写→评审→修改）；leader 领导模式（leader 统筹派活、成员执行、验收汇报）；"
                    "parallel 并行（每位 AI 在独立 git worktree 各做一份，用户择优合并，需 Git 仓库）。"
                    "仅在任务较大或明显受益于多人协作时调用；小改动请直接自己完成。调用后简短告知用户分工并结束本轮。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task": {"type": "string", "description": "写代码总任务（写清目标、范围、验收标准）。"},
                        "mode": {"type": "string", "enum": ["serial", "leader", "parallel"], "description": "协作模式，默认 serial。"},
                        "agents": {
                            "type": "array",
                            "items": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
                            "description": "可选：参与的 AI，默认全员；serial 模式第一位为主写。",
                        },
                        "leader": {"type": "string", "enum": ["claude", "codex", "antigravity"], "description": "可选：leader 模式的总负责人。"},
                        "agent_tasks": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                            "description": "可选：parallel 模式下按 AI 分配的独立子任务，如 {\"codex\": \"写后端\"}。",
                        },
                        "rounds": {"type": "integer", "description": "可选：最多轮数 1-5。"},
                        "reason": {"type": "string", "description": "可选：一句话说明分工理由（展示给用户）。"},
                    },
                    "required": ["task"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "read_conclusion",
                "description": "按需列出或读取当前工作区 .studio/conclusions/ 中的讨论结论文档。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "可选：结论文件名（*.md）；省略则返回结论列表。"},
                    },
                    "additionalProperties": False,
                },
            },
        ]

    return [
        {
            "name": "list_peers",
            "description": "查看当前本机已接入 triad_bus 的其他外部桌面/终端 AI 会话（与工作室讨论室严格隔离）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {
                        "type": "string",
                        "description": "可选：当前项目工作区绝对路径（若客户端未自动传递工作区目录时可显式传入）。",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "send_message",
            "description": (
                "向另一外部桌面/终端 AI 会话发送一条精简协作消息（仅在外部桌面域内传递）。"
                "带 reply_to 会自动锁定回原对方会话；若用户说明对方换了新会话、旧会话已删除或收不到消息，"
                "请省略 reply_to 并直接把 to 设为客户端名（claude / codex / antigravity）投递到同项目待领槽。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "description": "目标会话 peer_id（来自 list_peers），或客户端名 claude / codex / antigravity（切换新会话时请直接传客户端名）。",
                    },
                    "summary": {"type": "string", "description": "精炼的消息正文。"},
                    "refs": {"type": "array", "items": {"type": "string"}, "description": "可选：关联文件路径列表。"},
                    "reply_to": {
                        "type": "string",
                        "description": "可选：回复的消息 ID（bus-xxx，用于继续与同一会话 1 对 1 通信；若对方换了新会话请勿传）。",
                    },
                    "request_id": {"type": "string", "description": "可选：幂等请求 ID。"},
                    "cwd": {
                        "type": "string",
                        "description": "可选：当前项目工作区绝对路径（用于按项目隔离待领消息）。",
                    },
                },
                "required": ["to", "summary"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_message",
            "description": "拉取发给当前外部桌面会话的未读消息收件箱（默认不传参数即可），或按 msg_id 读取某条历史消息。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "msg_id": {"type": "string", "description": "可选：指定消息 ID（bus-xxx）。"},
                    "recent": {
                        "type": "integer",
                        "description": "可选：仅在需要回溯本会话早前的收发历史时传入（1-20，仅限本会话且自动排除 inbox 重复项）；平时拉未读消息请勿传。",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "可选：当前项目工作区绝对路径（若客户端默认目录为 `/` 时可显式传入以精准领取同项目消息）。",
                    },
                },
                "additionalProperties": False,
            },
        },
    ]


def _extract_caller(client_hint: str, meta: dict[str, Any] | None, cwd_override: Any = None) -> dict[str, Any]:
    m = meta if isinstance(meta, dict) else {}
    client = (client_hint or "").lower()
    peer_id = ""
    if os.environ.get("CLAUDE_CODE_SESSION_ID"):
        client = client or "claude"
        peer_id = f"claude:{os.environ['CLAUDE_CODE_SESSION_ID']}"
    elif m.get("threadId"):
        client = client or "codex"
        peer_id = f"codex:{m['threadId']}"
    elif m.get("antigravity.google/conversation_id"):
        client = client or "antigravity"
        peer_id = f"antigravity:{m['antigravity.google/conversation_id']}"
    else:
        client = client or "unknown"
        peer_id = f"{client}:pid-{os.getppid()}"
    eff_cwd = cwd_override.strip() if isinstance(cwd_override, str) and cwd_override.strip() else os.getcwd()
    return {
        "client": client,
        "peer_id": peer_id,
        "pid": os.getppid(),
        "cwd": eff_cwd,
    }


def _call_bus(sock_path: Path, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    if not sock_path.exists():
        # desktop 域在工作室关闭时无缝退回到无常驻文件信箱，外部桌面端随时可互通并即时刷新原生 Mac 桌面小组件
        if payload.get("scope") == "desktop" and sock_path == DESKTOP_SOCK:
            from .bus import handle_desktop_file_rpc
            return handle_desktop_file_rpc(payload)
        return {"ok": False, "error": "AI 脑力工作室当前未运行，跨端消息总线已关闭。"}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
        line = b"".join(chunks).split(b"\n", 1)[0]
        if not line:
            return {"ok": False, "error": "消息总线未返回响应"}
        return json.loads(line.decode("utf-8"))
    except OSError as exc:
        if payload.get("scope") == "desktop" and sock_path == DESKTOP_SOCK:
            from .bus import handle_desktop_file_rpc
            return handle_desktop_file_rpc(payload)
        return {"ok": False, "error": f"无法连接 AI 脑力工作室消息总线（可能未启动）：{exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"总线通信异常：{exc}"}
    finally:
        try:
            s.close()
        except OSError:
            pass


def _read_message(stream) -> tuple[dict[str, Any] | None, str]:
    """兼容换行分隔 JSON 与 LSP Content-Length 帧格式。"""
    while True:
        raw = stream.readline()
        if not raw:
            return None, "jsonl"
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(b"content-length:"):
            try:
                length = int(line.split(b":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return (json.loads(body.decode("utf-8")) if body else None), "lsp"
        return json.loads(line.decode("utf-8")), "jsonl"


def _write_message(stream, msg: dict[str, Any], framing: str) -> None:
    data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
        stream.write(header + data)
    else:
        stream.write(data + b"\n")
    stream.flush()


def serve_stdio(
    scope: str,
    sock_path: Path,
    room_id: int | None,
    agent: str,
    workspace: str = "",
) -> None:
    tools = _tools_for(scope)
    valid_tools = {t["name"] for t in tools}
    in_bin = sys.stdin.buffer
    out_bin = sys.stdout.buffer

    while True:
        try:
            msg, framing = _read_message(in_bin)
        except Exception:
            break
        if msg is None:
            break
        if not isinstance(msg, dict):
            continue

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if req_id is None:
            # JSON-RPC notification（如 notifications/initialized），无需回复
            continue

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or PROTOCOL_VERSION)
            _write_message(out_bin, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_ver,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                    "instructions": SCOPE_INSTRUCTIONS.get(scope, ""),
                },
            }, framing)
        elif method == "ping":
            _write_message(out_bin, {"jsonrpc": "2.0", "id": req_id, "result": {}}, framing)
        elif method == "tools/list":
            _write_message(out_bin, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}, framing)
        elif method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            if name not in valid_tools:
                _write_message(out_bin, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"未知工具：{name}"},
                }, framing)
                continue
            rpc_req: dict[str, Any] = {
                "action": name,
                "scope": scope,
                **args,
            }
            if scope == "studio":
                rpc_req["room_id"] = room_id
                rpc_req["agent"] = agent
                if workspace:
                    rpc_req["workspace"] = workspace
            else:
                rpc_req["caller"] = _extract_caller(agent, meta, cwd_override=args.get("cwd"))
            res = _call_bus(sock_path, rpc_req)
            is_err = not bool(res.get("ok"))
            _write_message(out_bin, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                    "isError": is_err,
                },
            }, framing)
        else:
            _write_message(out_bin, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"不支持的方法：{method}"},
            }, framing)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="AI 脑力工作室 triad_bus MCP stdio 中继")
    p.add_argument("--scope", choices=("studio", "desktop"), default="desktop")
    p.add_argument("--room", type=int, default=None)
    p.add_argument("--agent", default="")
    p.add_argument("--sock", default="")
    p.add_argument("--workspace", default="")
    ns = p.parse_args(argv)
    default_sock = STUDIO_SOCK if ns.scope == "studio" else DESKTOP_SOCK
    sock_path = Path(ns.sock).expanduser() if ns.sock else default_sock
    serve_stdio(ns.scope, sock_path, ns.room, ns.agent, workspace=ns.workspace)


if __name__ == "__main__":
    main()
