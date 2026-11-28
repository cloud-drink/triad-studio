"""Skill、Plugin、MCP 统一发现、只读查看与严格项目级写入隔离。

安全隔离铁律：
1. 全局（global）扩展（~/.claude、~/.codex、~/.gemini、~/.agents 等）只允许读取查看，任何修改/新增/删除请求一律拒绝（403）；
2. 仅允许修改当前工作区项目目录（workspace）内的项目级 Skill、Plugin、MCP；
3. 所有写入路径先做合法名称校验、禁止符号链接越界、canonical resolve 后必须严格位于 workspace 内；
4. MCP 环境变量与请求头中的敏感字段（KEY/TOKEN/SECRET/PASS/AUTH 等）在读取展示时自动脱敏。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from pathlib import Path

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SECRET_KEY_RE = re.compile(r"(?:KEY|TOKEN|SECRET|PASS|PWD|AUTH|COOKIE|CREDENTIAL|PRIVATE)", re.IGNORECASE)
FRONTMATTER_RE = re.compile(r"^---\s*\n([\s\S]*?)\n---\s*\n?", re.MULTILINE)
VALID_PROVIDERS = ("shared", "claude", "codex", "antigravity")

PROJECT_SKILL_DIRS = {
    "shared": ".agents/skills",
    "claude": ".claude/skills",
    "codex": ".codex/skills",
    "antigravity": ".gemini/skills",
}
PROJECT_PLUGIN_DIRS = {
    "claude": ".claude/plugins",
    "codex": ".codex/plugins",
    "antigravity": ".gemini/plugins",
    "shared": ".claude/plugins",
}


class ExtensionPermissionError(Exception):
    """试图修改全局配置或越出工作区边界（HTTP 403）。"""


class ExtensionValidationError(Exception):
    """扩展名称、格式或字段不合法（HTTP 422）。"""


class ExtensionNotFoundError(Exception):
    """目标扩展不存在（HTTP 404）。"""


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _codex_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _gemini_dir() -> Path:
    return Path.home() / ".gemini"


def _agents_dir() -> Path:
    return Path.home() / ".agents"


def _read_json(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _validate_name(name: str, label: str = "名称") -> str:
    s = (name or "").strip()
    if not s or ".." in s or not SAFE_NAME_RE.match(s):
        raise ExtensionValidationError(f"{label}不合法（仅允许字母、数字、点、横线和下划线，1-64 字符）：{name!r}")
    return s


def _assert_project_scope(scope: str | None) -> None:
    if (scope or "project") != "project":
        raise ExtensionPermissionError("全局配置仅支持只读查看，只允许修改当前项目工作区下的 Skill / Plugin / MCP")


def _assert_within_workspace(workspace: Path, target: Path) -> Path:
    """严格保证目标路径及所有祖先（不含 workspace 之上）不包含指向工作区外的符号链接且解析后位于 workspace 内。"""
    ws_root = workspace.resolve()
    rel_parts: list[str] = []
    try:
        rel_parts = list(target.relative_to(workspace).parts)
    except ValueError:
        try:
            rel_parts = list(target.resolve().relative_to(ws_root).parts)
        except ValueError:
            raise ExtensionPermissionError("目标路径超出当前项目工作区边界，已拒绝写入") from None
    cur = ws_root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise ExtensionPermissionError("禁止通过符号链接修改项目工作区外的配置")
    resolved = target.resolve()
    if resolved == ws_root or not resolved.is_relative_to(ws_root):
        raise ExtensionPermissionError("目标路径超出当前项目工作区边界，已拒绝写入")
    return resolved


def _rel_display(path: Path, workspace: Path, scope: str) -> str:
    if scope == "project":
        try:
            return path.resolve().relative_to(workspace.resolve()).as_posix()
        except ValueError:
            return str(path)
    home = Path.home().resolve()
    try:
        return "~/" + path.resolve().relative_to(home).as_posix()
    except ValueError:
        return str(path)


def _mask_secret(value: str) -> str:
    s = str(value or "")
    if not s:
        return ""
    if len(s) >= 10:
        return f"••••{s[-4:]}"
    return "••••••••"


def _redact_mapping(mapping: dict | None) -> dict[str, str]:
    if not isinstance(mapping, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in mapping.items():
        ks = str(k)
        vs = str(v) if v is not None else ""
        out[ks] = _mask_secret(vs) if SECRET_KEY_RE.search(ks) else vs
    return out


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """轻量解析 Markdown YAML frontmatter（支持单行与多行折行 description）。"""
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    block = m.group(1)
    meta: dict[str, str] = {}
    cur_key: str | None = None
    for raw in block.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in (" ", "\t") and cur_key:
            meta[cur_key] = (meta[cur_key] + " " + raw.strip()).strip()
            continue
        if ":" in raw:
            k, _, v = raw.partition(":")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if v in ("|", ">", "|-", ">-"):
                v = ""
            meta[k] = v
            cur_key = k
    return meta, text[m.end():]


def _skill_entry(path: Path, *, scope: str, provider: str, workspace: Path,
                 fallback_name: str, extra_meta: dict | None = None) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fm, body = _parse_frontmatter(text)
    name = (fm.get("name") or fallback_name).strip()
    desc = (fm.get("description") or "").strip()
    if not desc:
        for ln in body.splitlines():
            s = ln.strip().lstrip("#").strip()
            if s:
                desc = s[:160]
                break
    return {
        "id": f"{scope}:{provider}:{fallback_name}",
        "kind": "skill",
        "scope": scope,
        "editable": scope == "project",
        "provider": provider,
        "name": fallback_name,
        "title": name,
        "description": desc,
        "path": str(path),
        "rel_path": _rel_display(path, workspace, scope),
        "enabled": True,
        "meta": {"frontmatter": fm, **(extra_meta or {})},
    }


def _scan_skill_dir(base: Path, *, scope: str, provider: str, workspace: Path,
                    seen: set[str], out: list[dict], max_depth: int = 2) -> None:
    if not base.is_dir():
        return
    try:
        children = sorted(base.iterdir())
    except OSError:
        return
    for child in children:
        if child.name.startswith("."):
            continue
        if child.is_dir():
            skill_md = child / "SKILL.md"
            if skill_md.is_file():
                key = f"{scope}:{provider}:{child.name}"
                if key not in seen:
                    seen.add(key)
                    if item := _skill_entry(skill_md, scope=scope, provider=provider,
                                            workspace=workspace, fallback_name=child.name):
                        out.append(item)
            elif max_depth > 1:
                _scan_skill_dir(child, scope=scope, provider=provider, workspace=workspace,
                                seen=seen, out=out, max_depth=max_depth - 1)


def _scan_commands_dir(base: Path, *, scope: str, provider: str, workspace: Path,
                       seen: set[str], out: list[dict]) -> None:
    if not base.is_dir():
        return
    try:
        files = sorted(base.glob("*.md"))
    except OSError:
        return
    for f in files:
        if f.name.startswith("."):
            continue
        key = f"{scope}:{provider}:cmd:{f.stem}"
        if key in seen:
            continue
        seen.add(key)
        if item := _skill_entry(f, scope=scope, provider=provider, workspace=workspace,
                                fallback_name=f.stem, extra_meta={"is_command": True}):
            item["id"] = key
            out.append(item)


def _discover_skills(workspace: Path) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    # 1. 项目级（可编辑）
    for provider, rel in PROJECT_SKILL_DIRS.items():
        _scan_skill_dir(workspace / rel, scope="project", provider=provider,
                        workspace=workspace, seen=seen, out=out, max_depth=1)
    _scan_commands_dir(workspace / ".claude" / "commands", scope="project", provider="claude",
                       workspace=workspace, seen=seen, out=out)

    # 2. 全局级（严格只读）
    c_dir = _claude_dir()
    _scan_skill_dir(c_dir / "skills", scope="global", provider="claude", workspace=workspace, seen=seen, out=out, max_depth=2)
    _scan_commands_dir(c_dir / "commands", scope="global", provider="claude", workspace=workspace, seen=seen, out=out)

    cx_dir = _codex_dir()
    _scan_skill_dir(cx_dir / "skills", scope="global", provider="codex", workspace=workspace, seen=seen, out=out, max_depth=1)

    g_dir = _gemini_dir()
    _scan_skill_dir(g_dir / "antigravity" / "builtin" / "skills", scope="global", provider="antigravity",
                    workspace=workspace, seen=seen, out=out, max_depth=1)
    g_plugins = g_dir / "config" / "plugins"
    if g_plugins.is_dir():
        for pdir in sorted(g_plugins.iterdir()):
            if pdir.is_dir() and not pdir.name.startswith("."):
                _scan_skill_dir(pdir / "skills", scope="global", provider="antigravity",
                                workspace=workspace, seen=seen, out=out, max_depth=1)
    _scan_skill_dir(_agents_dir() / "skills", scope="global", provider="shared",
                    workspace=workspace, seen=seen, out=out, max_depth=1)
    return out


def _plugin_from_manifest(path: Path, *, scope: str, provider: str, workspace: Path,
                          fallback_name: str, enabled: bool = True) -> dict | None:
    data = _read_json(path)
    if not data:
        return None
    name = str(data.get("name") or fallback_name).strip()
    display = str(data.get("displayName") or name).strip()
    return {
        "id": f"{scope}:{provider}:{fallback_name}",
        "kind": "plugin",
        "scope": scope,
        "editable": scope == "project",
        "provider": provider,
        "name": fallback_name,
        "title": display,
        "description": str(data.get("description") or "").strip(),
        "path": str(path),
        "rel_path": _rel_display(path, workspace, scope),
        "enabled": bool(data.get("enabled", enabled)),
        "meta": {
            "version": str(data.get("version") or ""),
            "manifest": data,
        },
    }


def _discover_plugins(workspace: Path) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    # 1. 项目级（可编辑）
    for provider, rel in (("claude", ".claude/plugins"), ("codex", ".codex/plugins"), ("antigravity", ".gemini/plugins")):
        base = workspace / rel
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            mf = child / "plugin.json"
            if not mf.is_file():
                mf = child / ".claude-plugin" / "plugin.json"
            if mf.is_file():
                key = f"project:{provider}:{child.name}"
                if key not in seen:
                    seen.add(key)
                    if item := _plugin_from_manifest(mf, scope="project", provider=provider,
                                                     workspace=workspace, fallback_name=child.name):
                        out.append(item)
    root_mf = workspace / ".claude-plugin" / "plugin.json"
    if root_mf.is_file():
        key = "project:claude:.claude-plugin"
        if item := _plugin_from_manifest(root_mf, scope="project", provider="claude",
                                         workspace=workspace, fallback_name=workspace.name):
            out.append(item)

    # 2. 全局 Claude 插件（installed_plugins.json + settings.json enabledPlugins）
    c_dir = _claude_dir()
    c_settings = _read_json(c_dir / "settings.json")
    enabled_map = c_settings.get("enabledPlugins") if isinstance(c_settings.get("enabledPlugins"), dict) else {}
    inst = _read_json(c_dir / "plugins" / "installed_plugins.json")
    for pname, entries in sorted((inst.get("plugins") or {}).items()):
        if not isinstance(entries, list) or not entries:
            continue
        first = entries[0] if isinstance(entries[0], dict) else {}
        ipath = Path(first.get("installPath") or "")
        version = str(first.get("version") or "")
        desc = ""
        if ipath.is_dir():
            for cand in (ipath / "plugin.json", ipath / ".claude-plugin" / "plugin.json"):
                if cand.is_file():
                    desc = str(_read_json(cand).get("description") or "")
                    break
        out.append({
            "id": f"global:claude:{pname}",
            "kind": "plugin",
            "scope": "global",
            "editable": False,
            "provider": "claude",
            "name": pname,
            "title": pname.split("@", 1)[0],
            "description": desc or f"Claude 全局插件（{pname}）",
            "path": str(ipath if ipath.exists() else (c_dir / "plugins" / "installed_plugins.json")),
            "rel_path": _rel_display(c_dir / "plugins" / "installed_plugins.json", workspace, "global"),
            "enabled": bool(enabled_map.get(pname, True)),
            "meta": {"version": version, "registry": pname, "scope": first.get("scope") or "user"},
        })

    # 3. 全局 Codex 插件（~/.codex/config.toml [plugins]）
    cx_cfg = _read_toml(_codex_dir() / "config.toml")
    cx_plugins = cx_cfg.get("plugins") if isinstance(cx_cfg.get("plugins"), dict) else {}
    for pname, pcfg in sorted(cx_plugins.items()):
        enabled = bool(pcfg.get("enabled", True)) if isinstance(pcfg, dict) else bool(pcfg)
        out.append({
            "id": f"global:codex:{pname}",
            "kind": "plugin",
            "scope": "global",
            "editable": False,
            "provider": "codex",
            "name": pname,
            "title": pname.split("@", 1)[0],
            "description": f"Codex 全局插件（{pname}）",
            "path": str(_codex_dir() / "config.toml"),
            "rel_path": _rel_display(_codex_dir() / "config.toml", workspace, "global"),
            "enabled": enabled,
            "meta": {"registry": pname},
        })

    # 4. 全局 Antigravity 插件（~/.gemini/config/plugins/*/plugin.json）
    g_plugins = _gemini_dir() / "config" / "plugins"
    if g_plugins.is_dir():
        for child in sorted(g_plugins.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            mf = child / "plugin.json"
            if mf.is_file():
                if item := _plugin_from_manifest(mf, scope="global", provider="antigravity",
                                                 workspace=workspace, fallback_name=child.name):
                    out.append(item)
    return out


def _mcp_entry(name: str, cfg: dict, *, scope: str, provider: str, source_path: Path,
               workspace: Path, editable: bool) -> dict:
    command = str(cfg.get("command") or "").strip()
    args = [str(a) for a in (cfg.get("args") or [])] if isinstance(cfg.get("args"), list) else []
    url = str(cfg.get("url") or cfg.get("serverUrl") or cfg.get("httpUrl") or "").strip()
    transport = str(cfg.get("type") or ("http" if url and not command else "stdio")).strip()
    enabled = not bool(cfg.get("disabled")) and bool(cfg.get("enabled", True))
    summary = f"{command} {' '.join(args)}".strip() if command else (url or transport)
    return {
        "id": f"{scope}:{provider}:{name}",
        "kind": "mcp",
        "scope": scope,
        "editable": editable,
        "provider": provider,
        "name": name,
        "title": name,
        "description": summary[:160],
        "path": str(source_path),
        "rel_path": _rel_display(source_path, workspace, scope),
        "enabled": enabled,
        "meta": {
            "transport": transport,
            "command": command,
            "args": args,
            "url": url,
            "env": _redact_mapping(cfg.get("env")),
            "headers": _redact_mapping(cfg.get("headers")),
        },
    }


def _discover_mcps(workspace: Path) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()

    def add_map(servers: dict | None, *, scope: str, provider: str, path: Path, editable: bool):
        if not isinstance(servers, dict):
            return
        for name, cfg in sorted(servers.items()):
            if not isinstance(cfg, dict):
                continue
            key = f"{scope}:{provider}:{name}"
            if key in seen:
                continue
            seen.add(key)
            out.append(_mcp_entry(name, cfg, scope=scope, provider=provider,
                                  source_path=path, workspace=workspace, editable=editable))

    # 1. 项目级 MCP（.mcp.json 为统一项目可编辑入口，其他项目文件也一并展示）
    proj_mcp = workspace / ".mcp.json"
    add_map(_read_json(proj_mcp).get("mcpServers"), scope="project", provider="shared", path=proj_mcp, editable=True)
    for rel, prov in ((".claude/settings.json", "claude"), (".claude/settings.local.json", "claude"),
                      (".gemini/settings.json", "antigravity")):
        p = workspace / rel
        add_map(_read_json(p).get("mcpServers"), scope="project", provider=prov, path=p, editable=False)
    proj_codex = workspace / ".codex" / "config.toml"
    add_map(_read_toml(proj_codex).get("mcp_servers"), scope="project", provider="codex", path=proj_codex, editable=False)

    # 2. 全局 MCP（严格只读）
    claude_json = Path.home() / ".claude.json"
    add_map(_read_json(claude_json).get("mcpServers"), scope="global", provider="claude", path=claude_json, editable=False)
    claude_set = _claude_dir() / "settings.json"
    add_map(_read_json(claude_set).get("mcpServers"), scope="global", provider="claude", path=claude_set, editable=False)

    codex_toml = _codex_dir() / "config.toml"
    add_map(_read_toml(codex_toml).get("mcp_servers"), scope="global", provider="codex", path=codex_toml, editable=False)

    for gp in (_gemini_dir() / "config" / "mcp_config.json",
               _gemini_dir() / "antigravity" / "mcp_config.json",
               _gemini_dir() / "settings.json"):
        add_map(_read_json(gp).get("mcpServers"), scope="global", provider="antigravity", path=gp, editable=False)
    return out


def list_extensions(workspace: Path) -> dict:
    """列出当前工作区与全局全部 Skill / Plugin / MCP，并附带项目/全局计数。"""
    skills = _discover_skills(workspace)
    plugins = _discover_plugins(workspace)
    mcps = _discover_mcps(workspace)
    all_items = [*skills, *plugins, *mcps]
    return {
        "workspace": str(workspace),
        "skills": skills,
        "plugins": plugins,
        "mcps": mcps,
        "counts": {
            "skills": len(skills),
            "plugins": len(plugins),
            "mcps": len(mcps),
            "project": sum(1 for x in all_items if x["scope"] == "project"),
            "global": sum(1 for x in all_items if x["scope"] == "global"),
        },
    }


def get_extension_detail(workspace: Path, *, kind: str, scope: str, provider: str, name: str) -> dict:
    """读取单个 Skill / Plugin / MCP 的完整详情（全局与项目均支持只读查看）。"""
    data = list_extensions(workspace)
    bucket = {"skill": data["skills"], "plugin": data["plugins"], "mcp": data["mcps"]}.get(kind)
    if bucket is None:
        raise ExtensionValidationError(f"不支持的扩展类型：{kind!r}")
    item = next((x for x in bucket if x["scope"] == scope and x["provider"] == provider and x["name"] == name), None)
    if not item:
        raise ExtensionNotFoundError(f"找不到 {kind}：{name}")
    detail = dict(item)
    p = Path(item["path"])
    if kind == "skill" and p.is_file():
        detail["content"] = p.read_text(encoding="utf-8", errors="replace")[:80_000]
    elif kind == "plugin" and p.is_file() and p.suffix == ".json":
        detail["content"] = json.dumps(item["meta"].get("manifest") or _read_json(p), ensure_ascii=False, indent=2)
    elif kind == "mcp":
        detail["content"] = json.dumps(item["meta"], ensure_ascii=False, indent=2)
    return detail


def find_skill_content(workspace: Path, name: str) -> tuple[dict, str] | None:
    """按名称查找技能（优先项目级，其次全局级），返回 (item, full_markdown) 供 `/skill` 命令调用。"""
    skills = _discover_skills(workspace)
    target = (name or "").strip().lower()
    if not target:
        return None
    ordered = sorted(skills, key=lambda x: 0 if x["scope"] == "project" else 1)
    for it in ordered:
        if it["name"].lower() == target or it["title"].lower() == target:
            try:
                return it, Path(it["path"]).read_text(encoding="utf-8", errors="replace")[:40_000]
            except OSError:
                return None
    return None


# ── 以下均为严格限制在当前项目工作区内的写入/删除操作 ──

def save_project_skill(workspace: Path, *, name: str, content: str,
                       provider: str = "shared", description: str = "",
                       scope: str = "project") -> dict:
    """在当前项目工作区创建或更新 Skill（<workspace>/.<provider>/skills/<name>/SKILL.md）。"""
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "Skill 名称")
    if provider not in PROJECT_SKILL_DIRS:
        raise ExtensionValidationError(f"不支持的 Skill 归属：{provider!r}（可选：{', '.join(PROJECT_SKILL_DIRS)}）")
    body = (content or "").strip()
    if not body:
        raise ExtensionValidationError("Skill 内容不能为空")
    if not FRONTMATTER_RE.match(body):
        desc = (description or "").strip().replace("\n", " ") or f"项目技能 {clean_name}"
        body = f"---\nname: {clean_name}\ndescription: {desc}\n---\n\n{body}\n"
    else:
        body = body + "\n"
    target = workspace / PROJECT_SKILL_DIRS[provider] / clean_name / "SKILL.md"
    resolved = _assert_within_workspace(workspace, target)
    _write_text_atomic(resolved, body)
    return get_extension_detail(workspace, kind="skill", scope="project", provider=provider, name=clean_name)


def delete_project_skill(workspace: Path, *, name: str, provider: str = "shared",
                         scope: str = "project") -> dict:
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "Skill 名称")
    if provider not in PROJECT_SKILL_DIRS:
        raise ExtensionValidationError(f"不支持的 Skill 归属：{provider!r}")
    skill_dir = workspace / PROJECT_SKILL_DIRS[provider] / clean_name
    resolved = _assert_within_workspace(workspace, skill_dir)
    if not resolved.exists():
        raise ExtensionNotFoundError(f"项目 Skill 不存在：{clean_name}")
    shutil.rmtree(resolved)
    return {"deleted": True, "kind": "skill", "name": clean_name, "provider": provider}


def save_project_plugin(workspace: Path, *, name: str, provider: str = "claude",
                        display_name: str = "", description: str = "",
                        version: str = "0.1.0", enabled: bool = True,
                        scope: str = "project") -> dict:
    """在当前项目工作区创建或更新 Plugin 清单（plugin.json）。"""
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "Plugin 名称")
    if provider not in PROJECT_PLUGIN_DIRS:
        raise ExtensionValidationError(f"不支持的 Plugin 归属：{provider!r}")
    norm_provider = "claude" if provider == "shared" else provider
    target = workspace / PROJECT_PLUGIN_DIRS[norm_provider] / clean_name / "plugin.json"
    resolved = _assert_within_workspace(workspace, target)
    existing = _read_json(resolved) if resolved.exists() else {}
    manifest = {
        **existing,
        "name": clean_name,
        "displayName": (display_name or clean_name).strip(),
        "description": (description or "").strip(),
        "version": (version or "0.1.0").strip(),
        "enabled": bool(enabled),
    }
    _write_text_atomic(resolved, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return get_extension_detail(workspace, kind="plugin", scope="project", provider=norm_provider, name=clean_name)


def delete_project_plugin(workspace: Path, *, name: str, provider: str = "claude",
                          scope: str = "project") -> dict:
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "Plugin 名称")
    if provider not in PROJECT_PLUGIN_DIRS:
        raise ExtensionValidationError(f"不支持的 Plugin 归属：{provider!r}")
    norm_provider = "claude" if provider == "shared" else provider
    pdir = workspace / PROJECT_PLUGIN_DIRS[norm_provider] / clean_name
    resolved = _assert_within_workspace(workspace, pdir)
    if not resolved.exists():
        raise ExtensionNotFoundError(f"项目 Plugin 不存在：{clean_name}")
    shutil.rmtree(resolved)
    return {"deleted": True, "kind": "plugin", "name": clean_name, "provider": norm_provider}


def save_project_mcp(workspace: Path, *, name: str, transport: str = "stdio",
                     command: str = "", args: list[str] | None = None,
                     url: str = "", env: dict[str, str] | None = None,
                     enabled: bool = True, scope: str = "project") -> dict:
    """在当前项目根目录 .mcp.json 中新增或更新项目级 MCP 服务器配置。"""
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "MCP 服务器名称")
    transport = (transport or "stdio").strip().lower()
    if transport not in ("stdio", "http", "sse"):
        raise ExtensionValidationError("MCP 传输类型仅支持 stdio / http / sse")
    cmd = (command or "").strip()
    target_url = (url or "").strip()
    if transport == "stdio" and not cmd:
        raise ExtensionValidationError("stdio 类型的 MCP 必须填写启动命令（command）")
    if transport in ("http", "sse") and not target_url:
        raise ExtensionValidationError("http/sse 类型的 MCP 必须填写服务地址（url）")
    mcp_path = workspace / ".mcp.json"
    resolved = _assert_within_workspace(workspace, mcp_path)
    doc = _read_json(resolved) if resolved.exists() else {}
    servers = doc.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    prev_entry = servers.get(clean_name) if isinstance(servers.get(clean_name), dict) else {}
    prev_env = prev_entry.get("env") if isinstance(prev_entry.get("env"), dict) else {}

    entry: dict = {"type": transport, "enabled": bool(enabled)}
    if not enabled:
        entry["disabled"] = True
    if transport == "stdio":
        entry["command"] = cmd
        clean_args = [str(a) for a in (args or []) if str(a).strip()]
        if clean_args:
            entry["args"] = clean_args
    else:
        entry["url"] = target_url

    if isinstance(env, dict) and env:
        clean_env: dict[str, str] = {}
        for k, v in env.items():
            ks = str(k).strip()
            if not ks:
                continue
            vs = str(v)
            # 保留未修改的脱敏密钥原值，避免编辑其他字段时破坏已有密钥
            if vs.startswith("••••") and ks in prev_env:
                clean_env[ks] = str(prev_env[ks])
            else:
                clean_env[ks] = vs
        if clean_env:
            entry["env"] = clean_env

    servers[clean_name] = entry
    doc["mcpServers"] = servers
    _write_text_atomic(resolved, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return get_extension_detail(workspace, kind="mcp", scope="project", provider="shared", name=clean_name)


def delete_project_mcp(workspace: Path, *, name: str, scope: str = "project") -> dict:
    _assert_project_scope(scope)
    clean_name = _validate_name(name, "MCP 服务器名称")
    mcp_path = workspace / ".mcp.json"
    resolved = _assert_within_workspace(workspace, mcp_path)
    if not resolved.exists():
        raise ExtensionNotFoundError(f"项目 MCP 不存在：{clean_name}")
    doc = _read_json(resolved)
    servers = doc.get("mcpServers")
    if not isinstance(servers, dict) or clean_name not in servers:
        raise ExtensionNotFoundError(f"项目 MCP 不存在：{clean_name}")
    del servers[clean_name]
    doc["mcpServers"] = servers
    _write_text_atomic(resolved, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return {"deleted": True, "kind": "mcp", "name": clean_name, "provider": "shared"}
