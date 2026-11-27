import sys
from pathlib import Path

import pytest

from studio.adapters.jsonrpc import JsonRpcConnection, JsonRpcError
from studio.procman import ProcessManager

FAKE = Path(__file__).parent / "fixtures" / "fake_rpc_agent.py"


async def make(tmp_path, on_request=None):
    pm = ProcessManager(tmp_path / "pids.json", tmp_path / "logs")
    proc = await pm.spawn([sys.executable, str(FAKE)], tmp_path, label="fake")
    return pm, proc, JsonRpcConnection(proc, on_request)


async def test_request_and_notification(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    assert await rpc.request("echo", {"a": 1}) == {"a": 1}
    await rpc.request("notify_me", {})
    note = await rpc.notifications.get()
    assert note["method"] == "hello" and note["params"] == {"n": 1}
    await pm.terminate(proc)


async def test_error_response(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    with pytest.raises(JsonRpcError, match="boom"):
        await rpc.request("fail", {})
    await pm.terminate(proc)


async def test_server_request_answered(tmp_path):
    async def handler(method, params):
        return {"ok": method} if method == "please" else None

    pm, proc, rpc = await make(tmp_path, handler)
    await rpc.request("ask_client", {})
    note = await rpc.notifications.get()
    assert note["method"] == "client_answered" and note["params"]["result"] == {"ok": "please"}
    await pm.terminate(proc)


async def test_unknown_server_request_gets_error(tmp_path):
    pm, proc, rpc = await make(tmp_path, None)
    await rpc.request("ask_client", {})
    note = await rpc.notifications.get()
    assert note["params"]["error"]["code"] == -32601
    await pm.terminate(proc)


async def test_process_exit_fails_pending_and_signals_closed(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    await rpc.notify("exit")
    note = await rpc.notifications.get()
    assert note["method"] == "__closed__"
    with pytest.raises(ConnectionError):
        await rpc.request("echo", {}, timeout=2)
    await pm.terminate(proc)
