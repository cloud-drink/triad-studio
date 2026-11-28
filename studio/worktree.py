"""Git 仓库检测、隔离 worktree 管理、Diff 收集与安全合并。

并行写代码时，每个 AI 获得一个独立的 git worktree（位于 .studio/worktrees/<task_id>/<agent>）
和临时分支（studio/code-<task_id>-<agent>），彼此完全隔离、不触碰主工作区。
用户查看 Diff 确认后，再由本模块安全合并到主工作区并清理 worktree 与临时分支。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from .config import AGENTS

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
WORKTREE_SLOTS = (*AGENTS, "task")
SAFE_BRANCH_RE = re.compile(r"^studio/code-[A-Za-z0-9][A-Za-z0-9_-]{0,63}-(?:claude|codex|antigravity|task)$")
CONFLICT_FILE_RE = re.compile(r"(?:Merge conflict in|CONFLICT \([^)]+\):[^\n]*?\bin\s+)([^\n]+)$")
DEFAULT_DIFF_LIMIT = 120_000


class GitError(Exception):
    """Git 操作失败（非仓库、无提交、工作区脏、审阅版本过期或合并冲突）。"""

    def __init__(self, message: str, *, dirty: bool = False,
                 conflicts: list[str] | None = None, stale: bool = False):
        super().__init__(message)
        self.dirty = dirty
        self.conflicts = conflicts or []
        self.stale = stale


async def _run_git(cwd: Path, *args: str, timeout: float = 30.0,
                   extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"}
    if extra_env:
        env.update(extra_env)
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *args,
            cwd=str(cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except FileNotFoundError as e:
        raise GitError("系统未安装 git，无法使用 worktree 隔离") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise GitError(f"git {' '.join(args[:2])} 超时") from None
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _filter_porcelain(text: str) -> list[str]:
    """过滤掉 .studio/ 下的工作室自身文件，避免被误判为代码改动。"""
    lines = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        path = raw[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"')
        if path == ".studio" or path.startswith(".studio/"):
            continue
        lines.append(raw)
    return lines


async def git_info(workspace: Path) -> dict:
    """检查工作区是否为有效 Git 仓库及其分支、HEAD 与脏状态。"""
    rc, out, _ = await _run_git(workspace, "rev-parse", "--show-toplevel")
    if rc != 0 or not out.strip():
        return {"is_git": False, "root": None, "branch": None, "head": None, "dirty": False,
                "error": "当前工作区不是 Git 仓库（并行写代码需要 Git 仓库）"}
    root = Path(out.strip()).resolve()
    rc_head, head_out, _ = await _run_git(root, "rev-parse", "--verify", "HEAD")
    if rc_head != 0 or not head_out.strip():
        return {"is_git": True, "root": str(root), "branch": None, "head": None, "dirty": False,
                "error": "当前 Git 仓库还没有初始提交，请先完成至少一次 commit"}
    head = head_out.strip()
    rc_br, br_out, _ = await _run_git(root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = br_out.strip() if rc_br == 0 and br_out.strip() else head[:8]
    rc_st, st_out, _ = await _run_git(root, "status", "--porcelain")
    dirty = bool(_filter_porcelain(st_out)) if rc_st == 0 else False
    return {"is_git": True, "root": str(root), "branch": branch, "head": head, "dirty": dirty, "error": None}


async def ensure_studio_excluded(repo_root: Path) -> None:
    """把 .studio/ 写入仓库本地 .git/info/exclude（不动 .gitignore），避免 worktree 污染 git status。"""
    rc, _, _ = await _run_git(repo_root, "check-ignore", "-q", ".studio")
    if rc == 0:
        return
    rc_dir, out_dir, _ = await _run_git(repo_root, "rev-parse", "--git-common-dir")
    if rc_dir != 0 or not out_dir.strip():
        return
    git_dir = Path(out_dir.strip())
    if not git_dir.is_absolute():
        git_dir = (repo_root / git_dir).resolve()
    exclude = git_dir / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        lines = [ln.strip() for ln in existing.splitlines()]
        if ".studio/" not in lines and ".studio" not in lines:
            sep = "" if not existing or existing.endswith("\n") else "\n"
            exclude.write_text(existing + sep + ".studio/\n", encoding="utf-8")
    except OSError:
        pass


def branch_name(task_id: str, slot: str) -> str:
    if not SAFE_ID_RE.match(task_id) or slot not in WORKTREE_SLOTS:
        raise GitError(f"非法的任务 ID 或工作树标识：{task_id!r} / {slot!r}")
    return f"studio/code-{task_id}-{slot}"


async def create_worktree(repo_root: Path, worktrees_root: Path, task_id: str, slot: str,
                          base_ref: str) -> dict:
    """为指定任务和 AI（或单任务隔离槽位 'task'）创建独立分支与隔离 worktree 目录。"""
    branch = branch_name(task_id, slot)
    base_dir = worktrees_root.resolve()
    wt_path = (base_dir / task_id / slot).resolve()
    if not wt_path.is_relative_to(base_dir):
        raise GitError("worktree 路径越界")
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    if wt_path.exists():
        await remove_worktree(repo_root, wt_path, branch, worktrees_root)
    rc, _, err = await _run_git(repo_root, "worktree", "add", "-b", branch, str(wt_path), base_ref)
    if rc != 0:
        raise GitError(f"创建 {slot} 的 git worktree 失败：{err.strip() or '未知错误'}")
    return {"agent": slot, "branch": branch, "path": str(wt_path), "base_ref": base_ref}


async def commit_worktree_changes(wt_path: Path, agent: str, task_prompt: str) -> bool:
    """把 worktree 里所有代码改动（含新建文件，排除 .studio/）自动提交到其临时分支。"""
    rc, st_out, _ = await _run_git(wt_path, "status", "--porcelain")
    if rc != 0:
        return False
    if not _filter_porcelain(st_out):
        return False
    rc_add, _, err_add = await _run_git(wt_path, "add", "-A", "--", ".", ":!.studio")
    if rc_add != 0:
        # 仓库路径里没有 .studio 时旧版 git pathspec 可能报错，退回普通 git add -A 后取消暂存 .studio
        rc_add2, _, err_add2 = await _run_git(wt_path, "add", "-A")
        if rc_add2 != 0:
            raise GitError(f"暂存 worktree 改动失败：{err_add2.strip() or err_add.strip()}")
        await _run_git(wt_path, "reset", "-q", "HEAD", "--", ".studio")
    rc_diff, _, _ = await _run_git(wt_path, "diff", "--cached", "--quiet")
    if rc_diff == 0:
        return False
    title = " ".join(task_prompt.strip().splitlines())[:64] or "协作写代码"
    msg = f"studio({agent}): {title}"
    rc_cm, _, err_cm = await _run_git(
        wt_path,
        "-c", "user.name=AI Studio",
        "-c", "user.email=studio@local",
        "commit", "-m", msg, "--no-verify",
    )
    if rc_cm != 0:
        raise GitError(f"提交 worktree 改动失败：{err_cm.strip()}")
    return True


def _parse_files(name_status: str, numstat: str) -> list[dict]:
    stats: dict[str, tuple[int, int]] = {}
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            added = int(parts[0]) if parts[0].isdigit() else 0
            deleted = int(parts[1]) if parts[1].isdigit() else 0
            path = parts[-1]
            stats[path] = (added, deleted)
    files: list[dict] = []
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0][:1]
        path = parts[-1]
        if path == ".studio" or path.startswith(".studio/"):
            continue
        added, deleted = stats.get(path, (0, 0))
        files.append({"path": path, "status": code, "added": added, "deleted": deleted})
    return files


async def collect_diff(repo_path: Path, base_ref: str | None = None, target_ref: str | None = None,
                       max_diff_chars: int = DEFAULT_DIFF_LIMIT) -> dict:
    """收集代码改动摘要与 unified diff。
    - 给了 base_ref 和 target_ref：比较分支提交差异（用于并行 worktree）。
    - 只给 repo_path（或仅 base_ref）：比较当前工作区改动 + 未跟踪新文件（用于串行模式）。"""
    if base_ref and target_ref:
        spec = f"{base_ref}..{target_ref}"
        _, ns, _ = await _run_git(repo_path, "diff", "--name-status", spec, "--", ".", ":!.studio")
        _, num, _ = await _run_git(repo_path, "diff", "--numstat", spec, "--", ".", ":!.studio")
        _, stat, _ = await _run_git(repo_path, "diff", "--stat", spec, "--", ".", ":!.studio")
        _, diff, _ = await _run_git(repo_path, "diff", spec, "--", ".", ":!.studio")
        files = _parse_files(ns, num)
        truncated = len(diff) > max_diff_chars
        if truncated:
            diff = diff[:max_diff_chars] + "\n\n...（Diff 过长，已截断）"
        return {"has_changes": bool(files or diff.strip()), "files": files,
                "stat": stat.strip(), "diff": diff, "truncated": truncated}

    # 工作区实时对比（串行写代码）：包含已修改和新建未跟踪文件
    ref = base_ref or "HEAD"
    _, ns, _ = await _run_git(repo_path, "diff", "--name-status", ref)
    _, num, _ = await _run_git(repo_path, "diff", "--numstat", ref)
    _, stat, _ = await _run_git(repo_path, "diff", "--stat", ref)
    _, diff, _ = await _run_git(repo_path, "diff", ref)
    files = _parse_files(ns, num)

    _, untracked_out, _ = await _run_git(repo_path, "ls-files", "--others", "--exclude-standard")
    extra_diffs: list[str] = []
    seen = {f["path"] for f in files}
    for rel in untracked_out.splitlines():
        rel = rel.strip()
        if not rel or rel == ".studio" or rel.startswith(".studio/") or rel in seen:
            continue
        full = repo_path / rel
        if not full.is_file():
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
            line_count = len(text.splitlines())
        except OSError:
            text, line_count = "", 0
        files.append({"path": rel, "status": "A", "added": line_count, "deleted": 0})
        if text:
            shown = text.splitlines()[:200]
            body = "\n".join("+" + ln for ln in shown)
            extra_diffs.append(
                f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(shown)} @@\n{body}"
            )
    if extra_diffs:
        diff = (diff.rstrip("\n") + "\n\n" + "\n\n".join(extra_diffs)).strip()
        stat_lines = [stat.strip()] if stat.strip() else []
        stat_lines.append(f"新增未跟踪文件 {len(extra_diffs)} 个")
        stat = "\n".join(stat_lines)
    truncated = len(diff) > max_diff_chars
    if truncated:
        diff = diff[:max_diff_chars] + "\n\n...（Diff 过长，已截断）"
    return {"has_changes": bool(files or diff.strip()), "files": files,
            "stat": stat.strip(), "diff": diff, "truncated": truncated}


async def snapshot_tree(repo_path: Path) -> str | None:
    """使用临时 GIT_INDEX_FILE 生成当前工作区快照的 git tree hash（含未跟踪文件，排除 .studio/）。
    不改动仓库真实暂存区，也不产生任何 commit，专门用于串行/领导模式的轮次间增量 Diff。
    """
    with tempfile.TemporaryDirectory(prefix="studio-idx-") as td:
        idx_file = str(Path(td) / "index")
        env = {"GIT_INDEX_FILE": idx_file}
        rc_rd, _, _ = await _run_git(repo_path, "read-tree", "HEAD", extra_env=env)
        if rc_rd != 0:
            return None
        rc_add, _, _ = await _run_git(repo_path, "add", "-A", "--", ".", ":!.studio", extra_env=env)
        if rc_add != 0:
            rc_add2, _, _ = await _run_git(repo_path, "add", "-A", extra_env=env)
            if rc_add2 != 0:
                return None
            await _run_git(repo_path, "reset", "-q", "HEAD", "--", ".studio", extra_env=env)
        rc_wt, out, _ = await _run_git(repo_path, "write-tree", extra_env=env)
        if rc_wt != 0 or not out.strip():
            return None
        return out.strip()


async def collect_tree_diff(repo_path: Path, old_tree: str, new_tree: str,
                            max_diff_chars: int = DEFAULT_DIFF_LIMIT) -> dict:
    """对比两个工作区树快照（精确反映上一轮到本轮之间的增量改动，含新建/删除/修改文件）。"""
    if not old_tree or not new_tree or old_tree == new_tree:
        return {"has_changes": False, "files": [], "stat": "", "diff": "", "truncated": False}
    _, ns, _ = await _run_git(repo_path, "diff", "--name-status", old_tree, new_tree, "--", ".", ":!.studio")
    _, num, _ = await _run_git(repo_path, "diff", "--numstat", old_tree, new_tree, "--", ".", ":!.studio")
    _, stat, _ = await _run_git(repo_path, "diff", "--stat", old_tree, new_tree, "--", ".", ":!.studio")
    _, diff, _ = await _run_git(repo_path, "diff", old_tree, new_tree, "--", ".", ":!.studio")
    files = _parse_files(ns, num)
    truncated = len(diff) > max_diff_chars
    if truncated:
        diff = diff[:max_diff_chars] + "\n\n...（Diff 过长，已截断）"
    return {"has_changes": bool(files or diff.strip()), "files": files,
            "stat": stat.strip(), "diff": diff, "truncated": truncated}


async def merge_branch(repo_root: Path, branch: str, message: str | None = None) -> dict:
    """将 worktree 临时分支安全合并回主工作区当前分支；有未提交改动或冲突时拒绝并自动回滚。"""
    if not SAFE_BRANCH_RE.match(branch):
        raise GitError(f"非法的分支名：{branch}")
    info = await git_info(repo_root)
    if not info["is_git"] or info["error"]:
        raise GitError(info["error"] or "当前工作区不是有效的 Git 仓库")
    if info["dirty"]:
        raise GitError("主工作区有未提交的改动，请先提交或暂存后再合并，以免覆盖本地文件", dirty=True)
    args = [
        "-c", "user.name=AI Studio",
        "-c", "user.email=studio@local",
        "merge", "--no-ff", "--no-edit",
    ]
    if message:
        args += ["-m", message]
    args.append(branch)
    rc, _, err = await _run_git(repo_root, *args)
    if rc != 0:
        _, conflict_out, _ = await _run_git(repo_root, "diff", "--name-only", "--diff-filter=U")
        conflicts = [ln.strip() for ln in conflict_out.splitlines() if ln.strip()]
        await _run_git(repo_root, "merge", "--abort")
        if conflicts:
            raise GitError(f"合并产生冲突（已自动中止，主工作区未改动）：{', '.join(conflicts)}",
                           conflicts=conflicts)
        raise GitError(f"合并失败：{err.strip() or '未知错误'}")
    _, sha, _ = await _run_git(repo_root, "rev-parse", "--short", "HEAD")
    return {"merged": True, "commit": sha.strip()}


async def remove_worktree(repo_root: Path | None, wt_path: Path | None, branch: str | None,
                          worktrees_root: Path | None = None) -> None:
    """清理指定 worktree 目录与临时分支（只删安全边界内的目录与 studio/code-* 分支）。"""
    if repo_root and wt_path:
        await _run_git(repo_root, "worktree", "remove", "--force", str(wt_path))
    if wt_path and worktrees_root:
        try:
            resolved = wt_path.resolve()
            root = worktrees_root.resolve()
            if resolved != root and resolved.is_relative_to(root) and resolved.exists():
                shutil.rmtree(resolved, ignore_errors=True)
            parent = resolved.parent
            if parent != root and parent.is_relative_to(root) and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    if repo_root:
        await _run_git(repo_root, "worktree", "prune")
        if branch and SAFE_BRANCH_RE.match(branch):
            await _run_git(repo_root, "branch", "-D", branch)


async def head_sha(repo_path: Path, ref: str = "HEAD") -> str | None:
    rc, out, _ = await _run_git(repo_path, "rev-parse", "--verify", ref)
    return out.strip() if rc == 0 and out.strip() else None


async def is_ancestor(repo_root: Path, ancestor_ref: str, descendant_ref: str = "HEAD") -> bool:
    if not ancestor_ref:
        return False
    rc, _, _ = await _run_git(repo_root, "merge-base", "--is-ancestor", ancestor_ref, descendant_ref)
    return rc == 0


async def has_uncommitted_changes(wt_path: Path) -> bool:
    if not wt_path.exists():
        return False
    rc, out, _ = await _run_git(wt_path, "status", "--porcelain")
    return bool(_filter_porcelain(out)) if rc == 0 else False


async def has_commits_ahead(repo_root: Path, base_ref: str, branch: str) -> bool:
    if not base_ref or not branch:
        return False
    rc, out, _ = await _run_git(repo_root, "rev-list", "--count", f"{base_ref}..{branch}")
    return rc == 0 and out.strip().isdigit() and int(out.strip()) > 0


async def abort_if_merging(repo_root: Path) -> bool:
    """若主仓库残留未完成的 MERGE_HEAD（上次合并中途崩溃），安全中止以恢复干净状态。"""
    rc, _, _ = await _run_git(repo_root, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if rc != 0:
        return False
    await _run_git(repo_root, "merge", "--abort")
    return True


async def list_studio_branches(repo_root: Path) -> list[str]:
    rc, out, _ = await _run_git(repo_root, "for-each-ref", "--format=%(refname:short)", "refs/heads/studio/code-*")
    if rc != 0:
        return []
    return [ln.strip() for ln in out.splitlines() if SAFE_BRANCH_RE.match(ln.strip())]


def list_worktree_dirs(worktrees_root: Path) -> list[Path]:
    """列出 .studio/worktrees/<task_id>/<slot> 下真实存在的子目录。"""
    if not worktrees_root.exists():
        return []
    out: list[Path] = []
    for task_dir in sorted(worktrees_root.iterdir()):
        if not task_dir.is_dir():
            continue
        for slot_dir in sorted(task_dir.iterdir()):
            if slot_dir.is_dir():
                out.append(slot_dir)
    return out


async def prune_worktrees(repo_root: Path | None, worktrees_root: Path) -> None:
    if repo_root:
        await _run_git(repo_root, "worktree", "prune")
    if not worktrees_root.exists():
        return
    for task_dir in list(worktrees_root.iterdir()):
        try:
            if task_dir.is_dir() and not any(task_dir.iterdir()):
                task_dir.rmdir()
        except OSError:
            pass


async def preflight_merge(repo_root: Path, branch: str) -> dict:
    """只读预检合并冲突（基于 git merge-tree --write-tree，绝不触碰主工作区）。"""
    info = await git_info(repo_root)
    if not info["is_git"] or info["error"]:
        return {"supported": False, "can_merge": False, "conflicts": [],
                "target_branch": info.get("branch"), "target_head": info.get("head"),
                "candidate_sha": None, "error": info.get("error")}
    cand_sha = await head_sha(repo_root, branch)
    if not cand_sha:
        return {"supported": True, "can_merge": False, "conflicts": [],
                "target_branch": info["branch"], "target_head": info["head"],
                "candidate_sha": None, "error": f"候选分支 {branch} 不存在"}
    rc, out, err = await _run_git(repo_root, "merge-tree", "--write-tree", "HEAD", branch)
    combined = (out + "\n" + err).strip()
    if rc == 0:
        return {"supported": True, "can_merge": True, "conflicts": [],
                "target_branch": info["branch"], "target_head": info["head"],
                "candidate_sha": cand_sha, "dirty": info["dirty"], "error": None}
    # 兼容老版 git（< 2.38 不支持 --write-tree）：降级为 supported=False，由正式合并兜底
    if "unknown option" in combined.lower() or "usage:" in combined.lower():
        return {"supported": False, "can_merge": True, "conflicts": [],
                "target_branch": info["branch"], "target_head": info["head"],
                "candidate_sha": cand_sha, "dirty": info["dirty"], "error": None}
    conflicts: list[str] = []
    for ln in combined.splitlines():
        m = CONFLICT_FILE_RE.search(ln.strip())
        if m:
            fp = m.group(1).strip()
            if fp and fp not in conflicts:
                conflicts.append(fp)
    return {"supported": True, "can_merge": False, "conflicts": conflicts,
            "target_branch": info["branch"], "target_head": info["head"],
            "candidate_sha": cand_sha, "dirty": info["dirty"],
            "error": f"存在合并冲突：{', '.join(conflicts)}" if conflicts else "合并预检未通过"}
