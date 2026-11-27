import asyncio
import gc
import sys
from pathlib import Path

import pytest

from studio.adapters.base import read_json_lines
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


async def test_request_timeout_does_not_leak_pending(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    with pytest.raises(asyncio.TimeoutError):
        await rpc.request("ignore", {}, timeout=0.3)
    assert rpc._pending == {}
    await pm.terminate(proc)


async def test_send_failure_does_not_leak_pending(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    await rpc.notify("exit")
    assert (await rpc.notifications.get())["method"] == "__closed__"
    with pytest.raises(ConnectionError):
        await rpc.request("echo", {}, timeout=2)
    assert rpc._pending == {}
    await pm.terminate(proc)


async def test_reader_survives_malformed_responses(tmp_path):
    pm, proc, rpc = await make(tmp_path)
    with pytest.raises(JsonRpcError, match="oops"):
        await rpc.request("bad_error", {}, timeout=5)
    assert await rpc.request("echo", {"x": 2}, timeout=5) == {"x": 2}
    await pm.terminate(proc)


async def test_unserialisable_handler_result_gets_internal_error(tmp_path):
    async def handler(method, params):
        return {"bad": object()}

    pm, proc, rpc = await make(tmp_path, handler)
    await rpc.request("ask_client", {})
    note = await asyncio.wait_for(rpc.notifications.get(), 5)
    assert note["method"] == "client_answered" and note["params"]["error"]["code"] == -32603
    await pm.terminate(proc)


async def test_answer_after_close_is_silent(tmp_path):
    loop = asyncio.get_running_loop()
    errors = []
    loop.set_exception_handler(lambda l, ctx: errors.append(ctx))
    release = asyncio.Event()

    async def handler(method, params):
        await release.wait()
        return {"ok": 1}

    pm, proc, rpc = await make(tmp_path, handler)
    await rpc.request("ask_client", {})
    assert len(rpc._answer_tasks) == 1
    await rpc.notify("exit")
    while (await rpc.notifications.get())["method"] != "__closed__":
        pass
    release.set()
    for _ in range(50):
        if not rpc._answer_tasks:
            break
        await asyncio.sleep(0.02)
    assert not rpc._answer_tasks
    gc.collect()
    await asyncio.sleep(0)
    assert errors == []
    await pm.terminate(proc)


async def test_read_json_lines_skips_overlong_line():
    reader = asyncio.StreamReader(limit=64)
    reader.feed_data(b'{"big": "' + b"x" * 500 + b'"}\n{"ok": 1}\n')
    reader.feed_eof()
    assert [m async for m in read_json_lines(reader)] == [{"ok": 1}]
