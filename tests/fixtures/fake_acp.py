"""假的 agy acp（ACP JSON-RPC）。

环境变量：FAKE_LOG 记录收到的请求；FAKE_MODE：init_fail | load_fail | load_null | load_nomodels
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


MODELS = {"availableModels": [{"modelId": "g1", "name": "G1"}]}
prompt_id = None
prompt_session = None
prompts = 0


def update(kind, **fields):
    out({"method": "session/update", "params": {"sessionId": prompt_session, "update": {
        "sessionUpdate": kind, **fields}}})


def reply(text):
    update("agent_message_chunk", content={"type": "text", "text": text})


for line in sys.stdin:
    msg = json.loads(line)
    method, mid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
    log({"method": method, "params": p})
    if method == "session/cancel" and prompt_id is not None:
        out({"id": prompt_id, "result": {"stopReason": "cancelled"}})
        prompt_id = None
    if method is None and mid == "permission" and prompt_id is not None:
        answer = (msg.get("result") or {}).get("outcome") or {}
        log({"permission_answer": answer})
        assert answer.get("optionId") == "reject" or answer.get("outcome") == "cancelled"
        if MODE == "denied_wait_cancel":
            continue
        if MODE == "denied_recovers":
            time.sleep(.04)
            reply("原回合已回退到文字")
        if MODE == "denied_error":
            out({"id": prompt_id, "error": {"code": -1, "message": "Command permission denied"}})
        else:
            reason = "cancelled" if MODE in ("denied_cancelled", "denied_twice") else "end_turn"
            out({"id": prompt_id, "result": {"stopReason": reason}})
        prompt_id = None
        continue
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
        prompts += 1
        prompt_session = p["sessionId"]
        if MODE.startswith("denied_") and (prompts == 1 or MODE == "denied_twice"):
            prompt_id = mid
            update("agent_thought_chunk", content={"type": "text", "text": "private thought"})
            update("tool_call", title="模拟命令")
            options = [{"optionId": "allow", "kind": "allow_once"}]
            if MODE != "denied_cancelled":
                options.append({"optionId": "reject", "kind": "reject_once"})
            out({"id": "permission", "method": "session/request_permission", "params": {
                "sessionId": prompt_session, "options": options,
            }})
            continue
        reply("补充的文字回答" if MODE.startswith("denied_") else "hi")
        out({"id": mid, "result": {"stopReason": "end_turn"}})
    else:
        out({"id": mid, "result": {}})
