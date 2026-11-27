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
    assert any("讨论结论" in m["content"] for m in st.memory.list("claude"))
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
