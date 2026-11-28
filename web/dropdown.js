// 通用下拉菜单：同一时间只开一个；点外部或按 Esc 关闭。
// 用法：const dd = Dropdown.open(anchor, "ws-menu"); dd.body 里放内容；dd.close() 关闭；dd.closed 判断是否已关。
const Dropdown = (() => {
  let current = null;

  function close() {
    if (!current) return;
    const d = current; current = null;
    d.closed = true;
    d.anchor.setAttribute("aria-expanded", "false");
    d.anchor.removeAttribute("aria-controls");
    try { if (typeof d.root.hidePopover === "function" && d.root.matches(":popover-open")) d.root.hidePopover(); } catch {}
    d.root.remove();
    document.removeEventListener("mousedown", d.onDown, true);
    document.removeEventListener("keydown", d.onKey, true);
    document.removeEventListener("focusin", d.onFocus, true);
    window.removeEventListener("resize", d.onResize);
    window.removeEventListener("scroll", d.onScroll, true);
  }

  function place(d) {
    const r = d.anchor.getBoundingClientRect();
    const root = d.root;
    if (!r.width || r.bottom <= 0 || r.top >= window.innerHeight) { close(); return; }
    root.style.removeProperty("--dropdown-available");
    const below = window.innerHeight - r.bottom - 12, above = r.top - 12;
    const flip = (d.preferAbove || root.offsetHeight > below) && above > below;
    root.style.setProperty("--dropdown-available", Math.max(48, flip ? above : below) + "px");
    const w = root.offsetWidth;
    const h = root.offsetHeight;
    root.dataset.side = flip ? "top" : "bottom";
    root.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + "px";
    const rawTop = flip ? r.top - h - 4 : r.bottom + 4;
    root.style.top = Math.max(8, Math.min(rawTop, window.innerHeight - h - 8)) + "px";
  }

  function open(anchor, extraClass, { preferAbove = false } = {}) {
    const wasSame = current && current.anchor === anchor;
    close();
    if (wasSame) return null;  // 再点一次同一个按钮 = 关闭
    const root = document.createElement("div");
    root.className = "dropdown" + (extraClass ? " " + extraClass : "");
    root.id = "studio-dropdown";
    root.tabIndex = -1;
    const d = { anchor, root, body: root, closed: false, close, preferAbove };
    d.onDown = (e) => { if (!root.contains(e.target) && !anchor.contains(e.target)) close(); };
    d.onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        close();
        anchor.focus({ preventScroll: true });
        return;
      }
      if (e.target.matches?.("input, select, textarea")) return;
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
      if (!root.contains(e.target) && e.target !== anchor) return;
      const options = [...root.querySelectorAll("button:not(:disabled)")];
      if (!options.length) return;
      e.preventDefault();
      const currentIndex = options.indexOf(document.activeElement);
      const last = options.length - 1;
      const next = ({
        Home: 0, End: last, ArrowDown: currentIndex === last ? 0 : currentIndex + 1,
        ArrowUp: currentIndex <= 0 ? last : currentIndex - 1,
      })[e.key];
      options[next].focus();
    };
    d.onFocus = (e) => { if (!root.contains(e.target) && e.target !== anchor) close(); };
    d.onResize = () => place(d);
    d.onScroll = (e) => { if (e.target === window || !root.contains(e.target)) place(d); };
    document.addEventListener("mousedown", d.onDown, true);
    document.addEventListener("keydown", d.onKey, true);
    document.addEventListener("focusin", d.onFocus, true);
    window.addEventListener("resize", d.onResize);
    window.addEventListener("scroll", d.onScroll, true);
    // 挂在当前 showModal() <dialog> 内部（避免被模态对话框标为 inert 无法点选），
    // 同时用 popover="manual" + showPopover() 升至 Top Layer（突破 dialog 的 overflow 裁切与坐标偏移）
    if (typeof root.showPopover === "function") {
      root.setAttribute("popover", "manual");
    }
    const host = anchor.closest("dialog[open]") || document.body;
    host.appendChild(root);
    try { if (typeof root.showPopover === "function") root.showPopover(); } catch {}
    current = d;
    anchor.setAttribute("aria-expanded", "true");
    anchor.setAttribute("aria-controls", root.id);
    place(d);
    root.focus({ preventScroll: true });
    d.reposition = () => { if (!d.closed) place(d); };
    return d;
  }

  // 一行可点的菜单项
  function item(label, onPick, opts = {}) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "dropdown-item" + (opts.selected ? " selected" : "") + (opts.cls ? " " + opts.cls : "");
    const copy = el("span", "dropdown-copy");
    copy.appendChild(el("span", "dropdown-text", label));
    if (opts.detail) copy.appendChild(el("span", "dropdown-detail", opts.detail));
    if (opts.leading) b.appendChild(opts.leading);
    b.appendChild(copy);
    if (opts.selected) {
      b.appendChild(icon("check", "icon dropdown-check"));
      b.setAttribute("aria-current", "true");
    }
    if (opts.title) b.title = opts.title;
    if (opts.disabled) b.disabled = true;
    b.onclick = (e) => { e.preventDefault(); onPick(); };
    return b;
  }

  return { open, close, item };
})();
