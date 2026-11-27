// 通用下拉菜单：同一时间只开一个；点外部或按 Esc 关闭。
// 用法：const dd = Dropdown.open(anchor, "ws-menu"); dd.body 里放内容；dd.close() 关闭；dd.closed 判断是否已关。
const Dropdown = (() => {
  let current = null;

  function close() {
    if (!current) return;
    const d = current; current = null;
    d.closed = true;
    d.root.remove();
    document.removeEventListener("mousedown", d.onDown, true);
    document.removeEventListener("keydown", d.onKey, true);
    window.removeEventListener("resize", d.onResize);
    if (d.onClose) d.onClose();
  }

  function place(d) {
    const r = d.anchor.getBoundingClientRect();
    const root = d.root;
    root.style.top = r.bottom + 4 + "px";
    root.style.left = "0px";
    const w = root.offsetWidth;
    root.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + "px";
  }

  function open(anchor, extraClass) {
    const wasSame = current && current.anchor === anchor;
    close();
    if (wasSame) return null;  // 再点一次同一个按钮 = 关闭
    const root = document.createElement("div");
    root.className = "dropdown" + (extraClass ? " " + extraClass : "");
    root.style.position = "fixed";
    const d = { anchor, root, body: root, closed: false, close, onClose: null };
    d.onDown = (e) => { if (!root.contains(e.target) && !anchor.contains(e.target)) close(); };
    d.onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
    d.onResize = () => place(d);
    document.addEventListener("mousedown", d.onDown, true);
    document.addEventListener("keydown", d.onKey, true);
    window.addEventListener("resize", d.onResize);
    document.body.appendChild(root);
    current = d;
    place(d);
    d.reposition = () => { if (!d.closed) place(d); };
    return d;
  }

  // 一行可点的菜单项
  function item(label, onPick, opts = {}) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "dropdown-item" + (opts.selected ? " selected" : "") + (opts.cls ? " " + opts.cls : "");
    b.textContent = label;
    if (opts.title) b.title = opts.title;
    if (opts.disabled) b.disabled = true;
    b.onclick = (e) => { e.preventDefault(); onPick(); };
    return b;
  }

  return { open, close, item };
})();
