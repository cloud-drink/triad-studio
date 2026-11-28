// 输入框 @ 与 / 即时候选。
// attachAutocomplete(input, { onSubmit, onChange }) 接管输入框的回车：
// 候选打开时回车/Tab 只选中不发送（Shift+回车照常换行）；中文输入法组字期间不处理键盘与候选。
// Esc 关掉候选后，光标移到另一个 @ / / 位置时会重新弹出。
const MENTIONS = [
  { name: "@claude", desc: "Claude" },
  { name: "@codex", desc: "Codex" },
  { name: "@agy", desc: "Antigravity" },
  { name: "@全部", desc: "三位一起" },
];
const COMMANDS = [
  { name: "/讨论", insert: "/讨论 ", hint: "问题 轮数=3", desc: "三方结构化讨论" },
  { name: "/写代码", insert: "/写代码 ", hint: "任务 轮数=2", desc: "串行多角色流水线" },
  { name: "/领导写代码", insert: "/领导写代码 ", hint: "任务 @老大 轮数=3", desc: "总负责人统筹 @ 成员协作" },
  { name: "/并行写代码", insert: "/并行写代码 ", hint: "任务", desc: "独立 git worktree 并行开发" },
];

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
  let composing = false, dismissed = null;  // dismissed：按 Esc 时所在的候选位置 {kind, from}
  let newMentionFrom = null;

  // 当前光标处的候选上下文：{kind, from, to, prefix} 或 null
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
      // 新提及只替换实际输入的部分。编辑已有的完整提及时，允许替换整个提及。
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
      if (it.hint) { const h = document.createElement("span"); h.className = "ac-hint"; h.textContent = it.hint; row.appendChild(h); }
      const desc = document.createElement("span"); desc.className = "ac-desc"; desc.textContent = it.desc;
      row.appendChild(desc);
      row.onmousedown = (e) => e.preventDefault();  // 不让输入框失焦
      row.onclick = () => pick(i);
      popup.appendChild(row);
    });
    popup.classList.toggle("hidden", !items.length);
    input.setAttribute("aria-activedescendant", `${popup.id}-${active}`);
  }

  function refresh() {
    if (composing || document.activeElement !== input) { if (!composing) close(); return; }
    const ctx = context();
    if (ctx?.kind !== "mention" || ctx.from !== newMentionFrom) newMentionFrom = null;
    // 离开了按 Esc 的那个位置（换了位置或不在候选处）就不再压着
    if (dismissed && (!ctx || ctx.kind !== dismissed.kind || ctx.from !== dismissed.from)) dismissed = null;
    if (!ctx || dismissed) { close(); return; }
    const p = ctx.prefix.toLowerCase();
    const list = (ctx.kind === "command" ? COMMANDS : MENTIONS).filter((x) => x.name.toLowerCase().startsWith(p));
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
      input.setSelectionRange(start, start + hint.split(/\s/)[0].length);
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
    // 组字中（含 Safari 组字结束后紧跟的 229 回车）：交给输入法，绝不发送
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
