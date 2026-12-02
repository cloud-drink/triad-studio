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
    pool: dict[tuple[str, str, str | None, str | None, bool, str], object] = field(default_factory=dict)
    sessions: dict[str, tuple[str, Path, str]] = field(default_factory=dict)
    user_notes: list[str] = field(default_factory=list)
    bus_queue: list[dict] = field(default_factory=list)

    def can_resume(self, agent: str, cwd: Path, permission: str) -> bool:
        saved = self.sessions.get(agent)
        return bool(saved and saved[0] and saved[1] == cwd and saved[2] == permission)

    def drain_user_notes(self) -> list[str]:
        if not self.user_notes:
            return []
        notes = list(self.user_notes)
        self.user_notes.clear()
        return notes

    def take_bus_flights(
        self,
        *,
        from_agent: str | None = None,
        to_agents: list[str] | set[str] | None = None,
    ) -> list[dict]:
        """取出并消费本阶段通过 triad_bus 发出的匹配消息（保持发送顺序）。"""
        allowed = set(to_agents) if to_agents is not None else None
        matched: list[dict] = []
        remain: list[dict] = []
        for f in self.bus_queue:
            ok_from = from_agent is None or f.get("from_agent") == from_agent
            ok_to = allowed is None or f.get("to_agent") in allowed
            if ok_from and ok_to:
                matched.append(f)
            else:
                remain.append(f)
        self.bus_queue = remain
        return matched

    async def close_pool(self) -> None:
        """关闭本次写代码任务内复用的全部 AI 适配器进程，确保退出/取消/出错零残留。"""
        seen: set[int] = set()
        items = [*self.pool.values(), *self.adapters.values()]
        self.pool.clear()
        self.adapters.clear()
        for ad in items:
            if ad is None or id(ad) in seen:
                continue
            seen.add(id(ad))
            try:
                await ad.close()
            except Exception:
                pass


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


def _group_bus_dispatches(flights: list[dict]) -> list[dict]:
    """按发送顺序合并总负责人通过 triad_bus 发给各成员的任务消息。"""
    order: list[str] = []
    grouped: dict[str, dict] = {}
    for f in flights:
        w = f.get("to_agent")
        if not w:
            continue
        if w not in grouped:
            order.append(w)
            grouped[w] = {"worker": w, "summaries": [], "refs": [], "flight_ids": []}
        entry = grouped[w]
        s = (f.get("summary") or "").strip()
        if s:
            entry["summaries"].append(s)
        for r in (f.get("refs") or []):
            if isinstance(r, str) and r.strip() and r.strip() not in entry["refs"]:
                entry["refs"].append(r.strip())
        if f.get("id"):
            entry["flight_ids"].append(f["id"])
    return [
        {
            "worker": w,
            "summary": "\n\n".join(grouped[w]["summaries"]),
            "refs": grouped[w]["refs"],
            "flight_ids": grouped[w]["flight_ids"],
        }
        for w in order
    ]


def _format_bus_report(flights: list[dict]) -> tuple[str, list[str]]:
    """将成员通过 triad_bus 回传给总负责人的精简消息与文件引用汇总成文本。"""
    parts: list[str] = []
    refs: list[str] = []
    fids: list[str] = []
    for f in flights:
        s = (f.get("summary") or "").strip()
        if s:
            parts.append(s)
        for r in (f.get("refs") or []):
            if isinstance(r, str) and r.strip() and r.strip() not in refs:
                refs.append(r.strip())
        if f.get("id"):
            fids.append(f["id"])
    text = "\n\n".join(parts)
    if refs:
        text += ("\n\n" if text else "") + "关联文件：" + "、".join(f"`{r}`" for r in refs)
    return text, fids


def _sync_bus_ids(room, flight_ids: list[str], status: str) -> None:
    for fid in flight_ids:
        if fid:
            room._sync_bus_msg(fid, status=status)


def new_task_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _publish_task(studio, room_id: int, task_id: str) -> dict | None:
    task = studio.store.get_coding_task(task_id, include_diff=False)
    if task:
        studio.hub.publish(room_id, {"type": "coding_update", "task": task})
        # 由 AI 自动发起的写代码任务：讨论室里对应的模式切换卡片随任务状态同步（按 task_id 查库，重启后依然有效）
        # 讨论室未加载（例如从「代码协作」页直接合并/放弃）时同样直接落库并广播
        card = studio.store.find_mode_card(room_id, task_id)
        m = studio.store.get_message(card) if card is not None else None
        meta = dict((m or {}).get("meta") or {})
        if m and (meta.get("mode") or {}).get("status") != task.get("status"):
            meta["mode"] = {**(meta.get("mode") or {}), "status": task.get("status")}
            m = studio.store.update_message(card, meta=meta)
            if m:
                studio.hub.publish(room_id, {"type": "message_update", "message": m})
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
                            isolated: bool | None = None,
                            announce_user: bool = False) -> dict:
    """校验参数、落库任务记录并在后台排入房间锁执行。返回任务摘要。
    isolated：串行/领导模式下是否使用单任务隔离 worktree（None 时在干净 Git 仓库默认开启隔离，非 Git 或主工作区脏时回退直写）。"""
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
    git_ready = bool(info["is_git"] and not info["error"])
    if mode == "parallel":
        if not git_ready:
            raise worktree.GitError(info["error"] or "并行写代码需要有效的 Git 仓库")
        worktree_mode = "worktree"
    else:
        if isolated is True:
            if not git_ready:
                raise worktree.GitError(info["error"] or "隔离 Worktree 模式需要有效的 Git 仓库")
            worktree_mode = "worktree"
        elif isolated is False:
            worktree_mode = "direct"
        else:
            # 干净的 Git 仓库默认单任务 Worktree 隔离，主工作区脏或非 Git 时回退直写
            worktree_mode = "worktree" if (git_ready and not info["dirty"]) else "direct"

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
            tag = "隔离 Worktree" if worktree_mode == "worktree" else "直接写入主工作区"
            room.post("user", "chat", f"/领导写代码 {display_prompt}\n总负责人：{DISPLAY[lead]} ｜ 执行成员：{workers} ｜ {tag}")
        else:
            roster = "、".join(f"{DISPLAY[a]}({ROLE_LABELS[role_map[a]]})" for a in picked)
            tag = "隔离 Worktree" if worktree_mode == "worktree" else "直接写入主工作区"
            room.post("user", "chat", f"/写代码 {display_prompt}\n角色分配：{roster} ｜ {tag}")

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
        worktree_mode=worktree_mode,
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
    try:
        await room.lock.acquire()
    except asyncio.CancelledError:
        # 排队等锁时被取消（退出/删除讨论室）：不要让任务和卡片停在「进行中」
        room.pending_mode = None if room.pending_mode == "coding" else room.pending_mode
        room.s.store.update_coding_task(task_id, status="cancelled", error="任务在排队时被取消")
        _publish_task(room.s, room.id, task_id)
        raise
    try:
        if room.pending_mode == "coding":
            room.pending_mode = None
        await _execute_locked(room, task, task_id, state, gen)
    finally:
        room.lock.release()


async def _execute_locked(room, task: dict, task_id: str, state: "CodingRunState", gen: int) -> None:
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
        await state.close_pool()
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


async def _prepare_task_workdir(room, task: dict, owner_agent: str, owner_role: str) -> tuple[Path, Path | None, dict | None, str | None, bool]:
    """串行/领导模式执行目录准备：worktree 隔离模式创建单任务 worktree，直写模式直接返回主工作区。"""
    main_ws = room.s.paths.workspace
    if task.get("worktree_mode") != "worktree":
        git_ok = bool(task.get("base_ref"))
        return main_ws, None, None, task.get("base_ref"), git_ok

    info = await worktree.git_info(main_ws)
    if not info["is_git"] or info["error"]:
        raise worktree.GitError(info["error"] or "当前工作区不是有效的 Git 仓库")
    repo_root = Path(info["root"])
    base_ref = info["head"]
    await worktree.ensure_studio_excluded(repo_root)
    room.s.store.update_coding_task(task["id"], base_ref=base_ref, base_branch=info["branch"])
    wt = await worktree.create_worktree(repo_root, room.s.paths.worktrees, task["id"], "task", base_ref)
    room.s.store.upsert_coding_candidate(
        task["id"], owner_agent, role=owner_role,
        branch=wt["branch"], worktree_path=wt["path"], status="running",
    )
    _publish_task(room.s, room.id, task["id"])
    return Path(wt["path"]), repo_root, wt, base_ref, True


async def _finalize_task_workdir(room, task: dict, owner_agent: str, owner_role: str,
                                 owner_summary: str, work_cwd: Path, repo_root: Path | None,
                                 task_wt: dict | None, base_ref: str | None, git_ok: bool,
                                 *, cancelled: bool, done_summary: str, mode_cn: str) -> None:
    """串行/领导模式收尾：隔离模式自动提交并交由用户审阅合并（无改动则清理 worktree）；直写模式收集主工作区 Diff。"""
    task_id = task["id"]
    if task_wt is not None:
        branch = task_wt["branch"]
        await worktree.commit_worktree_changes(work_cwd, "task", task["prompt"])
        cand_sha = await worktree.head_sha(work_cwd, branch)
        diff = await worktree.collect_diff(work_cwd, base_ref=base_ref, target_ref=branch)
        if diff.get("has_changes"):
            room.s.store.upsert_coding_candidate(
                task_id, owner_agent,
                role=owner_role,
                branch=branch,
                worktree_path=task_wt["path"],
                head_sha=cand_sha,
                status="ready",
                summary=owner_summary[:2500],
                files=diff.get("files", []),
                diff_stat=diff.get("stat", ""),
                diff_text=diff.get("diff", ""),
            )
            if cancelled:
                msg = f"{mode_cn}已停止，隔离分支中已有改动保留待你审阅或放弃"
            else:
                msg = f"{done_summary}（改动位于隔离分支 {branch}，等待你审阅 Diff 后确认合并）"
            room.s.store.update_coding_task(task_id, status="awaiting_review", summary=msg)
            room.post("system", "system", f"{msg}。请前往「代码协作」面板查看 Diff 并确认合并或放弃。")
        else:
            await worktree.remove_worktree(repo_root, work_cwd, branch, room.s.paths.worktrees)
            room.s.store.upsert_coding_candidate(
                task_id, owner_agent,
                role=owner_role,
                branch=None,
                worktree_path=None,
                head_sha=None,
                status="cancelled" if cancelled else ("ready" if owner_summary else "no_changes"),
                summary=owner_summary[:2500],
                files=[], diff_stat="", diff_text="",
            )
            if cancelled:
                room.s.store.update_coding_task(task_id, status="cancelled", error="已停止")
                room.post("system", "system", f"{mode_cn}已停止，已自动清理空的临时 worktree。")
            else:
                room.s.store.update_coding_task(task_id, status="completed", summary=done_summary)
                room.post("system", "system", f"{mode_cn}完成：{done_summary}（未产生代码文件改动，已清理临时 worktree）。")
        _publish_task(room.s, room.id, task_id)
        return

    if cancelled:
        room.s.store.update_coding_task(task_id, status="cancelled", error="已停止")
        room.post("system", "system", f"{mode_cn}已停止。")
        _publish_task(room.s, room.id, task_id)
        return

    final_diff = await worktree.collect_diff(work_cwd) if git_ok else {"has_changes": False, "files": [], "stat": "", "diff": ""}
    room.s.store.upsert_coding_candidate(
        task_id, owner_agent,
        role=owner_role,
        branch=None,
        worktree_path=None,
        head_sha=None,
        status="ready" if final_diff.get("has_changes") or owner_summary else "no_changes",
        summary=owner_summary[:2500],
        files=final_diff.get("files", []),
        diff_stat=final_diff.get("stat", ""),
        diff_text=final_diff.get("diff", ""),
    )
    room.s.store.update_coding_task(task_id, status="completed", summary=done_summary)
    room.post("system", "system", f"{mode_cn}完成：{done_summary}。可在「代码协作」面板查看详情与 Diff。")
    _publish_task(room.s, room.id, task_id)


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
    diff_owner = (coders or testers or documenters or agents)[0]
    ws, repo_root, task_wt, base_ref, git_ok = await _prepare_task_workdir(
        room, task, diff_owner, role_map[diff_owner]
    )
    ctx_dir = room.s.paths.context / "coding" / task_id
    prev_tree = await worktree.snapshot_tree(ws) if git_ok else None

    roster_label = " → ".join(f"{DISPLAY[a]}({ROLE_LABELS[role_map[a]]})" for a in agents)
    iso_label = f" ｜ 隔离分支 {task_wt['branch']}" if task_wt else " ｜ 直接写入工作区"
    room.post("system", "round", f"串行流水线开始：{task['prompt']}（分工：{roster_label}{iso_label}）")

    # 阶段 1：规划架构
    plan_chunks: list[str] = []
    for p in planners:
        if state.cancelled or room.cancelled:
            break
        perm = _resolve_perm(p, "planner", perms, global_perm)
        u_notes = state.drain_user_notes()
        room.post("system", "round", f"── 方案规划（{DISPLAY[p]}）──")
        room.s.store.upsert_coding_candidate(task_id, p, role="planner", status="running")
        _publish_task(room.s, room.id, task_id)
        reply = await room.run_coding_turn(
            p, prompts.coding_planner(task["prompt"], room.name, "serial",
                                      extra_note=extra_notes.get(p, ""), permission=perm,
                                      user_notes=u_notes),
            cwd=ws, permission=perm, state=state, phase_label="正在规划架构与实现方案",
        )
        if state.cancelled or room.cancelled:
            break
        bus_plan = state.take_bus_flights(from_agent=p)
        if bus_plan:
            bus_txt, bus_fids = _format_bus_report(bus_plan)
            _sync_bus_ids(room, bus_fids, "delivered")
            plan_chunks.append(f"[{DISPLAY[p]} 规划]\n{bus_txt}")
            room.s.store.upsert_coding_candidate(task_id, p, role="planner", status="ready", summary=(reply or bus_txt)[:2500])
        elif reply:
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
            u_notes = state.drain_user_notes()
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
                user_notes=u_notes,
            )
            author_prompt = (
                prompts.coding_serial_author(
                    task["prompt"], round_no, feedback_notes, room.name,
                    prior_work="\n\n".join(prior_work_parts), permission=perm, resumed=True,
                    user_notes=u_notes,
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
            bus_code = state.take_bus_flights(from_agent=c)
            if not reply and not bus_code:
                room.s.store.upsert_coding_candidate(task_id, c, role="coder", status="error", error="未能完成本轮输出")
                if len(coders) == 1:
                    room.s.store.update_coding_task(task_id, status="failed", error=f"{DISPLAY[c]} 未返回编写结果")
                    room.post("system", "system", f"串行协作中止：{DISPLAY[c]} 未能完成编写。")
                    _publish_task(room.s, room.id, task_id)
                    return
            else:
                if bus_code:
                    compact_reply, bus_fids = _format_bus_report(bus_code)
                    _sync_bus_ids(room, bus_fids, "delivered")
                    last_coder_summaries[c] = reply or compact_reply
                else:
                    last_coder_summaries[c] = reply
                    compact_reply = context.compact_text(
                        reply, archive_dir=ctx_dir, workspace=ws, rel_name=f"r{round_no}-coder-{c}.md",
                    )
                last_coder_compact[c] = compact_reply
                prior_work_parts.append(f"[{DISPLAY[c]}]\n{compact_reply}")
                room.s.store.upsert_coding_candidate(task_id, c, role="coder", status="ready", summary=last_coder_summaries[c][:2500])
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
            u_notes = state.drain_user_notes()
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
                diff_context=diff_ctx, resumed=False, user_notes=u_notes,
            )
            t_prompt = (
                prompts.coding_tester(
                    task["prompt"], combined_author, round_no=round_no,
                    permission=perm, diff_context=diff_ctx, resumed=True,
                    user_notes=u_notes,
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
            bus_t = state.take_bus_flights(from_agent=t_agent)
            if bus_t:
                _, bus_fids = _format_bus_report(bus_t)
                _sync_bus_ids(room, bus_fids, "delivered")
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
                u_notes = state.drain_user_notes()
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
                    diff_context=diff_ctx, resumed=False, user_notes=u_notes,
                )
                rev_prompt = (
                    prompts.coding_serial_reviewer(
                        task["prompt"], author_name=author_names, author_summary=combined_author,
                        round_no=round_no, test_summary=last_test_summary, permission=perm,
                        diff_context=diff_ctx, resumed=True, user_notes=u_notes,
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
                bus_rev = state.take_bus_flights(from_agent=rev)
                if bus_rev:
                    _, bus_fids = _format_bus_report(bus_rev)
                    _sync_bus_ids(room, bus_fids, "delivered")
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
            u_notes = state.drain_user_notes()
            room.post("system", "round", f"── 文档整理（{DISPLAY[doc_agent]}）──")
            room.s.store.upsert_coding_candidate(task_id, doc_agent, role="documenter", status="running")
            _publish_task(room.s, room.id, task_id)
            d_prompt = prompts.coding_documenter(
                task["prompt"], work_summary=work_summary, writable=perm != "read-only",
                extra_note=extra_notes.get(doc_agent, ""), permission=perm, diff_context=diff_ctx,
                user_notes=u_notes,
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

    owner_summary = last_coder_summaries.get(diff_owner) or (
        next((c["summary"] for c in (room.s.store.get_coding_task(task_id, False) or {}).get("candidates", [])
              if c["agent"] == diff_owner), "")
    )
    if coders or testers or documenters:
        summary_line = (
            ("审查通过" if approved_all else "已达到审查轮数上限（可查看审查意见）")
            if task_wt
            else ("审查通过，代码已写入工作区" if approved_all else "已达到审查轮数上限，代码已写入工作区（可查看审查意见）")
        )
    else:
        summary_line = "规划与评审已完成"
    await _finalize_task_workdir(
        room, task, diff_owner, role_map[diff_owner], owner_summary,
        ws, repo_root, task_wt, base_ref, git_ok,
        cancelled=bool(state.cancelled or room.cancelled),
        done_summary=summary_line, mode_cn="串行协作",
    )


async def _run_leader(room, task: dict, state: CodingRunState) -> None:
    """串行领导模式（消息总线驱动）：总负责人通过 triad_bus.send_message 派活 → 成员执行并通过消息总线回传汇报 → 老大验收决策或交付。
    兼容未调用 MCP 工具时的文本回退解析；全程支持用户中途插话提建议并自动带入下一协作节点。"""
    task_id = task["id"]
    agents: list[str] = task["agents"]
    role_map = _role_map_for(task)
    extra_notes: dict[str, str] = task.get("agent_prompts") or {}
    perms: dict[str, str] = task.get("permissions") or {}
    global_perm = room.settings().get("permission_mode", "read-only")

    leader = next((a for a in agents if role_map.get(a) == "leader"), agents[0])
    workers = [a for a in agents if a != leader]
    max_rounds = task["rounds"]
    ws, repo_root, task_wt, base_ref, git_ok = await _prepare_task_workdir(
        room, task, leader, "leader"
    )
    ctx_dir = room.s.paths.context / "coding" / task_id
    prev_tree = await worktree.snapshot_tree(ws) if git_ok else None
    leader_perm = _resolve_perm(leader, "leader", perms, global_perm)
    worker_notes = {w: extra_notes.get(w, "") for w in workers}

    worker_names = "、".join(DISPLAY[w] for w in workers)
    iso_label = f" ｜ 隔离分支 {task_wt['branch']}" if task_wt else " ｜ 直接写入工作区"
    room.post("system", "round", f"领导模式协作开始：{task['prompt']}（总负责人：{DISPLAY[leader]} ｜ 成员：{worker_names}{iso_label}）")

    # 第 1 步：总负责人统筹拆解并通过 triad_bus.send_message 派活
    room.post("system", "round", f"── 第 1 轮 · 总负责人统筹派活（{DISPLAY[leader]}）──")
    room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="running")
    _publish_task(room.s, room.id, task_id)
    init_notes = state.drain_user_notes()
    dispatch_prompt = prompts.coding_leader_dispatch(
        task["prompt"], leader, workers, room.name,
        worker_notes=worker_notes, leader_note=extra_notes.get(leader, ""), permission=leader_perm,
        user_notes=init_notes,
    )
    leader_reply = await room.run_coding_turn(
        leader, dispatch_prompt, cwd=ws, permission=leader_perm, state=state,
        phase_label="正在统筹规划并通过消息总线派活",
    )
    if state.cancelled or room.cancelled:
        await _finalize_task_workdir(
            room, task, leader, "leader", "",
            ws, repo_root, task_wt, base_ref, git_ok,
            cancelled=True, done_summary="", mode_cn="领导模式协作",
        )
        return
    bus_dispatches = state.take_bus_flights(from_agent=leader, to_agents=workers)
    if not leader_reply and not bus_dispatches:
        if task_wt is not None:
            await worktree.remove_worktree(repo_root, ws, task_wt["branch"], room.s.paths.worktrees)
        room.s.store.upsert_coding_candidate(task_id, leader, role="leader", branch=None, worktree_path=None,
                                             status="error", error="总负责人未返回统筹指令")
        room.s.store.update_coding_task(task_id, status="failed", error=f"总负责人 {DISPLAY[leader]} 未返回统筹指令")
        room.post("system", "system", f"领导模式中止：总负责人 {DISPLAY[leader]} 未返回指令。")
        _publish_task(room.s, room.id, task_id)
        return

    final_leader_report = leader_reply or "\n\n".join(f.get("summary") or "" for f in bus_dispatches)
    room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="ready", summary=final_leader_report[:2500])
    _publish_task(room.s, room.id, task_id)

    def _fallback_dispatches(text: str, *, allow_broadcast: bool) -> list[dict]:
        raw = extract_leader_dispatches(text, workers)
        if not raw and allow_broadcast and text:
            raw = [(w, text) for w in workers]
        out: list[dict] = []
        for w, seg in raw:
            compact_seg = context.compact_text(seg, archive_dir=ctx_dir, workspace=ws, rel_name=f"dispatch-{w}.md")
            fl = room.post_coding_bus(leader, w, compact_seg, status="queued")
            out.append({"worker": w, "summary": seg, "refs": [], "flight_ids": [fl["id"]]})
        return out

    initial_verdict = parse_leader_verdict(leader_reply or "")
    if bus_dispatches:
        dispatches = _group_bus_dispatches(bus_dispatches)
    elif initial_verdict == "done" and not extract_leader_dispatches(leader_reply or "", workers):
        dispatches = []
    else:
        dispatches = _fallback_dispatches(leader_reply or "", allow_broadcast=True)

    latest_dispatch_compact = context.compact_text(
        leader_reply or "", archive_dir=ctx_dir, workspace=ws, rel_name="r1-leader-dispatch.md",
    ) if leader_reply else ""
    completed_rounds = 0

    for round_no in range(1, max_rounds + 1):
        if state.cancelled or room.cancelled or not dispatches:
            break
        completed_rounds = round_no
        round_start_tree = prev_tree
        round_reports: list[tuple[str, str]] = []
        prior_blocks: list[str] = []
        round_user_notes: list[str] = []
        pending_report_fids: list[str] = []

        for disp in dispatches:
            if state.cancelled or room.cancelled:
                break
            worker = disp["worker"]
            assigned = disp["summary"]
            disp_refs = disp["refs"]
            disp_fids = disp["flight_ids"]
            w_perm = _resolve_perm(worker, "worker", perms, global_perm)
            resumed = state.can_resume(worker, ws, w_perm)
            new_notes = state.drain_user_notes()
            if new_notes:
                round_user_notes.extend(new_notes)
            assigned_compact = context.compact_text(
                assigned, archive_dir=ctx_dir, workspace=ws,
                rel_name=f"r{round_no}-assign-{worker}.md",
            )
            _sync_bus_ids(room, disp_fids, "processing")
            room.post("system", "round", f"── 第 {round_no} 轮 · {DISPLAY[worker]} 执行并回传给 {DISPLAY[leader]} ──")
            room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="running")
            _publish_task(room.s, room.id, task_id)
            primary_fid = disp_fids[-1] if disp_fids else None
            full_w = prompts.coding_leader_worker(
                task["prompt"], leader, worker,
                leader_dispatch=latest_dispatch_compact,
                assigned_task=assigned_compact,
                round_no=round_no,
                prior_reports="\n\n".join(prior_blocks),
                extra_note=extra_notes.get(worker, ""),
                permission=w_perm,
                resumed=False,
                dispatch_flight_id=primary_fid,
                dispatch_refs=disp_refs,
                user_notes=new_notes,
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
                    dispatch_flight_id=primary_fid,
                    dispatch_refs=disp_refs,
                    user_notes=new_notes,
                )
                if resumed and round_no > 1
                else full_w
            )
            w_reply = await room.run_coding_turn(
                worker, w_prompt, cwd=ws, permission=w_perm, state=state,
                phase_label=f"正在执行任务并通过消息总线回报 {DISPLAY[leader]}",
                fallback_prompt=full_w if resumed and round_no > 1 else None,
            )
            if state.cancelled or room.cancelled:
                _sync_bus_ids(room, disp_fids, "failed")
                break
            worker_bus = state.take_bus_flights(from_agent=worker, to_agents={leader})
            if worker_bus:
                _sync_bus_ids(room, disp_fids, "delivered")
                rep_text, rep_fids = _format_bus_report(worker_bus)
                pending_report_fids.extend(rep_fids)
                round_reports.append((worker, rep_text))
                prior_blocks.append(f"[{DISPLAY[worker]} 回传给 {DISPLAY[leader]}]\n{rep_text}")
                room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="ready", summary=(w_reply or rep_text)[:2500])
            elif w_reply:
                _sync_bus_ids(room, disp_fids, "delivered")
                compact_w = context.compact_text(
                    w_reply, archive_dir=ctx_dir, workspace=ws,
                    rel_name=f"r{round_no}-worker-{worker}.md",
                )
                fl = room.post_coding_bus(worker, leader, compact_w, reply_to=primary_fid, status="queued")
                pending_report_fids.append(fl["id"])
                round_reports.append((worker, compact_w))
                prior_blocks.append(f"[{DISPLAY[worker]} 回传给 {DISPLAY[leader]}]\n{compact_w}")
                room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="ready", summary=w_reply[:2500])
            else:
                _sync_bus_ids(room, disp_fids, "failed")
                round_reports.append((worker, "（未返回执行汇报）"))
                room.s.store.upsert_coding_candidate(task_id, worker, role="worker", status="error", error="未返回执行汇报")
            _publish_task(room.s, room.id, task_id)

        if state.cancelled or room.cancelled:
            _sync_bus_ids(room, pending_report_fids, "failed")
            break

        # 总负责人验收成员消息汇报、用户中途建议与本轮增量改动清单（复用总负责人本任务会话）
        tail_notes = state.drain_user_notes()
        if tail_notes:
            round_user_notes.extend(tail_notes)
        is_final = round_no >= max_rounds
        leader_resumed = state.can_resume(leader, ws, leader_perm)
        diff_info, next_tree = await _collect_round_diff(ws, git_ok, round_start_tree)
        prev_tree = next_tree or prev_tree
        diff_title = f"第 {round_no} 轮工作区新增改动" if (leader_resumed and round_no > 1) else "当前工作区改动"
        diff_ctx = context.format_diff_context(
            diff_info, archive_dir=ctx_dir, workspace=ws,
            rel_name=f"r{round_no}-leader-diff.patch", title=diff_title,
        )
        _sync_bus_ids(room, pending_report_fids, "processing")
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
            user_notes=round_user_notes,
        )
        review_prompt = (
            prompts.coding_leader_review(
                task["prompt"], leader, workers, round_no, max_rounds, round_reports,
                worker_notes=worker_notes, is_final=is_final,
                permission=leader_perm, diff_context=diff_ctx, resumed=True,
                user_notes=round_user_notes,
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
            _sync_bus_ids(room, pending_report_fids, "failed")
            break
        next_bus = state.take_bus_flights(from_agent=leader, to_agents=workers)
        if review_reply or next_bus:
            _sync_bus_ids(room, pending_report_fids, "delivered")
            final_leader_report = review_reply or "\n\n".join(f.get("summary") or "" for f in next_bus)
            room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="ready", summary=final_leader_report[:2500])
        else:
            _sync_bus_ids(room, pending_report_fids, "failed")
            room.s.store.upsert_coding_candidate(task_id, leader, role="leader", status="error", error="总负责人未返回验收结论")
        _publish_task(room.s, room.id, task_id)

        if is_final or (not review_reply and not next_bus):
            break
        if next_bus:
            next_dispatches = _group_bus_dispatches(next_bus)
        else:
            verdict = parse_leader_verdict(review_reply or "")
            next_dispatches = [] if verdict == "done" else _fallback_dispatches(review_reply or "", allow_broadcast=False)
        if not next_dispatches:
            break
        latest_dispatch_compact = context.compact_text(
            review_reply or "", archive_dir=ctx_dir, workspace=ws,
            rel_name=f"r{round_no + 1}-leader-dispatch.md",
        ) if review_reply else ""
        dispatches = next_dispatches
        targets = "、".join(DISPLAY[d["worker"]] for d in dispatches)
        room.post("system", "round", f"{DISPLAY[leader]} 通过消息总线向 {targets} 派发第 {round_no + 1} 轮任务")

    summary_line = (
        f"总负责人 {DISPLAY[leader]} 统筹 {completed_rounds} 轮协作并完成验收汇报"
        if completed_rounds
        else f"总负责人 {DISPLAY[leader]} 已直接完成汇总汇报"
    )
    await _finalize_task_workdir(
        room, task, leader, "leader", final_leader_report,
        ws, repo_root, task_wt, base_ref, git_ok,
        cancelled=bool(state.cancelled or room.cancelled),
        done_summary=summary_line, mode_cn="领导模式协作",
    )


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
            cand_sha = await worktree.head_sha(wt_path, branch)
            diff = await worktree.collect_diff(wt_path, base_ref=base_ref, target_ref=branch)
            status = "ready" if diff["has_changes"] else "no_changes"
            room.s.store.upsert_coding_candidate(
                task_id, agent,
                role="coder",
                head_sha=cand_sha if diff["has_changes"] else None,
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


async def enrich_task_detail(studio, task: dict) -> dict:
    """为任务详情补充当前主仓库基线（branch/head/dirty）与各待合并分支的只读冲突预检结果。"""
    info = await worktree.git_info(studio.paths.workspace)
    task["repo_branch"] = info.get("branch")
    task["repo_head"] = info.get("head")
    task["repo_dirty"] = bool(info.get("dirty"))
    repo_root = Path(info["root"]) if info.get("is_git") and info.get("root") and not info.get("error") else None
    for cand in task.get("candidates") or []:
        if cand["status"] == "ready" and cand.get("branch") and repo_root is not None:
            preview = await worktree.preflight_merge(repo_root, cand["branch"])
            if preview.get("candidate_sha") and not cand.get("head_sha"):
                cand["head_sha"] = preview["candidate_sha"]
            cand["merge_preview"] = preview
        else:
            cand["merge_preview"] = None
    return task


async def merge_candidate(studio, task_id: str, agent: str, *,
                          expected_branch: str | None = None,
                          expected_base_head: str | None = None,
                          expected_candidate_sha: str | None = None) -> dict:
    """用户确认合并 worktree 分支到主工作区当前分支：
    1) 强校验审阅时的目标分支、目标 HEAD 与候选提交 SHA；
    2) 先用 git merge-tree 只读预检冲突；
    3) 合并前先落库 status='merging'，合并成功后再落库 'merged' 并清理 worktree，崩溃重启可自动恢复。"""
    async with studio.coding_lock:
        task = studio.store.get_coding_task(task_id, include_diff=False)
        if not task:
            raise KeyError(task_id)
        cand = next((c for c in task["candidates"] if c["agent"] == agent), None)
        if not cand:
            raise KeyError(agent)
        if not cand.get("branch"):
            raise ValueError("该任务没有可合并的隔离 worktree 分支")
        if cand["status"] != "ready":
            raise ValueError(f"{DISPLAY.get(agent, agent)} 当前不可合并（状态：{cand['status']}）")

        info = await worktree.git_info(studio.paths.workspace)
        if not info["is_git"] or info["error"]:
            raise worktree.GitError(info["error"] or "当前工作区不是有效的 Git 仓库")
        repo_root = Path(info["root"])

        # 1. 强校验审阅版本，避免主分支或候选分支变化后盲合并
        live_cand_sha = await worktree.head_sha(repo_root, cand["branch"])
        if not live_cand_sha:
            raise worktree.GitError(f"候选分支 {cand['branch']} 不存在，无法合并", stale=True)
        if expected_branch is not None and expected_branch != info["branch"]:
            raise worktree.GitError(
                f"当前分支已从 {expected_branch} 切换为 {info['branch']}，请刷新 Diff 重新审阅后再合并",
                stale=True,
            )
        if expected_base_head is not None and expected_base_head != info["head"]:
            raise worktree.GitError(
                "目标分支 HEAD 已更新（与审阅时不一致），请刷新 Diff 重新审阅后再合并",
                stale=True,
            )
        if expected_candidate_sha is not None and expected_candidate_sha != live_cand_sha:
            raise worktree.GitError(
                "候选分支提交已变化，请刷新 Diff 重新审阅后再合并",
                stale=True,
            )

        if info["dirty"]:
            raise worktree.GitError("主工作区有未提交的改动，请先提交或暂存后再合并，以免覆盖本地文件", dirty=True)

        # 2. 只读预检合并冲突（绝不触碰主工作区）
        pre = await worktree.preflight_merge(repo_root, cand["branch"])
        if pre.get("supported") and not pre.get("can_merge"):
            conflicts = pre.get("conflicts") or []
            if conflicts:
                raise worktree.GitError(
                    f"预检发现合并冲突（未改动主工作区）：{', '.join(conflicts)}",
                    conflicts=conflicts,
                )
            raise worktree.GitError(pre.get("error") or "合并预检未通过")

        # 3. 先落库 merging，再执行 git merge（崩溃后重启可依据 HEAD 祖先关系自动恢复）
        studio.store.upsert_coding_candidate(
            task_id, agent,
            status="merging",
            head_sha=live_cand_sha,
            merge_base_head=info["head"],
            error=None,
        )
        my_task = (task.get("agent_prompts") or {}).get(agent) or task["prompt"]
        title = " ".join(my_task.splitlines())[:60]
        try:
            res = await worktree.merge_branch(
                repo_root,
                cand["branch"],
                message=f"Merge {DISPLAY[agent]} ({cand['branch']}): {title}",
            )
        except Exception:
            studio.store.upsert_coding_candidate(
                task_id, agent, status="ready", merge_base_head=None,
            )
            raise

        # 先更新数据库为 merged，再删 worktree 与临时分支
        studio.store.upsert_coding_candidate(
            task_id, agent,
            status="merged",
            worktree_path=None,
            branch=None,
            merge_base_head=None,
            error=None,
        )
        await worktree.remove_worktree(
            repo_root,
            Path(cand["worktree_path"]) if cand.get("worktree_path") else None,
            cand["branch"],
            studio.paths.worktrees,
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
            label = "隔离分支" if task["mode"] != "parallel" else f"{DISPLAY[agent]} 的并行修改"
            msg = studio.store.add_message(
                task["room_id"], "system", "system",
                f"已确认合并{label}到当前分支（提交 {res['commit']}）",
            )
            studio.hub.publish(task["room_id"], {"type": "message", "message": msg})
        return {"merged": True, "commit": res["commit"], "task": final}


async def reconcile_startup(studio) -> dict:
    """拿到工作区实例锁后执行启动核对与清理：
    1. 恢复崩溃在 merging 状态的候选（对照 HEAD 祖先关系自动补录 merged 或回退 ready，并清理残留 MERGE_HEAD）；
    2. 对照 SQLite、磁盘 .studio/worktrees/ 与 git studio/code-* 分支：
       - 无改动的崩溃残留 worktree 与空分支直接清理；
       - 含未提交或已提交改动的崩溃 worktree 保留并转为待审阅，不丢失成果；
       - 覆盖「worktree 已建但数据库未落盘就崩溃」的孤儿目录/分支场景。
    3. 最后执行 git worktree prune 与空目录清理。
    """
    summary = {"recovered_merges": 0, "preserved": 0, "cleaned_worktrees": 0, "cleaned_branches": 0}
    info = await worktree.git_info(studio.paths.workspace)
    tasks = studio.store.list_coding_tasks(limit=200)
    if not info["is_git"] or info["error"] or not info.get("root"):
        for t in tasks:
            for c in t["candidates"]:
                if c["status"] == "merging":
                    studio.store.upsert_coding_candidate(t["id"], c["agent"], status="ready", merge_base_head=None)
        return summary

    repo_root = Path(info["root"])
    await worktree.abort_if_merging(repo_root)

    known_paths: set[Path] = set()
    known_branches: set[str] = set()

    for t in tasks:
        tid = t["id"]
        base_ref = t.get("base_ref") or info["head"]
        for c in t["candidates"]:
            wt_p = Path(c["worktree_path"]) if c.get("worktree_path") else None
            br = c.get("branch")
            if wt_p:
                known_paths.add(wt_p.resolve())
            if br and worktree.SAFE_BRANCH_RE.match(br):
                known_branches.add(br)

            # 1) 崩溃在 merging 中途的恢复
            if c["status"] == "merging":
                sha = c.get("head_sha") or (await worktree.head_sha(repo_root, br) if br else None)
                merged_already = bool(sha and await worktree.is_ancestor(repo_root, sha, "HEAD"))
                if merged_already:
                    if wt_p or br:
                        await worktree.remove_worktree(repo_root, wt_p, br, studio.paths.worktrees)
                    studio.store.upsert_coding_candidate(
                        tid, c["agent"], status="merged",
                        worktree_path=None, branch=None, merge_base_head=None, error=None,
                    )
                    summary["recovered_merges"] += 1
                else:
                    br_exists = bool(br and await worktree.head_sha(repo_root, br))
                    studio.store.upsert_coding_candidate(
                        tid, c["agent"],
                        status="ready" if br_exists else "error",
                        merge_base_head=None,
                        error=None if br_exists else "上次合并中断且候选分支已不存在",
                    )
                    summary["recovered_merges"] += 1
                refreshed = studio.store.get_coding_task(tid, include_diff=False)
                if refreshed:
                    still_ready = any(x["status"] == "ready" and x.get("branch") for x in refreshed["candidates"])
                    if still_ready:
                        studio.store.update_coding_task(tid, status="awaiting_review")
                    elif any(x["status"] == "merged" for x in refreshed["candidates"]):
                        studio.store.update_coding_task(tid, status="completed", summary="重启后已自动确认上次合并完成")
                continue

            if not (wt_p or (br and worktree.SAFE_BRANCH_RE.match(br))):
                continue

            # 2) 已待审阅候选：确认分支仍在
            if c["status"] == "ready":
                br_exists = bool(br and await worktree.head_sha(repo_root, br))
                if not br_exists:
                    if wt_p and wt_p.exists():
                        await worktree.remove_worktree(repo_root, wt_p, br, studio.paths.worktrees)
                        summary["cleaned_worktrees"] += 1
                    studio.store.upsert_coding_candidate(
                        tid, c["agent"], status="discarded", worktree_path=None, branch=None, head_sha=None,
                    )
                continue

            # 3) 中断/失败/已合并/已放弃候选仍有残留 worktree 或分支
            if c["status"] in ("merged", "discarded"):
                await worktree.remove_worktree(repo_root, wt_p, br, studio.paths.worktrees)
                studio.store.upsert_coding_candidate(tid, c["agent"], worktree_path=None, branch=None, head_sha=None)
                summary["cleaned_worktrees"] += 1
                continue

            dirty_wt = bool(wt_p and await worktree.has_uncommitted_changes(wt_p))
            ahead = bool(br and await worktree.has_commits_ahead(repo_root, base_ref, br))
            if dirty_wt or ahead:
                # 崩溃前已有真实改动：自动提交并保留给用户审阅或放弃，绝不静默丢数据
                if dirty_wt and wt_p:
                    await worktree.commit_worktree_changes(wt_p, c["agent"], t["prompt"])
                cand_sha = await worktree.head_sha(repo_root, br) if br else None
                diff = await worktree.collect_diff(wt_p or repo_root, base_ref=base_ref, target_ref=br) if br else {"files": [], "stat": "", "diff": ""}
                studio.store.upsert_coding_candidate(
                    tid, c["agent"],
                    status="ready",
                    head_sha=cand_sha,
                    files=diff.get("files", []),
                    diff_stat=diff.get("stat", ""),
                    diff_text=diff.get("diff", ""),
                )
                studio.store.update_coding_task(
                    tid, status="awaiting_review",
                    summary="上次退出时任务中断，已保留隔离分支中的改动供审阅或放弃",
                )
                summary["preserved"] += 1
            else:
                await worktree.remove_worktree(repo_root, wt_p, br, studio.paths.worktrees)
                studio.store.upsert_coding_candidate(tid, c["agent"], worktree_path=None, branch=None, head_sha=None)
                summary["cleaned_worktrees"] += 1

    # 4) 清理不在数据库里的孤儿 worktree（覆盖建完 worktree 未落库就崩溃的窗口）
    for wt_dir in worktree.list_worktree_dirs(studio.paths.worktrees):
        if wt_dir.resolve() in known_paths:
            continue
        tid_part, slot_part = wt_dir.parent.name, wt_dir.name
        br = f"studio/code-{tid_part}-{slot_part}" if worktree.SAFE_ID_RE.match(tid_part) and slot_part in worktree.WORKTREE_SLOTS else None
        if br:
            known_branches.add(br)
        dirty_wt = await worktree.has_uncommitted_changes(wt_dir)
        ahead = bool(br and await worktree.has_commits_ahead(repo_root, info["head"], br))
        if not dirty_wt and not ahead:
            await worktree.remove_worktree(repo_root, wt_dir, br, studio.paths.worktrees)
            summary["cleaned_worktrees"] += 1
        else:
            summary["preserved"] += 1

    # 5) 清理不在数据库里且无额外提交的孤儿 studio/code-* 分支
    for br in await worktree.list_studio_branches(repo_root):
        if br in known_branches:
            continue
        if not await worktree.has_commits_ahead(repo_root, info["head"], br):
            await worktree.remove_worktree(repo_root, None, br, studio.paths.worktrees)
            summary["cleaned_branches"] += 1

    await worktree.prune_worktrees(repo_root, studio.paths.worktrees)
    return summary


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
