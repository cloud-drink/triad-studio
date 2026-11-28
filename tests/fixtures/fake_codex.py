"""假的 codex：支持 `mcp list --json` 与 `app-server`（JSON-RPC）。

环境变量：FAKE_LOG 记录命令行；FAKE_MCP* 逗号分隔的 MCP 名称（见下）；
FAKE_MODE：resume_fail | late | slow_start
"""
import json
import os
import sys
import time

MODE = os.environ.get("FAKE_MODE", "")


def out(obj):
    print(json.dumps(obj), flush=True)


def log(obj):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a") as f:
            f.write(json.dumps(obj) + "\n")


log({"argv": sys.argv[1:]})

if sys.argv[1:3] == ["mcp", "list"]:
    def env_list(k):
        return [n for n in os.environ.get(k, "").split(",") if n]
    # FAKE_MCP 启用；FAKE_MCP_OFF 本来就是关的；FAKE_MCP_STUBBORN 不听 -c；
    # FAKE_MCP_PLUGIN 是插件带的（只认 plugins.*.mcp_servers.<名> 形式）
    off = set()
    for i, a in enumerate(sys.argv):
        if a == "-c" and i + 1 < len(sys.argv) and sys.argv[i + 1].endswith(".enabled=false"):
            off.add(sys.argv[i + 1][:-len(".enabled=false")])
    rows = []
    for n in env_list("FAKE_MCP") + env_list("FAKE_MCP_PLUGIN"):
        plugin = n in env_list("FAKE_MCP_PLUGIN")
        hit = any(k.startswith("plugins.") and k.endswith(f".mcp_servers.{n}") for k in off) if plugin \
            else f"mcp_servers.{n}" in off
        rows.append({"name": n, "enabled": n in env_list("FAKE_MCP_STUBBORN") or not hit})
    rows += [{"name": n, "enabled": False} for n in env_list("FAKE_MCP_OFF")]
    print(json.dumps(rows))
    sys.exit(0)

turns = 0
for line in sys.stdin:
    msg = json.loads(line)
    method, mid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
    log({"method": method, "params": p})
    if method == "initialize":
        out({"id": mid, "result": {}})
    elif method == "thread/resume":
        if MODE == "resume_fail":
            out({"id": mid, "error": {"code": -1, "message": "no such thread"}})
        else:
            out({"id": mid, "result": {"thread": {"id": p["threadId"]}}})
    elif method == "thread/start":
        out({"id": mid, "result": {"thread": {"id": "t-new"}}})
    elif method in ("thread/archive", "thread/unarchive", "thread/delete"):
        if p.get("threadId") == "gone":
            out({"id": mid, "error": {"code": -1, "message": "thread not found"}})
        else:
            out({"id": mid, "result": {}})
    elif method == "model/list":
        out({"id": mid, "result": {"data": [{"id": "m1", "displayName": "M1"}]}})
    elif method == "turn/start":
        turns += 1
        tid = f"turn-{turns}"
        th = p["threadId"]
        if MODE == "late" and turns == 1:
            out({"id": mid, "result": {"turn": {"id": tid}}})
            continue  # 这一轮被调用方放弃
        if MODE == "late" and turns == 2:  # 上一轮的迟到通知
            out({"method": "item/agentMessage/delta", "params": {"threadId": th, "turnId": "turn-1", "delta": "旧"}})
            out({"method": "turn/completed", "params": {"threadId": th, "turn": {"id": "turn-1", "status": "completed"}}})
        if MODE == "slow_start":
            time.sleep(0.5)
            out({"id": mid, "result": {"turn": {"id": tid}}})
            continue  # 等 turn/interrupt
        out({"id": mid, "result": {"turn": {"id": tid}}})
        if MODE == "summary":
            assert p["summary"] == "auto"
            out({"method": "item/reasoning/summaryTextDelta", "params": {
                "threadId": th, "turnId": tid, "delta": "可读摘要"}})
        out({"method": "item/agentMessage/delta", "params": {"threadId": th, "turnId": tid, "delta": "新"}})
        out({"method": "turn/completed", "params": {"threadId": th, "turn": {"id": tid, "status": "completed"}}})
    elif method == "turn/interrupt":
        out({"id": mid, "result": {}})
        out({"method": "turn/completed", "params": {"threadId": p["threadId"],
             "turn": {"id": p["turnId"], "status": "interrupted"}}})
