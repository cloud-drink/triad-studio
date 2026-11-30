"""假的 claude -p stream-json。

环境变量：FAKE_LOG 记录命令行；FAKE_MODE：hang_init | interrupt
`--resume missing` 模拟找不到会话：立刻退出。
"""
import json
import os
import sys

MODE = os.environ.get("FAKE_MODE", "")
argv = sys.argv[1:]


def out(obj):
    print(json.dumps(obj), flush=True)


if os.environ.get("FAKE_LOG"):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps({"argv": argv}) + "\n")

session = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-new"
if session in ("missing", "unpersisted-hook-sess"):
    print(f"No conversation found with session ID: {session}", file=sys.stderr)
    sys.exit(1)

for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        sub = msg["request"]["subtype"]
        if sub == "initialize":
            if MODE == "hang_init":
                continue
            if MODE == "init_hook_session":
                out({"type": "system", "subtype": "hook_started", "session_id": "unpersisted-hook-sess"})
            out({"type": "control_response", "response": {"subtype": "success", "request_id": "init",
                 "response": {"models": [{"value": "opus", "displayName": "Opus"}]}}})
        elif sub == "interrupt":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": "interrupt"}})
            out({"type": "result", "subtype": "error_during_execution", "is_error": True,
                 "result": "", "session_id": session})
    elif msg.get("type") == "user":
        out({"type": "system", "subtype": "init", "session_id": session})
        if MODE == "interrupt":
            continue
        out({"type": "stream_event", "event": {"type": "content_block_delta",
             "delta": {"type": "text_delta", "text": "好"}}, "session_id": session})
        out({"type": "result", "subtype": "success", "is_error": False, "result": "好", "session_id": session})
