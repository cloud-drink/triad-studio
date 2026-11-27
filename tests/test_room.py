import json


def chats(studio, room_id):
    return [(m["author"], m["content"]) for m in studio.store.messages(room_id) if m["kind"] == "chat"]


async def test_mention_routes_to_one_agent(make_studio):
    reg = {}
    st = make_studio(lambda a, t: f"{a} 收到", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex 你好")
    assert chats(st, room.id) == [("user", "@codex 你好"), ("codex", "codex 收到")]
    assert "claude" not in reg


async def test_first_turn_has_preamble_later_only_delta(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("@claude 第一句")
    await room.handle_user("@codex 插一句")
    await room.handle_user("@claude 第二句")
    first, second = reg["claude"][0].inputs
    assert "讨论室「架构」" in first and "[你] @claude 第一句" in first
    assert "讨论室「架构」" not in second
    assert "[你] @codex 插一句" in second and "[Codex] 好" in second and "第一句" not in second


async def test_sequential_relay_sees_previous(make_studio):
    reg = {}
    st = make_studio(lambda a, t: f"{a} 的观点", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude @codex 说说")
    assert "[Claude] claude 的观点" in reg["codex"][0].inputs[0]


async def test_random_draw_posts_notice(make_studio):
    st = make_studio(lambda a, t: "嗯")
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("大家好")
    notes = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "system"]
    assert notes and notes[0].startswith("随机选中：")


async def test_ai_mention_chain_and_hop_limit(make_studio):
    def script(agent, text):
        nxt = {"claude": "@codex", "codex": "@claude"}.get(agent, "")
        return f"{agent} 说 {nxt}"
    st = make_studio(script)
    st.store.update_settings({"max_ai_hops": 3})
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude 开始")
    authors = [a for a, _ in chats(st, room.id)][1:]
    assert authors == ["claude", "codex", "claude", "codex"]  # 首个 + 3 次接力
    assert any("暂停" in m["content"] for m in st.store.messages(room.id) if m["kind"] == "system")


async def test_memory_tag_is_stripped_and_saved(make_studio):
    st = make_studio(lambda a, t: '好的<memory type="user">用户喜欢简洁</memory>')
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex 记一下")
    assert chats(st, room.id)[-1] == ("codex", "好的")
    assert st.memory.list("codex")[0]["content"] == "用户喜欢简洁"
    mem = [json.loads(m["content"]) for m in st.store.messages(room.id) if m["kind"] == "memory"]
    assert mem[0]["action"] == "add" and mem[0]["agent"] == "codex"


async def test_new_memory_from_other_agent_is_announced(make_studio):
    reg = {}
    def script(agent, text):
        return '<memory type="user">偏好A</memory>好' if agent == "codex" else "嗯"
    st = make_studio(script, reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude 先打个招呼")
    await room.handle_user("@codex 记一下")
    await room.handle_user("@claude 继续")
    assert "偏好A" in reg["claude"][0].inputs[1]


async def test_error_is_reported_and_session_saved(make_studio):
    st = make_studio(lambda a, t: RuntimeError("额度已用完"))
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@claude hi")
    sys_msgs = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "system"]
    assert any("Claude" in s and "额度已用完" in s for s in sys_msgs)


async def test_set_model_persists_and_applies(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex hi")
    room.set_model("codex", "codex-m1", "high")
    assert reg["codex"][0].model == "codex-m1" and reg["codex"][0].effort == "high"
    assert st.store.agent_state(room.id, "codex")["model"] == "codex-m1"


async def test_reap_idle_closes(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex hi")
    room.last_used["codex"] = 0
    await room.reap_idle(15)
    assert reg["codex"][0].closed == 1


async def test_context_reset_on_start_notifies_and_resends_preamble(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("@claude 第一句")
    ad = reg["claude"][0]
    await ad.close()            # 比如闲置被回收
    ad.fail_resume = True       # 下次 --resume 失败，换新会话
    await room.handle_user("@claude 第二句")
    await room.handle_user("@claude 第三句")
    first, second, third = ad.inputs
    assert "讨论室「架构」" in second and "[你] @claude 第二句" in second
    assert "讨论室「架构」" not in third
    sys_msgs = [m["content"] for m in st.store.messages(room.id) if m["kind"] == "system"]
    assert sum("Claude 的上一段会话无法恢复" in s for s in sys_msgs) == 1
    assert ad.context_reset is False
    assert st.store.agent_state(room.id, "claude")["session_id"] == ad.session_id


async def test_context_reset_during_send_resends_preamble_next_time(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("架构")["id"])
    await room.handle_user("@codex 第一句")
    ad = reg["codex"][0]
    ad.reset_during_send = True
    await room.handle_user("@codex 第二句")
    assert ad.context_reset is False
    assert any("Codex 的上一段会话无法恢复" in m["content"]
               for m in st.store.messages(room.id) if m["kind"] == "system")
    await room.handle_user("@codex 第三句")
    third = ad.inputs[2]
    assert "讨论室「架构」" in third and "[你] @codex 第三句" in third
    await room.handle_user("@codex 第四句")
    assert "讨论室「架构」" not in ad.inputs[3]


async def test_stop_all_closes_adapters(make_studio):
    reg = {}
    st = make_studio(lambda a, t: "好", reg)
    room = st.room(st.store.create_room("r")["id"])
    await room.handle_user("@codex hi")
    await st.stop_all()
    assert reg["codex"][0].closed == 1 and not reg["codex"][0].running
