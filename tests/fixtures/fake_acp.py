"""假的 agy acp（ACP JSON-RPC）。

环境变量：FAKE_LOG 记录收到的请求；FAKE_MODE：init_fail | load_fail | load_null | load_nomodels
"""
import json
import os
import sys

MODE = os.environ.get("FAKE_MODE", "")


def out(obj):
    print(json.dumps(obj), flush=True)


def log(obj):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a") as f:
            f.write(json.dumps(obj) + "\n")


MODELS = {"availableModels": [{"modelId": "g1", "name": "G1"}]}

for line in sys.stdin:
    msg = json.loads(line)
    method, mid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
    log({"method": method, "params": p})
    if mid is None:
        continue
    if method == "initialize":
        if MODE == "init_fail":
            out({"id": mid, "error": {"code": -1, "message": "init boom"}})
        else:
            out({"id": mid, "result": {"agentCapabilities": {"loadSession": True}}})
    elif method == "session/load":
        if MODE == "load_fail":
            out({"id": mid, "error": {"code": -1, "message": "unknown session"}})
        elif MODE == "load_null":
            out({"id": mid, "result": None})
        elif MODE == "load_nomodels":
            out({"id": mid, "result": {}})
        else:
            out({"id": mid, "result": {"models": MODELS}})
    elif method == "session/new":
        out({"id": mid, "result": {"sessionId": "s-new", "models": MODELS}})
    elif method == "session/set_model":
        if p.get("modelId") == "bad":
            out({"id": mid, "error": {"code": -1, "message": "unknown model"}})
        else:
            out({"id": mid, "result": {}})
    elif method == "session/prompt":
        out({"method": "session/update", "params": {"sessionId": p["sessionId"], "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}}})
        out({"id": mid, "result": {"stopReason": "end_turn"}})
    else:
        out({"id": mid, "result": {}})
