// 输入框 @ 与 / 即时候选（支持中英文别名、分类徽标与动态项目 Skill 列表）。
// attachAutocomplete(input, { onSubmit, onChange }) 接管输入框的回车：
// 候选打开时回车/Tab 只选中不发送（Shift+回车照常换行）；中文输入法组字期间不处理键盘与候选。
// Esc 关掉候选后，光标移到另一个 @ / / 位置时会重新弹出。
const MENTIONS = [
  { name: "@claude", desc: "Claude" },
  { name: "@codex", desc: "Codex" },
  { name: "@agy", desc: "Antigravity" },
  { name: "@全部", desc: "三位一起" },
];
let COMMANDS = [
  { name: "/讨论", aliases: [], category: "协作", insert: "/讨论 ", hint: "问题 轮数=3", desc: "三方结构化讨论并沉淀结论" },
  { name: "/写代码", aliases: [], category: "协作", insert: "/写代码 ", hint: "任务 轮数=2", desc: "串行多角色流水线（默认隔离 Worktree）" },
  { name: "/领导写代码", aliases: [], category: "协作", insert: "/领导写代码 ", hint: "任务 @老大 轮数=3", desc: "总负责人通过消息总线统筹协作（支持中途插话）" },
  { name: "/并行写代码", aliases: [], category: "协作", insert: "/并行写代码 ", hint: "任务", desc: "独立 git worktree 并行开发" },
  { name: "/压缩", aliases: ["/compact"], category: "上下文", insert: "/压缩 ", hint: "@ai 保留重点", desc: "压缩摘要并重置窗口，释放上下文限额" },
  { name: "/清空", aliases: ["/clear", "/reset", "/new"], category: "上下文", insert: "/清空 ", hint: "@ai", desc: "重置 AI 会话上下文与窗口计量" },
  { name: "/上下文", aliases: ["/context", "/cost"], category: "上下文", insert: "/上下文", hint: "", desc: "查看三位 AI 上下文窗口占用与限额" },
  { name: "/状态", aliases: ["/status"], category: "工具", insert: "/状态", hint: "", desc: "查看讨论室权限、模型、进程与 Git 状态" },
  { name: "/权限", aliases: ["/perm"], category: "工具", insert: "/权限 ", hint: "只读|修改|完全", desc: "快速切换对话权限级别" },
  { name: "/diff", aliases: [], category: "工具", insert: "/diff", hint: "", desc: "查看当前工作区 Git 改动清单" },
  { name: "/评审", aliases: ["/review"], category: "开发", insert: "/评审 ", hint: "@ai 评审重点", desc: "针对当前工作区改动发起只读评审" },
  { name: "/规划", aliases: ["/plan"], category: "开发", insert: "/规划 ", hint: "@ai 需求目标", desc: "只读架构拆解与实施计划" },
  { name: "/记忆", aliases: ["/memory"], category: "知识", insert: "/记忆 ", hint: "关键词", desc: "检索工作区共享记忆" },
  { name: "/扩展", aliases: ["/skills", "/plugins", "/mcp"], category: "扩展", insert: "/扩展", hint: "", desc: "查看项目与全局 Skill / Plugin / MCP" },
  { name: "/技能", aliases: ["/skill"], category: "扩展", insert: "/技能 ", hint: "技能名 @ai 任务", desc: "按名称调用项目或全局 Skill" },
  { name: "/帮助", aliases: ["/help"], category: "工具", insert: "/帮助", hint: "", desc: "显示全部可用 / 命令速查" },
];

function setDynamicCommands(builtin, skills) {
  const base = Array.isArray(builtin) && builtin.length ? builtin : COMMANDS.filter((c) => !c.scope);
  const extra = Array.isArray(skills) ? skills : [];
  COMMANDS = [...base, ...extra];
}

function attachAutocomplete(input, { onSubmit, onChange } = {}) {
  const popup = document.createElement("div");
  popup.id = input.id + "-suggestions";
  popup.className = "ac-popup hidden";
  popup.setAttribute("role", "listbox");
  popup.setAttribute("aria-label", "输入候选");
  input.setAttribute("aria-controls", popup.id);
  input.setAttribute("aria-autocomplete", "list");
  input.form.appendChild(popup);

  let items = [], active = 0, range = null, kind = null;
  let composing = false, dismissed = null;
  let newMentionFrom = null;

  function context() {
    const v = input.value, caret = input.selectionStart;
    if (caret == null || caret !== input.selectionEnd) return null;
    const lead = v.length - v.trimStart().length;
    if (v[lead] === "/" && caret > lead && !/\s/.test(v.slice(lead, caret))) {
      const word = v.slice(lead).match(/^\S*/)[0];
      return { kind: "command", from: lead, to: lead + word.length, prefix: v.slice(lead, caret) };
    }
    const m = v.slice(0, caret).match(/[@＠]([A-Za-z]*|全(?:部)?)$/);
    if (m) {
      const from = caret - m[0].length;
      const after = v.slice(caret);
      const rest = after.match(/^(?:[A-Za-z]+|全(?:部)?|部)/)?.[0] || "";
      const prefix = "@" + m[1];
      if (newMentionFrom !== from && /[A-Za-z0-9_.]/.test(v[from - 1] || "") &&
          /^[\w-]+\.[A-Za-z0-9]/.test(m[1] + after)) return null;
      const whole = (prefix + rest).toLowerCase();
      const existing = newMentionFrom !== from && MENTIONS.some((it) => it.name === whole) &&
        !/^(?:[\d_]|\.[A-Za-z0-9])/.test(after.slice(rest.length));
      return { kind: "mention", from, to: caret + (existing ? rest.length : 0), prefix };
    }
    return null;
  }

  function close() {
    popup.classList.add("hidden");
    popup.textContent = "";
    input.removeAttribute("aria-activedescendant");
    items = []; range = null; kind = null;
  }
  const isOpen = () => items.length > 0;

  function render() {
    popup.textContent = "";
    items.forEach((it, i) => {
      const row = document.createElement("div");
      row.className = "ac-item" + (i === active ? " active" : "");
      row.id = `${popup.id}-${i}`;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(i === active));
      const name = document.createElement("span"); name.className = "ac-name"; name.textContent = it.name;
      row.appendChild(name);
      if (it.aliases?.length) {
        const al = document.createElement("span"); al.className = "ac-alias"; al.textContent = it.aliases[0];
        row.appendChild(al);
      }
      if (it.hint) { const h = document.createElement("span"); h.className = "ac-hint"; h.textContent = it.hint; row.appendChild(h); }
      const desc = document.createElement("span"); desc.className = "ac-desc"; desc.textContent = it.desc;
      row.appendChild(desc);
      if (it.category) {
        const cat = document.createElement("span"); cat.className = "ac-cat"; cat.textContent = it.category;
        row.appendChild(cat);
      }
      row.onmousedown = (e) => e.preventDefault();
      row.onclick = () => pick(i);
      popup.appendChild(row);
    });
    popup.classList.toggle("hidden", !items.length);
    input.setAttribute("aria-activedescendant", `${popup.id}-${active}`);
    popup.querySelector(".ac-item.active")?.scrollIntoView({ block: "nearest" });
  }

  function matchCommand(cmd, prefix) {
    if (prefix === "/") return !cmd.scope || cmd.scope === "project";
    const p = prefix.toLowerCase();
    const q = p.slice(1);
    if (cmd.name.toLowerCase().startsWith(p)) return true;
    if ((cmd.aliases || []).some((a) => a.toLowerCase().startsWith(p))) return true;
    if (q.length >= 1 && (cmd.name.toLowerCase().includes(q) || (cmd.desc || "").toLowerCase().includes(q))) return true;
    return false;
  }

  function refresh() {
    if (composing || document.activeElement !== input) { if (!composing) close(); return; }
    const ctx = context();
    if (ctx?.kind !== "mention" || ctx.from !== newMentionFrom) newMentionFrom = null;
    if (dismissed && (!ctx || ctx.kind !== dismissed.kind || ctx.from !== dismissed.from)) dismissed = null;
    if (!ctx || dismissed) { close(); return; }
    const p = ctx.prefix.toLowerCase();
    const list = (ctx.kind === "command"
      ? COMMANDS.filter((x) => matchCommand(x, p)).slice(0, 30)
      : MENTIONS.filter((x) => x.name.toLowerCase().startsWith(p)));
    if (!list.length) { close(); return; }
    const sameList = kind === ctx.kind && list.length === items.length && list.every((x, i) => x === items[i]);
    items = list; kind = ctx.kind; range = ctx;
    if (!sameList) active = 0;
    render();
  }

  function pick(i) {
    const it = items[i];
    if (!it || !range) return;
    const v = input.value;
    const after = v.slice(range.to);
    if (kind === "command") {
      const tail = after.trimStart();
      const hint = tail ? "" : (it.hint || "");
      const start = range.from + it.insert.length;
      input.value = v.slice(0, range.from) + it.insert + hint + tail;
      if (hint) input.setSelectionRange(start, start + hint.split(/\s/)[0].length);
      else input.setSelectionRange(start, start);
    } else {
      const prefix = /[A-Za-z0-9_.@＠]/.test(v[range.from - 1] || "") ? " " : "";
      const separator = /^[ \t]/.test(after) ? "" : " ";
      input.setRangeText(prefix + it.name + separator, range.from, range.to, "end");
      if (!separator) input.setSelectionRange(input.selectionStart + 1, input.selectionStart + 1);
      newMentionFrom = null;
    }
    close();
    if (onChange) onChange();
  }

  function openFor(trigger) {
    if (input.disabled || composing) return;
    input.focus();
    dismissed = null;
    const value = input.value;
    if (trigger === "/") {
      const first = value.search(/\S/);
      if (first >= 0 && value[first] === "/") input.setSelectionRange(first + 1, first + 1);
      else {
        input.value = value.trim() ? "/ " + value : "/";
        input.setSelectionRange(1, 1);
      }
    } else {
      const ctx = context();
      const from = ctx?.kind === "mention" ? ctx.from : input.selectionStart;
      const to = ctx?.kind === "mention" ? ctx.to : from;
      newMentionFrom = from;
      input.setRangeText("@", from, to, "end");
    }
    refresh();
    if (onChange) onChange();
  }

  input.addEventListener("compositionstart", () => { composing = true; close(); });
  input.addEventListener("compositionend", () => { composing = false; refresh(); });
  input.addEventListener("beforeinput", (e) => {
    if (composing || e.isComposing || e.inputType !== "insertText" || !/^[@＠]$/.test(e.data)) return;
    const from = input.selectionStart;
    dismissed = null;
    newMentionFrom = from;
    if (from !== input.selectionEnd && e.cancelable) {
      e.preventDefault();
      input.setRangeText(e.data, from, from, "end");
      refresh();
      if (onChange) onChange();
    }
  });
  input.addEventListener("input", (e) => {
    if (!composing && /^[@＠]$/.test(e.data)) {
      newMentionFrom = input.selectionStart - 1;
      dismissed = null;
    }
    refresh();
  });
  input.addEventListener("click", refresh);
  input.addEventListener("blur", close);
  input.addEventListener("keyup", (e) => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) refresh();
  });
  input.addEventListener("keydown", (e) => {
    if (composing || e.isComposing || e.keyCode === 229) { if (e.key === "Enter") e.preventDefault(); return; }
    if (isOpen()) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        active = (active + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
        render(); return;
      }
      if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") { e.preventDefault(); pick(active); return; }
      if (e.key === "Escape") { e.preventDefault(); dismissed = { kind: range.kind, from: range.from }; close(); return; }
    }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (onSubmit) onSubmit(); }
  });

  return { openFor };
}
