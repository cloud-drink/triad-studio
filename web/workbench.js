// 工作台升级模块：右侧 3 Tab（状态 / 改动 / 文件直达与编辑）、跨端 MCP 消息飞递卡片、左侧外部桌面会话与三家配额条
const WorkbenchUI = (() => {
  const FLIGHT_STATUS = {
    queued: { label: "排队中", tone: "warm" },
    processing: { label: "处理中", tone: "active" },
    delivered: { label: "已送达", tone: "ok" },
    replied: { label: "已回复", tone: "ok" },
    failed: { label: "未送达", tone: "danger" },
  };

  let busWs = null;
  let busFlights = [];
  let desktopPeers = [];
  let activeFileDrawer = null;
  let currentFileDir = "";
  let quotaTimer = null;

  function fmtReset(ts) {
    if (!ts) return "";
    const sec = Number(ts) > 1e12 ? Math.floor(Number(ts) / 1000) : Math.floor(Number(ts));
    const diff = sec - Math.floor(Date.now() / 1000);
    if (diff <= 0) return "即将重置";
    const h = Math.floor(diff / 3600);
    const m = Math.floor((diff % 3600) / 60);
    if (h >= 24) return `${Math.floor(h / 24)}天${h % 24}h后重置`;
    if (h > 0) return `${h}h${m}m后重置`;
    return `${Math.max(1, m)}m后重置`;
  }

  function fmtCompactTokens(n) {
    const v = Number(n || 0);
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
    if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
    return String(v);
  }

  // ---- 右侧栏 3 Tab（状态 / 改动 / 文件）----
  function switchInspectorTab(tab) {
    const stack = $("#participants-content");
    if (!stack) return;
    const valid = ["status", "changes", "files"].includes(tab) ? tab : "status";
    stack.dataset.activeTab = valid;
    try { localStorage.setItem("studio-insp-tab", valid); } catch {}
    document.querySelectorAll("#insp-tabs .insp-tab").forEach((btn) => {
      const on = btn.dataset.inspTab === valid;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", String(on));
    });
    if (valid === "files") refreshFiles(currentFileDir);
  }

  function initInspectorTabs() {
    let initial = "status";
    try {
      const saved = localStorage.getItem("studio-insp-tab");
      if (["status", "changes", "files"].includes(saved)) initial = saved;
    } catch {}
    document.querySelectorAll("#insp-tabs .insp-tab").forEach((btn) => {
      btn.onclick = () => switchInspectorTab(btn.dataset.inspTab);
    });
    const refBtn = $("#insp-files-refresh");
    if (refBtn) refBtn.onclick = () => refreshFiles(currentFileDir);
    const upBtn = $("#insp-files-up");
    if (upBtn) {
      upBtn.onclick = () => {
        const parts = currentFileDir.split("/").filter(Boolean);
        parts.pop();
        refreshFiles(parts.join("/"));
      };
    }
    switchInspectorTab(initial);
  }

  // ---- 工作区文件直达（AGENTS.md / docs/progress.md / 文件树）与在线预览/编辑抽屉 ----
  function closeFileDrawer() {
    if (!activeFileDrawer) return;
    const d = activeFileDrawer;
    activeFileDrawer = null;
    document.removeEventListener("keydown", d.onKey);
    d.layer.remove();
  }

  async function openFile(relPath) {
    const cleanPath = String(relPath || "").split(":")[0].trim();
    if (!cleanPath) return;
    closeFileDrawer();
    if (typeof closeRulesDrawer === "function") closeRulesDrawer();
    if (typeof closeNativeMemoryDrawer === "function") closeNativeMemoryDrawer();
    if (typeof closeWorkspaceDiffDrawer === "function") closeWorkspaceDiffDrawer();
    if (typeof ExtensionsUI !== "undefined") ExtensionsUI.closeDrawer();

    const layer = el("div", "ext-drawer-layer");
    const backdrop = el("div", "ext-drawer-backdrop");
    const drawer = el("aside", "ext-drawer file-drawer");
    drawer.setAttribute("role", "dialog");
    drawer.setAttribute("aria-modal", "true");
    drawer.setAttribute("aria-label", `查看文件 ${cleanPath}`);

    const head = el("div", "ext-drawer-head");
    const ident = el("div", "ext-drawer-ident");
    const titleCol = el("div", "ext-drawer-title-col");
    const title = el("h2", "ext-drawer-title", cleanPath.split("/").pop() || cleanPath);
    const badges = el("div", "ext-drawer-badges");
    badges.append(el("span", "nm-badge", cleanPath));
    titleCol.append(title, badges);
    ident.append(icon("file"), titleCol);

    const headActs = el("div", "file-drawer-acts");
    const modeBtn = el("button", "insp-action-btn insp-action-ghost", "编辑");
    modeBtn.type = "button";
    modeBtn.disabled = true;
    const saveBtn = el("button", "insp-action-btn hidden", "保存");
    saveBtn.type = "button";
    const closeBtn = el("button", "icon-button ext-drawer-close");
    closeBtn.type = "button";
    closeBtn.title = "关闭";
    closeBtn.appendChild(icon("close"));
    closeBtn.onclick = closeFileDrawer;
    headActs.append(modeBtn, saveBtn, closeBtn);
    head.append(ident, headActs);

    const body = el("div", "ext-drawer-body file-drawer-body");
    body.appendChild(el("p", "muted", "正在读取文件…"));
    drawer.append(head, body);
    layer.append(backdrop, drawer);
    document.body.appendChild(layer);

    backdrop.onclick = closeFileDrawer;
    const onKey = (e) => {
      if (e.key === "Escape" && !$("#confirm-dialog")?.open && !$("#studio-dropdown")) {
        e.preventDefault();
        closeFileDrawer();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s" && !saveBtn.classList.contains("hidden")) {
        e.preventDefault();
        saveBtn.click();
      }
    };
    document.addEventListener("keydown", onKey);
    const state = { layer, onKey };
    activeFileDrawer = state;

    try {
      const data = await api(`/api/workspace/file?path=${encodeURIComponent(cleanPath)}`);
      if (activeFileDrawer !== state) return;
      const sizeBadge = el("span", "nm-badge" + (data.kb >= 20 ? " is-project" : ""), `${data.kb} KB`);
      badges.appendChild(sizeBadge);
      if (data.truncated) badges.appendChild(el("span", "nm-badge", "已截断 · 只读"));

      let editing = false;
      let content = data.content || "";
      const isMd = /\.(md|markdown)$/i.test(data.path);

      const renderPreview = () => {
        body.replaceChildren();
        if (isMd && typeof renderMarkdown === "function") {
          const mdBox = el("div", "file-preview-md markdown-content");
          renderMarkdown(mdBox, content, false);
          body.appendChild(mdBox);
        } else {
          const pre = el("pre", "file-preview-code", content);
          body.appendChild(pre);
        }
        modeBtn.textContent = "编辑";
        saveBtn.classList.add("hidden");
      };

      const renderEditor = () => {
        body.replaceChildren();
        const ta = el("textarea", "file-editor-ta");
        ta.value = content;
        ta.spellcheck = false;
        body.appendChild(ta);
        ta.focus();
        modeBtn.textContent = "预览";
        saveBtn.classList.remove("hidden");
        saveBtn.onclick = async () => {
          saveBtn.disabled = true;
          try {
            const res = await api("/api/workspace/file", {
              method: "PUT",
              body: { path: data.path, content: ta.value, workspace },
            });
            content = ta.value;
            sizeBadge.textContent = `${res.kb} KB`;
            sizeBadge.classList.toggle("is-project", res.kb >= 20);
            showToast(`已保存 ${data.path}（${res.kb} KB）`, "success");
            refreshFiles(currentFileDir);
            if (typeof refreshInspectorSummary === "function") refreshInspectorSummary();
          } catch (err) {
            showToast("保存失败：" + err.message, "error");
          } finally {
            saveBtn.disabled = false;
          }
        };
      };

      modeBtn.disabled = Boolean(data.readonly);
      modeBtn.onclick = () => {
        editing = !editing;
        if (editing) renderEditor();
        else renderPreview();
      };
      renderPreview();
    } catch (err) {
      if (activeFileDrawer !== state) return;
      body.replaceChildren(el("p", "error", "无法打开文件：" + err.message));
    }
  }

  async function refreshFiles(dir = "") {
    const pinnedBox = $("#insp-pinned-files");
    const dirBox = $("#insp-dir-files");
    if (!pinnedBox || !dirBox) return;
    try {
      const data = await api(`/api/workspace/files?dir=${encodeURIComponent(dir)}`);
      currentFileDir = data.dir || "";
      const dirLbl = $("#insp-files-dir-label");
      const upBtn = $("#insp-files-up");
      if (dirLbl) dirLbl.textContent = currentFileDir ? `/${currentFileDir}` : "工作区文件";
      if (upBtn) upBtn.classList.toggle("hidden", !currentFileDir);

      if (!currentFileDir) {
        pinnedBox.replaceChildren();
        if (!data.pinned?.length) {
          pinnedBox.appendChild(el("div", "insp-empty-line", "未发现 AGENTS.md / docs 文档"));
        } else {
          data.pinned.forEach((f) => {
            const btn = el("button", "insp-file-item is-pinned");
            btn.type = "button";
            btn.title = f.path;
            const kbBadge = el("span", "insp-file-kb" + (f.kb >= 20 ? " is-over" : f.kb >= 14 ? " is-warn" : ""), `${f.kb} KB`);
            btn.append(icon("file"), el("span", "insp-file-name", f.path), kbBadge);
            btn.onclick = () => openFile(f.path);
            pinnedBox.appendChild(btn);
          });
        }
      }

      dirBox.replaceChildren();
      if (!data.entries?.length) {
        dirBox.appendChild(el("div", "insp-empty-line", "空目录"));
      } else {
        data.entries.forEach((entry) => {
          const btn = el("button", "insp-file-item" + (entry.kind === "dir" ? " is-dir" : ""));
          btn.type = "button";
          btn.title = entry.path;
          btn.append(
            icon(entry.kind === "dir" ? "folder" : "file"),
            el("span", "insp-file-name", entry.name),
            entry.kind === "file" ? el("span", "insp-file-kb", `${entry.kb} KB`) : icon("chevron", "icon chevron-right"),
          );
          btn.onclick = () => {
            if (entry.kind === "dir") refreshFiles(entry.path);
            else openFile(entry.path);
          };
          dirBox.appendChild(btn);
        });
      }
    } catch {
      // 忽略静默刷新失败
    }
  }

  // ---- 跨端消息飞递卡片（聊天流 & 右侧总线动态共用）----
  function buildBusFlightCard(flight, { compact = false } = {}) {
    const f = flight || {};
    const st = FLIGHT_STATUS[f.status] || { label: f.status || "已发送", tone: "ok" };
    const card = el("div", "bus-flight" + (compact ? " is-compact" : ""));
    card.dataset.flightId = f.id || "";
    card.dataset.status = f.status || "delivered";
    card.dataset.scope = f.scope || "studio";

    const head = el("div", "bus-flight-head");
    const route = el("div", "bus-flight-route");
    if (AGENT_IDS.includes(f.from_agent)) route.appendChild(agentAvatar(f.from_agent));
    route.appendChild(el("span", "bus-flight-actor", f.from_label || NAMES[f.from_agent] || f.from_agent || "AI"));
    // 纸飞机沿虚线航道飞行：排队时在起点待命，处理中往返穿梭，送达后落在终点
    const track = el("span", "bus-flight-track");
    track.setAttribute("aria-hidden", "true");
    track.append(el("span", "bus-flight-trail"), el("span", "bus-flight-arrow", "✈"));
    route.appendChild(track);
    if (AGENT_IDS.includes(f.to_agent)) route.appendChild(agentAvatar(f.to_agent));
    route.appendChild(el("span", "bus-flight-actor", f.to_label || NAMES[f.to_agent] || f.to_agent || "同伴"));

    const badges = el("div", "bus-flight-badges");
    if (f.scope === "desktop") badges.appendChild(el("span", "bus-scope-pill", "外部桌面"));
    const pill = el("span", "bus-status-pill", st.label);
    pill.dataset.tone = st.tone;
    badges.appendChild(pill);
    head.append(route, badges);

    const summaryText = String(f.summary || f.preview || "").trim();
    const preview = el("div", "bus-flight-preview", summaryText);
    card.append(head, preview);

    const refs = Array.isArray(f.refs) ? f.refs.filter(Boolean) : [];
    if (!compact && refs.length) {
      const refRow = el("div", "bus-flight-refs");
      refs.forEach((r) => {
        const chip = el("button", "bus-ref-chip", r);
        chip.type = "button";
        chip.title = `打开文件 ${r}`;
        chip.onclick = () => openFile(r);
        refRow.appendChild(chip);
      });
      card.appendChild(refRow);
    }

    if (!compact && (summaryText.length > 90 || summaryText.includes("\n"))) {
      card.classList.add("is-clamped");
      const toggle = el("button", "mem-toggle bus-flight-toggle", "展开");
      toggle.type = "button";
      toggle.onclick = () => {
        const open = !card.classList.contains("is-expanded");
        card.classList.toggle("is-expanded", open);
        toggle.textContent = open ? "收起" : "展开";
      };
      badges.appendChild(toggle);
    }
    return card;
  }

  // AI 之间交接时，从发送方参与者头像飞出一架纸飞机，沿弧线落到接收方头像上
  function animateHandoff(from, to) {
    if (!from || !to || from === to) return;
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const src = document.querySelector(`#agents-bar [data-agent="${from}"] .agent-avatar`);
    const dst = document.querySelector(`#agents-bar [data-agent="${to}"] .agent-avatar`);
    if (!src || !dst) return;
    const a = src.getBoundingClientRect(), b = dst.getBoundingClientRect();
    if (!a.width || !b.width) return;
    const plane = el("span", "handoff-plane", "✈");
    plane.dataset.from = from;
    plane.dataset.to = to;
    document.body.appendChild(plane);
    const x0 = a.left + a.width / 2, y0 = a.top + a.height / 2;
    const x1 = b.left + b.width / 2, y1 = b.top + b.height / 2;
    const bow = Math.max(36, Math.abs(y1 - y0) * 0.6);
    const frames = [];
    for (let i = 0; i <= 12; i++) {
      const t = i / 12;
      const x = x0 + (x1 - x0) * t + Math.sin(Math.PI * t) * bow;
      const y = y0 + (y1 - y0) * t;
      const dx = (x1 - x0) + Math.cos(Math.PI * t) * Math.PI * bow, dy = y1 - y0;
      const ang = Math.atan2(dy, dx) * 180 / Math.PI;
      frames.push({
        transform: `translate(${x}px, ${y}px) translate(-50%, -50%) rotate(${ang}deg) scale(${0.7 + Math.sin(Math.PI * t) * 0.5})`,
        opacity: t < 0.08 ? t / 0.08 : t > 0.9 ? (1 - t) / 0.1 : 1,
      });
    }
    const srcRow = src.closest(".agent-row"), dstRow = dst.closest(".agent-row");
    srcRow?.classList.add("is-sending");
    plane.animate(frames, { duration: 900, easing: "cubic-bezier(.45,.05,.35,1)", fill: "forwards" }).finished
      .catch(() => {})
      .finally(() => {
        plane.remove();
        srcRow?.classList.remove("is-sending");
        if (dstRow) {
          dstRow.classList.remove("is-receiving");
          void dstRow.offsetWidth;
          dstRow.classList.add("is-receiving");
          setTimeout(() => dstRow.classList.remove("is-receiving"), 1200);
        }
      });
  }

  function renderDesktopPeers() {
    const list = $("#desktop-peers-list");
    const cnt = $("#bus-peers-count");
    if (cnt) {
      cnt.textContent = String(desktopPeers.length);
      cnt.classList.toggle("is-online", desktopPeers.length > 0);
    }
    if (!list) return;
    list.replaceChildren();
    if (!desktopPeers.length) {
      const empty = el("button", "desktop-peers-empty desktop-peers-link", "未连接 · 设置可一键注册 MCP");
      empty.type = "button";
      empty.onclick = () => { if (typeof showView === "function") showView("settings"); };
      list.appendChild(empty);
      return;
    }
    desktopPeers.slice(0, 5).forEach((p) => {
      const row = el("div", "desktop-peer-row");
      row.title = `${p.label}\n${p.cwd || p.peer_id}`;
      if (AGENT_IDS.includes(p.client)) row.appendChild(agentAvatar(p.client));
      row.appendChild(el("span", "desktop-peer-name", p.label));
      if (p.unread > 0) row.appendChild(el("span", "desktop-peer-unread", `${p.unread}`));
      list.appendChild(row);
    });
  }

  function renderBusFeed() {
    const feed = $("#insp-bus-feed");
    const meta = $("#insp-bus-meta");
    if (!feed) return;
    if (meta) meta.textContent = busFlights.length ? `近 ${busFlights.length} 条` : "MCP 在线";
    feed.replaceChildren();
    if (!busFlights.length) {
      feed.appendChild(el("div", "insp-empty-line", "暂无跨端传递（AI 协作时通过 triad_bus 发送）"));
      return;
    }
    busFlights.slice(0, 6).forEach((f) => feed.appendChild(buildBusFlightCard(f, { compact: true })));
  }

  function upsertFlight(flight) {
    if (!flight || !flight.id) return;
    const idx = busFlights.findIndex((x) => x.id === flight.id);
    if (idx >= 0) busFlights[idx] = flight;
    else busFlights.unshift(flight);
    if (busFlights.length > 30) busFlights.length = 30;
    renderBusFeed();
  }

  // ---- 左下角三家订阅配额条（零 Token）----
  function renderQuotas(data) {
    const box = $("#quota-list");
    if (!box || !data?.agents) return;
    box.replaceChildren();
    AGENT_IDS.forEach((id) => {
      const q = data.agents[id];
      if (!q) return;
      const row = el("div", "quota-row");
      row.dataset.agent = id;
      row.dataset.level = q.level || "calm";

      const top = el("div", "quota-row-top");
      const ident = el("div", "quota-row-ident");
      ident.append(agentAvatar(id), el("span", "quota-row-name", q.name));
      const wins = Array.isArray(q.windows) ? q.windows : [];
      const rightTxt = wins.length
        ? wins.map((w) => `${w.label} ${Math.round(w.used_pct)}%`).join(" · ")
        : (q.today_tokens > 0 ? `今日 ${fmtCompactTokens(q.today_tokens)}` : "待命");
      const val = el("span", "quota-row-val", rightTxt);
      top.append(ident, val);
      row.appendChild(top);

      if (wins.length) {
        const primary = wins.reduce((a, b) => ((b.used_pct || 0) > (a.used_pct || 0) ? b : a), wins[0]);
        const track = el("div", "quota-track");
        const bar = el("span", "quota-bar");
        bar.style.width = `${Math.max(2, Math.min(100, Number(primary.used_pct || 0)))}%`;
        track.appendChild(bar);
        row.appendChild(track);
        const resets = wins.map((w) => (w.resets_at ? `${w.label} ${fmtReset(w.resets_at)}` : "")).filter(Boolean).join(" · ");
        row.title = `${q.name}（${q.plan || "订阅"}）\n` + wins.map((w) => `${w.label}: 已用 ${w.used_pct}% ${fmtReset(w.resets_at)}`).join("\n");
        if (resets) row.appendChild(el("div", "quota-row-sub", resets));
      } else {
        row.title = `${q.name}：今日已记录 ${fmtCompactTokens(q.today_tokens)} tokens（在工作室回复后会自动捕获官方实时限额）`;
      }
      box.appendChild(row);
    });
  }

  async function refreshQuotas({ force = false } = {}) {
    const btn = $("#quota-refresh-btn");
    if (btn && force) { btn.disabled = true; btn.textContent = "刷新中"; }
    try {
      const data = await api(force ? "/api/quotas/refresh" : "/api/quotas", force ? { method: "POST" } : {});
      renderQuotas(data);
    } catch {
      // 忽略静默失败
    } finally {
      if (btn && force) { btn.disabled = false; btn.textContent = "刷新"; }
    }
  }

  // ---- 全局总线 WebSocket（实时驱动跨端传递与外部在线会话）----
  function connectBusWs() {
    if (busWs) { try { busWs.onclose = null; busWs.close(); } catch {} }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const sock = new WebSocket(`${proto}//${location.host}/ws/bus`);
    busWs = sock;
    sock.onmessage = (ev) => {
      if (busWs !== sock) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === "bus_init") {
        desktopPeers = msg.desktop_peers || [];
        busFlights = msg.flights || [];
        renderDesktopPeers();
        renderBusFeed();
        if (msg.quotas) renderQuotas(msg.quotas);
      } else if (msg.type === "bus_flight" && msg.flight) {
        upsertFlight(msg.flight);
      } else if (msg.type === "bus_peers") {
        desktopPeers = msg.desktop_peers || [];
        renderDesktopPeers();
      }
    };
    sock.onclose = () => {
      if (busWs === sock) setTimeout(connectBusWs, 3000);
    };
  }

  // ---- 设置页：外部桌面端 MCP 一键注册卡片 ----
  async function renderBusSettingsCard() {
    const card = el("section", "settings-card");
    card.appendChild(el("h2", "settings-card-title", "跨端 MCP 消息总线（外部桌面端）"));
    card.appendChild(el("p", "muted settings-card-desc",
      "工作室内三家 CLI 自动通过 triad_bus（studio 域）互通；下方开关用于将同一总线一键注册到本机外部独立运行的 Claude / Codex / Antigravity（desktop 域），两域严格隔离、互不串台，随工作室退出自动关闭。"));
    const list = el("div", "bus-mcp-clients");
    list.appendChild(el("p", "muted", "正在检测外部客户端 MCP 状态…"));
    card.appendChild(list);

    try {
      const data = await api("/api/bus");
      const clients = data.mcp_clients || {};
      list.replaceChildren();
      AGENT_IDS.forEach((id) => {
        const c = clients[id];
        if (!c) return;
        const row = el("div", "row bus-mcp-row");
        const left = el("div", "bus-mcp-ident");
        left.append(agentAvatar(id));
        const copy = el("div", "bus-mcp-copy");
        copy.append(
          el("strong", "", `${c.name}（外部桌面 / 终端）`),
          el("span", "muted", c.config_path),
        );
        left.appendChild(copy);

        const btn = el("button", c.installed ? "insp-action-btn insp-action-ghost" : "insp-action-btn",
          c.installed ? "已注册 · 移除" : "一键注册");
        btn.type = "button";
        btn.onclick = async () => {
          btn.disabled = true;
          const next = !c.installed;
          try {
            const res = await api("/api/bus/mcp-client", { method: "POST", body: { agent: id, enabled: next } });
            const updated = res.mcp_clients?.[id];
            if (updated) c.installed = updated.installed;
            btn.className = c.installed ? "insp-action-btn insp-action-ghost" : "insp-action-btn";
            btn.textContent = c.installed ? "已注册 · 移除" : "一键注册";
            showToast(c.installed ? `已为外部 ${c.name} 注册 triad_bus MCP` : `已移除外部 ${c.name} 的 triad_bus MCP`, "success");
          } catch (err) {
            showToast("操作失败：" + err.message, "error");
          } finally {
            btn.disabled = false;
          }
        };
        row.append(left, btn);
        list.appendChild(row);
      });
    } catch (err) {
      list.replaceChildren(el("p", "error", "加载 MCP 状态失败：" + err.message));
    }
    return card;
  }

  function init() {
    initInspectorTabs();
    const qBtn = $("#quota-refresh-btn");
    if (qBtn) qBtn.onclick = () => refreshQuotas({ force: true });
    refreshQuotas();
    refreshFiles("");
    connectBusWs();
    if (quotaTimer) clearInterval(quotaTimer);
    quotaTimer = setInterval(() => refreshQuotas(), 60000);
  }

  return {
    init,
    switchInspectorTab,
    openFile,
    closeFileDrawer,
    refreshFiles,
    refreshQuotas,
    buildBusFlightCard,
    animateHandoff,
    renderBusSettingsCard,
  };
})();
