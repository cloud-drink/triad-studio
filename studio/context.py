"""上下文瘦身与按需归档工具（供群聊增量与协作写代码共用）。

核心思路：
1. 短文本 / 小 Diff 保持原样内联，零延迟、零额外工具调用；
2. 超长文本或含大段代码块的回复自动落盘至 .studio/context/...，内联时折叠大代码块并保留头尾关键结论 + 文件读取路径；
3. 大规模代码 Diff 不再整块塞进 Prompt，改为「改动文件清单 + --stat + .patch 归档路径」，让本地 Coding Agent 按需读取。
"""
from __future__ import annotations

import re
import shutil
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
