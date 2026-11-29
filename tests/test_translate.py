from pathlib import Path

from studio.adapters import antigravity, claude, codex, make_adapter


# Claude stream-json
def test_claude_models():
    raw = [{"value": "opus", "displayName": "Opus 5.5", "supportedEffortLevels": ["low", "max"]},
           {"value": "claude-haiku-4-5", "displayName": "Haiku 4.5", "supportedEffortLevels": None}]
    ms = claude.parse_models(raw)
    assert [(m.id, m.name, m.efforts) for m in ms] == [
        ("opus", "Opus 5.5", ["low", "max"]), ("claude-haiku-4-5", "Haiku 4.5", [])]


def test_claude_translate():
    delta = {"type": "stream_event", "event": {"type": "content_block_delta",
             "delta": {"type": "text_delta", "text": "你好"}}}
    tool = {"type": "stream_event", "event": {"type": "content_block_start",
            "content_block": {"type": "tool_use", "name": "Read"}}}
    ok = {"type": "result", "subtype": "success", "is_error": False, "result": "完整", "session_id": "s"}
    bad = {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "额度已用完"}
    assert claude.translate(delta).kind == "delta" and claude.translate(delta).text == "你好"
    assert claude.translate(tool).kind == "tool" and claude.translate(tool).text == "Read"
    assert claude.translate(ok).kind == "done" and claude.translate(ok).text == "完整"
    assert claude.translate(bad).kind == "error" and "额度" in claude.translate(bad).text
    assert claude.translate({"type": "system", "subtype": "init"}) is None


# Codex app-server
def test_codex_models_skip_hidden():
    data = [{"id": "gpt-6.2-sol", "displayName": "GPT-6.2-Sol", "hidden": False,
             "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "max"}]},
            {"id": "secret", "displayName": "x", "hidden": True, "supportedReasoningEfforts": []}]
    ms = codex.parse_models(data)
    assert [(m.id, m.name, m.efforts) for m in ms] == [("gpt-6.2-sol", "GPT-6.2-Sol", ["low", "max"])]


def test_codex_translate():
    t = codex.translate
    assert t({"method": "item/agentMessage/delta", "params": {"delta": "hi"}}).text == "hi"
    assert t({"method": "item/started", "params": {"item": {"type": "webSearch"}}}).kind == "tool"
    assert t({"method": "item/started", "params": {"item": {"type": "agentMessage"}}}) is None
    assert t({"method": "turn/completed", "params": {"turn": {"status": "completed"}}}).kind == "done"
    failed = t({"method": "turn/completed", "params": {"turn": {"status": "failed", "error": {"message": "额度不足"}}}})
    assert failed.kind == "error" and failed.text == "额度不足"
    assert t({"method": "turn/completed", "params": {"turn": {"status": "interrupted"}}}).kind == "error"
    assert t({"method": "error", "params": {"error": {"message": "x"}, "willRetry": True}}) is None
    assert t({"method": "error", "params": {"error": {"message": "x"}, "willRetry": False}}).kind == "error"
    assert t({"method": "__closed__", "params": {}}).kind == "error"


def test_tool_details_and_results_use_provider_item_ids():
    item = {"type": "commandExecution", "id": "cmd", "command": "rg --files"}
    start = codex.translate({"method": "item/started", "params": {"item": item}})
    complete = codex.translate({"method": "item/completed", "params": {"item": {
        **item, "status": "completed", "exitCode": 1, "aggregatedOutput": "ignored"}}})
    assert (start.text, start.tool.id, start.tool.action, start.tool.state) == ("rg --files", "cmd", "运行命令", "running")
    assert (complete.tool.id, complete.tool.state, complete.tool.detail) == ("cmd", "failed", "退出码 1")
    change = codex.translate({"method": "item/completed", "params": {"item": {
        "type": "fileChange", "id": "patch", "changes": [
            {"path": "web/app.js", "kind": {"type": "update"}},
            {"path": "web/image.png", "kind": {"type": "add"}},
        ], "status": "completed"}}})
    assert (change.text, change.tool.detail, change.tool.state) == ("编辑 web/app.js", "新增 web/image.png", "done")

    [read] = claude.tool_updates({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "id": "read", "input": {"file_path": "README.md"}},
    ]}})
    [result] = claude.tool_updates({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "read", "is_error": True, "content": "ignored"},
    ]}})
    assert (read.text, read.tool.action, read.tool.id, result.tool.id, result.tool.state) == (
        "README.md", "读取文件", "read", "read", "failed")

    update = antigravity.translate({"method": "session/update", "params": {"update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "acp", "status": "completed",
        "locations": [{"path": "/w/config.toml"}],
    }}})
    assert (update.tool.id, update.tool.state, update.tool.detail) == ("acp", "done", "/w/config.toml")


def test_codex_public_commentary_and_final_answer_are_separate():
    commentary = set()
    item = {"type": "agentMessage", "phase": "commentary", "id": "progress"}
    codex.translate({"method": "item/started", "params": {"item": item}}, commentary)
    for item_id, expected in [("progress", "commentary"), ("answer", "delta")]:
        event = codex.translate({"method": "item/agentMessage/delta", "params": {
            "itemId": item_id, "delta": "公开文本"}}, commentary)
        assert event.kind == expected and event.text == "公开文本"
    codex.translate({"method": "item/completed", "params": {"item": item}}, commentary)
    assert not commentary


# Antigravity ACP
def test_acp_models():
    ms = antigravity.parse_models([{"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"}])
    assert [(m.id, m.name, m.efforts) for m in ms] == [("gemini-4-neon-high", "Gemini 4 Neon (High)", [])]


def test_acp_translate():
    t = antigravity.translate
    chunk = {"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "嗨"}}}}
    tool = {"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "title": "读取文件"}}}
    other = {"method": "session/update", "params": {"update": {"sessionUpdate": "usage_update"}}}
    assert t(chunk).kind == "delta" and t(chunk).text == "嗨"
    assert t(tool).kind == "tool" and t(tool).text == "读取文件"
    assert t(other) is None
    assert t({"method": "__closed__", "params": {}}).kind == "error"


def test_acp_permission_rejects():
    opts = [{"optionId": "a", "kind": "allow_once"}, {"optionId": "r", "kind": "reject_once"}]
    assert antigravity.permission_answer(opts) == {"outcome": {"outcome": "selected", "optionId": "r"}}
    assert antigravity.permission_answer([]) == {"outcome": {"outcome": "cancelled"}}


def test_activity_does_not_expose_raw_thoughts():
    assert codex.translate({"method": "item/reasoning/summaryTextDelta", "params": {"delta": "摘要"}}).text == "摘要"
    assert codex.translate({"method": "item/reasoning/textDelta", "params": {"delta": "private"}}) is None
    start = {"type": "stream_event", "event": {
        "type": "content_block_start", "content_block": {"type": "thinking", "thinking": "private"}}}
    delta = {"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "private"}}}
    assert claude.translate(start).text == "正在分析"
    assert claude.translate(delta) is None
    thought = {"method": "session/update", "params": {"update": {
        "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "private"}}}}
    assert antigravity.translate(thought).text == "正在分析"


def test_claude_cmd_readonly_and_resume():
    a = make_adapter("claude", None, Path("/w"), session_id="s1", model="opus", effort="high", web=False)
    cmd = a.build_cmd()
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Glob,Grep"
    assert "Bash" in cmd[cmd.index("--disallowedTools") + 1]
    assert cmd[cmd.index("--resume") + 1] == "s1"
    assert cmd[cmd.index("--model") + 1] == "opus" and cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--setting-sources") + 1] == "user,project,local"
    assert "--strict-mcp-config" in cmd
    web = make_adapter("claude", None, Path("/w"), web=True).build_cmd()
    assert "WebSearch" in web[web.index("--allowedTools") + 1]
    assert "--resume" not in web


def test_codex_cmd_disables_memory():
    cmd = make_adapter("codex", None, Path("/w"), web=True).build_cmd()
    assert cmd[1] == "app-server"
    assert "features.memories=false" in cmd and 'web_search="live"' in cmd
    assert 'web_search="disabled"' in make_adapter("codex", None, Path("/w"), web=False).build_cmd()
    a = make_adapter("codex", None, Path("/w"))
    a._mcp_flags = ["-c", "mcp_servers.drawio.enabled=false"]
    cmd = a.build_cmd()
    assert cmd[cmd.index("mcp_servers.drawio.enabled=false") - 1] == "-c"


def test_antigravity_cmd():
    assert make_adapter("antigravity", None, Path("/w")).build_cmd()[1:] == ["acp"]
