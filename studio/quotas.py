"""零 Token 订阅配额与本地用量采集器（Claude / Codex / Antigravity）。

原则：
- 不发任何模型请求、不消耗 token、不阻塞主线程；
- 优先读本地已有缓存/日志与实时 CLI 事件（Codex rollout rate_limits、Claude stream rate_limit_event、本地今日 token 统计）；
- 仅在用户显式点击刷新且需要时，后台异步执行轻量 CLI 查询（带超时与缓存）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AGENTS, CLI_PATHS, DISPLAY

CACHE_TTL = 45.0
_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_live_limits: dict[str, dict[str, Any]] = {}  # agent -> {windows, plan, observed_at, source}


def _level_for(windows: list[dict[str, Any]]) -> str:
    if not windows:
        return "calm"
    mx = max((float(w.get("used_pct") or 0.0) for w in windows), default=0.0)
    if mx >= 90.0:
        return "hot"
    if mx >= 70.0:
        return "warm"
    return "calm"


def record_live_quota(agent: str, *, windows: list[dict[str, Any]] | None = None,
                      plan: str | None = None, source: str = "live") -> None:
    """适配器在运行中收到官方限额事件时实时写入内存缓存（零额外请求）。"""
    if agent not in AGENTS:
        return
    cur = dict(_live_limits.get(agent) or {})
    if windows is not None:
        by_id = {w["id"]: w for w in (cur.get("windows") or []) if isinstance(w, dict) and w.get("id")}
        for w in windows:
            if isinstance(w, dict) and w.get("id"):
                by_id[w["id"]] = w
        cur["windows"] = list(by_id.values())
    if plan:
        cur["plan"] = plan
    cur["observed_at"] = time.time()
    cur["source"] = source
    _live_limits[agent] = cur
    _cache["ts"] = 0.0  # 下次查询立刻体现最新限额


def record_claude_rate_limit(event: dict[str, Any]) -> None:
    """解析 Claude stream-json 的 rate_limit_event。"""
    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return
    r_type = str(info.get("rateLimitType") or info.get("type") or "")
    wid, label = {
        "five_hour": ("5h", "5h"),
        "seven_day": ("7d", "7天"),
        "seven_day_opus": ("7d_opus", "Opus 7天"),
        "seven_day_sonnet": ("7d_sonnet", "Sonnet 7天"),
    }.get(r_type, (r_type or "window", r_type or "窗口"))
    util = info.get("utilization")
    pct = None
    if isinstance(util, (int, float)):
        pct = round(util * 100.0 if util <= 1.0 else float(util), 1)
    elif info.get("status") == "rejected":
        pct = 100.0
    if pct is None:
        return
    resets = info.get("resetsAt")
    resets_ts = None
    if isinstance(resets, (int, float)):
        resets_ts = int(resets / 1000) if resets > 1e12 else int(resets)
    elif isinstance(resets, str):
        try:
            resets_ts = int(datetime.fromisoformat(resets.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    record_live_quota(
        "claude",
        windows=[{"id": wid, "label": label, "used_pct": max(0.0, min(100.0, pct)), "resets_at": resets_ts}],
        source="claude-stream",
    )


def _today_start_ts() -> float:
    now = datetime.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _read_codex_quota() -> dict[str, Any]:
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()
    sess_dir = codex_home / "sessions"
    windows: list[dict[str, Any]] = []
    plan = ""
    observed = 0.0
    today_tokens = 0
    today_ts = _today_start_ts()

    if sess_dir.is_dir():
        files = sorted(sess_dir.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for idx, path in enumerate(files[:12]):
            try:
                st = path.stat()
            except OSError:
                continue
            if idx > 0 and st.st_mtime < today_ts and windows:
                break
            try:
                lines = path.read_text("utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            last_total = 0
            for line in lines:
                if '"token_count"' not in line and '"rate_limits"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if not windows and isinstance(payload.get("rate_limits"), dict):
                    rl = payload["rate_limits"]
                    plan = str(rl.get("plan_type") or plan)
                    parsed: list[dict[str, Any]] = []
                    for key, fallback_id, fallback_lbl in (("primary", "5h", "5h"), ("secondary", "7d", "7天")):
                        slot = rl.get(key)
                        if isinstance(slot, dict) and isinstance(slot.get("used_percent"), (int, float)):
                            mins = int(slot.get("window_minutes") or 0)
                            lbl = f"{mins // 1440}天" if mins >= 1440 else (f"{mins // 60}h" if mins >= 60 else fallback_lbl)
                            parsed.append({
                                "id": fallback_id,
                                "label": lbl,
                                "used_pct": round(max(0.0, min(100.0, float(slot["used_percent"]))), 1),
                                "resets_at": slot.get("resets_at"),
                            })
                    if parsed:
                        windows = parsed
                        observed = st.st_mtime
                if st.st_mtime >= today_ts:
                    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                    tot = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                    t_val = int(tot.get("total_tokens") or 0)
                    if t_val > last_total:
                        last_total = t_val
            if st.st_mtime >= today_ts:
                today_tokens += last_total

    live = _live_limits.get("codex")
    if live and live.get("observed_at", 0) > observed and live.get("windows"):
        windows = live["windows"]
        plan = live.get("plan") or plan
        observed = live["observed_at"]

    return {
        "agent": "codex",
        "name": DISPLAY["codex"],
        "plan": plan or "Codex",
        "status": "ok" if windows else "idle",
        "level": _level_for(windows),
        "windows": windows,
        "today_tokens": today_tokens,
        "observed_at": observed or time.time(),
        "source": "codex-rollout" if windows else "local-activity",
    }


def _read_claude_quota() -> dict[str, Any]:
    plan = ""
    cj = Path.home() / ".claude.json"
    if cj.is_file():
        try:
            d = json.loads(cj.read_text("utf-8"))
            oa = d.get("oauthAccount") if isinstance(d.get("oauthAccount"), dict) else {}
            plan = str(oa.get("billingType") or oa.get("organizationRole") or "")
            if oa.get("hasExtraUsageEnabled") is False and not plan:
                plan = "Pro/Max"
        except (OSError, ValueError):
            pass

    today_tokens = 0
    today_ts = _today_start_ts()
    proj_dir = Path.home() / ".claude" / "projects"
    if proj_dir.is_dir():
        try:
            recent = sorted(proj_dir.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            recent = []
        for path in recent[:15]:
            try:
                if path.stat().st_mtime < today_ts:
                    break
                lines = path.read_text("utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            seen_ids: set[str] = set()
            for line in lines:
                if '"usage"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                u = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
                if not u:
                    continue
                mid = str(msg.get("id") or obj.get("uuid") or "")
                if mid and mid in seen_ids:
                    continue
                if mid:
                    seen_ids.add(mid)
                today_tokens += (
                    int(u.get("input_tokens") or 0)
                    + int(u.get("cache_read_input_tokens") or 0)
                    + int(u.get("cache_creation_input_tokens") or 0)
                    + int(u.get("output_tokens") or 0)
                )

    live = _live_limits.get("claude") or {}
    windows = list(live.get("windows") or [])
    return {
        "agent": "claude",
        "name": DISPLAY["claude"],
        "plan": live.get("plan") or plan or "Claude",
        "status": "ok" if windows else "activity",
        "level": _level_for(windows),
        "windows": windows,
        "today_tokens": today_tokens,
        "observed_at": live.get("observed_at") or time.time(),
        "source": live.get("source") or "local-activity",
    }


def _read_antigravity_quota() -> dict[str, Any]:
    live = _live_limits.get("antigravity") or {}
    windows = list(live.get("windows") or [])
    plan = str(live.get("plan") or "Antigravity")
    return {
        "agent": "antigravity",
        "name": DISPLAY["antigravity"],
        "plan": plan,
        "status": "ok" if windows else "activity",
        "level": _level_for(windows),
        "windows": windows,
        "today_tokens": int(live.get("today_tokens") or 0),
        "observed_at": live.get("observed_at") or time.time(),
        "source": live.get("source") or "local-activity",
    }


def collect_quotas(*, force: bool = False) -> dict[str, Any]:
    """同步读取本地零开销配额快照（45s 缓存）。"""
    now = time.time()
    if not force and _cache["data"] is not None and now - _cache["ts"] < CACHE_TTL:
        return _cache["data"]
    data = {
        "updated_at": now,
        "agents": {
            "claude": _read_claude_quota(),
            "codex": _read_codex_quota(),
            "antigravity": _read_antigravity_quota(),
        },
    }
    _cache["ts"] = now
    _cache["data"] = data
    return data


async def refresh_quotas_async() -> dict[str, Any]:
    """用户手动点刷新时，先立刻刷新本地缓存，并尝试后台轻量探一次 agy /usage（有超时保护）。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            CLI_PATHS["antigravity"], "-p", "/usage", "--output-format", "json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=12.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            out = b""
        if out:
            txt = out.decode("utf-8", errors="ignore").strip()
            # 解析类似 JSON 或百分比文本
            try:
                obj = json.loads(txt)
                buckets = obj.get("buckets") or obj.get("windows") or []
                parsed = []
                for idx, b in enumerate(buckets):
                    if not isinstance(b, dict):
                        continue
                    rem = b.get("remaining_fraction")
                    used = b.get("used_percent")
                    if isinstance(rem, (int, float)):
                        pct = round((1.0 - float(rem)) * 100.0, 1)
                    elif isinstance(used, (int, float)):
                        pct = round(float(used), 1)
                    else:
                        continue
                    parsed.append({
                        "id": str(b.get("id") or f"w{idx}"),
                        "label": str(b.get("label") or b.get("name") or f"窗口{idx + 1}")[:12],
                        "used_pct": max(0.0, min(100.0, pct)),
                        "resets_at": b.get("reset_time") or b.get("resets_at"),
                    })
                if parsed:
                    record_live_quota("antigravity", windows=parsed, plan=str(obj.get("plan_tier") or "Antigravity"), source="agy-cli")
            except ValueError:
                m = re.findall(r"(\d+(?:\.\d+)?)\s*%", txt)
                if m:
                    record_live_quota(
                        "antigravity",
                        windows=[{"id": "quota", "label": "配额", "used_pct": round(float(m[0]), 1), "resets_at": None}],
                        source="agy-cli",
                    )
    except OSError:
        pass
    return collect_quotas(force=True)
