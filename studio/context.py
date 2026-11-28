"""上下文瘦身与按需归档工具（供群聊增量与协作写代码共用）。

核心思路：
1. 短文本 / 小 Diff 保持原样内联，零延迟、零额外工具调用；
2. 超长文本或含大段代码块的回复自动落盘至 .studio/context/...，内联时折叠大代码块并保留头尾关键结论 + 文件读取路径；
3. 大规模代码 Diff 不再整块塞进 Prompt，改为「改动文件清单 + --stat + .patch 归档路径」，让本地 Coding Agent 按需读取。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

INLINE_TEXT_LIMIT = 1800
CHAT_MSG_COMPACT_LIMIT = 2400
INLINE_DIFF_LIMIT = 1500
CODE_BLOCK_MAX_LINES = 18
CODE_BLOCK_MAX_CHARS = 700
MAX_MANIFEST_FILES = 30
DEFAULT_RETENTION_DAYS = 14
DEFAULT_MAX_CACHE_BYTES = 50 * 1024 * 1024

FENCED_BLOCK_RE = re.compile(r"```([A-Za-z0-9_+-]*)\n([\s\S]*?)```")


def _rel_display(path: Path, workspace: Path) -> str:
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return str(path)


def archive_text(archive_dir: Path, workspace: Path, rel_name: str, content: str) -> str:
    """将完整文本归档到 .studio/context/... 并返回相对于工作区的可读路径。"""
    target = (archive_dir / rel_name).resolve()
    base = archive_dir.resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"归档路径越界：{rel_name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return _rel_display(target, workspace)


def compact_text(text: str, *, archive_dir: Path, workspace: Path, rel_name: str,
                 limit: int = INLINE_TEXT_LIMIT) -> str:
    """智能压缩超长消息/交接文本：折叠大代码块 + 保留头尾要点 + 附完整归档路径。
    未超限且不含大代码块时原样返回，不写磁盘文件。
    """
    raw = (text or "").strip()
    if not raw:
        return ""

    has_big_code = any(
        len(m.group(2)) > CODE_BLOCK_MAX_CHARS or m.group(2).count("\n") >= CODE_BLOCK_MAX_LINES
        for m in FENCED_BLOCK_RE.finditer(raw)
    )
    if len(raw) <= limit and not has_big_code:
        return raw

    ref = archive_text(archive_dir, workspace, rel_name, raw)

    def _fold(m: re.Match) -> str:
        lang = (m.group(1) or "code").strip()
        body = m.group(2)
        n_lines = body.count("\n") + (0 if body.endswith("\n") else 1)
        if len(body) <= CODE_BLOCK_MAX_CHARS and n_lines < CODE_BLOCK_MAX_LINES:
            return m.group(0)
        return f"[已折叠 {lang} 代码块（{n_lines} 行 / {len(body)} 字），完整内容见 `{ref}`]"

    folded = FENCED_BLOCK_RE.sub(_fold, raw)

    if len(folded) > limit:
        head_len = int(limit * 0.52)
        tail_len = max(240, limit - head_len - 120)
        omitted = len(folded) - head_len - tail_len
        if omitted > 80:
            head = folded[:head_len].rstrip()
            tail = folded[-tail_len:].lstrip()
            folded = f"{head}\n\n…（中间省略约 {omitted} 字，完整原文见 `{ref}`）…\n\n{tail}"
        else:
            folded = folded[:limit].rstrip() + f"\n…（完整原文见 `{ref}`）"

    footer = f"\n（原文共 {len(raw)} 字，已按需精简；如需完整细节请读取 `{ref}`）"
    if f"`{ref}`" in folded:
        return f"{folded}\n（原文共 {len(raw)} 字，以上为精简视图）"
    return folded + footer


def format_diff_context(diff_info: dict | None, *, archive_dir: Path, workspace: Path,
                        rel_name: str, inline_limit: int = INLINE_DIFF_LIMIT,
                        title: str = "当前工作区改动") -> str:
    """将 Diff 格式化为上下文友好块：
    - 小改动（<= inline_limit）：直接内联文件清单 + Diff；
    - 大改动（> inline_limit）：只内联改动文件清单 + --stat + .patch 路径，由 AI 按需读取文件或补丁。
    """
    if not diff_info or not diff_info.get("has_changes"):
        return ""

    files = diff_info.get("files") or []
    stat = (diff_info.get("stat") or "").strip()
    diff_text = (diff_info.get("diff") or "").strip()

    parts = [f"### {title}"]
    if files:
        lines = []
        for f in files[:MAX_MANIFEST_FILES]:
            code = f.get("status") or "M"
            added = f.get("added", 0)
            deleted = f.get("deleted", 0)
            lines.append(f"- `{code}` `{f['path']}` (+{added} / -{deleted})")
        if len(files) > MAX_MANIFEST_FILES:
            lines.append(f"- …另有 {len(files) - MAX_MANIFEST_FILES} 个文件（见完整补丁）")
        parts.append("改动文件清单：\n" + "\n".join(lines))
    elif stat:
        parts.append(f"改动统计：\n```\n{stat}\n```")

    if not diff_text:
        return "\n\n".join(parts)

    if len(diff_text) <= inline_limit:
        parts.append(f"Diff（共 {len(diff_text)} 字，小改动已直接内联）：\n```diff\n{diff_text}\n```")
    else:
        ref = archive_text(archive_dir, workspace, rel_name, diff_text)
        n_lines = diff_text.count("\n") + 1
        parts.append(
            f"完整 Diff 共 {len(diff_text)} 字（{n_lines} 行），已归档至 `{ref}`（未直接内联以节省上下文）。\n"
            f"请根据上方文件清单直接读取你关注的文件，或按需查阅 `{ref}`。"
        )
    return "\n\n".join(parts)


def cleanup_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def prune_expired(context_root: Path, *, max_age_days: int = DEFAULT_RETENTION_DAYS,
                  max_total_bytes: int = DEFAULT_MAX_CACHE_BYTES,
                  active_task_ids: set[str] | None = None,
                  now: float | None = None) -> dict:
    """清理 .studio/context/ 下过期的临时归档（超过 max_age_days 或总体积超出上限时按最旧淘汰）。
    保护正在进行/待审阅的写代码任务目录（coding/<task_id>），并自动裁剪空子目录。"""
    if not context_root.is_dir():
        return {"deleted_files": 0, "freed_bytes": 0}
    protected = active_task_ids or set()
    now_ts = time.time() if now is None else now
    cutoff = now_ts - max(1, int(max_age_days)) * 86400
    root_res = context_root.resolve()
    coding_root = root_res / "coding"

    deleted = 0
    freed = 0
    survivors: list[tuple[float, int, Path]] = []

    for f in context_root.rglob("*"):
        if not f.is_file() or f.is_symlink():
            continue
        f_res = f.resolve()
        if not f_res.is_relative_to(root_res):
            continue
        if protected and f_res.is_relative_to(coding_root):
            rel = f_res.relative_to(coding_root).parts
            if rel and rel[0] in protected:
                continue
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            try:
                f.unlink()
                deleted += 1
                freed += st.st_size
            except OSError:
                pass
        else:
            survivors.append((st.st_mtime, st.st_size, f))

    total = sum(sz for _, sz, _ in survivors)
    if max_total_bytes > 0 and total > max_total_bytes:
        survivors.sort(key=lambda item: item[0])
        for _mtime, sz, f in survivors:
            if total <= max_total_bytes:
                break
            try:
                f.unlink()
                deleted += 1
                freed += sz
                total -= sz
            except OSError:
                pass

    # 自底向上移除空子目录（不删 context_root 本身）
    dirs = sorted((d for d in context_root.rglob("*") if d.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for d in dirs:
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return {"deleted_files": deleted, "freed_bytes": freed}


# ---------------------------------------------------------------------------
# 项目规则文件（AGENTS.md / CLAUDE.md / GEMINI.md）超 20KB 自动无损三层拆分与备份还原
# ---------------------------------------------------------------------------

RULE_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    ".claude/CLAUDE.md",
)
RULE_WARN_BYTES = 16 * 1024
RULE_AUTO_SPLIT_BYTES = 20 * 1024
RULE_KEEP_TARGET_BYTES = 6 * 1024
RULE_MAX_KEEP_SECTION_BYTES = 3600
RULE_STATUS_TAIL_CHARS = 1800
AUTO_SPLIT_MARKER = "<!-- studio:auto-split -->"

_CORE_HEADING_RE = re.compile(
    r"约定|规范|红线|规则|原则|约束|环境|概况|目录|架构|必读|协作|分工|结构|安全|"
    r"rule|constraint|convention|overview|setup|architecture|guideline|policy|directory|structure",
    re.IGNORECASE,
)
_HISTORY_HEADING_RE = re.compile(
    r"进度|记录|历史|日志|实验|变更|归档|待办|总结|复盘|流水|结果|报告|里程碑|"
    r"history|log|changelog|progress|experiment|archive|todo|backlog|summary|milestone|record|\b20\d\d[-/.]\d{1,2}\b",
    re.IGNORECASE,
)


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _split_markdown_sections(text: str, level: int = 2) -> tuple[str, list[dict]]:
    """按指定级别 Markdown 标题（默认 ##）拆分章节，严格忽略围栏代码块内的伪标题。"""
    lines = text.splitlines(keepends=True)
    fence_char = ""
    fence_len = 0
    prefix = "#" * level + " "
    preamble_lines: list[str] = []
    sections: list[dict] = []
    cur_title: str | None = None
    cur_lines: list[str] = []

    for ln in lines:
        stripped = ln.lstrip()
        m_fence = re.match(r"^(`{3,}|~{3,})", stripped)
        if m_fence:
            tok = m_fence.group(1)
            if not fence_char:
                fence_char, fence_len = tok[0], len(tok)
            elif tok[0] == fence_char and len(tok) >= fence_len and stripped.strip() == tok[0] * len(stripped.strip()):
                fence_char, fence_len = "", 0
        if not fence_char and ln.startswith(prefix) and not ln.startswith("#" * (level + 1)):
            if cur_title is not None:
                body = "".join(cur_lines)
                sections.append({"title": cur_title, "body": body, "bytes": len(body.encode("utf-8"))})
            cur_title = ln[len(prefix):].strip()
            cur_lines = [ln]
        elif cur_title is None:
            preamble_lines.append(ln)
        else:
            cur_lines.append(ln)

    if cur_title is not None:
        body = "".join(cur_lines)
        sections.append({"title": cur_title, "body": body, "bytes": len(body.encode("utf-8"))})
    return "".join(preamble_lines), sections


def _load_backup_index(backups_dir: Path) -> list[dict]:
    idx = backups_dir / "index.json"
    try:
        data = json.loads(idx.read_text(encoding="utf-8"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_backup_index(backups_dir: Path, items: list[dict]) -> None:
    backups_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(backups_dir / "index.json", json.dumps(items[-40:], ensure_ascii=False, indent=2))


def inspect_rule_files(workspace: Path, backups_dir: Path | None = None) -> dict:
    """只读体检工作区自动加载的规则文件体积及三家截断风险。"""
    ws_res = workspace.resolve()
    files: list[dict] = []
    for rel in RULE_FILES:
        p = workspace / rel
        if not p.exists() or p.is_symlink() or not p.is_file():
            continue
        try:
            p_res = p.resolve()
            if not p_res.is_relative_to(ws_res):
                continue
            st = p.stat()
        except OSError:
            continue
        sz = st.st_size
        level = "over" if sz > RULE_AUTO_SPLIT_BYTES else ("warn" if sz > RULE_WARN_BYTES else "ok")
        impacts: list[str] = []
        if sz > 22 * 1024:
            impacts.append("Antigravity (~22KB 截断)")
        if sz > 32 * 1024:
            impacts.append("Codex (32KiB 截断)")
        if sz > RULE_AUTO_SPLIT_BYTES:
            impacts.append("Claude (改一次整份追加)")
        files.append({
            "rel_path": rel,
            "bytes": sz,
            "kb": round(sz / 1024.0, 1),
            "level": level,
            "impacts": impacts,
            "mtime": st.st_mtime,
        })
    backups = []
    if backups_dir is not None:
        for b in reversed(_load_backup_index(backups_dir)):
            bp = backups_dir / str(b.get("backup_name") or "")
            if bp.is_file():
                backups.append(b)
    return {
        "files": files,
        "over_limit": [f for f in files if f["level"] == "over"],
        "warn_files": [f for f in files if f["level"] == "warn"],
        "backups": backups[:12],
        "threshold_kb": round(RULE_AUTO_SPLIT_BYTES / 1024.0, 1),
    }


def _extract_status_excerpt(moved_sections: list[dict], fallback_text: str) -> str:
    """从迁出章节中提炼末尾最新状态（约 1.8KB），写入独立状态文件。"""
    if not moved_sections:
        tail = fallback_text[-RULE_STATUS_TAIL_CHARS:].lstrip()
        return tail
    # 优先取最后一个带历史/进度语义的章节末尾，或最后一个迁出章节末尾
    picked = moved_sections[-1]
    for sec in reversed(moved_sections):
        if _HISTORY_HEADING_RE.search(sec["title"]):
            picked = sec
            break
    body = picked["body"].strip()
    if len(body) <= RULE_STATUS_TAIL_CHARS:
        return body
    lines = body.splitlines()
    head = lines[0] if lines else ""
    tail_lines: list[str] = []
    used = len(head) + 2
    for ln in reversed(lines[1:]):
        if tail_lines and used + len(ln) + 1 > RULE_STATUS_TAIL_CHARS:
            break
        tail_lines.append(ln)
        used += len(ln) + 1
    tail_lines.reverse()
    return f"{head}\n\n（以下为最近记录节选，完整内容见历史归档）\n\n" + "\n".join(tail_lines)


def split_rule_file(workspace: Path, backups_dir: Path, rel_path: str, *,
                    threshold_bytes: int = RULE_AUTO_SPLIT_BYTES,
                    force: bool = False) -> dict | None:
    """无损三层拆分超标规则文件（主文件精简约定 + docs/<STEM>-status.md + docs/<STEM>-history.md）。

    1. 拆分前完整备份到 .studio/backups/<name>.<ts>.bak（支持一键无损还原）；
    2. 按 ## 章节（忽略代码块内假标题）保留核心约定，迁出历史/超长章节（一字不丢）；
    3. 原子替换主文件并写入章节行号索引表，带幂等标记防死循环。
    """
    ws_res = workspace.resolve()
    target = workspace / rel_path
    if not target.exists() or target.is_symlink() or not target.is_file():
        return None
    target_res = target.resolve()
    if not target_res.is_relative_to(ws_res):
        return None
    raw = target.read_text(encoding="utf-8", errors="replace")
    orig_bytes = len(raw.encode("utf-8"))
    if not force and orig_bytes <= threshold_bytes:
        return None

    # 剥离旧的自动拆分索引区块（若此前拆过、用户又追加导致再次超标，则增量归档）
    clean_raw = re.sub(
        r"\n*<!-- studio:auto-split -->[\s\S]*?<!-- /studio:auto-split -->\s*",
        "\n",
        raw,
    ).rstrip() + "\n"

    preamble, sections = _split_markdown_sections(clean_raw, level=2)
    if len(sections) < 2:
        preamble3, sections3 = _split_markdown_sections(clean_raw, level=3)
        if len(sections3) >= 2:
            preamble, sections = preamble3, sections3

    kept: list[dict] = []
    moved: list[dict] = []
    budget = RULE_KEEP_TARGET_BYTES

    preamble_bytes = len(preamble.encode("utf-8"))
    if preamble_bytes > budget:
        # 头部本身超大（无分节或巨型引言）：截留头部前 3.5KB，其余整块迁出
        cut_lines: list[str] = []
        acc = 0
        rem_lines: list[str] = []
        for ln in preamble.splitlines(keepends=True):
            b = len(ln.encode("utf-8"))
            if not rem_lines and acc + b <= 3500:
                cut_lines.append(ln)
                acc += b
            else:
                rem_lines.append(ln)
        if rem_lines:
            preamble = "".join(cut_lines).rstrip() + "\n"
            rem_body = "## 原文其余内容\n\n" + "".join(rem_lines).lstrip()
            moved.append({"title": "原文其余内容", "body": rem_body, "bytes": len(rem_body.encode("utf-8"))})
            preamble_bytes = len(preamble.encode("utf-8"))

    used_bytes = preamble_bytes
    for sec in sections:
        title = sec["title"]
        sz = sec["bytes"]
        is_hist = bool(_HISTORY_HEADING_RE.search(title))
        is_core = bool(_CORE_HEADING_RE.search(title)) and not is_hist
        if is_hist:
            moved.append(sec)
        elif (is_core or not kept) and sz <= RULE_MAX_KEEP_SECTION_BYTES and used_bytes + sz <= budget:
            kept.append(sec)
            used_bytes += sz
        else:
            moved.append(sec)

    # 若规则判定全留在 kept（极端情况），强行把尾部超预算章节迁出，确保主文件真正瘦身
    while not moved and len(kept) > 1 and used_bytes > budget:
        popped = kept.pop()
        moved.insert(0, popped)
        used_bytes -= popped["bytes"]

    if not moved:
        # 单一不可拆大块：保留首段，其余迁出
        lines = clean_raw.splitlines(keepends=True)
        head_lines: list[str] = []
        tail_lines: list[str] = []
        acc = 0
        for ln in lines:
            b = len(ln.encode("utf-8"))
            if not tail_lines and acc + b <= 3500:
                head_lines.append(ln)
                acc += b
            else:
                tail_lines.append(ln)
        if not tail_lines:
            return None
        preamble = "".join(head_lines).rstrip() + "\n"
        kept = []
        tail_body = "## 归档正文\n\n" + "".join(tail_lines).lstrip()
        moved = [{"title": "归档正文", "body": tail_body, "bytes": len(tail_body.encode("utf-8"))}]

    # 1. 先完整备份原文件到 .studio/backups/
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    safe_name = rel_path.replace("/", "__")
    backup_name = f"{safe_name}.{ts}.bak"
    n = 1
    while (backups_dir / backup_name).exists():
        n += 1
        backup_name = f"{safe_name}.{ts}-{n}.bak"
    _atomic_write_text(backups_dir / backup_name, raw)

    # 2. 写入历史归档与状态摘要（docs/<STEM>-history.md & docs/<STEM>-status.md）
    stem = Path(rel_path).stem
    hist_rel = f"docs/{stem}-history.md"
    status_rel = f"docs/{stem}-status.md"
    hist_path = workspace / hist_rel
    status_path = workspace / status_rel

    existing_hist = ""
    if hist_path.is_file() and not hist_path.is_symlink():
        existing_hist = hist_path.read_text(encoding="utf-8", errors="replace").rstrip()
    batch_head = (
        f"# {rel_path} 历史归档\n\n> 由 AI 脑力工作室自动无损迁出（完整原文未删减，按需只读取所需行范围）。\n"
        if not existing_hist
        else f"{existing_hist}\n\n---\n\n<!-- 增量归档批次 {ts} -->\n"
    )
    hist_parts = [batch_head]
    cur_line = batch_head.count("\n") + 2  # +1 for joining \n\n, +1 for 1-based line number
    index_rows: list[str] = []
    for sec in moved:
        sec_text = sec["body"].strip()
        n_lines = sec_text.count("\n") + 1
        start_ln = cur_line
        end_ln = cur_line + n_lines - 1
        index_rows.append(f"- **{sec['title']}**（`L{start_ln}-L{end_ln}`，约 {round(sec['bytes'] / 1024.0, 1)} KB）")
        hist_parts.append(sec_text)
        cur_line = end_ln + 2
    _atomic_write_text(hist_path, "\n\n".join(hist_parts).rstrip() + "\n")

    status_excerpt = _extract_status_excerpt(moved, clean_raw)
    status_doc = (
        f"# {rel_path} 当前状态摘要\n\n"
        f"> 更新时间：{time.strftime('%Y-%m-%d %H:%M:%S')}（拆自 `{rel_path}`，完整历史见 `{hist_rel}`）\n\n"
        f"{status_excerpt.strip()}\n"
    )
    _atomic_write_text(status_path, status_doc)

    # 3. 拼装精简主文件（原子写入）
    pointer_block = (
        f"{AUTO_SPLIT_MARKER}\n"
        f"## 拆分文档索引（防多端截断与上下文膨胀）\n\n"
        f"> 本文件超过 {round(threshold_bytes / 1024.0, 1)} KB 时已由工作室自动无损拆分（原文件已备份至 `.studio/backups/{backup_name}`，可一键还原）。\n"
        f"> - **当前状态摘要**：[`{status_rel}`]({status_rel})（高频更新状态请改此文件，勿往本文件追加长日志）\n"
        f"> - **完整历史归档**：[`{hist_rel}`]({hist_rel})（按需按行范围读取，本次迁出 {len(moved)} 个章节）：\n"
        + "\n".join(index_rows)
        + "\n<!-- /studio:auto-split -->\n"
    )
    new_parts = [p.strip() for p in [preamble, *(s["body"] for s in kept), pointer_block] if p and p.strip()]
    new_text = "\n\n".join(new_parts).rstrip() + "\n"
    new_bytes = len(new_text.encode("utf-8"))
    if new_bytes >= orig_bytes and not force:
        # 没能有效瘦身则回滚备份不改原文件
        try:
            (backups_dir / backup_name).unlink(missing_ok=True)
        except OSError:
            pass
        return None
    _atomic_write_text(target, new_text)

    record = {
        "id": backup_name,
        "rel_path": rel_path,
        "backup_name": backup_name,
        "history_path": hist_rel,
        "status_path": status_rel,
        "orig_bytes": orig_bytes,
        "new_bytes": new_bytes,
        "moved_count": len(moved),
        "created": time.time(),
    }
    items = _load_backup_index(backups_dir)
    items.append(record)
    _save_backup_index(backups_dir, items)
    return record


def auto_split_oversized_rules(workspace: Path, backups_dir: Path, *,
                               threshold_bytes: int = RULE_AUTO_SPLIT_BYTES) -> list[dict]:
    """扫描工作区所有规则文件，对超过 threshold_bytes 的文件自动无损拆分并返回本次拆分结果列表。"""
    results: list[dict] = []
    for rel in RULE_FILES:
        res = split_rule_file(workspace, backups_dir, rel, threshold_bytes=threshold_bytes)
        if res is not None:
            results.append(res)
    return results


def restore_rule_backup(workspace: Path, backups_dir: Path, backup_id: str) -> dict:
    """从 .studio/backups/ 一键无损还原拆分前的原规则文件。"""
    items = _load_backup_index(backups_dir)
    rec = next((x for x in items if x.get("id") == backup_id or x.get("backup_name") == backup_id), None)
    if not rec:
        raise KeyError("备份记录不存在")
    bp = (backups_dir / str(rec["backup_name"])).resolve()
    if not bp.is_relative_to(backups_dir.resolve()) or not bp.is_file():
        raise KeyError("备份文件已缺失")
    target = (workspace / str(rec["rel_path"])).resolve()
    if not target.is_relative_to(workspace.resolve()):
        raise ValueError("还原路径越界")
    raw = bp.read_text(encoding="utf-8", errors="replace")
    _atomic_write_text(target, raw)
    return {
        "restored": True,
        "rel_path": rec["rel_path"],
        "bytes": len(raw.encode("utf-8")),
        "backup_name": rec["backup_name"],
    }
