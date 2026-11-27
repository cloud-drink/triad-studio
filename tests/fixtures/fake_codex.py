"""假的 codex：支持 `mcp list --json` 与 `app-server`（JSON-RPC）。

环境变量：FAKE_LOG 记录命令行；FAKE_MCP 逗号分隔的 MCP 名称；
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
    names = [n for n in os.environ.get("FAKE_MCP", "").split(",") if n]
    print(json.dumps([{"name": n, "enabled": True} for n in names]))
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
        out({"method": "item/agentMessage/delta", "params": {"threadId": th, "turnId": tid, "delta": "新"}})
        out({"method": "turn/completed", "params": {"threadId": th, "turn": {"id": tid, "status": "completed"}}})
    elif method == "turn/interrupt":
        out({"id": mid, "result": {}})
        out({"method": "turn/completed", "params": {"threadId": p["threadId"],
             "turn": {"id": p["turnId"], "status": "interrupted"}}})
