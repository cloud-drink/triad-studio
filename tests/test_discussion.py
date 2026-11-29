import asyncio

from studio.discussion import parse_command, parse_verdict


def test_parse_verdict_takes_last():
    assert parse_verdict("前面 [DISAGREE: 太慢]\n后来改了 [AGREE]") == ("agree", "")
    assert parse_verdict("不行 [DISAGREE: 成本高]") == ("disagree", "成本高")
    assert parse_verdict("没表态") == (None, "")


def test_parse_command():
    assert parse_command("/讨论 登录怎么拆", 3) == ("登录怎么拆", 3)
    assert parse_command("/讨论 登录怎么拆 轮数=5", 3) == ("登录怎么拆", 5)
    assert parse_command("/讨论", 3) == ("", 3)


async def test_full_discussion_converges(make_studio):
    reg = {}

    def script(agent, text):
        if "整理结论" in text:
            return "## 结论\n用两层结构"
        if "第 1 轮" in text:
            return f"{agent} 初稿"
        return f"{agent} 修改稿\n[AGREE]"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("/讨论 登录怎么拆")
    # 第 1 轮互相看不到
    assert "初稿" not in reg["codex"][0].inputs[0]
    # 第 2 轮能看到另外两个
    assert "[Claude]\nclaude 初稿" in reg["codex"][0].inputs[1]
    files = list(st.paths.conclusions.glob("*.md"))
    assert len(files) == 1 and "用两层结构" in files[0].read_text()
    assert files[0].read_text().startswith(f"<!-- studio:room_id={room.id} -->\n# 登录怎么拆")
    assert st.memory.list("claude") == []  # 方案 C：结论直接存 .studio/conclusions，不再重复写自建记忆
    rounds = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "round"]
    assert any("第 2 轮" in r for r in rounds) and not any("第 3 轮" in r for r in rounds)
    assert room.discussion is None


async def test_discussion_stops_at_round_limit_and_reports_absent(make_studio):
    def script(agent, text):
        if agent == "antigravity" and "第 1 轮" not in text and "整理结论" not in text:
            return RuntimeError("掉线")
        if "整理结论" in text:
            assert "缺席：Antigravity" in text
            return "## 结论\nok"
        return f"{agent} 意见 [DISAGREE: 不同意]"

    st = make_studio(script)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("/讨论 选型 轮数=3")
    rounds = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "round"]
    assert any("第 3 轮" in r for r in rounds)
    assert len(list(st.paths.conclusions.glob("*.md"))) == 1


async def test_user_interjection_goes_to_next_round(make_studio):
    reg = {}
    holder = {}

    def script(agent, text):
        if "第 1 轮" in text and agent == "claude":
            holder["room"].discussion.notes.append("别忘了安全")
        if "整理结论" in text:
            return "## 结论"
        return f"{agent} [AGREE]"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    holder["room"] = room
    await room.handle_user("/讨论 话题")
    assert "别忘了安全" in reg["codex"][0].inputs[1]


def test_parse_verdict_only_last_lines():
    text = "我先说 [AGREE] 也许\n第二段\n第三段\n第四段\n结尾"
    assert parse_verdict(text) == (None, "")
    assert parse_verdict("方案\n\n[DISAGREE: 慢]\n\n") == ("disagree", "慢")


def sys_msgs(st, room_id):
    return [m["content"] for m in st.store.messages(room_id) if m["kind"] == "system"]


async def test_cancel_during_summary_does_not_save(make_studio):
    holder = {}

    def script(agent, text):
        if "整理结论" in text:
            holder["room"].discussion.cancelled = True  # 模拟整理途中点了停止
            return "## 结论\n半截"
        return f"{agent} [AGREE]"

    st = make_studio(script)
    room = st.room(st.store.create_room("r")["id"])
    holder["room"] = room
    await room.handle_user("/讨论 话题")
    assert list(st.paths.conclusions.glob("*.md")) == []
    assert "讨论已停止，结论未保存" in sys_msgs(st, room.id)


async def test_summarizer_failure_falls_back(make_studio):
    def script(agent, text):
        if "整理结论" in text:
            return RuntimeError("额度用完") if agent == "claude" else f"## 结论\n{agent} 整理"
        return f"{agent} [AGREE]"

    st = make_studio(script)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("/讨论 话题")
    files = list(st.paths.conclusions.glob("*.md"))
    assert len(files) == 1 and "codex 整理" in files[0].read_text()
    assert st.memory.list("codex") == []


async def test_all_summarizers_fail(make_studio):
    def script(agent, text):
        if "整理结论" in text:
            return RuntimeError("坏了")
        return f"{agent} [AGREE]"

    st = make_studio(script)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("/讨论 话题")
    assert list(st.paths.conclusions.glob("*.md")) == []
    assert "整理结论失败，结论未保存" in sys_msgs(st, room.id)


async def test_late_interjection_goes_to_summary(make_studio):
    reg = {}
    holder = {}

    def script(agent, text):
        if "第 1 轮" in text and agent == "claude":
            holder["room"].discussion.notes.append("预算有限")
        if "整理结论" in text:
            return "## 结论"
        return f"{agent} 方案"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    holder["room"] = room
    await room.handle_user("/讨论 话题 轮数=1")
    summary_in = reg["claude"][0].inputs[-1]
    assert "整理结论" in summary_in and "用户补充" in summary_in and "预算有限" in summary_in


async def test_discussion_delivers_pending_group_chat(make_studio):
    reg = {}

    def script(agent, text):
        if "整理结论" in text:
            return "## 结论"
        if "第 1 轮" in text:
            return f"{agent} 初稿"
        if "【结构化讨论" in text:
            return f"{agent} 修改稿\n[AGREE]"
        return f"{agent} 群聊意见X"

    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude 先说说")
    await room.handle_user("/讨论 话题")
    first = reg["codex"][0].inputs[0]
    # 讨论开始前的用户消息会被附带，但不再暴力塞入其他 AI 的日常群聊原文
    assert "[你] @claude 先说说" in first and "初稿" not in first and "群聊意见X" not in first
    # 讨论结束后回到日常单线模式：仅送用户新消息，不再强塞讨论全文
    await room.handle_user("@codex 继续")
    assert "[你] @codex 继续" in reg["codex"][0].inputs[-1]


async def test_message_while_discussion_waits_is_interjection(make_studio):
    reg = {}
    hold = asyncio.Event()

    def script(agent, text):
        if "整理结论" in text:
            return "## 结论"
        return f"{agent} 方案 [DISAGREE: 再想想]"

    st = make_studio(script, reg, hold=hold)
    room = st.room(st.store.create_room("r")["id"])
    t1 = asyncio.create_task(room.handle_user("@claude 先忙"))
    for _ in range(20):
        await asyncio.sleep(0)
    t2 = asyncio.create_task(room.handle_user("/讨论 话题 轮数=2"))
    for _ in range(20):
        await asyncio.sleep(0)
    t3 = asyncio.create_task(room.handle_user("补充一点"))
    for _ in range(20):
        await asyncio.sleep(0)
    hold.set()
    await asyncio.gather(t1, t2, t3)
    assert "补充一点" in reg["codex"][0].inputs[1]  # 第 2 轮的“用户插话”
    assert not any(m["content"].startswith("随机选中") for m in st.store.messages(room.id))
