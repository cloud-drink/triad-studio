"""三家 AI 上下文窗口限额与 Token 用量估算 / 归一化工具。

数据优先级：
1. CLI 实时回报的精确数值（Claude modelUsage/usage、Codex thread/tokenUsage/updated、ACP usage_update）；
2. 本地模型元数据缓存（如 ~/.codex/models_cache.json 里的 context_window）；
3. 按模型族的保守默认上限 + 中英文混合字符估算（当 CLI 本轮未回报精确用量时）。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

DEFAULT_WINDOWS = {
    "claude": 200_000,
    "codex": 272_000,
    "antigravity": 1_000_000,
}

_codex_cache: dict[str, object] = {"mtime": -1.0, "windows": {}}


def _codex_model_windows() -> dict[str, int]:
    """从 $CODEX_HOME/models_cache.json 读取真实模型上下文窗口上限（带 mtime 缓存）。"""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    cache_path = home / "models_cache.json"
    try:
        mtime = cache_path.stat().st_mtime
    except OSError:
        return {}
    if _codex_cache["mtime"] == mtime:
        return dict(_codex_cache["windows"])  # type: ignore[arg-type]
    windows: dict[str, int] = {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        models = raw.get("models") if isinstance(raw, dict) else raw
        if isinstance(models, list):
            for m in models:
                if not isinstance(m, dict):
                    continue
                cw = m.get("context_window")
                if isinstance(cw, int) and cw > 0:
                    for key in (m.get("slug"), m.get("id")):
                        if isinstance(key, str) and key:
                            windows[key.lower()] = cw
    except (OSError, ValueError):
        pass
    _codex_cache["mtime"] = mtime
    _codex_cache["windows"] = windows
    return dict(windows)


def context_window_for(agent: str, model: str | None = None,
                       reported: int | None = None) -> int:
    """解析该 AI 当前模型的上下文窗口上限（tokens）。"""
    if isinstance(reported, int) and reported >= 4096:
        return reported
    m = (model or "").strip().lower()
    if agent == "codex":
        if m:
            cached = _codex_model_windows()
            if m in cached:
                return cached[m]
            for slug, cw in cached.items():
                if m.startswith(slug) or slug.startswith(m):
                    return cw
        if "sol" in m or "terra" in m:
            return 500_000
        if "5.4" in m or "1m" in m:
            return 1_000_000
        return DEFAULT_WINDOWS["codex"]
    if agent == "claude":
        if "[1m]" in m or "1m" in m:
            return 1_000_000
        return DEFAULT_WINDOWS["claude"]
    if agent == "antigravity":
        if "claude" in m:
            return 200_000
        if "gpt" in m:
            return 272_000
        return DEFAULT_WINDOWS["antigravity"]
    return 200_000


def estimate_tokens(text: str) -> int:
    """快速中英文混合 token 估算（用于 CLI 未上报精确 usage 时的兜底统计）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
    other = len(text) - cjk
    return max(1, int(cjk * 0.65 + other * 0.28))


def _nonneg_int(v) -> int:
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


def normalize_usage(agent: str, model: str | None = None, raw: dict | None = None) -> dict:
    """将任意原始或已存用量字典归一化为前端可直接渲染的统一结构。"""
    data = raw if isinstance(raw, dict) else {}
    reported_limit = _nonneg_int(data.get("limit") or data.get("context_window"))
    limit = context_window_for(agent, model, reported_limit or None)
    inp = _nonneg_int(data.get("input_tokens"))
    cache_read = _nonneg_int(data.get("cache_read_tokens"))
    cache_create = _nonneg_int(data.get("cache_creation_tokens"))
    out = _nonneg_int(data.get("output_tokens"))
    used = _nonneg_int(data.get("used"))
    if used == 0 and (inp or cache_read or cache_create or out):
        used = inp + cache_read + cache_create + out
    total = max(used, _nonneg_int(data.get("total_tokens")))
    turns = _nonneg_int(data.get("turns"))
    source = str(data.get("source") or ("idle" if used == 0 and turns == 0 else "estimated"))
    if source not in ("exact", "estimated", "idle"):
        source = "estimated"
    pct = round(min(100.0, (used / limit) * 100.0), 1) if limit > 0 else 0.0
    remaining = max(0, limit - used)
    level = "critical" if pct >= 90 else ("high" if pct >= 75 else ("warm" if pct >= 55 else "calm"))
    return {
        "used": used,
        "limit": limit,
        "pct": pct,
        "remaining": remaining,
        "level": level,
        "input_tokens": inp,
        "cache_read_tokens": cache_read,
        "cache_creation_tokens": cache_create,
        "output_tokens": out,
        "total_tokens": total,
        "turns": turns,
        "source": source,
        "updated": float(data.get("updated") or 0.0),
    }


def merge_turn_usage(agent: str, model: str | None, prev: dict | None,
                     exact_usage: dict | None, *, prompt_text: str = "",
                     reply_text: str = "", reset: bool = False) -> dict:
    """结合本轮精确 usage（优先）或字符估算，更新该 AI 在当前讨论室的上下文用量。"""
    base = {} if reset else (prev if isinstance(prev, dict) else {})
    prev_turns = _nonneg_int(base.get("turns"))
    prev_total = _nonneg_int(base.get("total_tokens"))
    prev_used = _nonneg_int(base.get("used"))
    now = time.time()

    if isinstance(exact_usage, dict) and exact_usage:
        inp = _nonneg_int(exact_usage.get("input_tokens"))
        cache_read = _nonneg_int(exact_usage.get("cache_read_tokens"))
        cache_create = _nonneg_int(exact_usage.get("cache_creation_tokens"))
        out = _nonneg_int(exact_usage.get("output_tokens"))
        used = _nonneg_int(exact_usage.get("used")) or (inp + cache_read + cache_create + out)
        total = _nonneg_int(exact_usage.get("total_tokens")) or (prev_total + inp + out)
        limit = _nonneg_int(exact_usage.get("context_window") or exact_usage.get("limit"))
        return normalize_usage(agent, model, {
            "used": used,
            "limit": limit or None,
            "input_tokens": inp,
            "cache_read_tokens": cache_read,
            "cache_creation_tokens": cache_create,
            "output_tokens": out,
            "total_tokens": max(total, used),
            "turns": prev_turns + 1,
            "source": "exact",
            "updated": now,
        })

    est_in = estimate_tokens(prompt_text)
    est_out = estimate_tokens(reply_text)
    new_used = prev_used + est_in + est_out
    return normalize_usage(agent, model, {
        "used": new_used,
        "input_tokens": prev_used + est_in,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "output_tokens": est_out,
        "total_tokens": prev_total + est_in + est_out,
        "turns": prev_turns + 1,
        "source": "estimated",
        "updated": now,
    })


def format_tokens(n: int) -> str:
    if n >= 1_000_000:
        s = f"{n / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{s}M"
    if n >= 1_000:
        v = n / 1_000
        return f"{v:.1f}k" if v < 100 else f"{int(round(v))}k"
    return str(n)
