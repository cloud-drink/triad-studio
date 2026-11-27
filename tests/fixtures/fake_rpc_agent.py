"""假的 JSON-RPC agent，用于测试 JsonRpcConnection。"""
import json
import sys


def out(obj):
    print(json.dumps(obj), flush=True)


for line in sys.stdin:
    msg = json.loads(line)
    method, mid = msg.get("method"), msg.get("id")
    if method == "echo":
        out({"jsonrpc": "2.0", "id": mid, "result": msg["params"]})
    elif method == "notify_me":
        out({"jsonrpc": "2.0", "method": "hello", "params": {"n": 1}})
        out({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "ask_client":
        out({"jsonrpc": "2.0", "id": "srv1", "method": "please", "params": {"q": 1}})
        out({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif mid == "srv1" and "method" not in msg:
        out({"jsonrpc": "2.0", "method": "client_answered", "params": {"result": msg.get("result"), "error": msg.get("error")}})
    elif method == "fail":
        out({"jsonrpc": "2.0", "id": mid, "error": {"code": -1, "message": "boom"}})
    elif method == "ignore":
        pass
    elif method == "bad_error":
        out({"jsonrpc": "2.0", "id": [mid], "result": {}})  # 不可哈希的 id
        out({"jsonrpc": "2.0", "id": mid, "error": "oops"})  # error 不是对象
    elif method == "exit":
        sys.exit(0)
