"""第二期：多模式协作写代码引擎。

三种协作模式：
1. 串行多角色流水线（serial）：自由分配 planner / coder / tester / reviewer / documenter，
   支持按 AI 自定义权限（read-only / edit / full）与额外提示需求，测试或评审未通过自动回炉修改。
2. 串行领导模式（leader）：1 位总负责人（leader）统筹全局并通过 @ 成员派活，
   执行成员（worker）在工作区串行落地后 @老大 汇报，老大验收决定继续 @ 派活或向用户做最终汇报。
3. 并行独立任务（parallel）：无需角色分配，直接为每位参与 AI 分配专属任务（或共用总目标赛马），
   每位 AI 独占一个 git worktree 与临时分支并发开发，完成后由用户在面板对比 Diff 并逐个确认合并或放弃。
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import context, prompts, worktree
from .config import AGENTS, ALIASES, ALL_WORDS, DISPLAY, PERMISSION_MODES
from .router import MENTION_RE, parse_mentions

SERIAL_ROLES: tuple[str, ...] = ("planner", "coder", "tester", "reviewer", "documenter")
LEADER_ROLES: tuple[str, ...] = ("leader", "worker")
ROLES: tuple[str, ...] = SERIAL_ROLES + LEADER_ROLES

ROLE_LABELS: dict[str, str] = {
    "planner": "方案规划",
    "coder": "代码编写",
    "tester": "测试验证",
    "reviewer": "代码评审",
    "documenter": "文档整理",
    "leader": "总负责人",
    "worker": "执行成员",
}

DEFAULT_ROLE_PERMISSION: dict[str, str] = {
    "planner": "read-only",
    "coder": "edit",
    "tester": "edit",
    "reviewer": "read-only",
    "documenter": "edit",
    "leader": "read-only",
    "worker": "edit",
}

ROUNDS_RE = re.compile(r"\s*(?:轮数|rounds)\s*=\s*(\d+)\s*$")
REVIEW_VERDICT_RE = re.compile(r"\[(APPROVE|CHANGES_REQUESTED)(?::\s*([^\]]*))?\]")
LEADER_VERDICT_RE = re.compile(r"\[(DONE|CONTINUE)(?::\s*([^\]]*))?\]", re.IGNORECASE)
FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")


@dataclass
class CodingRunState:
    task_id: str
    mode: str
    cancelled: bool = False
    adapters: dict[str, object] = field(default_factory=dict)
    sessions: dict[str, tuple[str, Path, str]] = field(default_factory=dict)

    def can_resume(self, agent: str, cwd: Path, permission: str) -> bool:
        saved = self.sessions.get(agent)
        return bool(saved and saved[0] and saved[1] == cwd and saved[2] == permission)


def _clean_agent_prompts(raw: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for a, text in (raw or {}).items():
        if a in AGENTS and isinstance(text, str):
            val = text.strip()
            if val:
                out[a] = val
    return out


def _clean_permissions(raw: dict[str, str] | None, mode: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for a, perm in (raw or {}).items():
        if a not in AGENTS or not perm or perm == "default":
            continue
        if perm not in PERMISSION_MODES:
            raise ValueError(f"不支持的权限级别：{perm!r}（可选：{', '.join(PERMISSION_MODES)}）")
        if mode == "parallel" and perm == "read-only":
            raise ValueError("并行 Worktree 模式下的 AI 需要可写权限（修改或完全）")
        out[a] = perm
    return out


def _resolve_perm(agent: str, role: str, perms: dict[str, str], global_perm: str) -> str:
    if agent in perms:
        return perms[agent]
    base = DEFAULT_ROLE_PERMISSION.get(role, "edit")
    if base == "edit" and global_perm == "full":
        return "full"
    return base


def normalize_roles(mode: str, agents: list[str] | None = None,
                    roles: dict[str, str] | None = None,
                    leader: str | None = None) -> tuple[list[str], dict[str, str]]:
    """规范化参与 AI 列表与角色映射；兼容未传 roles 的旧调用与聊天斜杠命令。"""
    if mode == "parallel":
        ordered = list(dict.fromkeys(a for a in (agents or list(AGENTS)) if a in AGENTS))
        if not ordered:
            raise ValueError("请至少选择一位参与并行开发的 AI")
        return ordered, {a: "coder" for a in ordered}

    if mode == "leader":
        if roles:
            ordered = [a for a in (agents or list(roles.keys()))
                       if a in AGENTS and roles.get(a) not in (None, "", "skip")]
            for a, r in roles.items():
                if a in AGENTS and r not in (None, "", "skip") and a not in ordered:
                    ordered.append(a)
            ordered = list(dict.fromkeys(ordered))
            role_map: dict[str, str] = {}
            for a in ordered:
                r = roles.get(a)
                if r not in LEADER_ROLES:
                    raise ValueError(f"领导模式仅支持 leader（总负责人）与 worker（执行成员），收到：{r!r}")
                role_map[a] = r
        else:
            ordered = list(dict.fromkeys(a for a in (agents or list(AGENTS)) if a in AGENTS))
            if leader and leader in AGENTS:
                if leader in ordered:
                    ordered.remove(leader)
                ordered.insert(0, leader)
            if not ordered:
                ordered = list(AGENTS)
            if len(ordered) == 1:
                # 仅点名 1 位（例如 /领导写代码 ... @codex）时，默认其为老大、其余两位为成员
                lead = ordered[0]
                ordered = [lead, *(a for a in AGENTS if a != lead)]
            role_map = {a: ("leader" if i == 0 else "worker") for i, a in enumerate(ordered)}

        leaders = [a for a in ordered if role_map[a] == "leader"]
        workers = [a for a in ordered if role_map[a] == "worker"]
        if len(leaders) != 1:
            raise ValueError("领导模式必须且只能指定 1 位总负责人（老大）")
        if not workers:
            raise ValueError("领导模式至少需要 1 位执行成员")
        # 始终让总负责人排在第一位，便于展示与汇总
        ordered = [leaders[0], *workers]
        return ordered, role_map

    # serial 多角色流水线
    if roles:
        ordered = [a for a in (agents or list(roles.keys()))
                   if a in AGENTS and roles.get(a) not in (None, "", "skip")]
        for a, r in roles.items():
            if a in AGENTS and r not in (None, "", "skip") and a not in ordered:
                ordered.append(a)
        ordered = list(dict.fromkeys(ordered))
        if not ordered:
            raise ValueError("请至少为一位 AI 分配角色")
        role_map = {}
        for a in ordered:
            r = roles.get(a)
            if r not in SERIAL_ROLES:
                raise ValueError(f"串行流水线不支持的角色：{r!r}（可选：{', '.join(SERIAL_ROLES)}）")
            role_map[a] = r
    else:
        ordered = list(dict.fromkeys(a for a in (agents or list(AGENTS)) if a in AGENTS))
        if not ordered:
            raise ValueError("请至少选择一位 AI")
        role_map = {a: ("coder" if i == 0 else "reviewer") for i, a in enumerate(ordered)}
    return ordered, role_map


def parse_coding_command(text: str, default_rounds: int = 2) -> tuple[str, str, list[str], int] | None:
    """解析聊天命令 `/写代码 ...`、`/领导写代码 ...` 或 `/并行写代码 ...`。"""
    s = text.strip()
    if s.startswith("/并行写代码"):
        mode, body, base_rounds = "parallel", s[len("/并行写代码"):].strip(), default_rounds
    elif s.startswith("/领导写代码"):
        mode, body, base_rounds = "leader", s[len("/领导写代码"):].strip(), 3
    elif s.startswith("/写代码"):
        mode, body, base_rounds = "serial", s[len("/写代码"):].strip(), default_rounds
    else:
        return None
    rounds = max(1, min(5, int(base_rounds)))
    m = ROUNDS_RE.search(body)
    if m:
        rounds = max(1, min(5, int(m.group(1))))
        body = body[: m.start()].strip()
    mentioned = parse_mentions(body)
    if mentioned:
        cleaned = re.sub(r"(?:^|\s)@(?:[A-Za-z]+|全部)(?=\s|$)", " ", body).strip()
        body = cleaned
        agents = mentioned
    else:
        agents = list(AGENTS)
    return mode, body, agents, rounds


def parse_review_verdict(text: str) -> tuple[str | None, str]:
    """只看最后 3 个非空行，提取结论 [APPROVE] 或 [CHANGES_REQUESTED: 理由]。"""
    tail = "\n".join([ln for ln in (text or "").splitlines() if ln.strip()][-3:])
    found = list(REVIEW_VERDICT_RE.finditer(tail))
    if not found:
        return None, ""
    m = found[-1]
    return m.group(1).lower(), (m.group(2) or "").strip()


def parse_leader_verdict(text: str) -> str | None:
    """只看最后 3 个非空行，提取总负责人结论 [DONE] 或 [CONTINUE]。"""
    tail = "\n".join([ln for ln in (text or "").splitlines() if ln.strip()][-3:])
    found = list(LEADER_VERDICT_RE.finditer(tail))
    if not found:
        return None
    return found[-1].group(1).lower()


def extract_leader_dispatches(text: str, workers: list[str]) -> list[tuple[str, str]]:
    """从总负责人回复中解析被 @ 点名的执行成员（按首次出现顺序）及其对应的指令片段。"""
    if not text or not workers:
        return []
    # 忽略围栏代码块内的 @，避免示例文本误触发派活
    scrubbed = FENCED_CODE_RE.sub(lambda m: " " * len(m.group(0)), text)
    hits: list[tuple[int, int, str]] = []
    all_mentioned = False
    for m in MENTION_RE.finditer(scrubbed):
        word = m.group(1).lower() if m.group(1) != "全部" else "全部"
        if word in ALL_WORDS:
            all_mentioned = True
            break
        agent = ALIASES.get(word)
        if agent in workers:
            hits.append((m.start(), m.end(), agent))
    if all_mentioned:
        return [(w, text.strip()) for w in workers]
    if not hits:
        return []
    order: list[str] = []
    segments: dict[str, list[str]] = {}
    for idx, (start, _end, agent) in enumerate(hits):
        nxt_start = hits[idx + 1][0] if idx + 1 < len(hits) else len(text)
        seg = text[start:nxt_start].strip()
        if agent not in segments:
            order.append(agent)
            segments[agent] = []
        if seg:
            segments[agent].append(seg)
    return [(a, "\n\n".join(segments[a]) or text.strip()) for a in order]


def new_task_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _publish_task(studio, room_id: int, task_id: str) -> dict | None:
    task = studio.store.get_coding_task(task_id, include_diff=False)
    if task:
        studio.hub.publish(room_id, {"type": "coding_update", "task": task})
    return task


def _synthesize_parallel_title(picked: list[str], agent_prompts: dict[str, str]) -> str:
    parts = []
    for a in picked:
        t = (agent_prompts.get(a) or "").strip()
        if t:
            first = t.splitlines()[0].strip()[:36]
            parts.append(f"{DISPLAY[a]}：{first}")
    return "并行分工 · " + " / ".join(parts) if parts else "并行独立任务"


async def start_coding_task(room, mode: str, prompt: str, agents: list[str] | None = None,
                            rounds: int = 2, roles: dict[str, str] | None = None,
                            agent_prompts: dict[str, str] | None = None,
                            permissions: dict[str, str] | None = None,
                            leader: str | None = None,
                            announce_user: bool = False) -> dict:
    """校验参数、落库任务记录并在后台排入房间锁执行。返回任务摘要。"""
    if mode not in ("serial", "leader", "parallel"):
        raise ValueError("协作模式只支持 serial、leader 或 parallel")
    prompt = (prompt or "").strip()
    clean_prompts = _clean_agent_prompts(agent_prompts)
    clean_perms = _clean_permissions(permissions, mode)

    if mode == "parallel" and not agents and clean_prompts:
        agents = [a for a in AGENTS if a in clean_prompts]
    picked, role_map = normalize_roles(mode, agents, roles, leader=leader)
    clean_prompts = {a: clean_prompts[a] for a in picked if a in clean_prompts}
    clean_perms = {a: clean_perms[a] for a in picked if a in clean_perms}

    if mode == "parallel":
        missing = [DISPLAY[a] for a in picked if not (clean_prompts.get(a) or prompt)]
        if missing:
            raise ValueError(f"请填写公共总任务，或为 {'、'.join(missing)} 填写独立任务")
        display_prompt = prompt or _synthesize_parallel_title(picked, clean_prompts)
    else:
        if not prompt:
            raise ValueError("请填写写代码任务描述")
        display_prompt = prompt

    rounds = max(1, min(5, int(rounds)))

    info = await worktree.git_info(room.s.paths.workspace)
    if mode == "parallel":
        if not info["is_git"] or info["error"]:
            raise worktree.GitError(info["error"] or "并行写代码需要有效的 Git 仓库")

    if announce_user:
        if mode == "parallel":
            lines = [f"/并行写代码 {display_prompt}"]
            for a in picked:
                sub = clean_prompts.get(a)
                if sub:
                    lines.append(f"- {DISPLAY[a]}：{sub}")
            room.post("user", "chat", "\n".join(lines))
        elif mode == "leader":
            lead = picked[0]
            workers = "、".join(DISPLAY[a] for a in picked[1:])
            room.post("user", "chat", f"/领导写代码 {display_prompt}\n总负责人：{DISPLAY[lead]} ｜ 执行成员：{workers}")
        else:
            roster = "、".join(f"{DISPLAY[a]}({ROLE_LABELS[role_map[a]]})" for a in picked)
            room.post("user", "chat", f"/写代码 {display_prompt}\n角色分配：{roster}")

    task_id = new_task_id()
    task = room.s.store.create_coding_task(
        task_id=task_id,
        room_id=room.id,
        mode=mode,
        prompt=display_prompt,
        agents=picked,
        roles=role_map,
        agent_prompts=clean_prompts,
        permissions=clean_perms,
        rounds=rounds,
        base_ref=info.get("head"),
        base_branch=info.get("branch"),
    )
    for agent in picked:
        room.s.store.upsert_coding_candidate(task_id, agent, role=role_map[agent], status="pending")
    _publish_task(room.s, room.id, task_id)
    room.s.spawn(_execute_coding_task(room, task_id), room_id=room.id)
    return room.s.store.get_coding_task(task_id, include_diff=False) or task


async def _execute_coding_task(room, task_id: str) -> None:
    gen = room._gen()
    task = room.s.store.get_coding_task(task_id)
    if not task:
        return
    state = CodingRunState(task_id=task_id, mode=task["mode"])
    async with room.lock:
        if room._gen() != gen or room.deleted:
            room.s.store.update_coding_task(task_id, status="cancelled", error="任务在排队时被取消")
            _publish_task(room.s, room.id, task_id)
            return
        room.cancelled = False
        room.coding = state
        try:
            if task["mode"] == "serial":
                await _run_serial(room, task, state)
            elif task["mode"] == "leader":
                await _run_leader(room, task, state)
            else:
                await _run_parallel(room, task, state)
        except asyncio.CancelledError:
            room.s.store.update_coding_task(task_id, status="cancelled", error="任务被中断")
            _publish_task(room.s, room.id, task_id)
            raise
        except Exception as e:
            err = str(e) or type(e).__name__
            room.s.store.update_coding_task(task_id, status="failed", error=err)
            room.post("system", "system", f"协作写代码失败：{err}")
            _publish_task(room.s, room.id, task_id)
        finally:
            if room.coding is state:
                room.coding = None


def _role_map_for(task: dict) -> dict[str, str]:
    saved = task.get("roles") or {}
    agents = task.get("agents") or []
    if saved:
        return {a: saved.get(a, "coder") for a in agents}
    if task["mode"] == "parallel":
        return {a: "coder" for a in agents}
    if task["mode"] == "leader":
        return {a: ("leader" if i == 0 else "worker") for i, a in enumerate(agents)}
    return {a: ("coder" if i == 0 else "reviewer") for i, a in enumerate(agents)}


async def _collect_round_diff(ws: Path, git_ok: bool, prev_tree: str | None) -> tuple[dict, str | None]:
    """优先计算相对上一轮树快照的增量 Diff；非 Git 仓库或快照不可用时回退到常规工作区 Diff。"""
    if not git_ok:
        return {"has_changes": False, "files": [], "stat": "", "diff": ""}, prev_tree
    curr_tree = await worktree.snapshot_tree(ws)
    if prev_tree and curr_tree:
        return await worktree.collect_tree_diff(ws, prev_tree, curr_tree), curr_tree
    return await worktree.collect_diff(ws), curr_tree or prev_tree


async def _run_serial(room, task: dict, state: CodingRunState) -> None:
    """串行多角色协作：规划 → 编写 → 测试 → 评审（未通过退回修改）→ 文档收尾。
    任务内复用各 AI 会话、轮次间采用增量 Diff，超长文本与大块 Diff 自动归档转指针按需读取。"""
    task_id = task["id"]
    agents: list[str] = task["agents"]
    role_map = _role_map_for(task)
    extra_notes: dict[str, str] = task.get("agent_prompts") or {}
    perms: dict[str, str] = task.get("permissions") or {}
    global_perm = room.settings().get("permission_mode", "read-only")

    planners = [a for a in agents if role_map[a] == "planner"]
    coders = [a for a in agents if role_map[a] == "coder"]
    testers = [a for a in agents if role_map[a] == "tester"]
    reviewers = [a for a in agents if role_map[a] == "reviewer"]
    documenters = [a for a in agents if role_map[a] == "documenter"]

    max_rounds = task["rounds"]
    ws = room.s.paths.workspace
    git_ok = bool(task.get("base_ref"))
    ctx_dir = room.s.paths.context / "coding" / task_id
    prev_tree = await worktree.snapshot_tree(ws) if git_ok else None

    roster_label = " → ".join(f"{DISPLAY[a]}({ROLE_LABELS[role_map[a]]})" for a in agents)
    room.post("system", "round", f"串行流水线开始：{task['prompt']}（分工：{roster_label}）")

    # 阶段 1：规划架构
    plan_chunks: list[str] = []
    for p in planners:
        if state.cancelled or room.cancelled:
            break
        perm = _resolve_perm(p, "planner", perms, global_perm)
        room.post("system", "round", f"── 方案规划（{DISPLAY[p]}）──")
        room.s.store.upsert_coding_candidate(task_id, p, role="planner", status="running")
        _publish_task(room.s, room.id, task_id)
        reply = await room.run_coding_turn(
            p, prompts.coding_planner(task["prompt"], room.name, "serial",
                                      extra_note=extra_notes.get(p, ""), permission=perm),
            cwd=ws, permission=perm, state=state, phase_label="正在规划架构与实现方案",
        )
        if state.cancelled or room.cancelled:
            break
        if reply:
            compact_plan = context.compact_text(
                reply, archive_dir=ctx_dir, workspace=ws, rel_name=f"plan-{p}.md",
            )
            plan_chunks.append(f"[{DISPLAY[p]} 规划]\n{compact_plan}")
            room.s.store.upsert_coding_candidate(task_id, p, role="planner", status="ready", summary=reply[:2500])
        else:
            room.s.store.upsert_coding_candidate(task_id, p, role="planner", status="error", error="未输出规划方案")
        _publish_task(room.s, room.id, task_id)
    plan_text = "\n\n".join(plan_chunks)

    # 阶段 2：编写 → 测试 → 评审迭代闭环
    feedback_notes: list[str] = []
    last_coder_summaries: dict[str, str] = {}
    last_coder_compact: dict[str, str] = {}
    last_test_summary = ""
    approved_all = False
    has_gates = bool(testers or reviewers)
    loop_rounds = max_rounds if (coders and has_gates) else 1

    for round_no in range(1, loop_rounds + 1):
        if state.cancelled or room.cancelled:
            break
        round_start_tree = prev_tree
        prior_work_parts: list[str] = []
        for c in coders:
            if state.cancelled or room.cancelled:
                break
            perm = _resolve_perm(c, "coder", perms, global_perm)
            resumed = state.can_resume(c, ws, perm)
            stage_title = (
                f"第 {round_no} 轮 · 代码编写（{DISPLAY[c]}）"
                if round_no == 1
                else f"第 {round_no} 轮 · 按反馈修改（{DISPLAY[c]}）"
            )
            room.post("system", "round", f"── {stage_title} ──")
            room.s.store.upsert_coding_candidate(task_id, c, role="coder", status="running")
            _publish_task(room.s, room.id, task_id)
            full_prompt = prompts.coding_serial_author(
                task["prompt"], round_no, feedback_notes, room.name,
                plan=plan_text, prior_work="\n\n".join(prior_work_parts),
                extra_note=extra_notes.get(c, ""), permission=perm, resumed=False,
            )
            author_prompt = (
                prompts.coding_serial_author(
                    task["prompt"], round_no, feedback_notes, room.name,
                    prior_work="\n\n".join(prior_work_parts), permission=perm, resumed=True,
                )
                if resumed and round_no > 1
                else full_prompt
            )
            reply = await room.run_coding_turn(
                c, author_prompt, cwd=ws, permission=perm, state=state,
                phase_label="正在编写与修改代码",
                fallback_prompt=full_prompt if resumed and round_no > 1 else None,
            )
            if state.cancelled or room.cancelled:
                break
            if not reply:
                room.s.store.upsert_coding_candidate(task_id, c, role="coder", status="error", error="未能完成本轮输出")
                if len(coders) == 1:
                    room.s.store.update_coding_task(task_id, status="failed", error=f"{DISPLAY[c]} 未返回编写结果")
                    room.post("system", "system", f"串行协作中止：{DISPLAY[c]} 未能完成编写。")
                    _publish_task(room.s, room.id, task_id)
                    return
            else:
                last_coder_summaries[c] = reply
                compact_reply = context.compact_text(
                    reply, archive_dir=ctx_dir, workspace=ws, rel_name=f"r{round_no}-coder-{c}.md",
                )
                last_coder_compact[c] = compact_reply
                prior_work_parts.append(f"[{DISPLAY[c]}]\n{compact_reply}")
                room.s.store.upsert_coding_candidate(task_id, c, role="coder", status="ready", summary=reply[:2500])
            _publish_task(room.s, room.id, task_id)

        if state.cancelled or room.cancelled:
            break

        if not has_gates:
            approved_all = True
            break

        combined_author = "\n\n".join(f"[{DISPLAY[a]}]\n{txt}" for a, txt in last_coder_compact.items()) or "（无前序编写说明）"
        author_names = "、".join(DISPLAY[a] for a in coders) if coders else "编写者"
        feedback_notes = []
        round_approved = True

        # 测试验证阶段（只传本轮增量改动清单 + 小 Diff 内联 / 大 Diff 归档指针）
        test_summaries: list[str] = []
        for t_agent in testers:
            if state.cancelled or room.cancelled:
                break
            perm = _resolve_perm(t_agent, "tester", perms, global_perm)
            resumed = state.can_resume(t_agent, ws, perm)
            diff_info, _ = await _collect_round_diff(ws, git_ok, round_start_tree)
            diff_title = f"第 {round_no} 轮新增改动" if (resumed and round_no > 1) else "当前工作区改动"
            diff_ctx = context.format_diff_context(
                diff_info, archive_dir=ctx_dir, workspace=ws,
                rel_name=f"r{round_no}-test-{t_agent}.patch", title=diff_title,
            )
            room.post("system", "round", f"── 第 {round_no} 轮 · 测试验证（{DISPLAY[t_agent]}）──")
            room.s.store.upsert_coding_candidate(task_id, t_agent, role="tester", status="running")
            _publish_task(room.s, room.id, task_id)
            full_t = prompts.coding_tester(
                task["prompt"], combined_author, round_no=round_no, plan=plan_text,
                extra_note=extra_notes.get(t_agent, ""), permission=perm,
                diff_context=diff_ctx, resumed=False,
            )
            t_prompt = (
                prompts.coding_tester(
                    task["prompt"], combined_author, round_no=round_no,
                    permission=perm, diff_context=diff_ctx, resumed=True,
                )
                if resumed and round_no > 1
                else full_t
            )
            t_reply = await room.run_coding_turn(
                t_agent, t_prompt, cwd=ws, permission=perm, state=state,
                phase_label="正在编写与运行测试",
                fallback_prompt=full_t if resumed and round_no > 1 else None,
            )
            if state.cancelled or room.cancelled:
                break
            if not t_reply:
                room.s.store.upsert_coding_candidate(task_id, t_agent, role="tester", status="error", error="测试验证未返回内容")
            else:
                compact_t = context.compact_text(
                    t_reply, archive_dir=ctx_dir, workspace=ws, rel_name=f"r{round_no}-tester-{t_agent}.md",
                )
                test_summaries.append(f"[{DISPLAY[t_agent]}]\n{compact_t}")
                verdict, reason = parse_review_verdict(t_reply)
                if verdict == "changes_requested":
                    round_approved = False
                    feedback_notes.append(f"[{DISPLAY[t_agent]} · 测试发现问题（{reason or '见下方'}）]：\n{compact_t}")
                room.s.store.upsert_coding_candidate(task_id, t_agent, role="tester", status="ready", summary=t_reply[:2500])
            _publish_task(room.s, room.id, task_id)
        last_test_summary = "\n\n".join(test_summaries)

        if state.cancelled or room.cancelled:
            break

        # 评审阶段（大 Diff 自动转清单+归档指针；续聊轮次只传本轮增量改动）
        if reviewers:
            for rev in reviewers:
                if state.cancelled or room.cancelled:
                    break
                perm = _resolve_perm(rev, "reviewer", perms, global_perm)
                resumed = state.can_resume(rev, ws, perm)
                diff_info, _ = await _collect_round_diff(ws, git_ok, round_start_tree)
                diff_title = f"第 {round_no} 轮新增改动" if (resumed and round_no > 1) else "当前工作区改动"
                diff_ctx = context.format_diff_context(
                    diff_info, archive_dir=ctx_dir, workspace=ws,
                    rel_name=f"r{round_no}-review-{rev}.patch", title=diff_title,
                )
                room.post("system", "round", f"── 第 {round_no} 轮 · 代码评审（{DISPLAY[rev]}）──")
                room.s.store.upsert_coding_candidate(task_id, rev, role="reviewer", status="running")
                _publish_task(room.s, room.id, task_id)
                full_rev = prompts.coding_serial_reviewer(
                    task["prompt"], author_name=author_names, author_summary=combined_author,
                    round_no=round_no, plan=plan_text, test_summary=last_test_summary,
                    extra_note=extra_notes.get(rev, ""), permission=perm,
                    diff_context=diff_ctx, resumed=False,
                )
                rev_prompt = (
                    prompts.coding_serial_reviewer(
                        task["prompt"], author_name=author_names, author_summary=combined_author,
                        round_no=round_no, test_summary=last_test_summary, permission=perm,
                        diff_context=diff_ctx, resumed=True,
                    )
                    if resumed and round_no > 1
                    else full_rev
                )
                rev_reply = await room.run_coding_turn(
                    rev, rev_prompt, cwd=ws, permission=perm, state=state,
                    phase_label="正在评审代码改动",
                    fallback_prompt=full_rev if resumed and round_no > 1 else None,
                )
                if state.cancelled or room.cancelled:
                    break
                if not rev_reply:
                    room.s.store.upsert_coding_candidate(task_id, rev, role="reviewer", status="error", error="评审未返回内容")
                else:
                    compact_rev = context.compact_text(
                        rev_reply, archive_dir=ctx_dir, workspace=ws, rel_name=f"r{round_no}-reviewer-{rev}.md",
                    )
                    verdict, reason = parse_review_verdict(rev_reply)
                    if verdict == "changes_requested":
                        round_approved = False
                        feedback_notes.append(f"[{DISPLAY[rev]} · 评审意见（{reason or '见下方'}）]：\n{compact_rev}")
                    room.s.store.upsert_coding_candidate(task_id, rev, role="reviewer", status="ready", summary=rev_reply[:2500])
                _publish_task(room.s, room.id, task_id)

        # 本轮结束时推进工作区快照基线，下一轮即可只看增量 Diff
        if git_ok:
            prev_tree = await worktree.snapshot_tree(ws) or prev_tree

        if state.cancelled or room.cancelled:
            break
        if round_approved:
            approved_all = True
            room.post("system", "round", f"第 {round_no} 轮测试与评审通过")
            break
        if round_no < loop_rounds and coders:
            room.post("system", "round", f"第 {round_no} 轮收到修改建议，交回 {author_names} 调整")

    # 阶段 3：文档整理与变更总结
    if not (state.cancelled or room.cancelled) and documenters:
        diff_info = await worktree.collect_diff(ws) if git_ok else {"has_changes": False, "files": [], "stat": "", "diff": ""}
        diff_ctx = context.format_diff_context(
            diff_info, archive_dir=ctx_dir, workspace=ws,
            rel_name="final-doc.patch", title="最终改动",
        )
        work_summary = "\n\n".join(
            [*(f"[{DISPLAY[a]}]\n{txt}" for a, txt in last_coder_compact.items()),
             *([last_test_summary] if last_test_summary else [])]
        )
        for doc_agent in documenters:
            if state.cancelled or room.cancelled:
                break
            perm = _resolve_perm(doc_agent, "documenter", perms, global_perm)
            room.post("system", "round", f"── 文档整理（{DISPLAY[doc_agent]}）──")
            room.s.store.upsert_coding_candidate(task_id, doc_agent, role="documenter", status="running")
            _publish_task(room.s, room.id, task_id)
            d_prompt = prompts.coding_documenter(
                task["prompt"], work_summary=work_summary, writable=perm != "read-only",
                extra_note=extra_notes.get(doc_agent, ""), permission=perm, diff_context=diff_ctx,
            )
            d_reply = await room.run_coding_turn(
                doc_agent, d_prompt, cwd=ws, permission=perm, state=state, phase_label="正在整理文档与变更说明",
            )
            if state.cancelled or room.cancelled:
                break
            if d_reply:
                room.s.store.upsert_coding_candidate(task_id, doc_agent, role="documenter", status="ready", summary=d_reply[:2500])
            else:
                room.s.store.upsert_coding_candidate(task_id, doc_agent, role="documenter", status="error", error="未输出文档总结")
            _publish_task(room.s, room.id, task_id)

    if state.cancelled or room.cancelled:
        room.s.store.update_coding_task(task_id, status="cancelled", error="已停止")
        room.post("system", "system", "串行协作已停止。")
        _publish_task(room.s, room.id, task_id)
        return

    final_diff = await worktree.collect_diff(ws) if git_ok else {"has_changes": False, "files": [], "stat": "", "diff": ""}
    diff_owner = (coders or testers or documenters or agents)[0]
    owner_summary = last_coder_summaries.get(diff_owner) or (
        next((c["summary"] for c in (room.s.store.get_coding_task(task_id, False) or {}).get("candidates", [])
              if c["agent"] == diff_owner), "")
    )
    room.s.store.upsert_coding_candidate(
        task_id, diff_owner,
        role=role_map[diff_owner],
        branch=task.get("base_branch"),
        status="ready" if final_diff.get("has_changes") or owner_summary else "no_changes",
        summary=owner_summary[:2500],
        files=final_diff.get("files", []),
        diff_stat=final_diff.get("stat", ""),
        diff_text=final_diff.get("diff", ""),
    )
    if coders or testers or documenters:
        summary_line = "审查通过，代码已写入工作区" if approved_all else "已达到审查轮数上限，代码已写入工作区（可查看审查意见）"
    else:
        summary_line = "规划与评审已完成"
    room.s.store.update_coding_task(task_id, status="completed", summary=summary_line)
    room.post("system", "system", f"串行协作完成：{summary_line}。可在「代码协作」面板查看详情与 Diff。")
    _publish_task(room.s, room.id, task_id)


async def _run_leader(room, task: dict, state: CodingRunState) -> None:
    """串行领导模式：总负责人统筹 @ 派活 → 成员串行执行并 @老大 汇报 → 老大验收复核/继续派活或向用户总汇报。
    复用总负责人与成员的任务内会话，轮次间只传增量改动与精简汇报。"""
    task_id = task["id"]
    agents: list[str] = task["agents"]
    role_map = _role_map_for(task)
    extra_notes: dict[str, str] = task.get("agent_prompts") or {}
    perms: dict[str, str] = task.get("permissions") or {}
    global_perm = room.settings().get("permission_mode", "read-only")

    leader = next((a for a in agents if role_map.get(a) == "leader"), agents[0])
    workers = [a for a in agents if a != leader]
    max_rounds = task["rounds"]
    ws = room.s.paths.workspace
    git_ok = bool(task.get("base_ref"))
    ctx_dir = room.s.paths.context / "coding" / task_id
    prev_tree = await worktree.snapshot_tree(ws) if git_ok else None
    leader_perm = _resolve_perm(leader, "leader", perms, global_perm)
    worker_notes = {w: extra_notes.get(w, "") for w in workers}

    worker_names = "、".join(DISPLAY[w] for w in workers)
    room.post("system", "round", f"领导模式协作开始：{task['prompt']}（总负责人：{DISPLAY[leader]} ｜ 成员：{worker_names}）")

    # 第 1 步：总负责人统筹拆解并 @ 派活
    room.post("system", "round", f"── 第 1 轮 · 总负责人统筹派活（{DISPLAY[leader]}）──")
    room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="running")
    _publish_task(room.s, room.id, task_id)
    dispatch_prompt = prompts.coding_leader_dispatch(
        task["prompt"], leader, workers, room.name,
        worker_notes=worker_notes, leader_note=extra_notes.get(leader, ""), permission=leader_perm,
    )
    leader_reply = await room.run_coding_turn(
        leader, dispatch_prompt, cwd=ws, permission=leader_perm, state=state,
        phase_label="正在统筹规划并 @ 成员派活",
    )
    if state.cancelled or room.cancelled:
        room.s.store.update_coding_task(task_id, status="cancelled", error="已停止")
        room.post("system", "system", "领导模式协作已停止。")
        _publish_task(room.s, room.id, task_id)
        return
    if not leader_reply:
        room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="error", error="总负责人未返回统筹指令")
        room.s.store.update_coding_task(task_id, status="failed", error=f"总负责人 {DISPLAY[leader]} 未返回统筹指令")
        room.post("system", "system", f"领导模式中止：总负责人 {DISPLAY[leader]} 未返回指令。")
        _publish_task(room.s, room.id, task_id)
        return

    final_leader_report = leader_reply
    room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="ready", summary=leader_reply[:2500])
    _publish_task(room.s, room.id, task_id)

    initial_verdict = parse_leader_verdict(leader_reply)
    dispatches = extract_leader_dispatches(leader_reply, workers)
    if initial_verdict == "done" and not dispatches:
        dispatches = []
    elif not dispatches:
        dispatches = [(w, leader_reply) for w in workers]

    latest_dispatch_compact = context.compact_text(
        leader_reply, archive_dir=ctx_dir, workspace=ws, rel_name="r1-leader-dispatch.md",
    )
    completed_rounds = 0

    for round_no in range(1, max_rounds + 1):
        if state.cancelled or room.cancelled or not dispatches:
            break
        completed_rounds = round_no
        round_start_tree = prev_tree
        round_reports: list[tuple[str, str]] = []
        prior_blocks: list[str] = []

        for worker, assigned in dispatches:
            if state.cancelled or room.cancelled:
                break
            w_perm = _resolve_perm(worker, "worker", perms, global_perm)
            resumed = state.can_resume(worker, ws, w_perm)
            leader_tag = prompts.AGENT_MENTION[leader]
            assigned_compact = context.compact_text(
                assigned, archive_dir=ctx_dir, workspace=ws,
                rel_name=f"r{round_no}-assign-{worker}.md",
            )
            room.post("system", "round", f"── 第 {round_no} 轮 · {DISPLAY[worker]} 执行并向 {leader_tag} 汇报 ──")
            room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="running")
            _publish_task(room.s, room.id, task_id)
            full_w = prompts.coding_leader_worker(
                task["prompt"], leader, worker,
                leader_dispatch=latest_dispatch_compact,
                assigned_task=assigned_compact,
                round_no=round_no,
                prior_reports="\n\n".join(prior_blocks),
                extra_note=extra_notes.get(worker, ""),
                permission=w_perm,
                resumed=False,
            )
            w_prompt = (
                prompts.coding_leader_worker(
                    task["prompt"], leader, worker,
                    leader_dispatch=latest_dispatch_compact,
                    assigned_task=assigned_compact,
                    round_no=round_no,
                    prior_reports="\n\n".join(prior_blocks),
                    permission=w_perm,
                    resumed=True,
                )
                if resumed and round_no > 1
                else full_w
            )
            w_reply = await room.run_coding_turn(
                worker, w_prompt, cwd=ws, permission=w_perm, state=state,
                phase_label=f"正在执行任务并向 {DISPLAY[leader]} 汇报",
                fallback_prompt=full_w if resumed and round_no > 1 else None,
            )
            if state.cancelled or room.cancelled:
                break
            if w_reply:
                compact_w = context.compact_text(
                    w_reply, archive_dir=ctx_dir, workspace=ws,
                    rel_name=f"r{round_no}-worker-{worker}.md",
                )
                round_reports.append((worker, compact_w))
                prior_blocks.append(f"[{DISPLAY[worker]} 向 {DISPLAY[leader]} 汇报]\n{compact_w}")
                room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="ready", summary=w_reply[:2500])
            else:
                round_reports.append((worker, "（未返回执行汇报）"))
                room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="error", error="未返回执行汇报")
            _publish_task(room.s, room.id, task_id)

        if state.cancelled or room.cancelled:
            break

        # 总负责人验收成员汇报与本轮增量改动清单（复用总负责人本任务会话）
        is_final = round_no >= max_rounds
        leader_resumed = state.can_resume(leader, ws, leader_perm)
        diff_info, next_tree = await _collect_round_diff(ws, git_ok, round_start_tree)
        prev_tree = next_tree or prev_tree
        diff_title = f"第 {round_no} 轮工作区新增改动" if (leader_resumed and round_no > 1) else "当前工作区改动"
        diff_ctx = context.format_diff_context(
            diff_info, archive_dir=ctx_dir, workspace=ws,
            rel_name=f"r{round_no}-leader-diff.patch", title=diff_title,
        )
        stage_title = (
            f"最终验收与向你汇报（{DISPLAY[leader]}）"
            if is_final
            else f"第 {round_no} 轮 · 总负责人验收复核（{DISPLAY[leader]}）"
        )
        room.post("system", "round", f"── {stage_title} ──")
        room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="running")
        _publish_task(room.s, room.id, task_id)

        full_review = prompts.coding_leader_review(
            task["prompt"], leader, workers, round_no, max_rounds, round_reports,
            worker_notes=worker_notes, leader_note=extra_notes.get(leader, ""),
            is_final=is_final, permission=leader_perm, diff_context=diff_ctx, resumed=False,
        )
        review_prompt = (
            prompts.coding_leader_review(
                task["prompt"], leader, workers, round_no, max_rounds, round_reports,
                worker_notes=worker_notes, is_final=is_final,
                permission=leader_perm, diff_context=diff_ctx, resumed=True,
            )
            if leader_resumed
            else full_review
        )
        review_reply = await room.run_coding_turn(
            leader, review_prompt, cwd=ws, permission=leader_perm, state=state,
            phase_label="正在验收成员汇报并向你总结" if is_final else "正在验收汇报并决策下一步",
            fallback_prompt=full_review if leader_resumed else None,
        )
        if state.cancelled or room.cancelled:
            break
        if review_reply:
            final_leader_report = review_reply
            room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="ready", summary=review_reply[:2500])
        else:
            room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="error", error="总负责人未返回验收结论")
        _publish_task(room.s, room.id, task_id)

        if is_final or not review_reply:
            break
        verdict = parse_leader_verdict(review_reply)
        next_dispatches = extract_leader_dispatches(review_reply, workers)
        if verdict == "done" or not next_dispatches:
            break
        latest_dispatch_compact = context.compact_text(
            review_reply, archive_dir=ctx_dir, workspace=ws,
            rel_name=f"r{round_no + 1}-leader-dispatch.md",
        )
        dispatches = next_dispatches
        targets = "、".join(prompts.AGENT_MENTION[w] for w, _ in dispatches)
        room.post("system", "round", f"{DISPLAY[leader]} 继续向 {targets} 派发第 {round_no + 1} 轮任务")

    if state.cancelled or room.cancelled:
        room.s.store.update_coding_task(task_id, status="cancelled", error="已停止")
        room.post("system", "system", "领导模式协作已停止。")
        _publish_task(room.s, room.id, task_id)
        return

    final_diff = await worktree.collect_diff(ws) if git_ok else {"has_changes": False, "files": [], "stat": "", "diff": ""}
    room.s.store.upsert_coding_candidate(
        task_id, leader,
        role="leader",
        branch=task.get("base_branch"),
        status="ready",
        summary=final_leader_report[:2500],
        files=final_diff.get("files", []),
        diff_stat=final_diff.get("stat", ""),
        diff_text=final_diff.get("diff", ""),
    )
    summary_line = (
        f"总负责人 {DISPLAY[leader]} 统筹 {completed_rounds} 轮协作并完成验收汇报"
        if completed_rounds
        else f"总负责人 {DISPLAY[leader]} 已直接完成汇总汇报"
    )
    room.s.store.update_coding_task(task_id, status="completed", summary=summary_line)
    room.post("system", "system", f"领导模式协作完成：{summary_line}。可在「代码协作」面板查看最终汇报与 Diff。")
    _publish_task(room.s, room.id, task_id)


async def _run_parallel(room, task: dict, state: CodingRunState) -> None:
    """并行独立任务：每位参与 AI 独占一个 git worktree 并发完成各自任务 → 等待用户逐个审阅 Diff 并确认合并。"""
    task_id = task["id"]
    coders: list[str] = task["agents"]
    agent_tasks: dict[str, str] = task.get("agent_prompts") or {}
    perms: dict[str, str] = task.get("permissions") or {}
    global_perm = room.settings().get("permission_mode", "read-only")

    ws = room.s.paths.workspace
    info = await worktree.git_info(ws)
    if not info["is_git"] or info["error"]:
        raise worktree.GitError(info["error"] or "当前工作区不是有效的 Git 仓库")
    repo_root = Path(info["root"])
    base_ref = info["head"]
    await worktree.ensure_studio_excluded(repo_root)
    room.s.store.update_coding_task(task_id, base_ref=base_ref, base_branch=info["branch"])

    names = " / ".join(DISPLAY[a] for a in coders)
    room.post("system", "round", f"并行独立开发开始：{task['prompt']}（隔离 Worktree：{names}）")

    created: dict[str, dict] = {}
    try:
        for agent in coders:
            wt = await worktree.create_worktree(repo_root, room.s.paths.worktrees, task_id, agent, base_ref)
            created[agent] = wt
            room.s.store.upsert_coding_candidate(
                task_id, agent, role="coder", branch=wt["branch"], worktree_path=wt["path"], status="running"
            )
    except Exception:
        for wt in created.values():
            await worktree.remove_worktree(repo_root, Path(wt["path"]), wt["branch"], room.s.paths.worktrees)
        raise

    _publish_task(room.s, room.id, task_id)

    async def run_one(agent: str) -> None:
        wt = created[agent]
        wt_path = Path(wt["path"])
        branch = wt["branch"]
        my_task = (agent_tasks.get(agent) or "").strip() or task["prompt"]
        perm = _resolve_perm(agent, "coder", perms, global_perm)
        if perm == "read-only":
            perm = "edit"
        prompt_text = prompts.coding_parallel_worker(
            my_task, agent, branch, str(wt_path),
            shared_goal=task["prompt"] if agent_tasks.get(agent) else "",
            permission=perm,
        )
        try:
            reply = await room.run_coding_turn(
                agent, prompt_text, cwd=wt_path, permission=perm, state=state,
                phase_label="正在独立分支执行专属任务",
            )
            if state.cancelled or room.cancelled:
                room.s.store.upsert_coding_candidate(task_id, agent, role="coder", status="cancelled",
                                                     summary=(reply or "")[:2500])
                _publish_task(room.s, room.id, task_id)
                return
            await worktree.commit_worktree_changes(wt_path, agent, my_task)
            diff = await worktree.collect_diff(wt_path, base_ref=base_ref, target_ref=branch)
            status = "ready" if diff["has_changes"] else "no_changes"
            room.s.store.upsert_coding_candidate(
                task_id, agent,
                role="coder",
                status=status,
                summary=(reply or "")[:2500],
                files=diff["files"],
                diff_stat=diff["stat"],
                diff_text=diff["diff"],
                error=None if reply or diff["has_changes"] else "未输出代码改动",
            )
        except Exception as e:
            room.s.store.upsert_coding_candidate(task_id, agent, role="coder", status="error",
                                                 error=str(e) or type(e).__name__)
        _publish_task(room.s, room.id, task_id)

    await asyncio.gather(*(run_one(a) for a in coders))

    fresh = room.s.store.get_coding_task(task_id, include_diff=False)
    candidates = (fresh or {}).get("candidates") or []
    ready_branches = [c for c in candidates if c["status"] == "ready" and c.get("branch")]

    if state.cancelled or room.cancelled:
        for c in candidates:
            if c["status"] != "ready" and c.get("worktree_path"):
                await worktree.remove_worktree(repo_root, Path(c["worktree_path"]), c.get("branch"),
                                               room.s.paths.worktrees)
                room.s.store.upsert_coding_candidate(task_id, c["agent"], worktree_path=None, branch=None)
        status = "awaiting_review" if ready_branches else "cancelled"
        room.s.store.update_coding_task(task_id, status=status, summary="并行协作已停止")
        room.post("system", "system", "并行协作已停止。" + ("已生成的 worktree 改动保留在「代码协作」面板。" if ready_branches else ""))
        _publish_task(room.s, room.id, task_id)
        return

    for c in candidates:
        if c["status"] in ("no_changes", "error") and c.get("worktree_path"):
            await worktree.remove_worktree(repo_root, Path(c["worktree_path"]), c.get("branch"),
                                           room.s.paths.worktrees)
            room.s.store.upsert_coding_candidate(task_id, c["agent"], worktree_path=None, branch=None)

    if ready_branches:
        who = "、".join(DISPLAY[c["agent"]] for c in ready_branches)
        msg = f"{len(ready_branches)} 个独立分支已完成改动（{who}），等待你逐个审阅并确认合并"
        room.s.store.update_coding_task(task_id, status="awaiting_review", summary=msg)
        room.post("system", "system", f"并行开发完成：{msg}。请前往「代码协作」面板查看 Diff 并确认合并。")
    else:
        room.s.store.update_coding_task(task_id, status="completed", summary="各独立分支均未产生代码文件改动")
        room.post("system", "system", "并行开发结束：各独立分支均未产生代码文件改动，已自动清理临时 worktree。")
    _publish_task(room.s, room.id, task_id)


async def merge_candidate(studio, task_id: str, agent: str) -> dict:
    """用户确认合并某位 AI 的并行 worktree 分支到主工作区当前分支。"""
    async with studio.coding_lock:
        task = studio.store.get_coding_task(task_id, include_diff=False)
        if not task:
            raise KeyError(task_id)
        if task["mode"] != "parallel":
            raise ValueError("只有并行写代码任务支持合并 worktree 分支")
        cand = next((c for c in task["candidates"] if c["agent"] == agent), None)
        if not cand:
            raise KeyError(agent)
        if cand["status"] != "ready" or not cand.get("branch"):
            raise ValueError(f"{DISPLAY.get(agent, agent)} 当前不可合并（状态：{cand['status']}）")

        info = await worktree.git_info(studio.paths.workspace)
        if not info["is_git"] or info["error"]:
            raise worktree.GitError(info["error"] or "当前工作区不是有效的 Git 仓库")
        repo_root = Path(info["root"])

        my_task = (task.get("agent_prompts") or {}).get(agent) or task["prompt"]
        title = " ".join(my_task.splitlines())[:60]
        res = await worktree.merge_branch(
            repo_root,
            cand["branch"],
            message=f"Merge {DISPLAY[agent]} ({cand['branch']}): {title}",
        )
        await worktree.remove_worktree(
            repo_root,
            Path(cand["worktree_path"]) if cand.get("worktree_path") else None,
            cand["branch"],
            studio.paths.worktrees,
        )
        studio.store.upsert_coding_candidate(
            task_id, agent, status="merged", worktree_path=None, branch=None, error=None
        )
        updated = studio.store.get_coding_task(task_id, include_diff=False)
        still_ready = any(c["status"] == "ready" and c.get("branch") for c in updated["candidates"])
        if not still_ready:
            merged_names = [DISPLAY[c["agent"]] for c in updated["candidates"] if c["status"] == "merged"]
            studio.store.update_coding_task(
                task_id, status="completed",
                summary=f"已合并 {'、'.join(merged_names)} 的分支（{res['commit']}）",
            )
        final = _publish_task(studio, task["room_id"], task_id)
        if task["room_id"] in studio.rooms or studio.store.get_room(task["room_id"]):
            msg = studio.store.add_message(
                task["room_id"], "system", "system",
                f"已确认合并 {DISPLAY[agent]} 的并行修改到当前分支（提交 {res['commit']}）",
            )
            studio.hub.publish(task["room_id"], {"type": "message", "message": msg})
        return {"merged": True, "commit": res["commit"], "task": final}


async def discard_candidate(studio, task_id: str, agent: str) -> dict:
    """放弃并清理某位 AI 的并行 worktree 分支。"""
    async with studio.coding_lock:
        task = studio.store.get_coding_task(task_id, include_diff=False)
        if not task:
            raise KeyError(task_id)
        cand = next((c for c in task["candidates"] if c["agent"] == agent), None)
        if not cand:
            raise KeyError(agent)
        info = await worktree.git_info(studio.paths.workspace)
        repo_root = Path(info["root"]) if info.get("root") else None
        if cand.get("worktree_path") or cand.get("branch"):
            await worktree.remove_worktree(
                repo_root,
                Path(cand["worktree_path"]) if cand.get("worktree_path") else None,
                cand.get("branch"),
                studio.paths.worktrees,
            )
        if cand["status"] != "merged":
            studio.store.upsert_coding_candidate(task_id, agent, status="discarded",
                                                 worktree_path=None, branch=None)
        updated = studio.store.get_coding_task(task_id, include_diff=False)
        still_ready = any(c["status"] == "ready" and c.get("branch") for c in updated["candidates"])
        if not still_ready and updated["status"] == "awaiting_review":
            merged_names = [DISPLAY[c["agent"]] for c in updated["candidates"] if c["status"] == "merged"]
            if merged_names:
                studio.store.update_coding_task(
                    task_id, status="completed",
                    summary=f"已合并 {'、'.join(merged_names)}，其余分支已清理",
                )
            else:
                studio.store.update_coding_task(task_id, status="cancelled", summary="已放弃并清理全部并行分支")
        final = _publish_task(studio, task["room_id"], task_id)
        return {"ok": True, "task": final}


async def cleanup_task(studio, task_id: str) -> dict:
    """清理任务下所有尚未合并的 worktree 与临时分支。"""
    async with studio.coding_lock:
        task = studio.store.get_coding_task(task_id, include_diff=False)
        if not task:
            raise KeyError(task_id)
        info = await worktree.git_info(studio.paths.workspace)
        repo_root = Path(info["root"]) if info.get("root") else None
        for cand in task["candidates"]:
            if cand.get("worktree_path") or cand.get("branch"):
                await worktree.remove_worktree(
                    repo_root,
                    Path(cand["worktree_path"]) if cand.get("worktree_path") else None,
                    cand.get("branch"),
                    studio.paths.worktrees,
                )
                if cand["status"] in ("ready", "pending", "running"):
                    studio.store.upsert_coding_candidate(task_id, cand["agent"], status="discarded",
                                                         worktree_path=None, branch=None)
        updated = studio.store.get_coding_task(task_id, include_diff=False)
        merged_names = [DISPLAY[c["agent"]] for c in updated["candidates"] if c["status"] == "merged"]
        if updated["status"] in ("awaiting_review", "running"):
            if merged_names:
                studio.store.update_coding_task(
                    task_id, status="completed",
                    summary=f"已合并 {'、'.join(merged_names)}，其余未合并分支已清理",
                )
            else:
                studio.store.update_coding_task(task_id, status="cancelled", summary="已清理全部未合并分支")
        final = _publish_task(studio, task["room_id"], task_id)
        return {"ok": True, "task": final}


async def cleanup_room_worktrees(studio, room_id: int) -> None:
    """删除讨论室前清理该讨论室关联的所有残留 worktree 与临时分支。"""
    tasks = studio.store.list_coding_tasks(room_id=room_id)
    if not tasks:
        return
    info = await worktree.git_info(studio.paths.workspace)
    repo_root = Path(info["root"]) if info.get("root") else None
    for t in tasks:
        for c in t["candidates"]:
            if c.get("worktree_path") or c.get("branch"):
                await worktree.remove_worktree(
                    repo_root,
                    Path(c["worktree_path"]) if c.get("worktree_path") else None,
                    c.get("branch"),
                    studio.paths.worktrees,
                )
        context.cleanup_dir(studio.paths.context / "coding" / t["id"])
    studio.store.delete_room_coding_tasks(room_id)
