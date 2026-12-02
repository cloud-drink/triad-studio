"""融合 Claude / Codex / Antigravity 三家 CLI 习惯的工作室 `/` 命令引擎。

提供统一的命令目录（供前端自动补全）与命令执行器：
- 会话与上下文管理：/compact(/压缩)、/clear(/清空/reset/new)、/context(/上下文/cost)、/status(/状态)
- 权限与开发工具：/perm(/权限)、/diff、/review(/评审)、/plan(/规划)
- 记忆与扩展：/memory(/记忆)、/skills(/mcp/plugins/扩展)、/skill(/技能)、/help(/帮助)
"""
from __future__ import annotations

import asyncio
import re

from . import context, extensions, prompts, usage, worktree
from .config import AGENTS, DISPLAY, PERMISSION_MODES
from .router import parse_mentions

# 前端自动补全与 /help 共用的命令目录
BUILTIN_COMMANDS: list[dict] = [
    {"name": "/讨论", "aliases": [], "category": "协作", "insert": "/讨论 ", "hint": "问题 轮数=3", "desc": "三方结构化讨论并沉淀结论"},
    {"name": "/写代码", "aliases": [], "category": "协作", "insert": "/写代码 ", "hint": "任务 轮数=2", "desc": "串行多角色流水线（默认隔离 Worktree）"},
    {"name": "/领导写代码", "aliases": [], "category": "协作", "insert": "/领导写代码 ", "hint": "任务 @老大 轮数=3", "desc": "总负责人通过消息总线统筹协作（支持中途插话）"},
    {"name": "/并行写代码", "aliases": [], "category": "协作", "insert": "/并行写代码 ", "hint": "任务", "desc": "独立 git worktree 并行开发"},
    {"name": "/压缩", "aliases": ["/compact"], "category": "上下文", "insert": "/压缩 ", "hint": "@ai 保留重点", "desc": "压缩上下文摘要并开启新会话，释放窗口额度"},
    {"name": "/清空", "aliases": ["/clear", "/reset", "/new"], "category": "上下文", "insert": "/清空 ", "hint": "@ai", "desc": "重置 AI 会话上下文与窗口计量（保留历史记录）"},
    {"name": "/上下文", "aliases": ["/context", "/cost"], "category": "上下文", "insert": "/上下文", "hint": "", "desc": "查看三位 AI 当前上下文窗口占用与剩余额度"},
    {"name": "/状态", "aliases": ["/status"], "category": "工具", "insert": "/状态", "hint": "", "desc": "查看讨论室权限、模型、进程与 Git 基线"},
    {"name": "/权限", "aliases": ["/perm"], "category": "工具", "insert": "/权限 ", "hint": "只读|修改|完全", "desc": "快速切换当前对话权限级别"},
    {"name": "/diff", "aliases": [], "category": "工具", "insert": "/diff", "hint": "", "desc": "查看当前工作区 Git 改动清单与增删行数"},
    {"name": "/评审", "aliases": ["/review"], "category": "开发", "insert": "/评审 ", "hint": "@ai 评审重点", "desc": "针对当前工作区改动发起只读代码评审"},
    {"name": "/规划", "aliases": ["/plan"], "category": "开发", "insert": "/规划 ", "hint": "@ai 需求目标", "desc": "仅做只读架构拆解与实施计划，不改代码"},
    {"name": "/总线", "aliases": ["/bus"], "category": "协作", "insert": "/总线", "hint": "", "desc": "查看 MCP 跨端消息总线状态与近期传递记录"},
    {"name": "/扩展", "aliases": ["/skills", "/plugins", "/mcp"], "category": "扩展", "insert": "/扩展", "hint": "", "desc": "查看项目与全局的 Skill / Plugin / MCP 扩展"},
    {"name": "/技能", "aliases": ["/skill"], "category": "扩展", "insert": "/技能 ", "hint": "技能名 @ai 任务", "desc": "按名称调用项目或全局 Skill 指导 AI 回复"},
    {"name": "/帮助", "aliases": ["/help"], "category": "工具", "insert": "/帮助", "hint": "", "desc": "显示全部可用 / 命令与用法速查"},
]

PERM_ALIASES = {
    "只读": "read-only", "readonly": "read-only", "read-only": "read-only", "plan": "read-only",
    "修改": "edit", "edit": "edit", "write": "edit",
    "完全": "full", "full": "full", "bypass": "full",
}
PERM_CN = {"read-only": "只读", "edit": "修改", "full": "完全"}
MENTION_STRIP_RE = re.compile(r"(?:^|\s)@(?:[A-Za-z]+|全部)(?=\s|$)")


def _split_cmd(text: str) -> tuple[str, str] | None:
    s = text.strip()
    if not s.startswith("/"):
        return None
    parts = s.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return cmd, arg


def _strip_mentions(text: str) -> tuple[list[str], str]:
    mentioned = parse_mentions(text)
    cleaned = MENTION_STRIP_RE.sub(" ", text).strip() if mentioned else text.strip()
    return mentioned, cleaned


def _help_markdown() -> str:
    lines = [
        "**自由对话**：无需 @ 或命令，直接说需求即可。主理 AI 会自行判断：直接回答、"
        "通过 `triad_bus` 派给同伴、发起结构化讨论，或切换为协作写代码（串行 / 领导 / 并行）。"
        "`@` 点名与下面的 `/` 命令仍可随时使用。",
        "",
        "**工作室 `/` 命令速查**（支持中英文别名）：", "",
    ]
    for item in BUILTIN_COMMANDS:
        alias_txt = f" / {' / '.join(item['aliases'])}" if item["aliases"] else ""
        hint_txt = f" `{item['hint']}`" if item["hint"] else ""
        lines.append(f"- `{item['name']}`{alias_txt}{hint_txt} — {item['desc']}")
    return "\n".join(lines)


async def try_handle_command(room, text: str, gen: tuple[int, int]) -> bool:
    """尝试把用户输入当作工作室扩展 `/` 命令处理；若命中并已处理返回 True，否则返回 False。"""
    parsed = _split_cmd(text)
    if not parsed:
        return False
    cmd, arg = parsed

    # 1. /help | /帮助
    if cmd in ("/帮助", "/help"):
        room.post("user", "chat", text)
        room.post("system", "system", _help_markdown())
        return True

    # 2. /context | /上下文 | /cost
    if cmd in ("/上下文", "/context", "/cost"):
        room.post("user", "chat", text)
        lines = ["**当前讨论室各 AI 上下文窗口用量**："]
        for info in room.agent_info():
            u = info["usage"]
            src = {"exact": "CLI实测", "estimated": "估算", "idle": "未开始"}.get(u["source"], u["source"])
            if u["used"]:
                parts = [f"输入 {usage.format_tokens(u['input_tokens'])}"]
                if u.get("cache_creation_tokens"):
                    parts.append(f"缓存写入 {usage.format_tokens(u['cache_creation_tokens'])}")
                parts.append(f"缓存读取 {usage.format_tokens(u['cache_read_tokens'])}")
                parts.append(f"输出 {usage.format_tokens(u['output_tokens'])}")
                detail = " · ".join(parts)
            else:
                detail = "尚无会话占用"
            lines.append(
                f"- **{info['name']}**（`{info['model'] or '默认模型'}`）："
                f"**{usage.format_tokens(u['used'])} / {usage.format_tokens(u['limit'])}**（{u['pct']}%，剩余 {usage.format_tokens(u['remaining'])}，{src}）· {detail}"
            )
        lines.append("\n提示：用 `/压缩` 整理摘要并释放窗口，或用 `/清空` 开启全新会话。")
        room.post("system", "system", "\n".join(lines))
        return True

    # 3. /status | /状态
    if cmd in ("/状态", "/status"):
        room.post("user", "chat", text)
        cfg = room.settings()
        git = await worktree.git_info(room.s.paths.workspace)
        git_txt = (
            f"分支 `{git['branch']}`（{'有未提交改动' if git['dirty'] else '干净'}）"
            if git["is_git"] and not git["error"]
            else "非 Git 目录"
        )
        agents_lines = []
        for info in room.agent_info():
            u = info["usage"]
            st = "回复中" if info["busy"] else ("运行中" if info["running"] else "待机")
            agents_lines.append(
                f"- **{info['name']}**：{st} · 模型 `{info['model'] or '默认'}`"
                + (f"（{info['effort']}）" if info["effort"] else "")
                + f" · 上下文 {usage.format_tokens(u['used'])}/{usage.format_tokens(u['limit'])} ({u['pct']}%)"
            )
        rules_info = context.inspect_rule_files(room.s.paths.workspace, room.s.paths.backups)
        if rules_info["over_limit"]:
            rules_txt = "超限：" + "、".join(f"`{f['rel_path']}` ({f['kb']} KB)" for f in rules_info["over_limit"])
        elif rules_info["warn_files"]:
            rules_txt = "偏大：" + "、".join(f"`{f['rel_path']}` ({f['kb']} KB)" for f in rules_info["warn_files"])
        elif rules_info["files"]:
            rules_txt = "正常（" + "、".join(f"`{f['rel_path']}` {f['kb']} KB" for f in rules_info["files"]) + "）"
        else:
            rules_txt = "无规则文件"
        body = (
            f"**讨论室状态**：`{room.name}`\n"
            f"- 工作区：`{room.s.paths.workspace}`（{git_txt}）\n"
            f"- 规则文件体检：{rules_txt}（自动拆分：{'开' if cfg.get('auto_split_rules', True) else '关'}）\n"
            f"- 默认主理 AI：**{DISPLAY.get(cfg.get('default_agent', 'claude'), 'Claude')}** · 权限：**{PERM_CN.get(cfg.get('permission_mode', 'read-only'), '只读')}** · 联网：{'开' if cfg.get('web_search') else '关'}\n"
            f"- 活跃 AI 进程：{len(room.s.procman.running())}\n"
            + "\n".join(agents_lines)
        )
        room.post("system", "system", body)
        return True

    # 4. /权限 | /perm
    if cmd in ("/权限", "/perm"):
        room.post("user", "chat", text)
        target = PERM_ALIASES.get(arg.lower())
        if target not in PERMISSION_MODES:
            cur = room.settings().get("permission_mode", "read-only")
            room.post("system", "system", f"当前权限：**{PERM_CN.get(cur, cur)}**。用法：`/权限 只读` | `/权限 修改` | `/权限 完全`")
            return True
        room.s.store.update_settings({"permission_mode": target})
        room.post("system", "system", f"已切换对话权限为：**{PERM_CN[target]}**（下一条消息生效，会话上下文保留）")
        return True

    # 5. /diff
    if cmd == "/diff":
        room.post("user", "chat", text)
        git = await worktree.git_info(room.s.paths.workspace)
        if not git["is_git"] or git["error"]:
            room.post("system", "system", f"无法查看 Diff：{git.get('error') or '非 Git 仓库'}")
            return True
        diff = await worktree.collect_diff(room.s.paths.workspace)
        if not diff["has_changes"]:
            room.post("system", "system", f"当前分支 `{git['branch']}` 工作区干净，没有未提交的代码改动。")
            return True
        files_txt = "\n".join(
            f"- `{f['status']}` `{f['path']}` (+{f['added']} / -{f['deleted']})"
            for f in diff["files"][:30]
        )
        extra = f"\n- …另有 {len(diff['files']) - 30} 个文件" if len(diff["files"]) > 30 else ""
        added = sum(int(f.get("added") or 0) for f in diff["files"])
        deleted = sum(int(f.get("deleted") or 0) for f in diff["files"])
        room.post(
            "system", "system",
            f"**当前分支 `{git['branch']}` 未提交改动（{len(diff['files'])} 个文件，+{added} / -{deleted}）**：\n{files_txt}{extra}",
            meta={
                "diff": {
                    "branch": git["branch"],
                    "files": diff["files"][:120],
                    "diff_text": (diff.get("diff") or "")[:160_000],
                }
            },
        )
        return True

    # 6. /总线 | /bus
    if cmd in ("/总线", "/bus"):
        room.post("user", "chat", text)
        bus = getattr(room.s, "bus", None)
        if not bus:
            room.post("system", "system", "跨端消息总线当前未启用。")
            return True
        desktop = bus.desktop_peers()
        flights = bus.recent_flights(limit=8)
        lines = [
            f"**跨端 MCP 消息总线 (`triad_bus`)**：在线（Socket：`{bus.sock_path}`）",
            f"- 外部桌面端在线会话：{len(desktop)} 个" + (
                "（" + "、".join(p["label"] for p in desktop[:6]) + "）" if desktop else ""
            ),
        ]
        if flights:
            lines.append("\n**最近消息传递**：")
            for f in flights:
                scope_tag = "讨论室" if f["scope"] == "studio" else "外部桌面"
                lines.append(f"- `[{scope_tag}]` **{f['from_label']} → {f['to_label']}**（{f['status']}）：{f['preview']}")
        else:
            lines.append("- 暂无跨端传递记录。AI 会在需要协作时自主调用 `triad_bus.send_message`。")
        room.post("system", "system", "\n".join(lines))
        return True

    # 7. /扩展 | /skills | /plugins | /mcp
    if cmd in ("/扩展", "/skills", "/plugins", "/mcp"):
        room.post("user", "chat", text)
        ext = extensions.list_extensions(room.s.paths.workspace)
        c = ext["counts"]
        lines = [
            f"**扩展中心概览**（本项目可编辑 **{c['project']}** 项 · 全局只读 **{c['global']}** 项）：",
            f"- Skills：{c['skills']} 个（项目 {sum(1 for x in ext['skills'] if x['scope'] == 'project')} / 全局 {sum(1 for x in ext['skills'] if x['scope'] == 'global')}）",
            f"- Plugins：{c['plugins']} 个（项目 {sum(1 for x in ext['plugins'] if x['scope'] == 'project')} / 全局 {sum(1 for x in ext['plugins'] if x['scope'] == 'global')}）",
            f"- MCP 服务器：{c['mcps']} 个（项目 {sum(1 for x in ext['mcps'] if x['scope'] == 'project')} / 全局 {sum(1 for x in ext['mcps'] if x['scope'] == 'global')}）",
        ]
        proj_items = [x for x in (*ext["skills"], *ext["plugins"], *ext["mcps"]) if x["scope"] == "project"]
        if proj_items:
            lines.append("\n**本项目扩展（可在左侧「扩展中心」编辑）**：")
            for x in proj_items[:15]:
                lines.append(f"- `[{x['kind']}]` **{x['title']}**（`{x['rel_path']}`）")
        lines.append("\n可在左侧导航进入「扩展中心」查看全部全局只读配置或管理本项目扩展。")
        room.post("system", "system", "\n".join(lines))
        return True

    # 8. /清空 | /clear | /reset | /new
    if cmd in ("/清空", "/clear", "/reset", "/new"):
        room.post("user", "chat", text)
        targets, _ = _strip_mentions(arg)
        targets = targets or list(AGENTS)
        async with room.lock:
            if room._gen() != gen:
                return True
            await room.reset_sessions(targets)
            who = "、".join(DISPLAY[a] for a in targets)
            room.post("system", "round", f"── 已重置 {who} 的会话上下文与窗口计量（历史消息保留）──")
        return True

    # 9. /压缩 | /compact
    if cmd in ("/压缩", "/compact"):
        room.post("user", "chat", text)
        targets, focus = _strip_mentions(arg)
        targets = targets or list(AGENTS)
        async with room.lock:
            if room._gen() != gen:
                return True
            room.cancelled = False
            await _run_compact(room, targets, focus)
        return True

    # 10. /评审 | /review
    if cmd in ("/评审", "/review"):
        room.post("user", "chat", text)
        targets, focus = _strip_mentions(arg)
        targets = targets or list(AGENTS)
        async with room.lock:
            if room._gen() != gen:
                return True
            room.cancelled = False
            await _run_review(room, targets, focus)
        return True

    # 11. /规划 | /plan
    if cmd in ("/规划", "/plan"):
        room.post("user", "chat", text)
        targets, goal = _strip_mentions(arg)
        if not goal:
            room.post("system", "system", "用法：`/规划 [@ai] 你的需求描述`（只读输出可执行架构与步骤，不改代码）")
            return True
        targets = targets or list(AGENTS)
        async with room.lock:
            if room._gen() != gen:
                return True
            room.cancelled = False
            plan_body = (
                f"【只读架构规划模式 /plan】\n\n需求目标：\n{goal}\n\n"
                "请只做只读分析（不要修改文件或运行写命令），输出简洁可落地的实施方案：\n"
                "1) 涉及文件与模块边界；2) 关键接口与数据结构；3) 实施步骤、边界风险与验证方式。"
            )
            room.post("system", "round", f"── 只读规划（{'、'.join(DISPLAY[a] for a in targets)}）──")
            upto = room.s.store.last_message_id(room.id)
            await asyncio.gather(*(room.run_turn(a, plan_body, upto) for a in targets))
        return True

    # 12. /技能 | /skill <name> [@ai] [task]
    if cmd in ("/技能", "/skill"):
        room.post("user", "chat", text)
        parts = arg.split(None, 1)
        if not parts:
            room.post("system", "system", "用法：`/技能 <技能名> [@ai] [具体任务]`（优先匹配本项目 Skill，其次全局 Skill）")
            return True
        skill_name = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        found = extensions.find_skill_content(room.s.paths.workspace, skill_name)
        if not found:
            room.post("system", "system", f"找不到名为 `{skill_name}` 的 Skill。可输入 `/扩展` 或在「扩展中心」查看可用技能。")
            return True
        item, skill_md = found
        targets, task_txt = _strip_mentions(rest)
        targets = targets or [AGENTS[0]]
        compact_md = context.compact_text(
            skill_md,
            archive_dir=room.s.paths.context / f"room-{room.id}",
            workspace=room.s.paths.workspace,
            rel_name=f"skill-{item['name']}.md",
            limit=3200,
        )
        body = (
            f"【调用技能 `{item['title']}`（{item['scope']} · `{item['rel_path']}`）】\n\n"
            f"{compact_md}\n\n"
            f"用户任务：\n{task_txt or '请按照上述 Skill 指南说明你能如何协助当前工作区。'}"
        )
        async with room.lock:
            if room._gen() != gen:
                return True
            room.cancelled = False
            room.post("system", "round", f"── 调用技能 {item['title']}（{'、'.join(DISPLAY[a] for a in targets)}）──")
            upto = room.s.store.last_message_id(room.id)
            for a in targets:
                if room.cancelled:
                    break
                await room.run_turn(a, body, upto)
        return True

    return False


async def _run_compact(room, targets: list[str], focus: str) -> None:
    """跨家上下文压缩：让摘要 AI 凝练当前讨论要点 → 重置目标 AI 会话 → 用压缩摘要接续新会话。"""
    room.post("system", "round", f"── 正在压缩上下文（{'、'.join(DISPLAY[a] for a in targets)}）──")
    summarizer = room.settings().get("summarizer") or AGENTS[0]
    if summarizer not in targets:
        summarizer = targets[0]
    focus_line = f"\n重点保留：{focus}" if focus else ""
    compact_prompt = (
        "【上下文压缩 /compact】请把本讨论室至今的核心背景、已定方案、关键代码改动、尚未解决的问题与下一步待办，"
        f"压缩为一份 400–600 字的精炼交接摘要（禁止贴长代码）。{focus_line}"
    )
    summary = await room.run_turn(summarizer, compact_prompt)
    if room.cancelled:
        return
    await room.reset_sessions(targets)
    if summary:
        # 把压缩摘要作为下一轮新会话的基线消息落库（推进前保留这条摘要让新会话看到）
        keep_id = room.post(
            "system", "chat",
            f"【上下文压缩摘要（已重置 {'、'.join(DISPLAY[a] for a in targets)} 的会话窗口）】\n\n{summary.strip()}",
        )["id"]
        for a in targets:
            room.s.store.update_agent_state(room.id, a, last_seen=keep_id - 1)
        room.post("system", "system", f"已完成上下文压缩并释放 {'、'.join(DISPLAY[a] for a in targets)} 的窗口额度，后续对话将基于压缩摘要继续。")
    else:
        room.post("system", "system", f"未能生成摘要，但已重置 {'、'.join(DISPLAY[a] for a in targets)} 的会话窗口。")


async def _run_review(room, targets: list[str], focus: str) -> None:
    """针对当前工作区实时 Diff 发起只读代码评审（复用 context.format_diff_context 避免大 Diff 爆上下文）。"""
    ws = room.s.paths.workspace
    git = await worktree.git_info(ws)
    if not git["is_git"] or git["error"]:
        room.post("system", "system", f"无法执行 /评审：{git.get('error') or '当前工作区不是 Git 仓库'}")
        return
    diff = await worktree.collect_diff(ws)
    if not diff["has_changes"]:
        room.post("system", "system", f"当前分支 `{git['branch']}` 没有未提交的代码改动可评审。")
        return
    diff_ctx = context.format_diff_context(
        diff,
        archive_dir=room.s.paths.context / f"room-{room.id}",
        workspace=ws,
        rel_name=f"review-{room.s.store.last_message_id(room.id)}.patch",
        title=f"分支 {git['branch']} 未提交改动",
    )
    focus_line = f"\n评审重点：{focus}" if focus else ""
    body = (
        f"【工作区代码评审 /review】{focus_line}\n\n{diff_ctx}\n\n"
        "请只读审查以上改动（大改动请按清单直接读取相关文件），按严重程度列出：1) Bug/边界/安全隐患；2) 改进建议；3) 总体评价。"
    )
    room.post("system", "round", f"── 代码评审（{'、'.join(DISPLAY[a] for a in targets)} · {len(diff['files'])} 个改动文件）──")
    upto = room.s.store.last_message_id(room.id)
    await asyncio.gather(*(room.run_turn(a, body, upto) for a in targets))
