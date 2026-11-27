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
const COMMANDS = [{ name: "/讨论", insert: "/讨论 ", hint: "问题 轮数=3", desc: "三方结构化讨论" }];

function attachAutocomplete(input, { onSubmit, onChange } = {}) {
  const popup = document.createElement("div");
  popup.className = "ac-popup hidden";
  popup.setAttribute("role", "listbox");
  input.parentElement.appendChild(popup);

  let items = [], active = 0, range = null, kind = null;
  let composing = false, dismissed = null;  // dismissed：按 Esc 时所在的候选位置 {kind, from}

  // 当前光标处的候选上下文：{kind, from, to, prefix} 或 null
  function context() {
    const v = input.value, caret = input.selectionStart;
    if (caret == null || caret !== input.selectionEnd) return null;
    const lead = v.length - v.trimStart().length;
    if (v[lead] === "/" && caret > lead && !/\s/.test(v.slice(lead, caret))) {
      const word = v.slice(lead).match(/^\S*/)[0];
      return { kind: "command", from: lead, to: lead + word.length, prefix: v.slice(lead, caret) };
    }
    const m = v.slice(0, caret).match(/(^|\s)@([^\s@]*)$/);
    if (m) {
      const from = caret - m[2].length - 1;
      const rest = v.slice(caret).match(/^[^\s@]*/)[0];
      return { kind: "mention", from, to: caret + rest.length, prefix: "@" + m[2] };
    }
    return null;
  }

  function close() {
    popup.classList.add("hidden");
    popup.textContent = "";
    items = []; range = null; kind = null;
  }
  const isOpen = () => items.length > 0;

  function render() {
    popup.textContent = "";
    items.forEach((it, i) => {
      const row = document.createElement("div");
      row.className = "ac-item" + (i === active ? " active" : "");
      row.setAttribute("role", "option");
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
  }

  function refresh() {
    if (composing || document.activeElement !== input) { if (!composing) close(); return; }
    const ctx = context();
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
    let insert, selFrom, selTo;
    if (kind === "command") {
      insert = it.insert + (it.hint || "");
      const first = (it.hint || "").split(/\s/)[0];
      selFrom = range.from + it.insert.length; selTo = selFrom + first.length;  // 选中「问题」占位
    } else {
      insert = it.name + " ";
      selFrom = selTo = range.from + insert.length;
    }
    let after = v.slice(range.to);
    if (kind === "mention") after = after.replace(/^ /, "");  // 已补过空格，不要两个
    else if (after && !/^\s/.test(after)) after = " " + after;
    input.value = v.slice(0, range.from) + insert + after;
    input.setSelectionRange(selFrom, selTo);
    close();
    if (onChange) onChange();
  }

  input.addEventListener("compositionstart", () => { composing = true; close(); });
  input.addEventListener("compositionend", () => { composing = false; refresh(); });
  input.addEventListener("input", refresh);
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

  return { close, isOpen };
}
