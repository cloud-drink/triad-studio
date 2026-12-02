from __future__ import annotations

from .config import AGENTS, DISPLAY


def preamble(agent: str, room_name: str, memory_index: str = "", web: bool = True,
             permission: str = "read-only", native_memory: str = "", lead: bool = False) -> str:
    others = "、".join(DISPLAY[a] for a in AGENTS if a != agent)
    web_txt = "、联网搜索" if web else ""
    perm_rule = {
        "read-only": f"当前为只读模式：可读取/搜索工作区文件{web_txt}，不要修改文件或执行写命令。",
        "edit": f"当前为修改模式：可读写工作区文件并运行构建/测试命令{web_txt}；改动时简要说明变更。",
        "full": f"当前为完全权限模式：可自由读写文件并执行命令{web_txt}；高风险操作请审慎并汇报结果。",
    }.get(permission, f"当前为只读模式：可读取/搜索工作区文件{web_txt}，不要修改文件或执行写命令。")
    base = (
        f"你是「AI 脑力工作室」讨论室「{room_name}」里的 {DISPLAY[agent]}（同伴：{others}）。\n"
        f"- 权限：{perm_rule}\n"
        f"- 协作：默认不会把其他 AI 的长回复强塞进你的上下文。若需让同伴接手、复核或补充，请自主调用 MCP `triad_bus` 的 `send_message` 发送精简要点与文件路径（`refs`）；想查历史消息或结论时按需调用 `read_message` / `read_conclusion`。无需协作时直接用中文简洁回复用户。\n"
        f"- 格式：用户消息以行首 `[你] ` 开头。"
    )
    if lead:
        base += (
            "\n- 调度：你是本讨论室的主理 AI，用户无需 @ 任何人，自由对话都先交给你。请根据意图自行决定："
            "简单问答或小改动→直接完成；需要某位同伴的专长、复核或分担→`send_message` 派给对方；"
            "开放性、需多方权衡的问题（或用户想听大家意见）→`start_discussion`；"
            "需多人分工的较大编码任务→`start_coding`（serial / leader / parallel）。"
            "切换模式后只需一两句话告诉用户安排，不要自己把活全做完。"
        )
    else:
        base += "\n- 调度：主理 AI 负责分派任务；若你判断确有必要，也可用 `start_discussion` / `start_coding` 发起协作。"
    if native_memory:
        base += (
            "\n\n本讨论室手动只读导入的外部原生记忆（仅供本室参考，严禁写回原生记忆目录）：\n\n"
            f"{native_memory}"
        )
    return base


def bus_delivery(flight: dict) -> str:
    """跨端 MCP 消息总线投递给目标 AI 的极简报文（只带发送者提炼的要点与文件引用）。"""
    sender = flight.get("from_label") or DISPLAY.get(flight.get("from_agent", ""), flight.get("from_agent", "同伴"))
    fid = flight.get("id") or ""
    lines = [f"【跨端协作消息 · {fid}】来自 {sender}："]
    lines.append(str(flight.get("summary") or "").strip())
    refs = flight.get("refs") or []
    if refs:
        lines.append("关联文件（请按需自行读取）：" + "、".join(f"`{r}`" for r in refs))
    if flight.get("reply_to"):
        lines.append(f"（回复消息：{flight['reply_to']}）")
    if flight.get("expect_reply", True) and not flight.get("reply_to"):
        lines.append(
            f"{sender} 在等你的结果：处理完后请调用 `triad_bus.send_message`（to=\"{flight.get('from_agent', '')}\"、"
            f"`reply_to=\"{fid}\"`）回传精简结论与相关文件路径，由对方汇总给用户；同时可简短回复用户。"
        )
    else:
        lines.append(
            f"请直接处理或回答；若需回传结果给 {sender}，可调用 `triad_bus.send_message`（带上 `reply_to=\"{fid}\"`），否则直接回复用户即可。"
        )
    return "\n\n".join(lines)


def native_memory_update(native_memory: str) -> str:
    """讨论室中途开启或更新只读原生记忆时，给已有会话补发一次增量参考块。"""
    return (
        "【本讨论室已更新只读导入的外部原生记忆（仅供本讨论室参考，严禁写回原生记忆目录）】\n\n"
        f"{native_memory}"
    )


MEMORY_INDEX_LIMIT = 80


def memory_index(items: list[dict], limit: int = MEMORY_INDEX_LIMIT) -> str:
    """开场说明里的记忆索引：只放最新 limit 条（按作者分组、组内按创建时间）。"""
    keep = sorted(items, key=lambda m: m["created"])[-limit:] if limit else []
    order = {a: i for i, a in enumerate(AGENTS)}
    keep.sort(key=lambda m: (order.get(m.get("agent"), len(order)), m["created"]))
    lines = [f"[{DISPLAY.get(m.get('agent', ''), m.get('agent', ''))}] {m['id']} ({m['type']}) "
             f"{(m['content'].strip().splitlines() or [''])[0][:80]}" for m in keep]
    if len(items) > len(keep):
        lines.append(f"（另有 {len(items) - len(keep)} 条，需时读取 .studio/memory/）")
    return "\n".join(lines)


def chat_line(label: str, content: str) -> str:
    """「[发言人] 内容」；后续行缩进，别人无法在回复里伪造出一行 [你] …"""
    first, *rest = content.split("\n")
    return "\n".join([f"[{label}] {first}"] + [f"  {ln}" for ln in rest])


def new_memories(items: list[dict]) -> str:
    lines = [f"[{DISPLAY.get(m.get('agent', ''), m.get('agent', ''))}] {m['id']} ({m['type']}) {m['content'][:80]}"
             for m in items]
    return "新增或更新的记忆：\n" + "\n".join(lines)


def own_memory_receipt(saved: list[dict], deleted_ids: list[str] | None = None) -> str:
    """作者写入或删除记忆后的极简落盘回执（只返 id 与类型，不回吐全文，约 15 token）。"""
    parts: list[str] = []
    if saved:
        parts.append("已保存 " + "、".join(f"{m['id']} ({m.get('type', 'project')})" for m in saved))
    if deleted_ids:
        parts.append("已删除 " + "、".join(deleted_ids))
    if not parts:
        return ""
    return "你的记忆操作已落盘（后续更新或删除请引用对应 id）：" + "；".join(parts)


def pending_chats(lines: list[str]) -> str:
    """讨论回合前附带的、该 AI 还没看过的群聊消息。"""
    return "（讨论开始前讨论室里你还没看过的消息）\n\n" + "\n\n".join(lines)


def wrap_delta(agent: str, lines: list[str]) -> str:
    if not lines:
        return f"（暂无新消息）请以 {DISPLAY[agent]} 的身份继续。"
    return "\n\n".join(lines)


def discussion_first(question: str) -> str:
    return (f"【结构化讨论 · 第 1 轮】问题：{question}\n"
            "请独立给出你的方案（不要参考其他 AI 的回答），条理清晰，控制在 400 字左右。")


def discussion_round(n: int, question: str, others: dict[str, str], notes: list[str]) -> str:
    parts = [f"【结构化讨论 · 第 {n} 轮】问题：{question}", "其他 AI 的最新方案："]
    parts += [f"[{DISPLAY[a]}]\n{text}" for a, text in others.items()]
    if notes:
        parts.append("用户插话：\n" + "\n".join(f"- {x}" for x in notes))
    parts.append("请：1) 指出他们方案的问题或可取之处；2) 给出你修改后的完整方案。\n"
                 "最后一行必须是 [AGREE]（认为大家方向已一致，可以收敛）或 [DISAGREE: 简短理由]。")
    return "\n\n".join(parts)


def summary_prompt(question: str, finals: dict[str, str], verdicts: dict[str, tuple],
                   absent: list[str], notes: list[str] | None = None) -> str:
    parts = [f"【结构化讨论 · 整理结论】问题：{question}", "各方最终方案："]
    parts += [f"[{DISPLAY[a]}]\n{t}" for a, t in finals.items()]
    stance = []
    for a in finals:
        v, reason = verdicts.get(a, (None, ""))
        stance.append(f"{DISPLAY[a]}：" + {"agree": "同意", "disagree": f"不同意（{reason}）"}.get(v, "未表态"))
    parts.append("各方立场：\n" + "\n".join(stance))
    if absent:
        parts.append("缺席：" + "、".join(DISPLAY[a] for a in absent))
    if notes:
        parts.append("用户补充（讨论中没来得及纳入，请一并考虑）：\n" + "\n".join(f"- {x}" for x in notes))
    parts.append("请整理成最终方案文档（Markdown），包含：## 结论、## 共识、## 各方观点、"
                 "## 未解决的分歧、## 下一步。不要输出 [AGREE] 或 [DISAGREE]。")
    return "\n\n".join(parts)


AGENT_MENTION: dict[str, str] = {
    "claude": "@claude",
    "codex": "@codex",
    "antigravity": "@agy",
}


def _perm_desc(permission: str) -> str:
    return {
        "read-only": "只读权限（仅读取与分析文件，不直接修改文件）",
        "edit": "修改权限（可读写工作区文件并运行构建/测试命令）",
        "full": "完全权限（可读写文件并自由执行命令，高风险操作请审慎）",
    }.get(permission, "修改权限")


def _extra_note_block(extra_note: str) -> str:
    note = (extra_note or "").strip()
    return f"用户给你的额外提示与要求（请务必遵守）：\n{note}" if note else ""


def _user_notes_block(user_notes: list[str] | None) -> str:
    notes = [n.strip() for n in (user_notes or []) if isinstance(n, str) and n.strip()]
    if not notes:
        return ""
    return "【用户中途补充建议（请务必优先采纳并在汇报中回应）】\n" + "\n".join(f"- {n}" for n in notes)


BRIEF_REPORT_RULE = (
    "汇报精简原则：代码已保存在工作区文件中，禁止在回复里粘贴大段完整源码；"
    "请聚焦改动文件、核心思路、验证结果与风险（建议 300–500 字）。"
)


def _legacy_diff_block(diff_stat: str, diff_excerpt: str, title: str = "当前工作区改动") -> str:
    parts = []
    if diff_stat:
        parts.append(f"{title}统计：\n```\n{diff_stat}\n```")
    if diff_excerpt:
        parts.append(f"{title} Diff 摘录：\n```diff\n{diff_excerpt}\n```")
    return "\n\n".join(parts)


def coding_planner(task: str, room_name: str, mode: str,
                   extra_note: str = "", permission: str = "read-only",
                   user_notes: list[str] | None = None) -> str:
    """规划架构师提示词（默认只读勘察代码库，产出清晰实现方案供后续编写者执行）。"""
    parts = [
        f"【协作写代码 · 方案规划】讨论室「{room_name}」",
        f"任务目标：\n{task}",
    ]
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    parts.append(
        f"你担任**规划架构师**（当前为{_perm_desc(permission)}）。请先阅读相关代码，然后输出一份精炼、可直接指导编码的实现计划：\n"
        f"1) 涉及修改/新增的文件与模块职责；\n"
        f"2) 关键数据结构、函数签名与边界条件；\n"
        f"3) 建议的验证与测试要点。\n"
        f"后续编写者将按照你的方案直接在工作区编码，请给出具体可落地的步骤，不要粘贴大段现有源码。"
    )
    return "\n\n".join(parts)


def coding_serial_author(task: str, round_no: int, feedback: list[str], room_name: str,
                         plan: str = "", prior_work: str = "",
                         extra_note: str = "", permission: str = "edit",
                         resumed: bool = False,
                         user_notes: list[str] | None = None) -> str:
    """串行写代码：编写者提示词（直接在工作区实现；续聊轮次只发本轮增量反馈）。"""
    if resumed and round_no > 1:
        parts = [f"【协作写代码 · 代码编写 · 第 {round_no} 轮（延续本任务会话）】"]
        if prior_work:
            parts.append(f"本轮前序编写者更新：\n{prior_work}")
        if feedback:
            parts.append("上一轮测试/评审意见（请逐条评估并修改代码）：\n" + "\n\n".join(feedback))
        if unote := _user_notes_block(user_notes):
            parts.append(unote)
        parts.append(
            f"请直接在工作区按意见修改代码并运行相关测试验证。{BRIEF_REPORT_RULE}"
        )
        return "\n\n".join(parts)

    parts = [
        f"【协作写代码 · 代码编写 · 第 {round_no} 轮】讨论室「{room_name}」",
        f"任务目标：\n{task}",
    ]
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    if plan:
        parts.append(f"架构规划方案（请据此落实，如有更优调整请说明）：\n{plan}")
    if prior_work:
        parts.append(f"前序编写者已完成的内容（请在其基础上继续完善，避免重复劳动）：\n{prior_work}")
    parts.append(
        f"你担任**代码编写者**，当前拥有**{_perm_desc(permission)}**。"
        f"请直接完成代码修改并尽量运行相关测试验证。{BRIEF_REPORT_RULE}"
    )
    if feedback:
        parts.append("上一轮测试/评审意见（请逐条评估并修改代码）：\n" + "\n\n".join(feedback))
    return "\n\n".join(parts)


def coding_tester(task: str, author_summary: str, diff_stat: str = "", diff_excerpt: str = "",
                  round_no: int = 1, plan: str = "", extra_note: str = "",
                  permission: str = "edit", diff_context: str = "",
                  resumed: bool = False,
                  user_notes: list[str] | None = None) -> str:
    """测试验证工程师提示词（按需读文件/增量 Diff；续聊轮次只发本轮变更）。"""
    diff_block = diff_context or _legacy_diff_block(diff_stat, diff_excerpt)
    if resumed and round_no > 1:
        parts = [f"【协作写代码 · 测试验证 · 第 {round_no} 轮（延续本任务会话 · 增量复测）】"]
        if author_summary:
            parts.append(f"本轮编写者修复说明：\n{author_summary}")
        if diff_block:
            parts.append(diff_block)
        if unote := _user_notes_block(user_notes):
            parts.append(unote)
        parts.append(
            f"请针对本轮新增改动重新验证并运行测试套件；{BRIEF_REPORT_RULE}\n"
            "最后一行单独输出 `[APPROVE]`（通过）或 `[CHANGES_REQUESTED: 简短理由]`（仍需修复）。"
        )
        return "\n\n".join(parts)

    parts = [
        f"【协作写代码 · 测试验证 · 第 {round_no} 轮】",
        f"任务目标：\n{task}",
    ]
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    if plan:
        parts.append(f"架构规划要点：\n{plan}")
    if author_summary:
        parts.append(f"编写者说明：\n{author_summary}")
    if diff_block:
        parts.append(diff_block)
    parts.append(
        f"你担任**测试验证工程师**（当前拥有{_perm_desc(permission)}）。请：\n"
        "1) 按改动文件清单按需读取相关代码，针对本次改动补充或完善自动化测试；\n"
        "2) 运行测试套件并汇报真实结果；\n"
        f"3) {BRIEF_REPORT_RULE}\n"
        "4) 若测试全部通过且未发现阻塞缺陷，最后一行单独输出 `[APPROVE]`；"
        "若发现实现存在需要编写者修复的 Bug，请清晰列出复现与报错，并在最后一行单独输出 `[CHANGES_REQUESTED: 简短理由]`。"
    )
    return "\n\n".join(parts)


def coding_serial_reviewer(task: str, author_name: str, author_summary: str,
                           diff_stat: str = "", diff_excerpt: str = "", round_no: int = 1,
                           plan: str = "", test_summary: str = "",
                           extra_note: str = "", permission: str = "read-only",
                           diff_context: str = "", resumed: bool = False,
                           user_notes: list[str] | None = None) -> str:
    """串行写代码：评审者提示词（大改动推文件清单 + 归档指针，续聊轮次只审增量）。"""
    diff_block = diff_context or _legacy_diff_block(diff_stat, diff_excerpt)
    if resumed and round_no > 1:
        parts = [f"【协作写代码 · 代码评审 · 第 {round_no} 轮（延续本任务会话 · 增量复审）】"]
        parts.append(f"{author_name} 的本轮修改说明：\n{author_summary}")
        if test_summary:
            parts.append(f"本轮测试验证汇报：\n{test_summary}")
        if diff_block:
            parts.append(diff_block)
        if unote := _user_notes_block(user_notes):
            parts.append(unote)
        parts.append(
            f"请重点复查上一轮意见是否已妥善修复及本轮新增改动是否引入新问题（按需读取相关文件）。{BRIEF_REPORT_RULE}\n"
            "**最后一行必须单独输出**：`[APPROVE]`（评审通过）或 `[CHANGES_REQUESTED: 简短理由]`（需要退回修改）。"
        )
        return "\n\n".join(parts)

    parts = [
        f"【协作写代码 · 代码评审 · 第 {round_no} 轮】",
        f"任务目标：\n{task}",
    ]
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    if plan:
        parts.append(f"原定规划蓝图：\n{plan}")
    parts.append(f"{author_name} 的实现说明：\n{author_summary}")
    if test_summary:
        parts.append(f"测试验证汇报：\n{test_summary}")
    if diff_block:
        parts.append(diff_block)
    parts.append(
        f"你担任**代码评审者**（当前为{_perm_desc(permission)}）。请按改动文件清单直接读取关键文件审查上述实现：\n"
        "1) 检查逻辑正确性、边界条件、安全隐患、测试覆盖与代码风格；\n"
        "2) 若发现必须修复的问题，给出具体文件名与修改建议；\n"
        f"3) {BRIEF_REPORT_RULE}\n"
        "4) **最后一行必须单独输出**：`[APPROVE]`（评审通过）或 `[CHANGES_REQUESTED: 简短理由]`（需要退回修改）。"
    )
    return "\n\n".join(parts)


def coding_documenter(task: str, diff_stat: str = "", diff_excerpt: str = "",
                      work_summary: str = "", writable: bool = True,
                      extra_note: str = "", permission: str | None = None,
                      diff_context: str = "",
                      user_notes: list[str] | None = None) -> str:
    """文档整理与变更总结提示词。"""
    eff_perm = permission or ("edit" if writable else "read-only")
    can_write = eff_perm != "read-only"
    diff_block = diff_context or _legacy_diff_block(diff_stat, diff_excerpt, title="最终改动")
    parts = [
        "【协作写代码 · 文档整理与变更总结】",
        f"任务目标：\n{task}",
    ]
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    if work_summary:
        parts.append(f"实现与评审摘要：\n{work_summary}")
    if diff_block:
        parts.append(diff_block)
    if can_write:
        parts.append(
            f"你担任**文档整理者**（当前拥有{_perm_desc(eff_perm)}）。请按需读取改动文件并同步更新相关文档（如 README、接口文档或关键注释），"
            f"并用中文输出一份清晰的最终变更总结（改动要点、使用方式、注意事项）。{BRIEF_REPORT_RULE}"
        )
    else:
        parts.append(f"你担任**文档整理者**（当前只读）。请根据上述改动输出一份清晰的中文变更总结与使用说明。{BRIEF_REPORT_RULE}")
    return "\n\n".join(parts)


def coding_leader_dispatch(goal: str, leader: str, workers: list[str], room_name: str,
                           worker_notes: dict[str, str] | None = None,
                           leader_note: str = "", permission: str = "read-only",
                           user_notes: list[str] | None = None) -> str:
    """领导模式 · 第 1 轮：总负责人统筹规划，并通过 triad_bus.send_message 向各位执行成员派发精简任务。"""
    worker_notes = worker_notes or {}
    roster_lines = []
    for w in workers:
        note = (worker_notes.get(w) or "").strip()
        extra = f"（用户注明擅长/要求：{note}）" if note else ""
        roster_lines.append(f"- {DISPLAY[w]}（成员 ID：`{w}`）{extra}")
    parts = [
        f"【串行协作 · 领导模式 · 统筹派活】讨论室「{room_name}」",
        f"用户总目标：\n{goal}",
    ]
    if note := _extra_note_block(leader_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    parts.append("你麾下的执行成员：\n" + "\n".join(roster_lines))
    parts.append(
        f"你是本次协作的**总负责人（{DISPLAY[leader]}）**，当前为{_perm_desc(permission)}。\n"
        f"请先阅读工作区相关代码、理解上下文，然后通过消息总线完成任务拆解与分工：\n"
        f"1) **请直接调用 MCP 工具 `triad_bus.send_message(to=\"<成员ID>\", summary=\"...\", refs=[...])`** 逐个向需要执行的成员派发任务（例如 `to=\"{workers[0]}\"`），"
        f"在 `summary` 中写清具体改动要求、接口契约与验收标准，关联文件路径填进 `refs`；\n"
        f"2) 成员将按你发消息的顺序串行执行，完成后同样通过 `triad_bus.send_message` 把改动摘要与文件路径回传给你，届时由你统一验收；\n"
        f"3) 派完消息后，在正文里用 2–4 句简洁中文向用户说明整体思路与分工即可（无需在正文重复粘贴大段源码或用 `@` 点名）；\n"
        f"4) 如无需任何成员改动代码，请不要调用 `send_message`，直接面向用户作答并在最后一行单独输出 `[DONE]`。"
    )
    return "\n\n".join(parts)


def coding_leader_worker(goal: str, leader: str, worker: str, leader_dispatch: str,
                         assigned_task: str, round_no: int, prior_reports: str = "",
                         extra_note: str = "", permission: str = "edit",
                         resumed: bool = False,
                         dispatch_flight_id: str | None = None,
                         dispatch_refs: list[str] | None = None,
                         user_notes: list[str] | None = None) -> str:
    """领导模式：执行成员接收总负责人消息并落地修改，完成后通过 triad_bus.send_message 回传结果。"""
    refs_line = (
        "关联文件（请按需自行读取）：" + "、".join(f"`{r}`" for r in (dispatch_refs or []) if r)
        if dispatch_refs
        else ""
    )
    reply_hint = f'（建议带上 `reply_to="{dispatch_flight_id}"`）' if dispatch_flight_id else ""
    bus_report_rule = (
        f"完成后请**调用 MCP 工具 `triad_bus.send_message(to=\"{leader}\", summary=\"...\", refs=[...])`**{reply_hint} "
        f"向总负责人 {DISPLAY[leader]} 回传精简汇报（改动要点、验证结果、风险）并把改动文件路径填进 `refs`，"
        f"同时在正文里简明交代完成情况。{BRIEF_REPORT_RULE}"
    )

    if resumed and round_no > 1:
        parts = [
            f"【串行协作 · 领导模式 · 第 {round_no} 轮继续执行（延续本任务会话）】",
            f"总负责人 {DISPLAY[leader]} 发给你的新一轮消息：\n{assigned_task or leader_dispatch}",
        ]
        if refs_line:
            parts.append(refs_line)
        if prior_reports:
            parts.append(f"本轮前序成员已向 {DISPLAY[leader]} 回传的汇报：\n{prior_reports}")
        if unote := _user_notes_block(user_notes):
            parts.append(unote)
        parts.append(f"请直接在工作区按指令落实修改并运行验证；{bus_report_rule}")
        return "\n\n".join(parts)

    parts = [
        f"【串行协作 · 领导模式 · 第 {round_no} 轮执行】",
        f"项目总目标：\n{goal}",
        f"总负责人 {DISPLAY[leader]} 发给你的任务消息：\n{assigned_task or leader_dispatch}",
    ]
    if refs_line:
        parts.append(refs_line)
    if leader_dispatch and assigned_task and assigned_task.strip() != leader_dispatch.strip():
        parts.append(f"总负责人整体统筹背景：\n{leader_dispatch}")
    if prior_reports:
        parts.append(f"本轮前序成员已向 {DISPLAY[leader]} 回传的汇报（请在此基础上继续，避免覆盖其成果）：\n{prior_reports}")
    if note := _extra_note_block(extra_note):
        parts.append(note)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    parts.append(
        f"你是执行成员 **{DISPLAY[worker]}**，当前拥有**{_perm_desc(permission)}**。\n"
        f"请严格按总负责人 {DISPLAY[leader]} 的要求在工作区落实改动并尽量运行验证/测试；\n"
        f"{bus_report_rule}"
    )
    return "\n\n".join(parts)


def coding_leader_review(goal: str, leader: str, workers: list[str], round_no: int,
                         max_rounds: int, reports: list[tuple[str, str]],
                         diff_stat: str = "", diff_excerpt: str = "",
                         worker_notes: dict[str, str] | None = None,
                         leader_note: str = "", is_final: bool = False,
                         permission: str = "read-only", diff_context: str = "",
                         resumed: bool = False,
                         user_notes: list[str] | None = None) -> str:
    """领导模式：总负责人收到成员消息汇报后验收，按需通过 triad_bus.send_message 继续派活或向用户交付。"""
    worker_notes = worker_notes or {}
    diff_block = diff_context or _legacy_diff_block(diff_stat, diff_excerpt)
    tag = "最终验收与用户汇报" if is_final else f"第 {round_no}/{max_rounds} 轮验收"
    parts = [f"【串行协作 · 领导模式 · {tag}{'（延续本任务会话）' if resumed else ''}】"]
    if not resumed:
        parts.append(f"用户总目标：\n{goal}")
        if note := _extra_note_block(leader_note):
            parts.append(note)
    if reports:
        rep_blocks = [f"### {DISPLAY[w]} 回传的协作消息：\n{txt}" for w, txt in reports]
        parts.append("本轮成员汇报汇总：\n\n" + "\n\n".join(rep_blocks))
    if diff_block:
        parts.append(diff_block)
    if unote := _user_notes_block(user_notes):
        parts.append(unote)
    if is_final:
        parts.append(
            f"已达本任务最后一轮协调，请勿再调用 `triad_bus.send_message` 派活，直接面向**用户**提交简洁清晰的最终交付汇报：\n"
            f"1) 总体完成情况与核心改动文件；\n"
            f"2) 各位执行成员的产出与验证状态；\n"
            f"3) 潜在风险、用户建议回应或建议关注的后续事项。{BRIEF_REPORT_RULE}"
        )
    else:
        worker_hint = "\n".join(
            f"- `{w}`（{DISPLAY[w]}）" + (f"：{worker_notes[w]}" if worker_notes.get(w) else "")
            for w in workers
        )
        parts.append(
            f"可调度成员（`triad_bus.send_message` 的 `to` 参数）：\n{worker_hint}\n\n"
            f"请结合成员汇报、用户中途建议与工作区真实改动（按需读取文件核对）严格验收，二选一：\n"
            f"- **需要继续修正 / 补充测试 / 落实用户新建议**：直接调用 `triad_bus.send_message(to=\"<成员ID>\", summary=\"...\", refs=[...])` 给对应成员派发下一轮精简任务，并在正文最后一行单独输出 `[CONTINUE]`；\n"
            f"- **已全部达标可向用户交付**：不要调用 `send_message`，直接面向**用户**输出完整最终汇报（总览、改动文件、各成员贡献、验证结果与风险提示），并在最后一行单独输出 `[DONE]`。\n"
            f"{BRIEF_REPORT_RULE}"
        )
    return "\n\n".join(parts)


def coding_parallel_worker(task: str, agent: str, branch: str, wt_path: str,
                           shared_goal: str = "", permission: str = "edit",
                           plan: str = "") -> str:
    """并行写代码：独立 git worktree 编写者提示词（每个 AI 专注自己的具体任务）。"""
    parts = [f"【协作写代码 · 并行独立开发】你是 {DISPLAY[agent]}。"]
    shared = (shared_goal or "").strip()
    mine = (task or "").strip()
    if shared and mine and shared != mine:
        parts.append(f"项目公共背景 / 总目标：\n{shared}")
        parts.append(f"分配给你的专属任务（请专注完成此项）：\n{mine}")
    else:
        parts.append(f"分配给你的独立任务：\n{mine or shared}")
    if plan:
        parts.append(f"参考方案：\n{plan}")
    parts.append(
        f"运行环境说明：\n"
        f"- 你当前处于专属隔离的 git worktree（分支 `{branch}`，目录 `{wt_path}`），拥有**{_perm_desc(permission)}**，可自由修改文件并运行测试，与其他 AI 和主工作区完全隔离。\n"
        f"- 完成后工作室会自动为你提交改动并生成 Unified Diff，由用户审阅后确认合并到主分支。\n"
        f"- 请保持改动聚焦于你的任务范围（避免误改无关文件以减少合并冲突），完成后用中文简洁汇报：改动文件、核心思路与测试结果。"
    )
    return "\n\n".join(parts)
