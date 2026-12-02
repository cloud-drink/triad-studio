// 第二期：多模式协作写代码界面
// 1) 串行多角色流水线（角色 + 权限微调 + 每 AI 额外提示需求）
// 2) 串行领导模式（1 位总负责人统筹并 @ 派活 → 成员执行并 @老大 汇报 → 老大向用户汇总）
// 3) 并行独立任务 Worktree（无需角色，按模型直接分配独立任务，隔离分支开发、逐个审阅 Diff 并确认合并）
const CodingUI = (() => {
  const TASK_STATUS = {
    running: "执行中",
    awaiting_review: "待确认合并",
    completed: "已完成",
    failed: "失败",
    cancelled: "已停止",
  };
  const CAND_STATUS = {
    pending: "排队中",
    running: "执行中",
    ready: "待确认",
    no_changes: "无文件改动",
    merged: "已合并",
    discarded: "已放弃",
    error: "出错",
    cancelled: "已停止",
  };
  const MODE_LABEL = {
    serial: "串行流水线",
    leader: "领导模式",
    parallel: "并行 Worktree",
  };
  const PERM_LABEL = {
    "read-only": "只读",
    edit: "修改",
    full: "完全",
  };

  const SERIAL_ROLES = [
    { id: "planner", label: "方案规划", short: "规划", done: "已规划", active: "规划中", defaultPerm: "read-only", desc: "只读勘察代码并产出落地实施蓝图" },
    { id: "coder", label: "代码编写", short: "编写", done: "已写入", active: "编写中", defaultPerm: "edit", desc: "按需求或方案直接编写并验证代码" },
    { id: "tester", label: "测试验证", short: "测试", done: "已验证", active: "测试中", defaultPerm: "edit", desc: "补充测试用例并运行验证改动正确性" },
    { id: "reviewer", label: "代码评审", short: "评审", done: "已评审", active: "评审中", defaultPerm: "read-only", desc: "只读审查 Diff、边界条件与潜在风险" },
    { id: "documenter", label: "文档整理", short: "文档", done: "已整理", active: "整理中", defaultPerm: "edit", desc: "同步更新文档并输出最终变更总结" },
    { id: "skip", label: "不参与", short: "不参与", done: "", active: "", defaultPerm: "read-only", desc: "本次流水线不调用该 AI" },
  ];
  const LEADER_ROLES = [
    { id: "leader", label: "总负责人", short: "老大", done: "已验收", active: "统筹中", defaultPerm: "read-only", desc: "统筹拆解并通过消息总线派活，最后验收汇报" },
    { id: "worker", label: "执行成员", short: "成员", done: "已汇报", active: "执行中", defaultPerm: "edit", desc: "按总负责人消息落地修改并通过消息总线回传汇报" },
    { id: "skip", label: "不参与", short: "不参与", done: "", active: "", defaultPerm: "read-only", desc: "本次协作不调用该 AI" },
  ];
  const ROLE_BY_ID = Object.fromEntries([...SERIAL_ROLES, ...LEADER_ROLES].map((r) => [r.id, r]));

  const SERIAL_PRESETS = [
    { name: "规划 → 编写 → 评审", roles: { claude: "planner", codex: "coder", antigravity: "reviewer" } },
    { name: "编写 → 测试 → 评审", roles: { claude: "coder", codex: "tester", antigravity: "reviewer" } },
    { name: "编写 → 评审 → 文档", roles: { claude: "coder", codex: "reviewer", antigravity: "documenter" } },
    { name: "双人写审", roles: { claude: "coder", codex: "reviewer", antigravity: "skip" } },
  ];
  const LEADER_PRESETS = [
    { name: "Claude 挂帅", roles: { claude: "leader", codex: "worker", antigravity: "worker" } },
    { name: "Codex 挂帅", roles: { claude: "worker", codex: "leader", antigravity: "worker" } },
    { name: "Antigravity 挂帅", roles: { claude: "worker", codex: "worker", antigravity: "leader" } },
  ];

  let selectedTaskId = null;
  let selectedAgent = null;
  let taskFilter = "all";
  let viewRenderRev = 0;

  function fmtShortTime(sec) {
    if (!sec) return "";
    const d = new Date(sec * 1000);
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    if (d.toDateString() === now.toDateString()) return `今天 ${hm}`;
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
  }

  function makeDot(tone) {
    const dot = el("span", "coding-opt-dot");
    if (tone) dot.dataset.tone = tone;
    return dot;
  }

  function customSelect({ ariaLabel, value, options, onChange, cls = "", menuCls = "" }) {
    const cur = options.find((o) => o.value === value) || options[0];
    const btn = el("button", "coding-select-btn" + (cls ? " " + cls : ""));
    btn.type = "button";
    btn.setAttribute("aria-label", ariaLabel);
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    if (cur?.tone) btn.dataset.tone = cur.tone;
    if (cur?.tone) btn.appendChild(makeDot(cur.tone));
    btn.append(el("span", "coding-select-label", cur ? cur.label : ""), icon("chevron", "icon chevron"));
    btn.onclick = () => {
      const dd = Dropdown.open(btn, "coding-select-menu" + (menuCls ? " " + menuCls : ""));
      if (!dd) return;
      const list = el("div", "dropdown-options");
      options.forEach((opt) => {
        list.appendChild(Dropdown.item(opt.label, () => {
          dd.close();
          if (opt.value !== value) onChange(opt.value);
        }, {
          selected: opt.value === value,
          detail: opt.desc || "",
          leading: opt.tone ? makeDot(opt.tone) : null,
        }));
      });
      dd.body.appendChild(list);
      dd.reposition();
    };
    return btn;
  }

  function statusPill(status, map = TASK_STATUS) {
    const span = el("span", "coding-status-pill", map[status] || status);
    span.dataset.status = status;
    return span;
  }

  function rolePill(role) {
    const meta = ROLE_BY_ID[role];
    const span = el("span", "role-pill", meta ? meta.short : (role || "编写"));
    span.dataset.role = role || "coder";
    return span;
  }

  function permTag(perm) {
    if (!perm || !PERM_LABEL[perm]) return null;
    const span = el("span", "coding-perm-pill", PERM_LABEL[perm]);
    span.dataset.permission = perm;
    return span;
  }

  function candStatusPill(cand, task) {
    const role = cand.role || "coder";
    const meta = ROLE_BY_ID[role];
    const hasMergeBranch = Boolean(cand.branch);
    let label = CAND_STATUS[cand.status] || cand.status;
    let visual = cand.status;
    if (cand.status === "merging") {
      label = "合并中";
      visual = "running";
    } else if (cand.status === "ready" && !hasMergeBranch) {
      label = meta?.done || "已完成";
      visual = "completed";
    } else if (cand.status === "running") {
      label = task?.mode === "parallel" ? "开发中" : (meta?.active || "执行中");
    }
    const span = el("span", "coding-status-pill", label);
    span.dataset.status = visual;
    return span;
  }

  function modePill(mode) {
    const span = el("span", "coding-mode-pill", MODE_LABEL[mode] || mode);
    span.dataset.mode = mode;
    return span;
  }

  function parseUnifiedDiff(diffText, filesMeta = []) {
    const metaByPath = new Map((filesMeta || []).map((f) => [f.path, f]));
    const raw = (diffText || "").replace(/\r\n/g, "\n");
    if (!raw.trim()) return [];
    const lines = raw.split("\n");
    const chunks = [];
    let cur = null;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const gitMatch = line.match(/^diff --git a\/(.+?) b\/(.+)$/);
      const standaloneOld = !cur && line.startsWith("--- ") && (lines[i + 1] || "").startsWith("+++ ");
      if (gitMatch) {
        cur = { path: gitMatch[2], oldPath: gitMatch[1], status: "M", lines: [line], added: 0, deleted: 0 };
        chunks.push(cur);
        continue;
      }
      if (standaloneOld) {
        const nextLine = lines[i + 1] || "";
        const p = nextLine.replace(/^\+\+\+\s+(?:b\/)?/, "").trim() || line.replace(/^---\s+(?:a\/)?/, "").trim();
        cur = { path: p, oldPath: p, status: "M", lines: [line], added: 0, deleted: 0 };
        chunks.push(cur);
        continue;
      }
      if (!cur) {
        cur = { path: "改动详情", oldPath: "", status: "M", lines: [], added: 0, deleted: 0 };
        chunks.push(cur);
      }
      cur.lines.push(line);
      if (line.startsWith("new file mode")) cur.status = "A";
      else if (line.startsWith("deleted file mode")) cur.status = "D";
      else if (line.startsWith("rename to ")) { cur.status = "R"; cur.path = line.slice(10).trim(); }
      else if (line.startsWith("+") && !line.startsWith("+++")) cur.added++;
      else if (line.startsWith("-") && !line.startsWith("---")) cur.deleted++;
    }
    return chunks.map((ch) => {
      const meta = metaByPath.get(ch.path) || metaByPath.get(ch.oldPath);
      return {
        ...ch,
        status: meta?.status || ch.status,
        added: meta?.added != null ? meta.added : ch.added,
        deleted: meta?.deleted != null ? meta.deleted : ch.deleted,
      };
    });
  }

  function renderFileDiffLines(lines) {
    const body = el("div", "diff-term-lines");
    let oldLn = 0, newLn = 0, inHunk = false;
    lines.forEach((line) => {
      if (line.startsWith("diff --git ") || line.startsWith("index ") ||
          line.startsWith("--- ") || line.startsWith("+++ ") ||
          line === "new file" || line.startsWith("new file mode") ||
          line.startsWith("deleted file mode") ||
          line.startsWith("similarity index") || line.startsWith("rename ")) {
        return;
      }
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
      if (hunk) {
        oldLn = Number(hunk[1]);
        newLn = Number(hunk[2]);
        inHunk = true;
        const row = el("div", "diff-row diff-hunk");
        row.append(
          el("span", "diff-ln", "···"),
          el("span", "diff-ln", "···"),
          el("span", "diff-code", line),
        );
        body.appendChild(row);
        return;
      }
      if (!inHunk && line === "") return;
      if (line.startsWith("\\ No newline")) {
        const row = el("div", "diff-row diff-meta");
        row.append(el("span", "diff-ln", ""), el("span", "diff-ln", ""), el("span", "diff-code", line));
        body.appendChild(row);
        return;
      }
      const row = el("div", "diff-row");
      let oText = "", nText = "";
      if (line.startsWith("+")) {
        row.classList.add("diff-add");
        nText = newLn ? String(newLn++) : "";
      } else if (line.startsWith("-")) {
        row.classList.add("diff-del");
        oText = oldLn ? String(oldLn++) : "";
      } else {
        row.classList.add("diff-ctx");
        oText = oldLn ? String(oldLn++) : "";
        nText = newLn ? String(newLn++) : "";
      }
      row.append(
        el("span", "diff-ln diff-ln-old", oText),
        el("span", "diff-ln diff-ln-new", nText),
        el("span", "diff-code", line || " "),
      );
      body.appendChild(row);
    });
    if (!body.childNodes.length) {
      const row = el("div", "diff-row diff-meta");
      row.append(el("span", "diff-ln", ""), el("span", "diff-ln", ""), el("span", "diff-code", "（二进制文件或仅模式变更）"));
      body.appendChild(row);
    }
    return body;
  }

  function renderDiff(diffText, filesMeta = [], { defaultOpenMax = 3 } = {}) {
    const box = el("div", "diff-box diff-accordion");
    const sections = parseUnifiedDiff(diffText, filesMeta);
    const totalAdd = sections.reduce((s, x) => s + (x.added || 0), 0);
    const totalDel = sections.reduce((s, x) => s + (x.deleted || 0), 0);

    const toolbar = el("div", "diff-toolbar");
    const summary = el("div", "diff-toolbar-meta");
    summary.append(
      el("span", "diff-toolbar-count", `${sections.length} 个改动文件`),
      el("span", "diff-plus", `+${totalAdd}`),
      el("span", "diff-minus", `-${totalDel}`),
    );
    const rightActs = el("div", "diff-toolbar-actions");
    const detailsEls = [];
    if (sections.length > 0) {
      const toggleAll = el("button", "diff-toggle-all", "");
      toggleAll.type = "button";
      const syncToggleLabel = () => {
        const allOpen = detailsEls.every((d) => d.open);
        toggleAll.textContent = allOpen ? "全部折叠" : "全部展开";
      };
      toggleAll.onclick = () => {
        const target = !detailsEls.every((d) => d.open);
        detailsEls.forEach((d) => { d.open = target; });
        syncToggleLabel();
      };
      rightActs.appendChild(toggleAll);
      rightActs._sync = syncToggleLabel;
    }
    if (diffText && diffText.trim()) {
      rightActs.appendChild(copyButton(diffText, "复制 Diff", "复制完整 Diff"));
    }
    toolbar.append(summary, rightActs);
    box.appendChild(toolbar);

    if (!sections.length) {
      const empty = el("div", "diff-empty muted", "（无代码差异）");
      box.appendChild(empty);
      return box;
    }

    const list = el("div", "diff-file-list");
    sections.forEach((sec) => {
      const card = el("details", "diff-file-card");
      card.dataset.path = sec.path;
      card.open = sections.length <= defaultOpenMax && sec.lines.length <= 220;
      const head = el("summary", "diff-file-head");
      const st = el("span", "diff-file-status", sec.status || "M");
      st.dataset.code = (sec.status || "M").slice(0, 1);
      const pathEl = el("span", "diff-file-path", sec.path);
      const counts = el("span", "diff-file-counts");
      if (sec.added) counts.appendChild(el("span", "diff-plus", `+${sec.added}`));
      if (sec.deleted) counts.appendChild(el("span", "diff-minus", `-${sec.deleted}`));
      const rawPatch = sec.lines.join("\n");
      const copyFileBtn = copyButton(rawPatch, "", "复制该文件 Diff");
      copyFileBtn.addEventListener("click", (e) => e.stopPropagation());
      head.append(icon("chevron", "icon diff-file-chevron"), st, pathEl, counts, copyFileBtn);

      const bodyWrap = el("div", "diff-file-body");
      let rendered = false;
      const ensureRendered = () => {
        if (rendered) return;
        rendered = true;
        bodyWrap.appendChild(renderFileDiffLines(sec.lines));
      };
      if (card.open) ensureRendered();
      card.addEventListener("toggle", () => {
        if (card.open) ensureRendered();
        if (rightActs._sync) rightActs._sync();
      });

      card.append(head, bodyWrap);
      detailsEls.push(card);
      list.appendChild(card);
    });
    if (rightActs._sync) rightActs._sync();
    box.appendChild(list);
    return box;
  }

  async function refreshBadgeAndRoomCard() {
    try {
      const tasks = await api("/api/coding/tasks");
      const activeCount = tasks.filter((t) => t.status === "running" || t.status === "awaiting_review").length;
      const badge = $("#coding-nav-badge");
      if (badge) {
        badge.textContent = String(activeCount);
        badge.classList.toggle("hidden", activeCount === 0);
      }
      const card = $("#room-coding-card");
      if (!card) return;
      const roomTask = currentRoom ? tasks.find((t) => t.room_id === currentRoom) : null;
      if (!roomTask) {
        card.classList.add("hidden");
        return;
      }
      card.classList.remove("hidden");
      const pill = $("#room-coding-badge");
      pill.textContent = TASK_STATUS[roomTask.status] || roomTask.status;
      pill.dataset.status = roomTask.status;
      $("#room-coding-prompt").textContent = `${MODE_LABEL[roomTask.mode] || roomTask.mode} · ${roomTask.prompt}`;
      const wrap = $("#room-coding-agents");
      wrap.replaceChildren();
      (roomTask.candidates || []).forEach((c) => {
        const pillEl = candStatusPill(c, roomTask);
        const rShort = roomTask.mode === "parallel" ? "" : (ROLE_BY_ID[c.role]?.short || "");
        pillEl.textContent = `${NAMES[c.agent] || c.agent}${rShort ? "(" + rShort + ")" : ""} · ${pillEl.textContent}`;
        wrap.appendChild(pillEl);
      });
      $("#room-coding-open").onclick = () => {
        selectedTaskId = roomTask.id;
        showView("coding");
      };
    } catch {
      // 网络断开时静默跳过
    }
  }

  async function openModal(defaultMode = "serial") {
    let targetRoom = currentRoom || (roomList[0]?.id ?? null);
    if (!targetRoom) {
      showToast("请先新建或打开一个讨论室，再发起协作写代码。", "error");
      return;
    }
    let git = { is_git: false, branch: null, dirty: false, error: "正在检查 Git 状态…" };
    try { git = await api("/api/coding/git"); } catch (err) { git = { is_git: false, error: err.message }; }

    const canParallel = Boolean(git.is_git && !git.error);
    let mode = defaultMode === "parallel" && !canParallel
      ? "serial"
      : (["serial", "leader", "parallel"].includes(defaultMode) ? defaultMode : "serial");

    const serialRoles = { ...(SERIAL_PRESETS[0].roles) };
    const leaderRoles = { ...(LEADER_PRESETS[0].roles) };
    const parallelActive = { claude: true, codex: true, antigravity: false };
    const agentPerms = {
      serial: { claude: "default", codex: "default", antigravity: "default" },
      leader: { claude: "default", codex: "default", antigravity: "default" },
      parallel: { claude: "edit", codex: "edit", antigravity: "edit" },
    };
    const agentNotes = {
      serial: { claude: "", codex: "", antigravity: "" },
      leader: { claude: "", codex: "", antigravity: "" },
      parallel: { claude: "", codex: "", antigravity: "" },
    };
    const roundsByMode = { serial: 2, leader: 3 };
    let isolated = Boolean(canParallel && !git.dirty);

    const promptInput = el("textarea", "confirm-textarea");
    promptInput.autofocus = true;

    const ok = await confirmDialog("发起协作写代码", [], "开始协作", {
      primary: true,
      wide: true,
      setup(dialog, submit) {
        const body = dialog.querySelector(".confirm-body");
        body.replaceChildren();
        const form = el("div", "coding-modal-form");

        // 1. 三种协作模式切换
        const modePicker = el("div", "coding-mode-picker coding-mode-picker-3");
        const modeSpecs = [
          {
            id: "serial",
            icon: "code",
            title: "串行 · 多角色流水线",
            desc: "规划 / 编写 / 测试 / 评审 / 文档，可按 AI 设权限与额外要求。",
            disabled: false,
          },
          {
            id: "leader",
            icon: "crown",
            title: "串行 · 领导模式",
            desc: "1 位总负责人通过消息总线派活统筹，成员落地后回传汇报（支持你随时插话提建议）。",
            disabled: false,
          },
          {
            id: "parallel",
            icon: "git-branch",
            title: "并行 · 独立任务",
            desc: "无需角色，直接为每个 AI 分配任务，独立 Worktree 开发后逐个合并。",
            disabled: !canParallel,
          },
        ];
        const modeBtns = modeSpecs.map((spec) => {
          const btn = el("button", "mode-option");
          btn.type = "button";
          btn.disabled = spec.disabled;
          const h = el("strong");
          h.append(icon(spec.icon), el("span", "", spec.title));
          btn.append(h, el("span", "", spec.desc));
          btn.onclick = () => {
            if (btn.disabled) return;
            mode = spec.id;
            renderDynamic();
          };
          modePicker.appendChild(btn);
          return { id: spec.id, btn };
        });

        // 2. Git 状态条
        const gitBar = el("div", "coding-git-meta");
        const gitPill = el("span", "git-pill");
        gitPill.append(icon("git-branch"));
        if (canParallel) {
          gitPill.dataset.state = git.dirty ? "dirty" : "clean";
          gitPill.appendChild(el("span", "", `Git 分支：${git.branch}${git.dirty ? "（主工作区有未提交改动，合并前需先提交）" : " · 主工作区干净"}`));
        } else {
          gitPill.dataset.state = "error";
          gitPill.appendChild(el("span", "", git.error || "非 Git 仓库（仅支持串行与领导模式）"));
        }
        gitBar.appendChild(gitPill);

        // 2.5 安全隔离选项（串行与领导模式可选：单任务 Worktree 隔离 或 直接写入主工作区）
        const isoWrap = el("div", "coding-iso-wrap");
        const isoBtns = el("div", "coding-iso-picker");
        const btnIsoWt = el("button", "preset-chip");
        btnIsoWt.type = "button";
        btnIsoWt.append(icon("git-branch"), el("span", "", "隔离 Worktree（推荐 · 可一键撤销）"));
        btnIsoWt.disabled = !canParallel;
        const btnIsoDirect = el("button", "preset-chip");
        btnIsoDirect.type = "button";
        btnIsoDirect.append(icon("edit"), el("span", "", "直接写入主工作区"));
        isoBtns.append(btnIsoWt, btnIsoDirect);
        const isoHint = el("div", "coding-iso-hint muted");
        isoWrap.append(isoBtns, isoHint);
        btnIsoWt.onclick = () => { if (!btnIsoWt.disabled) { isolated = true; syncIso(); } };
        btnIsoDirect.onclick = () => { isolated = false; syncIso(); };

        function syncIso() {
          isoWrap.classList.toggle("hidden", mode === "parallel");
          btnIsoWt.setAttribute("aria-pressed", String(isolated));
          btnIsoDirect.setAttribute("aria-pressed", String(!isolated));
          if (!canParallel) {
            isoHint.textContent = "非 Git 仓库：改动将直接写入当前工作区，请注意提前备份。";
            isoHint.className = "coding-iso-hint warn";
          } else if (isolated) {
            isoHint.textContent = git.dirty
              ? `将在独立分支（基于 ${git.branch} HEAD）隔离执行，不含当前未提交改动；合并前需先提交主工作区。`
              : `所有参与 AI 共用同一隔离 Worktree（基于 ${git.branch}），完成后审阅 Diff 再确认合并或一键放弃。`;
            isoHint.className = "coding-iso-hint muted";
          } else {
            isoHint.textContent = git.dirty
              ? `将直接修改当前工作区（保留你现有未提交改动，方便接着开发；不会自动回滚）。`
              : "将直接写入当前工作区文件（不经独立分支合并确认）。";
            isoHint.className = "coding-iso-hint warn";
          }
        }

        // 3. 总任务描述区（并行模式下可选）
        const promptWrap = el("label", "form-label");
        const promptLabel = el("span", "", "协作任务目标");
        promptWrap.append(promptLabel, promptInput);

        // 4. 动态配置区（快捷模板 + 每 AI 卡片 + 预览 + 轮数）
        const presetWrap = el("div", "form-label");
        const presetTitle = el("span", "");
        const presetBar = el("div", "role-presets");
        presetWrap.append(presetTitle, presetBar);

        const agentCardsWrap = el("div", "role-matrix");
        const flowPreview = el("div", "role-flow-preview muted");

        const roundsWrap = el("div", "row");
        const roundsLabel = el("label", "", "最大协调轮数");
        const roundsInput = el("input");
        roundsInput.type = "number";
        roundsInput.min = "1";
        roundsInput.max = "5";
        roundsInput.step = "1";
        const spin = numberSetting(roundsInput, "最大轮数");
        roundsInput.onchange = roundsInput.oninput = () => {
          const val = Math.max(1, Math.min(5, Number(roundsInput.value) || 2));
          if (mode === "serial" || mode === "leader") roundsByMode[mode] = val;
        };
        roundsWrap.append(roundsLabel, spin.control);

        function updateValidation() {
          const globalPrompt = promptInput.value.trim();
          let valid = true;
          let previewText = "";
          let isError = false;

          if (mode === "serial") {
            const active = AGENT_IDS.filter((a) => serialRoles[a] && serialRoles[a] !== "skip");
            const byRole = (r) => active.filter((a) => serialRoles[a] === r).map((a) => NAMES[a]);
            const parts = [];
            if (byRole("planner").length) parts.push(`规划(${byRole("planner").join("/")})`);
            if (byRole("coder").length) parts.push(`编写(${byRole("coder").join("→")})`);
            if (byRole("tester").length) parts.push(`测试(${byRole("tester").join("/")})`);
            if (byRole("reviewer").length) parts.push(`评审(${byRole("reviewer").join("/")})`);
            if (byRole("documenter").length) parts.push(`文档(${byRole("documenter").join("/")})`);
            if (!active.length) {
              previewText = "请至少为一位 AI 分配角色。";
              isError = true;
              valid = false;
            } else {
              previewText = "串行流程：" + parts.join(" → ");
              valid = Boolean(globalPrompt);
            }
          } else if (mode === "leader") {
            const lead = AGENT_IDS.find((a) => leaderRoles[a] === "leader");
            const workers = AGENT_IDS.filter((a) => leaderRoles[a] === "worker");
            if (!lead || !workers.length) {
              previewText = "领导模式需要 1 位总负责人和至少 1 位执行成员。";
              isError = true;
              valid = false;
            } else {
              previewText = `协作链路：${NAMES[lead]}(老大) 消息派活 → ${workers.map((w) => NAMES[w]).join(" → ")} 执行并回传消息 → ${NAMES[lead]} 验收并向你汇总`;
              valid = Boolean(globalPrompt);
            }
          } else {
            const active = AGENT_IDS.filter((a) => parallelActive[a]);
            if (!active.length) {
              previewText = "请至少勾选一位 AI 参与并行开发。";
              isError = true;
              valid = false;
            } else {
              const missing = active.filter((a) => !agentNotes.parallel[a].trim() && !globalPrompt);
              if (missing.length) {
                previewText = `请填写公共总目标，或为 ${missing.map((a) => NAMES[a]).join("、")} 填写专属任务。`;
                isError = false;
                valid = false;
              } else {
                const detail = active.map((a) => {
                  const hasSub = Boolean(agentNotes.parallel[a].trim());
                  return `${NAMES[a]}(${hasSub ? "专属任务" : "共用总目标"})`;
                }).join(" ∥ ");
                previewText = `并行 Worktree：${detail} → 各自隔离提交，完成后由你审阅 Diff 并确认合并`;
                valid = true;
              }
            }
          }

          flowPreview.textContent = previewText;
          flowPreview.classList.toggle("error", isError);
          submit.disabled = !valid;
        }

        function buildPermSelect(agentId, currentPerm, defaultPerm, allowReadOnly) {
          const eff = currentPerm || (allowReadOnly ? "default" : "edit");
          const opts = allowReadOnly
            ? [
                { value: "default", label: `默认(${PERM_LABEL[defaultPerm] || "修改"})`, tone: defaultPerm || "edit", desc: "遵循当前角色的推荐安全权限" },
                { value: "read-only", label: "只读", tone: "read-only", desc: "仅读取与搜索代码，不改文件" },
                { value: "edit", label: "修改", tone: "edit", desc: "可读写工作区文件与运行测试命令" },
                { value: "full", label: "完全", tone: "full", desc: "完整文件读写与命令执行权限" },
              ]
            : [
                { value: "edit", label: "修改权限", tone: "edit", desc: "在独立 Worktree 内读写并测试" },
                { value: "full", label: "完全权限", tone: "full", desc: "在独立 Worktree 内拥有完整命令权限" },
              ];
          return customSelect({
            ariaLabel: `${NAMES[agentId]} 的权限级别`,
            value: eff,
            options: opts,
            cls: "coding-select-perm",
            onChange: (next) => {
              agentPerms[mode][agentId] = next;
              renderDynamic();
            },
          });
        }

        function renderDynamic() {
          Dropdown.close();
          modeBtns.forEach(({ id, btn }) => btn.setAttribute("aria-pressed", String(mode === id)));
          syncIso();

          if (mode === "serial") {
            promptLabel.textContent = "协作任务目标";
            promptInput.placeholder = "描述要实现的功能、重构目标、测试范围或文档要求…";
            presetWrap.classList.remove("hidden");
            presetTitle.textContent = "快速分工模板";
            presetBar.replaceChildren();
            SERIAL_PRESETS.forEach((preset) => {
              const b = el("button", "preset-chip", preset.name);
              b.type = "button";
              b.setAttribute("aria-pressed", String(AGENT_IDS.every((a) => serialRoles[a] === preset.roles[a])));
              b.onclick = () => {
                Object.assign(serialRoles, preset.roles);
                renderDynamic();
              };
              presetBar.appendChild(b);
            });
            roundsWrap.classList.remove("hidden");
            roundsLabel.textContent = "最大回炉修改轮数";
            roundsInput.value = String(roundsByMode.serial);
            spin.sync();
          } else if (mode === "leader") {
            promptLabel.textContent = "总任务目标（交付给总负责人统筹）";
            promptInput.placeholder = "描述最终要达成的目标；总负责人会自动拆解并通过消息总线派给成员落实（进行中你也可随时插话提建议）…";
            presetWrap.classList.remove("hidden");
            presetTitle.textContent = "指定总负责人（老大）";
            presetBar.replaceChildren();
            LEADER_PRESETS.forEach((preset) => {
              const b = el("button", "preset-chip", preset.name);
              b.type = "button";
              b.setAttribute("aria-pressed", String(AGENT_IDS.every((a) => leaderRoles[a] === preset.roles[a])));
              b.onclick = () => {
                Object.assign(leaderRoles, preset.roles);
                renderDynamic();
              };
              presetBar.appendChild(b);
            });
            roundsWrap.classList.remove("hidden");
            roundsLabel.textContent = "最大统筹协调轮数";
            roundsInput.value = String(roundsByMode.leader);
            spin.sync();
          } else {
            promptLabel.textContent = "公共背景 / 总任务（可选，留空时按下方各自独立任务执行）";
            promptInput.placeholder = "可选：填写公共项目背景或统一目标；若下方某 AI 任务留空，则默认执行此处总任务（适合多方案赛马对比）…";
            presetWrap.classList.add("hidden");
            roundsWrap.classList.add("hidden");
          }

          agentCardsWrap.replaceChildren();
          const rosterBox = el("div", "coding-roster-list");
          const activeCount = mode === "serial"
            ? AGENT_IDS.filter((a) => serialRoles[a] !== "skip").length
            : mode === "leader"
              ? AGENT_IDS.filter((a) => leaderRoles[a] !== "skip").length
              : AGENT_IDS.filter((a) => parallelActive[a]).length;
          const rosterHead = el("div", "coding-roster-head");
          rosterHead.append(
            el("span", "coding-roster-title", mode === "parallel" ? "并行分支与专属任务分配" : "成员角色与权限配置"),
            el("span", "coding-roster-count", `${activeCount} / ${AGENT_IDS.length} 参与`),
          );
          rosterBox.appendChild(rosterHead);

          AGENT_IDS.forEach((id) => {
            const row = el("div", "coding-roster-row");
            const top = el("div", "agent-config-head");
            const who = el("div", "role-agent");
            const nameWrap = el("div", "role-agent-copy");
            const modelInfo = typeof readAgentModel === "function" && typeof ModelMenu !== "undefined"
              ? ModelMenu.describe(id, readAgentModel(id))
              : { name: "默认模型", effort: "" };
            nameWrap.append(
              el("span", "role-agent-name", NAMES[id]),
              el("span", "role-agent-model", [modelInfo.name, modelInfo.effort].filter(Boolean).join(" · ")),
            );
            who.append(agentAvatar(id), nameWrap);
            const controls = el("div", "agent-config-controls");

            let participating = true;
            if (mode === "serial") {
              const role = serialRoles[id];
              participating = role !== "skip";
              controls.appendChild(customSelect({
                ariaLabel: `${NAMES[id]} 的协作角色`,
                value: role,
                options: SERIAL_ROLES.map((opt) => ({ value: opt.id, label: opt.label, tone: opt.id, desc: opt.desc })),
                cls: "coding-select-role",
                onChange: (next) => {
                  serialRoles[id] = next;
                  renderDynamic();
                },
              }));
              if (participating) {
                controls.appendChild(buildPermSelect(id, agentPerms.serial[id], ROLE_BY_ID[role]?.defaultPerm || "edit", true));
              }
            } else if (mode === "leader") {
              const role = leaderRoles[id];
              participating = role !== "skip";
              controls.appendChild(customSelect({
                ariaLabel: `${NAMES[id]} 的领导模式身份`,
                value: role,
                options: LEADER_ROLES.map((opt) => ({ value: opt.id, label: opt.label, tone: opt.id, desc: opt.desc })),
                cls: "coding-select-role",
                onChange: (next) => {
                  if (next === "leader") {
                    AGENT_IDS.forEach((other) => {
                      if (other !== id && leaderRoles[other] === "leader") leaderRoles[other] = "worker";
                    });
                  }
                  leaderRoles[id] = next;
                  renderDynamic();
                },
              }));
              if (participating) {
                controls.appendChild(buildPermSelect(id, agentPerms.leader[id], ROLE_BY_ID[role]?.defaultPerm || "edit", true));
              }
            } else {
              participating = Boolean(parallelActive[id]);
              const toggle = el("button", "parallel-pill-toggle");
              toggle.type = "button";
              toggle.setAttribute("aria-pressed", String(participating));
              toggle.setAttribute("aria-label", `让 ${NAMES[id]} 参与并行开发`);
              toggle.append(makeDot(participating ? "coder" : "skip"), el("span", "", participating ? "独立 Worktree" : "不参与"));
              toggle.onclick = () => {
                parallelActive[id] = !parallelActive[id];
                renderDynamic();
              };
              controls.appendChild(toggle);
              if (participating) {
                controls.appendChild(buildPermSelect(id, agentPerms.parallel[id], "edit", false));
              }
            }

            row.classList.toggle("skipped", !participating);
            if (mode === "leader" && leaderRoles[id] === "leader") row.classList.add("is-leader");
            top.append(who, controls);
            row.appendChild(top);

            if (participating) {
              const noteWrap = el("div", "coding-roster-note");
              if (mode === "parallel") {
                const ta = el("textarea", "agent-task-input");
                ta.rows = 2;
                ta.value = agentNotes.parallel[id];
                ta.placeholder = `给 ${NAMES[id]} 的专属任务（将在独立分支开发；留空则沿用上方总任务）…`;
                ta.oninput = () => {
                  agentNotes.parallel[id] = ta.value;
                  updateValidation();
                };
                noteWrap.appendChild(ta);
              } else {
                const noteInput = el("input", "agent-note-input");
                noteInput.type = "text";
                noteInput.value = agentNotes[mode][id];
                if (mode === "leader") {
                  noteInput.placeholder = leaderRoles[id] === "leader"
                    ? `给总负责人 ${NAMES[id]} 的统筹要求（可选，如：先拆接口契约、要求成员跑完测试再汇报）`
                    : `给成员 ${NAMES[id]} 的擅长方向或约束（可选，总负责人派活时会参考，如：负责前端与样式）`;
                } else {
                  noteInput.placeholder = `给 ${NAMES[id]}（${ROLE_BY_ID[serialRoles[id]]?.short || ""}）的额外提示（可选，如：保持向后兼容、重点检查边界条件）`;
                }
                noteInput.oninput = () => {
                  agentNotes[mode][id] = noteInput.value;
                };
                noteWrap.appendChild(noteInput);
              }
              row.appendChild(noteWrap);
            }
            rosterBox.appendChild(row);
          });
          agentCardsWrap.appendChild(rosterBox);

          updateValidation();
        }

        promptInput.oninput = updateValidation;
        form.append(modePicker, gitBar, isoWrap, promptWrap, presetWrap, agentCardsWrap, flowPreview, roundsWrap);
        body.appendChild(form);
        renderDynamic();
      },
    });
    if (!ok) return;

    const payload = {
      room_id: targetRoom,
      mode,
      prompt: promptInput.value.trim(),
      workspace,
    };
    const notesOut = {};
    const permsOut = {};

    if (mode === "serial") {
      const activeRoles = Object.fromEntries(
        AGENT_IDS.filter((a) => serialRoles[a] && serialRoles[a] !== "skip").map((a) => [a, serialRoles[a]])
      );
      payload.agents = Object.keys(activeRoles);
      payload.roles = activeRoles;
      payload.rounds = roundsByMode.serial;
      payload.isolated = isolated;
      payload.agents.forEach((a) => {
        if (agentNotes.serial[a].trim()) notesOut[a] = agentNotes.serial[a].trim();
        if (agentPerms.serial[a] && agentPerms.serial[a] !== "default") permsOut[a] = agentPerms.serial[a];
      });
    } else if (mode === "leader") {
      const activeRoles = Object.fromEntries(
        AGENT_IDS.filter((a) => leaderRoles[a] && leaderRoles[a] !== "skip").map((a) => [a, leaderRoles[a]])
      );
      payload.agents = Object.keys(activeRoles);
      payload.roles = activeRoles;
      payload.rounds = roundsByMode.leader;
      payload.isolated = isolated;
      payload.agents.forEach((a) => {
        if (agentNotes.leader[a].trim()) notesOut[a] = agentNotes.leader[a].trim();
        if (agentPerms.leader[a] && agentPerms.leader[a] !== "default") permsOut[a] = agentPerms.leader[a];
      });
    } else {
      payload.agents = AGENT_IDS.filter((a) => parallelActive[a]);
      payload.agents.forEach((a) => {
        if (agentNotes.parallel[a].trim()) notesOut[a] = agentNotes.parallel[a].trim();
        if (agentPerms.parallel[a] && agentPerms.parallel[a] !== "default") permsOut[a] = agentPerms.parallel[a];
      });
    }
    if (Object.keys(notesOut).length) payload.agent_prompts = notesOut;
    if (Object.keys(permsOut).length) payload.permissions = permsOut;

    try {
      const task = await api("/api/coding/tasks", { method: "POST", body: payload });
      selectedTaskId = task.id;
      showToast(`已启动${MODE_LABEL[mode]}任务`, "success");
      refreshBadgeAndRoomCard();
      if ($("main").dataset.view === "coding") renderView($("#view-coding"));
    } catch (err) {
      showToast("启动协作写代码失败：" + err.message, "error");
    }
  }

  async function renderView(container) {
    const rev = ++viewRenderRev;
    const tok = viewTok;
    const [git, tasks, rooms] = await Promise.all([
      api("/api/coding/git"),
      api("/api/coding/tasks"),
      api("/api/rooms"),
    ]);
    if (tok !== viewTok || rev !== viewRenderRev) return;
    roomList = rooms;
    container.replaceChildren();

    // 顶栏 Git 状态与快捷操作
    const header = el("div", "coding-header-bar");
    const meta = el("div", "coding-git-meta");
    const gitPill = el("span", "git-pill");
    gitPill.append(icon("git-branch"));
    if (git.is_git && !git.error) {
      gitPill.dataset.state = git.dirty ? "dirty" : "clean";
      gitPill.appendChild(el("span", "", `分支 ${git.branch} · ${git.dirty ? "主工作区有未提交改动" : "主工作区干净"}`));
    } else {
      gitPill.dataset.state = "error";
      gitPill.appendChild(el("span", "", git.error || "非 Git 仓库"));
    }
    const awaiting = tasks.filter((t) => t.status === "awaiting_review").length;
    meta.appendChild(gitPill);
    if (awaiting) {
      const waitPill = el("span", "coding-status-pill", `${awaiting} 个并行任务待确认合并`);
      waitPill.dataset.status = "awaiting_review";
      meta.appendChild(waitPill);
    }

    const actions = el("div", "coding-header-actions");
    const btnNew = el("button", "primary");
    btnNew.type = "button";
    btnNew.append(icon("code"), el("span", "", "发起协作写代码"));
    btnNew.onclick = () => openModal("serial");
    const btnRefresh = el("button");
    btnRefresh.type = "button";
    btnRefresh.append(icon("restore"), el("span", "", "刷新"));
    btnRefresh.onclick = () => renderView(container).catch(() => {});
    actions.append(btnRefresh, btnNew);
    header.append(meta, actions);
    container.appendChild(header);

    if (!tasks.length) {
      const empty = el("div", "coding-empty");
      empty.append(
        el("h2", "", "第二期 · 协作写代码"),
        el("p", "muted", "串行模式支持多角色流水线与总控领导模式（支持每个 AI 自定义权限与额外提示）；并行模式无需分配角色，直接给每个 AI 布置独立任务并隔离合并。"),
      );
      const grid = el("div", "coding-empty-modes coding-empty-modes-3");

      const m1 = el("div", "coding-mode-card");
      const h1 = el("h3"); h1.append(icon("code"), el("span", "", "串行 · 多角色流水线"));
      const b1 = el("button", "primary", "发起流水线"); b1.type = "button";
      b1.onclick = () => openModal("serial");
      m1.append(h1, el("p", "", "自由组合规划、编写、测试、评审、文档角色，并可为每位 AI 补充额外提示与权限，未通过自动回炉修改。"), b1);

      const m2 = el("div", "coding-mode-card");
      const h2 = el("h3"); h2.append(icon("crown"), el("span", "", "串行 · 领导模式"));
      const b2 = el("button", "", "发起领导模式"); b2.type = "button";
      b2.onclick = () => openModal("leader");
      m2.append(h2, el("p", "", "选定 1 位总负责人统领全局并通过消息总线派活，成员落地后回传精简汇报，进行中你可随时插话提建议。"), b2);

      const m3 = el("div", "coding-mode-card");
      const h3 = el("h3"); h3.append(icon("git-branch"), el("span", "", "并行 · 独立任务"));
      const b3 = el("button", "", "发起并行开发"); b3.type = "button";
      b3.disabled = !git.is_git || Boolean(git.error);
      b3.onclick = () => openModal("parallel");
      m3.append(h3, el("p", "", "直接为每个 AI 布置独立任务（或共用总目标赛马），各占独立 git worktree 分支互不干扰，审阅 Diff 后逐个合并。"), b3);

      grid.append(m1, m2, m3);
      empty.appendChild(grid);
      container.appendChild(empty);
      return;
    }

    const filterSpecs = [
      { id: "all", label: "全部", match: () => true },
      { id: "running", label: "进行中", match: (t) => t.status === "running" },
      { id: "review", label: "待合并", match: (t) => t.status === "awaiting_review" },
      { id: "done", label: "已结束", match: (t) => ["completed", "failed", "cancelled"].includes(t.status) },
    ];
    const activeFilter = filterSpecs.find((f) => f.id === taskFilter) || filterSpecs[0];
    const filteredTasks = tasks.filter(activeFilter.match);

    if (!selectedTaskId || !tasks.some((t) => t.id === selectedTaskId)) {
      selectedTaskId = (filteredTasks[0] || tasks[0]).id;
    }

    const layout = el("div", "coding-workspace");
    const listCol = el("div", "coding-task-list");
    const detailCol = el("div", "coding-detail");

    const listHead = el("div", "coding-task-list-head");
    listHead.append(
      el("span", "coding-task-list-title", "协作任务"),
      el("span", "coding-roster-count", `${filteredTasks.length} / ${tasks.length}`),
    );
    const filterBar = el("div", "coding-task-filters");
    filterBar.setAttribute("role", "tablist");
    filterSpecs.forEach((f) => {
      const cnt = tasks.filter(f.match).length;
      const b = el("button", "coding-filter-pill" + (f.id === activeFilter.id ? " active" : ""));
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(f.id === activeFilter.id));
      b.append(el("span", "", f.label));
      if (cnt > 0 && f.id !== "all") b.appendChild(el("span", "coding-filter-cnt", String(cnt)));
      b.onclick = () => {
        if (taskFilter === f.id) return;
        taskFilter = f.id;
        const nextList = tasks.filter(f.match);
        if (nextList.length && !nextList.some((x) => x.id === selectedTaskId)) {
          selectedTaskId = nextList[0].id;
          selectedAgent = null;
        }
        renderView(container).catch(() => {});
      };
      filterBar.appendChild(b);
    });

    const itemsBox = el("div", "coding-task-items");
    if (!filteredTasks.length) {
      itemsBox.appendChild(el("div", "coding-task-empty muted", `「${activeFilter.label}」下暂无协作任务`));
    } else {
      filteredTasks.forEach((t) => {
        const item = el("button", "coding-task-item" + (t.id === selectedTaskId ? " active" : ""));
        item.type = "button";
        const top = el("div", "coding-task-top");
        const topLeft = el("div", "coding-task-pills");
        topLeft.append(modePill(t.mode), statusPill(t.status));
        top.append(topLeft, el("span", "coding-task-time", fmtShortTime(t.created)));

        const foot = el("div", "coding-task-foot");
        const avStack = el("div", "coding-mini-avatars");
        (t.agents || []).forEach((a) => {
          const av = agentAvatar(a);
          av.title = NAMES[a] || a;
          avStack.appendChild(av);
        });
        const roster = (t.agents || []).map((a) => {
          if (t.mode === "parallel") return NAMES[a] || a;
          const r = t.roles?.[a];
          const s = ROLE_BY_ID[r]?.short;
          return s ? `${NAMES[a] || a}(${s})` : (NAMES[a] || a);
        }).join(" · ");
        foot.append(avStack, el("span", "coding-task-roster", roster));

        item.append(
          top,
          el("div", "coding-task-prompt", t.prompt),
          foot,
        );
        item.onclick = () => {
          if (selectedTaskId === t.id) return;
          selectedTaskId = t.id;
          selectedAgent = null;
          renderView(container).catch(() => {});
        };
        itemsBox.appendChild(item);
      });
    }
    listCol.append(listHead, filterBar, itemsBox);

    detailCol.appendChild(el("p", "muted", "正在加载 Diff 与协作详情…"));
    layout.append(listCol, detailCol);
    container.appendChild(layout);

    const detail = await api(`/api/coding/tasks/${encodeURIComponent(selectedTaskId)}`);
    if (tok !== viewTok || rev !== viewRenderRev) return;
    drawDetail(detailCol, detail, git, container);
  }

  function drawDetail(detailCol, task, git, container) {
    detailCol.replaceChildren();
    const head = el("div", "coding-detail-head");
    const titleBox = el("div", "coding-detail-title");
    const badges = el("div", "coding-detail-badges");
    badges.append(modePill(task.mode), statusPill(task.status));
    if (task.mode !== "parallel" && task.worktree_mode) {
      const wtTag = el("span", "git-pill", task.worktree_mode === "worktree" ? "隔离 Worktree" : "直写主工作区");
      wtTag.dataset.state = task.worktree_mode === "worktree" ? "clean" : "dirty";
      badges.appendChild(wtTag);
    }
    if (task.base_branch) badges.appendChild(el("span", "git-pill", `基准分支：${task.base_branch}`));
    const link = roomLink(task.room_id);
    if (link) badges.appendChild(link);
    titleBox.append(badges, el("h2", "", task.prompt));
    if (task.summary) titleBox.appendChild(el("p", "muted", task.summary));
    if (task.error) titleBox.appendChild(el("p", "error", "错误：" + task.error));
    head.appendChild(titleBox);

    const hasPendingWorktrees = (task.candidates || []).some((c) => c.worktree_path || (c.status === "ready" && c.branch));
    if (hasPendingWorktrees) {
      const cleanup = el("button", "danger");
      cleanup.type = "button";
      cleanup.append(icon("trash"), el("span", "", "清理全部未合并分支"));
      cleanup.onclick = async () => {
        const ok = await confirmDialog("清理未合并的并行分支？", [
          "将删除该任务下所有尚未合并的 git worktree 目录和临时分支，不可恢复。",
          "已合并到主分支的代码不受影响。",
        ], "确认清理");
        if (!ok) return;
        try {
          await api(`/api/coding/tasks/${encodeURIComponent(task.id)}/cleanup?${wsQuery()}`, { method: "POST" });
          showToast("已清理未合并的 worktree 分支", "success");
          refreshBadgeAndRoomCard();
          renderView(container).catch(() => {});
        } catch (err) {
          showToast("清理失败：" + err.message, "error");
        }
      };
      head.appendChild(cleanup);
    }
    detailCol.appendChild(head);

    const candidates = task.candidates || [];
    if (!candidates.length) {
      detailCol.appendChild(el("p", "muted", "暂无参与者记录。"));
      return;
    }
    if (!selectedAgent || !candidates.some((c) => c.agent === selectedAgent)) {
      selectedAgent = (candidates.find((c) => c.status === "ready" && c.branch) || candidates[0]).agent;
    }

    const tabs = el("div", "coding-cand-tabs");
    candidates.forEach((c) => {
      const tab = el("button", "coding-cand-tab" + (c.agent === selectedAgent ? " active" : ""));
      tab.type = "button";
      const plus = (c.files || []).reduce((s, f) => s + (f.added || 0), 0);
      const minus = (c.files || []).reduce((s, f) => s + (f.deleted || 0), 0);
      tab.append(agentAvatar(c.agent), el("span", "", NAMES[c.agent] || c.agent));
      if (task.mode !== "parallel") tab.appendChild(rolePill(c.role));
      tab.appendChild(candStatusPill(c, task));
      if (plus || minus) {
        const stat = el("span", "card-meta");
        stat.append(el("span", "diff-plus", `+${plus}`), document.createTextNode(" "), el("span", "diff-minus", `-${minus}`));
        tab.appendChild(stat);
      }
      tab.onclick = () => {
        selectedAgent = c.agent;
        drawDetail(detailCol, task, git, container);
      };
      tabs.appendChild(tab);
    });
    detailCol.appendChild(tabs);

    const cand = candidates.find((c) => c.agent === selectedAgent) || candidates[0];
    const bar = el("div", "coding-cand-bar");
    const info = el("div", "coding-cand-info");
    if (task.mode !== "parallel") info.appendChild(rolePill(cand.role));
    const pTag = permTag(cand.permission || task.permissions?.[cand.agent]);
    if (pTag) info.appendChild(pTag);
    info.appendChild(candStatusPill(cand, task));
    if (cand.branch) info.appendChild(el("span", "coding-branch-code", cand.branch));
    if (cand.files?.length) info.appendChild(el("span", "muted", `${cand.files.length} 个文件改动`));
    const preview = cand.merge_preview;
    if (cand.status === "ready" && cand.branch && preview?.supported) {
      const prePill = el("span", "coding-status-pill");
      if (!preview.can_merge) {
        prePill.textContent = preview.conflicts?.length ? `预检冲突(${preview.conflicts.length})` : "预检未通过";
        prePill.dataset.status = "error";
      } else if (task.repo_dirty || preview.dirty) {
        prePill.textContent = "主工作区未提交";
        prePill.dataset.status = "awaiting_review";
      } else {
        prePill.textContent = "预检可无冲突合并";
        prePill.dataset.status = "completed";
      }
      info.appendChild(prePill);
    }
    bar.appendChild(info);

    if (cand.status === "ready" && cand.branch) {
      const acts = el("div", "coding-cand-actions");
      const mergeBtn = el("button", "primary");
      mergeBtn.type = "button";
      mergeBtn.append(icon("git-merge"), el("span", "", "确认合并到当前分支"));
      if (preview?.supported && !preview.can_merge) mergeBtn.disabled = true;
      mergeBtn.onclick = async () => {
        const filesSummary = (cand.files || []).slice(0, 8).map((f) => `${f.status} ${f.path}`).join("、");
        const targetBranch = preview?.target_branch || task.repo_branch || git.branch || task.base_branch || "当前分支";
        const targetHead = preview?.target_head || task.repo_head || null;
        const candSha = preview?.candidate_sha || cand.head_sha || null;
        const ok = await confirmDialog(`合并 ${NAMES[cand.agent]} 的隔离修改？`, [
          `来源分支：${cand.branch}${candSha ? " (" + candSha.slice(0, 7) + ")" : ""}`,
          `目标分支：${targetBranch}${targetHead ? " (" + targetHead.slice(0, 7) + ")" : ""}`,
          `涉及文件（${(cand.files || []).length} 个）：${filesSummary || "见 Diff"}`,
          "合并前将校验目标分支与候选提交未发生变化；如遇冲突会自动中止，不会破坏主工作区。",
        ], "确认合并", { primary: true });
        if (!ok) return;
        mergeBtn.disabled = true;
        try {
          const res = await api(`/api/coding/tasks/${encodeURIComponent(task.id)}/candidates/${cand.agent}/merge?${wsQuery()}`, {
            method: "POST",
            body: {
              expected_branch: preview?.target_branch || task.repo_branch || null,
              expected_base_head: targetHead,
              expected_candidate_sha: candSha,
            },
          });
          showToast(`已合并到当前分支（提交 ${res.commit}）`, "success");
          refreshBadgeAndRoomCard();
          renderView(container).catch(() => {});
        } catch (err) {
          mergeBtn.disabled = false;
          showToast("合并未完成：" + err.message, "error");
          renderView(container).catch(() => {});
        }
      };

      const discardBtn = el("button", "danger");
      discardBtn.type = "button";
      discardBtn.append(icon("trash"), el("span", "", "放弃并清理"));
      discardBtn.onclick = async () => {
        const ok = await confirmDialog(`放弃隔离分支 ${cand.branch}？`, [
          `将删除分支 ${cand.branch} 及其隔离 worktree（彻底撤销本次修改），不可恢复。`,
        ], "放弃并清理");
        if (!ok) return;
        try {
          await api(`/api/coding/tasks/${encodeURIComponent(task.id)}/candidates/${cand.agent}/discard?${wsQuery()}`, { method: "POST" });
          showToast(`已清理 ${NAMES[cand.agent]} 的隔离 worktree`, "success");
          refreshBadgeAndRoomCard();
          renderView(container).catch(() => {});
        } catch (err) {
          showToast("清理失败：" + err.message, "error");
        }
      };
      acts.append(discardBtn, mergeBtn);
      bar.appendChild(acts);
    }
    detailCol.appendChild(bar);

    if (cand.status === "ready" && cand.branch && preview?.supported && !preview.can_merge) {
      const warnBox = el("div", "coding-conflict-banner");
      const filesTxt = preview.conflicts?.length ? `冲突文件：${preview.conflicts.join("、")}` : (preview.error || "与当前 HEAD 存在冲突");
      warnBox.append(el("strong", "", "合并预检冲突"), el("span", "", `${filesTxt}。合并操作未触碰主工作区；请先处理冲突分支或放弃该分支。`));
      detailCol.appendChild(warnBox);
    }

    const assignedNote = (cand.agent_prompt || task.agent_prompts?.[cand.agent] || "").trim();
    if (assignedNote) {
      const noteBox = el("div", "coding-note-banner");
      const label = task.mode === "parallel" ? "专属任务" : (cand.role === "leader" ? "统筹要求" : "额外提示");
      noteBox.append(el("strong", "", label), el("span", "", assignedNote));
      detailCol.appendChild(noteBox);
    }

    if (cand.error) detailCol.appendChild(el("p", "error", "错误：" + cand.error));
    if (cand.summary) {
      const box = el("div", "coding-summary-box markdown-content");
      renderMarkdown(box, cand.summary);
      detailCol.appendChild(box);
    }

    let diffEl = null;
    if (cand.diff_text) {
      diffEl = renderDiff(cand.diff_text, cand.files || []);
    }

    if (cand.files?.length) {
      const filesWrap = el("div", "diff-files");
      cand.files.forEach((f) => {
        const chip = el("button", "diff-file-chip");
        chip.type = "button";
        const st = el("span", "diff-file-status", f.status || "M");
        st.dataset.code = (f.status || "M").slice(0, 1);
        chip.append(st, el("span", "", f.path));
        if (f.added) chip.appendChild(el("span", "diff-plus", `+${f.added}`));
        if (f.deleted) chip.appendChild(el("span", "diff-minus", `-${f.deleted}`));
        chip.onclick = () => {
          const target = diffEl?.querySelector(`.diff-file-card[data-path="${CSS.escape(f.path)}"]`);
          if (target) {
            target.open = true;
            target.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
        };
        filesWrap.appendChild(chip);
      });
      detailCol.appendChild(filesWrap);
    }

    if (diffEl) {
      detailCol.appendChild(diffEl);
    } else if (cand.status === "running" || cand.status === "pending") {
      detailCol.appendChild(el("p", "muted", "该 AI 正在执行中，完成后将在此处展示产出与 Diff…"));
    } else if (cand.role === "planner") {
      detailCol.appendChild(el("p", "muted", "规划架构师仅做方案拆解；实际代码 Diff 请切换至编写者标签查看。"));
    } else if (cand.role === "reviewer") {
      detailCol.appendChild(el("p", "muted", "评审者仅做代码审查；代码 Diff 请切换至编写者标签查看。"));
    } else if (cand.role === "worker") {
      const lead = candidates.find((c) => c.role === "leader");
      detailCol.appendChild(el("p", "muted", `成员已向总负责人汇报；完整工作区汇总 Diff 请切换至 ${lead ? NAMES[lead.agent] : "总负责人"} 标签查看。`));
    }
  }

  function onTaskEvent(task) {
    refreshBadgeAndRoomCard();
    if ($("main").dataset.view === "coding") {
      if (!selectedTaskId || selectedTaskId === task.id) selectedTaskId = task.id;
      renderView($("#view-coding")).catch(() => {});
    }
  }

  function openTask(id) {
    selectedTaskId = id;
    showView("coding");
  }

  return { openModal, renderView, refreshBadgeAndRoomCard, onTaskEvent, renderDiff, openTask };
})();
