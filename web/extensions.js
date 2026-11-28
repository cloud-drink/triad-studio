// 扩展中心：通栏目录布局（本项目可编辑列表 + 全局只读双列目录）+ 右侧玻璃详情抽屉
// 严格执行项目级权限隔离：全局配置只读受保护，仅当前工作区支持新增 / 修改 / 删除
const ExtensionsUI = (() => {
  const KIND_SEGMENTS = [
    { id: "all", label: "全部" },
    { id: "skill", label: "Skills" },
    { id: "plugin", label: "Plugins" },
    { id: "mcp", label: "MCP" },
  ];
  const KIND_META = {
    skill: { label: "Skill", icon: "spark" },
    plugin: { label: "Plugin", icon: "puzzle" },
    mcp: { label: "MCP", icon: "plug" },
  };
  const SCOPE_OPTIONS = [
    { id: "all", label: "全部作用域", desc: "同时显示本项目与全局扩展" },
    { id: "project", label: "仅本项目（可编辑）", desc: "只看当前工作区内的本地配置" },
    { id: "global", label: "仅全局（只读）", desc: "只看用户全局目录受保护配置" },
  ];
  const PROVIDER_OPTIONS = [
    { id: "all", label: "全部来源" },
    { id: "shared", label: "通用 / 项目" },
    { id: "claude", label: "Claude" },
    { id: "codex", label: "Codex" },
    { id: "antigravity", label: "Antigravity" },
  ];
  const PROVIDER_LABELS = Object.fromEntries(PROVIDER_OPTIONS.map((p) => [p.id, p.label]));

  const DEFAULT_PROJECT_LIMIT = 8;
  const DEFAULT_GLOBAL_LIMIT = 14;

  let activeKind = "all"; // all | skill | plugin | mcp
  let activeScope = "all"; // all | project | global
  let activeProvider = "all"; // all | shared | claude | codex | antigravity
  let searchQuery = "";
  let showAllProject = false;
  let showAllGlobal = false;
  let lastData = null;
  let renderRev = 0;

  let activeDrawer = null; // { layer, item, close }
  let activeContainer = null;

  async function refreshBadge() {
    try {
      const data = await api("/api/extensions");
      lastData = data;
      const badge = $("#extensions-nav-badge");
      if (badge) {
        const projCount = data.counts?.project || 0;
        badge.textContent = String(projCount);
        badge.classList.toggle("hidden", projCount === 0);
      }
    } catch {
      // 忽略网络错误
    }
  }

  function closeDrawer() {
    if (!activeDrawer) return;
    const d = activeDrawer;
    activeDrawer = null;
    document.removeEventListener("keydown", d.onKey);
    d.layer.remove();
  }

  function kindGlyph(item, size = "md") {
    const meta = KIND_META[item.kind] || KIND_META.skill;
    const box = el("span", `ext-glyph ext-glyph-${size}`);
    box.dataset.kind = item.kind;
    box.dataset.provider = item.provider;
    box.appendChild(icon(meta.icon));
    return box;
  }

  function scopePill(scope, editable) {
    const span = el("span", "ext-scope-pill");
    span.dataset.scope = scope;
    if (scope === "global" || !editable) {
      span.append(icon("lock"), el("span", "", scope === "global" ? "全局 · 只读" : "项目 · 只读"));
    } else {
      span.append(icon("edit"), el("span", "", "项目 · 可编辑"));
    }
    return span;
  }

  function providerPill(provider) {
    const span = el("span", "ext-provider-pill", PROVIDER_LABELS[provider] || provider);
    span.dataset.provider = provider;
    return span;
  }

  function useSkillInChat(item) {
    closeDrawer();
    showView("chat");
    const inp = $("#input");
    if (inp) {
      inp.value = `/技能 ${item.name} `;
      inp.focus();
      if (typeof updateHint === "function") updateHint();
    }
  }

  async function deleteProjectItem(item, container) {
    const ok = await confirmDialog(`删除本项目 ${item.kind.toUpperCase()}「${item.name}」？`, [
      `路径：${item.rel_path || item.path}`,
      "仅删除当前项目工作区内的这份扩展配置，不会影响任何全局配置。",
    ], "确认删除");
    if (!ok) return;
    try {
      const ep = item.kind === "skill"
        ? `/api/extensions/skills/${encodeURIComponent(item.name)}?scope=project&provider=${encodeURIComponent(item.provider)}&${wsQuery()}`
        : item.kind === "plugin"
          ? `/api/extensions/plugins/${encodeURIComponent(item.name)}?scope=project&provider=${encodeURIComponent(item.provider)}&${wsQuery()}`
          : `/api/extensions/mcps/${encodeURIComponent(item.name)}?scope=project&${wsQuery()}`;
      await api(ep, { method: "DELETE" });
      showToast(`已删除项目 ${item.kind}「${item.name}」`, "success");
      if (activeDrawer?.item?.id === item.id) closeDrawer();
      refreshBadge();
      if (typeof loadDynamicCommands === "function") loadDynamicCommands();
      if (container) renderView(container).catch(() => {});
    } catch (err) {
      showToast("删除失败：" + err.message, "error");
    }
  }

  async function openSkillEditor(existing = null, container = activeContainer) {
    const isEdit = Boolean(existing);
    const nameInput = el("input", "confirm-name");
    nameInput.value = existing?.name || "";
    nameInput.placeholder = "例如：code-audit（仅字母数字和 - _ .）";
    nameInput.disabled = isEdit;
    if (!isEdit) nameInput.autofocus = true;

    const providerSel = el("select");
    [["shared", "通用（.agents/skills/）"], ["claude", "Claude（.claude/skills/）"],
     ["codex", "Codex（.codex/skills/）"], ["antigravity", "Antigravity（.gemini/skills/）"]].forEach(([v, t]) => {
      const o = el("option", "", t);
      o.value = v;
      providerSel.appendChild(o);
    });
    providerSel.value = existing?.provider || "shared";
    providerSel.disabled = isEdit;

    const descInput = el("input", "confirm-name");
    descInput.value = existing?.description || "";
    descInput.placeholder = "一句话描述这个技能的用途与触发场景";

    const contentArea = el("textarea", "confirm-textarea ext-editor-area");
    contentArea.value = existing?.content || "# 技能说明\n\n请在这里编写该项目的规范、检查清单或工作流步骤。\n";
    if (isEdit) contentArea.autofocus = true;

    const ok = await confirmDialog(isEdit ? `编辑项目 Skill「${existing.name}」` : "新建项目 Skill", [], "保存", {
      primary: true,
      wide: true,
      setup(dialog, submit) {
        const body = dialog.querySelector(".confirm-body");
        body.replaceChildren();
        const form = el("div", "coding-modal-form");
        const note = el("div", "ext-guard-banner");
        note.append(icon("shield"), el("span", "", "写入位置严格限定在当前项目工作区目录内，不会影响任何全局 Skill。"));

        const grid = el("div", "ext-form-grid");
        const lName = el("label", "form-label", "技能名称（文件夹名）");
        lName.appendChild(nameInput);
        const lProv = el("label", "form-label", "存放目录");
        const provWrap = el("div", "setting-select");
        provWrap.append(providerSel, icon("chevron", "icon chevron"));
        lProv.appendChild(provWrap);
        grid.append(lName, lProv);

        const lDesc = el("label", "form-label", "简短描述（未写 frontmatter 时自动写入）");
        lDesc.appendChild(descInput);
        const lBody = el("label", "form-label", "SKILL.md 正文（支持 Markdown 与 YAML Frontmatter）");
        lBody.appendChild(contentArea);

        const sync = () => {
          submit.disabled = !nameInput.value.trim() || !contentArea.value.trim();
        };
        nameInput.oninput = contentArea.oninput = sync;
        form.append(note, grid, lDesc, lBody);
        body.appendChild(form);
        sync();
      },
    });
    if (!ok) return;
    try {
      const saved = await api(`/api/extensions/skills/${encodeURIComponent(nameInput.value.trim())}`, {
        method: "PUT",
        body: {
          scope: "project",
          provider: providerSel.value,
          description: descInput.value.trim(),
          content: contentArea.value,
          workspace,
        },
      });
      showToast(`已保存项目 Skill「${saved.name}」`, "success");
      refreshBadge();
      if (typeof loadDynamicCommands === "function") loadDynamicCommands();
      if (container) await renderView(container).catch(() => {});
      if (activeDrawer?.item?.id === saved.id) openDrawer(saved, container);
    } catch (err) {
      showToast("保存失败：" + err.message, "error");
    }
  }

  async function openPluginEditor(existing = null, container = activeContainer) {
    const isEdit = Boolean(existing);
    const nameInput = el("input", "confirm-name");
    nameInput.value = existing?.name || "";
    nameInput.placeholder = "例如：my-project-tools";
    nameInput.disabled = isEdit;
    if (!isEdit) nameInput.autofocus = true;

    const providerSel = el("select");
    [["claude", "Claude（.claude/plugins/）"], ["antigravity", "Antigravity（.gemini/plugins/）"],
     ["codex", "Codex（.codex/plugins/）"]].forEach(([v, t]) => {
      const o = el("option", "", t);
      o.value = v;
      providerSel.appendChild(o);
    });
    providerSel.value = existing?.provider && existing.provider !== "shared" ? existing.provider : "claude";
    providerSel.disabled = isEdit;

    const titleInput = el("input", "confirm-name");
    titleInput.value = existing?.title || "";
    titleInput.placeholder = "插件展示名";

    const versionInput = el("input", "confirm-name");
    versionInput.value = existing?.meta?.version || "0.1.0";
    versionInput.placeholder = "0.1.0";

    const descInput = el("textarea", "confirm-textarea");
    descInput.value = existing?.description || "";
    descInput.placeholder = "描述该本地项目插件提供的能力与适用场景…";
    if (isEdit) descInput.autofocus = true;

    const enabledCb = el("input");
    enabledCb.type = "checkbox";
    enabledCb.checked = existing ? Boolean(existing.enabled) : true;

    const ok = await confirmDialog(isEdit ? `编辑项目 Plugin「${existing.name}」` : "新建项目 Plugin", [], "保存", {
      primary: true,
      wide: true,
      setup(dialog, submit) {
        const body = dialog.querySelector(".confirm-body");
        body.replaceChildren();
        const form = el("div", "coding-modal-form");
        const note = el("div", "ext-guard-banner");
        note.append(icon("shield"), el("span", "", "仅在当前项目目录内生成或更新 plugin.json，全局插件目录保持只读隔离。"));

        const grid1 = el("div", "ext-form-grid");
        const lName = el("label", "form-label", "插件 ID"); lName.appendChild(nameInput);
        const lProv = el("label", "form-label", "存放目录");
        const provWrap = el("div", "setting-select");
        provWrap.append(providerSel, icon("chevron", "icon chevron"));
        lProv.appendChild(provWrap);
        grid1.append(lName, lProv);

        const grid2 = el("div", "ext-form-grid");
        const lTitle = el("label", "form-label", "展示名称"); lTitle.appendChild(titleInput);
        const lVer = el("label", "form-label", "版本号"); lVer.appendChild(versionInput);
        grid2.append(lTitle, lVer);

        const lDesc = el("label", "form-label", "插件说明"); lDesc.appendChild(descInput);
        const toggle = el("label", "parallel-check");
        toggle.append(enabledCb, el("span", "", "启用该插件"));

        const sync = () => { submit.disabled = !nameInput.value.trim(); };
        nameInput.oninput = sync;
        form.append(note, grid1, grid2, lDesc, toggle);
        body.appendChild(form);
        sync();
      },
    });
    if (!ok) return;
    try {
      const saved = await api(`/api/extensions/plugins/${encodeURIComponent(nameInput.value.trim())}`, {
        method: "PUT",
        body: {
          scope: "project",
          provider: providerSel.value,
          displayName: titleInput.value.trim() || nameInput.value.trim(),
          version: versionInput.value.trim() || "0.1.0",
          description: descInput.value.trim(),
          enabled: enabledCb.checked,
          workspace,
        },
      });
      showToast(`已保存项目 Plugin「${saved.name}」`, "success");
      refreshBadge();
      if (container) await renderView(container).catch(() => {});
      if (activeDrawer?.item?.id === saved.id) openDrawer(saved, container);
    } catch (err) {
      showToast("保存失败：" + err.message, "error");
    }
  }

  async function openMcpEditor(existing = null, container = activeContainer) {
    const isEdit = Boolean(existing);
    const meta = existing?.meta || {};
    const nameInput = el("input", "confirm-name");
    nameInput.value = existing?.name || "";
    nameInput.placeholder = "例如：project-docs";
    nameInput.disabled = isEdit;
    if (!isEdit) nameInput.autofocus = true;

    const transportSel = el("select");
    [["stdio", "stdio（本地子进程命令）"], ["http", "http（远程 Streamable HTTP）"], ["sse", "sse（SSE 服务）"]].forEach(([v, t]) => {
      const o = el("option", "", t);
      o.value = v;
      transportSel.appendChild(o);
    });
    transportSel.value = ["stdio", "http", "sse"].includes(meta.transport) ? meta.transport : "stdio";

    const cmdInput = el("input", "confirm-name");
    cmdInput.value = meta.command || "";
    cmdInput.placeholder = "例如：npx 或 python";

    const argsInput = el("input", "confirm-name");
    argsInput.value = (meta.args || []).join(" ");
    argsInput.placeholder = "参数（空格分隔，如 -y @modelcontextprotocol/server-filesystem .）";

    const urlInput = el("input", "confirm-name");
    urlInput.value = meta.url || "";
    urlInput.placeholder = "https://example.com/mcp";

    const envArea = el("textarea", "confirm-textarea");
    envArea.value = Object.entries(meta.env || {}).map(([k, v]) => `${k}=${v}`).join("\n");
    envArea.placeholder = "可选环境变量，每行一条 KEY=VALUE（敏感值在列表展示时会自动脱敏）";

    const enabledCb = el("input");
    enabledCb.type = "checkbox";
    enabledCb.checked = existing ? Boolean(existing.enabled) : true;

    const ok = await confirmDialog(isEdit ? `编辑项目 MCP「${existing.name}」` : "新增项目 MCP 服务器", [], "保存", {
      primary: true,
      wide: true,
      setup(dialog, submit) {
        const body = dialog.querySelector(".confirm-body");
        body.replaceChildren();
        const form = el("div", "coding-modal-form");
        const note = el("div", "ext-guard-banner");
        note.append(icon("shield"), el("span", "", "写入当前工作区根目录 .mcp.json；绝不修改全局 ~/.claude.json、~/.codex 或 ~/.gemini 配置。"));

        const grid = el("div", "ext-form-grid");
        const lName = el("label", "form-label", "服务器名称"); lName.appendChild(nameInput);
        const lTrans = el("label", "form-label", "传输方式");
        const tWrap = el("div", "setting-select");
        tWrap.append(transportSel, icon("chevron", "icon chevron"));
        lTrans.appendChild(tWrap);
        grid.append(lName, lTrans);

        const stdioWrap = el("div", "coding-modal-form");
        const lCmd = el("label", "form-label", "启动命令（command）"); lCmd.appendChild(cmdInput);
        const lArgs = el("label", "form-label", "命令参数（args）"); lArgs.appendChild(argsInput);
        stdioWrap.append(lCmd, lArgs);

        const urlWrap = el("label", "form-label", "服务地址（url）");
        urlWrap.appendChild(urlInput);

        const lEnv = el("label", "form-label", "环境变量（可选，每行 KEY=VALUE）");
        lEnv.appendChild(envArea);
        const toggle = el("label", "parallel-check");
        toggle.append(enabledCb, el("span", "", "启用该 MCP 服务器"));

        const sync = () => {
          const isStdio = transportSel.value === "stdio";
          stdioWrap.classList.toggle("hidden", !isStdio);
          urlWrap.classList.toggle("hidden", isStdio);
          const hasTarget = isStdio ? Boolean(cmdInput.value.trim()) : Boolean(urlInput.value.trim());
          submit.disabled = !nameInput.value.trim() || !hasTarget;
        };
        transportSel.onchange = nameInput.oninput = cmdInput.oninput = urlInput.oninput = sync;
        form.append(note, grid, stdioWrap, urlWrap, lEnv, toggle);
        body.appendChild(form);
        sync();
      },
    });
    if (!ok) return;

    const env = {};
    envArea.value.split("\n").forEach((ln) => {
      const trimmed = ln.trim();
      if (!trimmed || trimmed.startsWith("#") || !trimmed.includes("=")) return;
      const idx = trimmed.indexOf("=");
      const k = trimmed.slice(0, idx).trim();
      const v = trimmed.slice(idx + 1).trim();
      if (k) env[k] = v;
    });
    const args = argsInput.value.trim() ? argsInput.value.trim().split(/\s+/) : [];
    try {
      const saved = await api(`/api/extensions/mcps/${encodeURIComponent(nameInput.value.trim())}`, {
        method: "PUT",
        body: {
          scope: "project",
          transport: transportSel.value,
          command: cmdInput.value.trim(),
          args,
          url: urlInput.value.trim(),
          env,
          enabled: enabledCb.checked,
          workspace,
        },
      });
      showToast(`已保存项目 MCP「${saved.name}」到 .mcp.json`, "success");
      refreshBadge();
      if (container) await renderView(container).catch(() => {});
      if (activeDrawer?.item?.id === saved.id) openDrawer(saved, container);
    } catch (err) {
      showToast("保存失败：" + err.message, "error");
    }
  }

  function openEditFor(item, container) {
    if (item.kind === "skill") openSkillEditor(item, container);
    else if (item.kind === "plugin") openPluginEditor(item, container);
    else openMcpEditor(item, container);
  }

  async function openDrawer(item, container = activeContainer) {
    closeDrawer();
    const layer = el("div", "ext-drawer-layer");
    const backdrop = el("div", "ext-drawer-backdrop");
    const drawer = el("aside", "ext-drawer");
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "true");
    drawer.setAttribute("aria-label", `${item.title || item.name} 扩展详情`);

    const head = el("div", "ext-drawer-head");
    const ident = el("div", "ext-drawer-ident");
    ident.append(kindGlyph(item, "lg"));
    const titleCol = el("div", "ext-drawer-title-col");
    titleCol.append(el("h2", "ext-drawer-title", item.title || item.name));
    const badges = el("div", "ext-drawer-badges");
    badges.append(scopePill(item.scope, item.editable), providerPill(item.provider));
    if (item.meta?.version) badges.appendChild(el("span", "ext-meta-tag", `v${item.meta.version}`));
    if (item.enabled === false) badges.appendChild(el("span", "ext-meta-tag is-muted", "已禁用"));
    titleCol.appendChild(badges);
    ident.appendChild(titleCol);

    const closeBtn = el("button", "icon-button ext-drawer-close");
    closeBtn.type = "button";
    closeBtn.title = "关闭详情";
    closeBtn.setAttribute("aria-label", "关闭详情");
    closeBtn.appendChild(icon("close"));
    closeBtn.onclick = closeDrawer;
    head.append(ident, closeBtn);

    const body = el("div", "ext-drawer-body");
    body.appendChild(el("p", "muted", "正在读取完整配置…"));

    drawer.append(head, body);
    layer.append(backdrop, drawer);
    (container || document.body).appendChild(layer);

    backdrop.onclick = closeDrawer;
    const onKey = (e) => {
      if (e.key === "Escape" && !$("#confirm-dialog")?.open && !$("#studio-dropdown")) {
        e.preventDefault();
        closeDrawer();
      }
    };
    document.addEventListener("keydown", onKey);
    const drawerState = { layer, item, onKey, close: closeDrawer };
    activeDrawer = drawerState;

    try {
      const q = `kind=${encodeURIComponent(item.kind)}&scope=${encodeURIComponent(item.scope)}`
        + `&provider=${encodeURIComponent(item.provider)}&name=${encodeURIComponent(item.name)}`;
      const detail = await api(`/api/extensions/detail?${q}`);
      if (activeDrawer !== drawerState) return;
      drawerState.item = detail;
      renderDrawerBody(body, detail, container);
    } catch (err) {
      if (activeDrawer !== drawerState) return;
      body.replaceChildren(el("p", "error", "读取详情失败：" + err.message));
    }
  }

  function renderDrawerBody(body, item, container) {
    body.replaceChildren();

    // 操作条
    const bar = el("div", "ext-drawer-actions");
    if (item.kind === "skill") {
      const useBtn = el("button");
      useBtn.type = "button";
      useBtn.append(icon("spark"), el("span", "", "在讨论室调用"));
      useBtn.onclick = () => useSkillInChat(item);
      bar.appendChild(useBtn);
    }
    if (item.scope === "project" && item.editable) {
      const editBtn = el("button", "primary");
      editBtn.type = "button";
      editBtn.append(icon("edit"), el("span", "", "编辑"));
      editBtn.onclick = () => openEditFor(item, container);
      const delBtn = el("button", "danger");
      delBtn.type = "button";
      delBtn.append(icon("trash"), el("span", "", "删除"));
      delBtn.onclick = () => deleteProjectItem(item, container);
      bar.append(editBtn, delBtn);
    } else {
      const locked = el("span", "ext-locked-note");
      locked.append(icon("lock"), el("span", "", item.scope === "global" ? "全局只读受保护" : "只读来源"));
      bar.appendChild(locked);
    }
    body.appendChild(bar);

    // 路径与说明
    const metaCard = el("div", "ext-drawer-meta");
    metaCard.appendChild(el("div", "coding-branch-code ext-path-line", item.rel_path || item.path));
    if (item.description) metaCard.appendChild(el("p", "ext-drawer-desc", item.description));
    body.appendChild(metaCard);

    // MCP 结构化连接信息
    if (item.kind === "mcp" && item.meta) {
      const kv = el("div", "ext-mcp-grid");
      const addKv = (k, v) => {
        if (!v) return;
        const cell = el("div", "ext-kv");
        cell.append(el("span", "ext-kv-k", k), el("code", "ext-kv-v", v));
        kv.appendChild(cell);
      };
      addKv("传输类型", item.meta.transport || "stdio");
      if (item.meta.command) addKv("启动命令", `${item.meta.command} ${(item.meta.args || []).join(" ")}`.trim());
      if (item.meta.url) addKv("服务地址", item.meta.url);
      if (kv.childNodes.length) body.appendChild(kv);

      const envPairs = Object.entries(item.meta.env || {});
      if (envPairs.length) {
        const envBox = el("div", "ext-kv");
        envBox.appendChild(el("span", "ext-kv-k", "环境变量（敏感值已脱敏）"));
        const chips = el("div", "ext-env-chips");
        envPairs.forEach(([k, v]) => {
          chips.appendChild(el("code", "ext-env-chip", `${k}=${v}`));
        });
        envBox.appendChild(chips);
        body.appendChild(envBox);
      }
    }

    // 源码 / JSON 预览
    if (item.content) {
      const box = el("div", "diff-box ext-drawer-code");
      const tb = el("div", "diff-toolbar");
      tb.append(
        el("span", "", item.kind === "skill" ? "SKILL.md 原文" : "配置内容（敏感凭据已脱敏）"),
        copyButton(item.content, "复制", "复制配置内容"),
      );
      const pre = el("pre", "diff-viewer ext-code-preview", item.content);
      box.append(tb, pre);
      body.appendChild(box);
    } else {
      body.appendChild(el("p", "muted", "该扩展无额外文本内容。"));
    }
  }

  function openFilterMenu(anchor, redraw) {
    const dd = Dropdown.open(anchor, "ext-filter-menu");
    if (!dd) return;
    dd.body.appendChild(el("div", "dropdown-label", "作用域"));
    const scopeList = el("div", "dropdown-options");
    SCOPE_OPTIONS.forEach((opt) => {
      scopeList.appendChild(Dropdown.item(opt.label, () => {
        activeScope = opt.id;
        dd.close();
        redraw();
      }, { selected: activeScope === opt.id, detail: opt.desc }));
    });
    dd.body.appendChild(scopeList);

    dd.body.appendChild(el("div", "dropdown-label", "AI 来源"));
    const provList = el("div", "dropdown-options");
    PROVIDER_OPTIONS.forEach((opt) => {
      provList.appendChild(Dropdown.item(opt.label, () => {
        activeProvider = opt.id;
        dd.close();
        redraw();
      }, { selected: activeProvider === opt.id }));
    });
    dd.body.appendChild(provList);

    if (activeScope !== "all" || activeProvider !== "all") {
      const foot = el("div", "ext-menu-foot");
      const reset = el("button", "ext-link-btn", "重置筛选");
      reset.type = "button";
      reset.onclick = () => {
        activeScope = "all";
        activeProvider = "all";
        dd.close();
        redraw();
      };
      foot.appendChild(reset);
      dd.body.appendChild(foot);
    }
    dd.reposition();
  }

  function openAddMenu(anchor, container) {
    const dd = Dropdown.open(anchor, "ext-add-menu");
    if (!dd) return;
    dd.body.appendChild(el("div", "dropdown-label", "新建当前项目扩展（仅限本工作区）"));
    const list = el("div", "dropdown-options");
    list.appendChild(Dropdown.item("新建项目 Skill", () => {
      dd.close();
      openSkillEditor(null, container);
    }, { leading: icon("spark"), detail: "写入 .agents/skills/ 或各 AI 项目技能目录" }));
    list.appendChild(Dropdown.item("新建项目 Plugin", () => {
      dd.close();
      openPluginEditor(null, container);
    }, { leading: icon("puzzle"), detail: "写入当前项目 plugin.json 清单" }));
    list.appendChild(Dropdown.item("新增项目 MCP", () => {
      dd.close();
      openMcpEditor(null, container);
    }, { leading: icon("plug"), detail: "写入当前工作区根目录 .mcp.json" }));
    dd.body.appendChild(list);

    const foot = el("div", "ext-menu-foot");
    const refreshBtn = el("button", "ext-link-btn");
    refreshBtn.type = "button";
    refreshBtn.append(icon("restore"), el("span", "", "刷新扩展目录"));
    refreshBtn.onclick = () => {
      dd.close();
      renderView(container).catch(() => {});
    };
    foot.appendChild(refreshBtn);
    dd.body.appendChild(foot);
    dd.reposition();
  }

  function openRowMenu(anchor, item, container) {
    const dd = Dropdown.open(anchor, "ext-row-menu");
    if (!dd) return;
    const list = el("div", "dropdown-options");
    list.appendChild(Dropdown.item("查看详情", () => {
      dd.close();
      openDrawer(item, container);
    }, { leading: icon("file") }));
    if (item.kind === "skill") {
      list.appendChild(Dropdown.item("在讨论室调用 (/技能)", () => {
        dd.close();
        useSkillInChat(item);
      }, { leading: icon("spark") }));
    }
    if (item.scope === "project" && item.editable) {
      list.appendChild(Dropdown.item("编辑配置", async () => {
        dd.close();
        try {
          const q = `kind=${encodeURIComponent(item.kind)}&scope=${encodeURIComponent(item.scope)}`
            + `&provider=${encodeURIComponent(item.provider)}&name=${encodeURIComponent(item.name)}`;
          const detail = await api(`/api/extensions/detail?${q}`);
          openEditFor(detail, container);
        } catch {
          openEditFor(item, container);
        }
      }, { leading: icon("edit") }));
      list.appendChild(Dropdown.item("删除项目扩展", () => {
        dd.close();
        deleteProjectItem(item, container);
      }, { leading: icon("trash"), cls: "is-danger" }));
    }
    dd.body.appendChild(list);
    dd.reposition();
  }

  async function renderView(container) {
    activeContainer = container;
    const rev = ++renderRev;
    const tok = viewTok;
    closeDrawer();
    const data = await api("/api/extensions");
    if (tok !== viewTok || rev !== renderRev) return;
    lastData = data;

    const allItems = [...(data.skills || []), ...(data.plugins || []), ...(data.mcps || [])];

    const shell = el("div", "ext-shell");

    // ── 顶部统一命令栏（参考 Claude Plugins 极简精致排版）──
    const cmdBar = el("div", "ext-command-bar");

    const searchBox = el("div", "ext-search-box");
    searchBox.appendChild(icon("search", "icon ext-search-ico"));
    const searchInput = el("input", "ext-search-input");
    searchInput.type = "text";
    searchInput.autocomplete = "off";
    searchInput.placeholder = "搜索 Skill、Plugin、MCP、来源或路径…";
    searchInput.setAttribute("aria-label", "搜索扩展");
    searchInput.value = searchQuery;
    const clearBtn = el("button", "ext-search-clear" + (searchQuery ? "" : " hidden"));
    clearBtn.type = "button";
    clearBtn.title = "清空搜索";
    clearBtn.setAttribute("aria-label", "清空搜索");
    clearBtn.appendChild(icon("close"));
    clearBtn.onclick = () => {
      searchQuery = "";
      searchInput.value = "";
      clearBtn.classList.add("hidden");
      drawDirectory();
      searchInput.focus();
    };
    searchInput.oninput = () => {
      searchQuery = searchInput.value;
      clearBtn.classList.toggle("hidden", !searchQuery);
      drawDirectory();
    };
    searchBox.append(searchInput, clearBtn);

    const controls = el("div", "ext-command-controls");

    const seg = el("div", "ext-seg");
    seg.setAttribute("role", "tablist");
    seg.setAttribute("aria-label", "扩展类型");
    const segButtons = new Map();
    KIND_SEGMENTS.forEach((tab) => {
      const b = el("button", "ext-seg-btn" + (activeKind === tab.id ? " active" : ""), tab.label);
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(activeKind === tab.id));
      b.onclick = () => {
        activeKind = tab.id;
        showAllGlobal = false;
        segButtons.forEach((btn, id) => {
          const on = id === activeKind;
          btn.classList.toggle("active", on);
          btn.setAttribute("aria-selected", String(on));
        });
        drawDirectory();
      };
      segButtons.set(tab.id, b);
      seg.appendChild(b);
    });

    const filterBtn = el("button", "icon-button ext-filter-btn");
    filterBtn.type = "button";
    filterBtn.title = "按作用域或 AI 来源筛选";
    filterBtn.setAttribute("aria-label", "筛选扩展");
    filterBtn.setAttribute("aria-expanded", "false");
    filterBtn.append(icon("sliders"), el("span", "ext-filter-dot hidden"));
    filterBtn.onclick = () => openFilterMenu(filterBtn, () => {
      syncFilterState();
      drawDirectory();
    });

    const addBtn = el("button", "primary ext-add-btn");
    addBtn.type = "button";
    addBtn.setAttribute("aria-expanded", "false");
    addBtn.append(el("span", "", "新建"), icon("chevron", "icon chevron"));
    addBtn.onclick = () => openAddMenu(addBtn, container);

    controls.append(seg, filterBtn, addBtn);
    cmdBar.append(searchBox, controls);

    const activeChips = el("div", "ext-active-chips hidden");
    const directory = el("div", "ext-directory");

    shell.append(cmdBar, activeChips, directory);
    container.replaceChildren(shell);

    function syncFilterState() {
      const hasFilter = activeScope !== "all" || activeProvider !== "all";
      filterBtn.classList.toggle("is-active", hasFilter);
      filterBtn.querySelector(".ext-filter-dot")?.classList.toggle("hidden", !hasFilter);

      activeChips.replaceChildren();
      if (activeScope !== "all") {
        const label = SCOPE_OPTIONS.find((s) => s.id === activeScope)?.label || activeScope;
        const chip = el("button", "ext-filter-chip");
        chip.type = "button";
        chip.append(el("span", "", `作用域：${label}`), icon("close"));
        chip.onclick = () => { activeScope = "all"; syncFilterState(); drawDirectory(); };
        activeChips.appendChild(chip);
      }
      if (activeProvider !== "all") {
        const chip = el("button", "ext-filter-chip");
        chip.type = "button";
        chip.append(el("span", "", `来源：${PROVIDER_LABELS[activeProvider] || activeProvider}`), icon("close"));
        chip.onclick = () => { activeProvider = "all"; syncFilterState(); drawDirectory(); };
        activeChips.appendChild(chip);
      }
      activeChips.classList.toggle("hidden", !activeChips.childNodes.length);
    }

    function matchesFilter(it) {
      if (activeKind !== "all" && it.kind !== activeKind) return false;
      if (activeProvider !== "all" && it.provider !== activeProvider) return false;
      const q = searchQuery.trim().toLowerCase();
      if (q && !(`${it.name} ${it.title} ${it.description} ${it.rel_path} ${it.provider} ${it.kind}`).toLowerCase().includes(q)) {
        return false;
      }
      return true;
    }

    function buildProjectRow(it) {
      const row = el("div", "ext-row");
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      row.onclick = (e) => {
        if (e.target.closest("button")) return;
        openDrawer(it, container);
      };
      row.onkeydown = (e) => {
        if ((e.key === "Enter" || e.key === " ") && e.target === row) {
          e.preventDefault();
          openDrawer(it, container);
        }
      };

      const main = el("div", "ext-row-main");
      const topLine = el("div", "ext-row-top");
      topLine.append(el("span", "ext-row-title", it.title || it.name));
      topLine.append(el("span", "ext-meta-tag is-project", "本项目"));
      topLine.append(el("span", "ext-meta-tag", KIND_META[it.kind]?.label || it.kind));
      if (it.meta?.version) topLine.append(el("span", "ext-meta-tag", `v${it.meta.version}`));
      if (it.enabled === false) topLine.append(el("span", "ext-meta-tag is-muted", "已禁用"));

      const subLine = el("div", "ext-row-sub");
      const parts = [it.description || it.rel_path, PROVIDER_LABELS[it.provider] || it.provider];
      if (it.description && it.rel_path) parts.push(it.rel_path);
      subLine.textContent = parts.filter(Boolean).join(" · ");

      main.append(topLine, subLine);

      const moreBtn = el("button", "icon-button ext-more-btn");
      moreBtn.type = "button";
      moreBtn.title = "更多操作";
      moreBtn.setAttribute("aria-label", `${it.title || it.name} 操作菜单`);
      moreBtn.setAttribute("aria-expanded", "false");
      moreBtn.appendChild(icon("more"));
      moreBtn.onclick = (e) => {
        e.stopPropagation();
        openRowMenu(moreBtn, it, container);
      };

      row.append(kindGlyph(it, "md"), main, moreBtn);
      return row;
    }

    function buildGlobalTile(it) {
      const tile = el("button", "ext-tile");
      tile.type = "button";
      tile.onclick = () => openDrawer(it, container);

      const body = el("div", "ext-tile-body");
      const head = el("div", "ext-tile-head");
      head.append(el("span", "ext-tile-title", it.title || it.name));
      const lockIco = icon("lock", "icon ext-tile-lock");
      lockIco.setAttribute("aria-label", "全局只读");
      head.appendChild(lockIco);

      const desc = el("div", "ext-tile-desc", it.description || it.rel_path);
      const foot = el("div", "ext-tile-foot");
      foot.append(
        el("span", "", KIND_META[it.kind]?.label || it.kind),
        el("span", "ext-dot", "·"),
        el("span", `ext-prov-text prov-${it.provider}`, PROVIDER_LABELS[it.provider] || it.provider),
      );
      if (it.meta?.version) {
        foot.append(el("span", "ext-dot", "·"), el("span", "", `v${it.meta.version}`));
      }

      body.append(head, desc, foot);
      tile.append(kindGlyph(it, "lg"), body);
      return tile;
    }

    function drawDirectory() {
      directory.replaceChildren();
      const filtered = allItems.filter(matchesFilter);
      const projectItems = filtered.filter((x) => x.scope === "project");
      const globalItems = filtered.filter((x) => x.scope === "global");
      const isSearching = Boolean(searchQuery.trim());

      // ── Section 1: 本项目扩展（单列细分割线列表，支持编辑/删除）──
      if (activeScope !== "global") {
        const sec = el("section", "ext-section");
        const head = el("div", "ext-section-head");
        const left = el("div", "ext-section-title-group");
        left.append(
          el("h2", "ext-section-title", "本项目扩展"),
          el("span", "ext-section-count", String(projectItems.length)),
        );
        const guardTag = el("span", "ext-guard-inline");
        guardTag.append(icon("shield"), el("span", "", "仅本项目可编辑 · 全局目录只读隔离"));
        left.appendChild(guardTag);
        head.appendChild(left);

        if (projectItems.length > DEFAULT_PROJECT_LIMIT && !isSearching) {
          const toggle = el("button", "ext-show-all");
          toggle.type = "button";
          toggle.append(el("span", "", showAllProject ? "收起" : `显示全部 (${projectItems.length})`), icon("arrow-right"));
          toggle.onclick = () => { showAllProject = !showAllProject; drawDirectory(); };
          head.appendChild(toggle);
        }
        sec.appendChild(head);

        if (!projectItems.length) {
          const empty = el("div", "ext-empty-card");
          const msg = el("div", "ext-empty-copy");
          msg.append(
            el("strong", "", isSearching ? "本项目内没有匹配的扩展" : "当前项目尚未配置专属扩展"),
            el("span", "muted", isSearching ? "试试清空关键词或切换分类查看全局只读扩展。" : "新建的 Skill、Plugin 和 MCP 将仅保存在当前工作区内。"),
          );
          const quick = el("div", "ext-empty-actions");
          if (!isSearching) {
            const b1 = el("button", "", "+ 新建 Skill"); b1.type = "button"; b1.onclick = () => openSkillEditor(null, container);
            const b2 = el("button", "", "+ 新增 MCP"); b2.type = "button"; b2.onclick = () => openMcpEditor(null, container);
            quick.append(b1, b2);
          }
          empty.append(msg, quick);
          sec.appendChild(empty);
        } else {
          const list = el("div", "ext-project-list");
          const visible = (showAllProject || isSearching) ? projectItems : projectItems.slice(0, DEFAULT_PROJECT_LIMIT);
          visible.forEach((it) => list.appendChild(buildProjectRow(it)));
          sec.appendChild(list);
        }
        directory.appendChild(sec);
      }

      // ── Section 2: 全局只读扩展（双列目录网格，受保护只读）──
      if (activeScope !== "project") {
        const sec = el("section", "ext-section");
        const head = el("div", "ext-section-head");
        const left = el("div", "ext-section-title-group");
        left.append(
          el("h2", "ext-section-title", "全局只读扩展"),
          el("span", "ext-section-count", String(globalItems.length)),
        );
        const lockNote = el("span", "ext-section-note");
        lockNote.append(icon("lock"), el("span", "", "只读受保护 · 点击查看详情"));
        left.appendChild(lockNote);
        head.appendChild(left);

        if (globalItems.length > DEFAULT_GLOBAL_LIMIT && !isSearching) {
          const toggle = el("button", "ext-show-all");
          toggle.type = "button";
          toggle.append(
            el("span", "", showAllGlobal ? "收起" : `显示全部 (${globalItems.length})`),
            icon("arrow-right"),
          );
          toggle.onclick = () => { showAllGlobal = !showAllGlobal; drawDirectory(); };
          head.appendChild(toggle);
        }
        sec.appendChild(head);

        if (!globalItems.length) {
          const empty = el("div", "ext-empty-card");
          empty.appendChild(el("span", "muted", "没有符合当前筛选条件的全局扩展。"));
          sec.appendChild(empty);
        } else {
          const grid = el("div", "ext-global-grid");
          const visible = (showAllGlobal || isSearching) ? globalItems : globalItems.slice(0, DEFAULT_GLOBAL_LIMIT);
          visible.forEach((it) => grid.appendChild(buildGlobalTile(it)));
          sec.appendChild(grid);

          if (!showAllGlobal && !isSearching && globalItems.length > DEFAULT_GLOBAL_LIMIT) {
            const moreRow = el("div", "ext-more-footer");
            const moreBtn = el("button", "ext-more-pill");
            moreBtn.type = "button";
            moreBtn.append(el("span", "", `展开其余 ${globalItems.length - DEFAULT_GLOBAL_LIMIT} 项全局扩展`), icon("arrow-right"));
            moreBtn.onclick = () => { showAllGlobal = true; drawDirectory(); };
            moreRow.appendChild(moreBtn);
            sec.appendChild(moreRow);
          }
        }
        directory.appendChild(sec);
      }
    }

    syncFilterState();
    drawDirectory();
  }

  return { renderView, refreshBadge, closeDrawer };
})();
