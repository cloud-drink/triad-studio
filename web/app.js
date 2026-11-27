const NAMES = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", user: "你", system: "系统" };
const AGENT_IDS = ["claude", "codex", "antigravity"];
const $ = (s) => document.querySelector(s);
// roomTok：每次切换讨论室 +1，await 之后发现它变了就放弃（防止旧讨论室的结果画到新讨论室里）
// viewTok：每次切换 / 重画页面 +1，作用相同
let currentRoom = null, roomTok = 0, viewTok = 0, ws = null;
// msgEls：消息 id → 页面元素（含正在输出的预留行），按 id 原位更新
let msgEls = new Map(), lastId = 0, discussing = false, settings = {}, roomList = [], workspace = null, resetFor = null;

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-Studio": "1" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText || "HTTP " + r.status);
  return r.json();
}

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function nearBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 80; }

// 通用确认框：lines 为若干行文字；setup(body, ok) 可往正文里加控件（如复选框）并控制确定按钮。返回 Promise<boolean>
function confirmDialog(title, lines, okLabel = "确定", setup = null) {
  const dlg = $("#confirm-dialog");
  if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(confirm([title, ...lines].join("\n")));
  dlg.textContent = "";
  dlg.classList.remove("permanent");
  dlg.appendChild(el("h4", "confirm-title", title));
  const body = el("div", "confirm-body");
  lines.forEach((l) => body.appendChild(el("p", "confirm-line", l)));
  dlg.appendChild(body);
  const row = el("div", "confirm-actions");
  const cancel = el("button", "", "取消"), ok = el("button", "danger", okLabel);
  cancel.type = ok.type = "button";
  row.append(cancel, ok);
  if (setup) setup(dlg, ok);
  dlg.appendChild(row);
  return new Promise((resolve) => {
    // Esc 走 cancel 事件而不是 close：close 事件是异步派发的，连续弹两个确认框时
    // 上一个的 close 会落到下一个身上把它直接取消
    const done = (v) => { dlg.oncancel = null; if (dlg.open) dlg.close(); resolve(v); };
    cancel.onclick = () => done(false);
    ok.onclick = () => done(true);
    dlg.oncancel = (e) => { e.preventDefault(); done(false); };
    dlg.showModal();
    cancel.focus();
  });
}

// 顶栏
async function refreshState() {
  try {
    const s = await api("/api/state");
    if (workspace && s.workspace !== workspace) { resetWorkspace(s.workspace); return; }  // 别处切换了工作区
    workspace = s.workspace;
    $("#workspace").textContent = "工作区：" + s.workspace + " ▾";
    $("#procs").textContent = "运行中 " + s.processes.length;
    settings = s.settings;
    $("#web-toggle").checked = !!s.settings.web_search;
    updateHint();
  } catch {
    $("#procs").textContent = "已断开";
  }
}
$("#web-toggle").onchange = async (e) => {
  try { settings = await api("/api/settings", { method: "PUT", body: { web_search: e.target.checked } }); }
  catch (err) { e.target.checked = !e.target.checked; alert("保存失败：" + err.message); }
};
$("#stop-all").onclick = async () => {
  try { await api("/api/stop-all", { method: "POST" }); } catch (err) { alert("停止失败：" + err.message); }
  refreshState();
};
setInterval(refreshState, 5000);

// 工作区菜单
$("#workspace").onclick = async () => {
  const dd = Dropdown.open($("#workspace"), "ws-menu");
  if (!dd) return;
  dd.body.appendChild(Dropdown.item("选择文件夹…", async () => {
    dd.close();
    let res;
    try { res = await api("/api/workspace/pick", { method: "POST" }); }
    catch (err) { alert("无法选择文件夹：" + err.message); return; }
    if (res.path) switchWorkspace(res.path);
  }, { cls: "ws-pick" }));
  const loading = el("div", "dropdown-note", "加载中…");
  dd.body.appendChild(loading);
  let info;
  try { info = await api("/api/workspaces"); }
  catch (err) { loading.textContent = "加载失败：" + err.message; return; }
  if (dd.closed) return;
  loading.remove();
  dd.body.appendChild(el("div", "dropdown-label", "最近"));
  const recent = info.recent.length ? info.recent : [info.current];
  recent.forEach((p) => {
    const cur = p === info.current;
    dd.body.appendChild(Dropdown.item(p + (cur ? "（当前）" : ""), () => { dd.close(); switchWorkspace(p); },
      { selected: cur, disabled: cur, title: p, cls: "ws-recent" }));
  });
  dd.reposition();
};

async function switchWorkspace(path) {
  if (path === workspace) return;
  const ok = await confirmDialog("切换工作区", [`切换会结束当前所有 AI 进程，确定切换到 ${path}？`], "切换");
  if (!ok) return;
  try {
    const res = await api("/api/workspace", { method: "POST", body: { path } });
    resetWorkspace(res.current);
  } catch (err) { alert("切换失败：" + err.message); }
}

// 工作区已切换：关掉旧连接、清空状态，整体重新加载
function resetWorkspace(newWs) {
  if (newWs && newWs === resetFor) return;  // 同一次切换（接口返回 + workspace_changed）只刷新一次
  resetFor = newWs || null;
  workspace = newWs || null;
  roomTok++;
  Dropdown.close();
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  currentRoom = null; roomList = [];
  clearChat();
  $("#rooms").textContent = "";
  showView("chat");
  refreshState();
  loadRooms().catch(() => { $("#procs").textContent = "已断开"; });
}

function clearChat() {
  msgEls = new Map(); lastId = 0; discussing = false;
  $("#messages").textContent = "";
  $("#agents-bar").textContent = "";
}

// 讨论室；autoOpen=false 时不自动打开第一个讨论室（留在当前页面，如回收站）
async function loadRooms(autoOpen = true) {
  roomList = await api("/api/rooms");
  const ul = $("#rooms"); ul.textContent = "";
  roomList.forEach((r) => {
    const li = el("li", r.id === currentRoom ? "room active" : "room");
    li.dataset.id = r.id;
    li.appendChild(el("span", "room-name", "# " + r.name));
    const del = el("button", "room-del", "删除");
    del.type = "button"; del.title = "删除讨论室";
    del.onclick = (e) => { e.stopPropagation(); deleteRoom(r); };
    li.appendChild(del);
    li.onclick = () => openRoom(r.id);
    ul.appendChild(li);
  });
  $("#input").disabled = !roomList.length;
  updateHint();
  if (currentRoom && !roomList.some((r) => r.id === currentRoom)) closeRoom();
  if (autoOpen && !currentRoom && roomList.length) openRoom(roomList[0].id);
}
$("#new-room").onclick = async () => {
  const name = prompt("讨论室名称", "新讨论室"); if (!name) return;
  try {
    const r = await api("/api/rooms", { method: "POST", body: { name } });
    await loadRooms(); openRoom(r.id);
  } catch (err) { alert("新建失败：" + err.message); }
};

// 当前讨论室已不存在：回到空白状态
function closeRoom() {
  roomTok++;
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  currentRoom = null;
  clearChat();
  updateHint();
}

const AGENT_STATUS = { exists: "找到了", moved: "已移入回收区", archived: "已归档", deleted: "已删除", missing: "没有找到", none: "没有会话" };
async function deleteRoom(r) {
  // 带上讨论室名、创建时间和当前工作区：服务端对不上就拒绝（409），不会删错讨论室
  const ident = `name=${encodeURIComponent(r.name)}&created=${encodeURIComponent(r.created)}`
    + `&workspace=${encodeURIComponent(workspace || "")}`;
  let p;
  try { p = await api(`/api/rooms/${r.id}/delete-preview?${ident}`); }
  catch (err) { alert("无法删除讨论室：" + err.message); return; }
  const agents = Object.entries(p.agents || {});
  const withRecords = agents.filter(([, st]) => st.status !== "none").map(([a]) => NAMES[a] || a);
  const memoryNotes = () => [
    ...(p.kept_memories ? [`保留 ${p.kept_memories} 条跨讨论室的偏好记忆（user / feedback 类），不会删除`] : []),
    ...(p.ambiguous_memories ? [`另有 ${p.ambiguous_memories} 条旧记忆只记了讨论室名、而这个名字有多个讨论室在用，无法确定归属，不会删除`] : []),
  ];
  const recoverable = () => [
    `消息：${p.messages} 条`,
    `本讨论室产生的记忆：${p.memories} 条`,
    ...memoryNotes(),
    ...agents.map(([a, st]) =>
      `${NAMES[a] || a} 自己的对话记录文件：${AGENT_STATUS[st.status] || st.status}${st.detail ? "（" + st.detail + "）" : ""}`),
    `以上内容都会移入可恢复的回收区，大致位置：${p.trash}（实际文件夹名按删除时的时间生成）`,
  ];
  const permanentLines = () => [
    `将永久删除：消息 ${p.messages} 条、本讨论室产生的记忆 ${p.memories} 条`
      + (withRecords.length ? `，以及 ${withRecords.join("、")} 自己的对话记录文件。` : "。"),
    ...memoryNotes(),
    "永久删除后无法恢复。",
  ];
  let permanent = false;
  const ok = await confirmDialog(`删除讨论室「${r.name}」？`, recoverable(), "删除", (dlg, okBtn) => {
    const body = dlg.querySelector(".confirm-body");
    const box = el("label", "confirm-permanent");
    const cb = el("input"); cb.type = "checkbox";
    box.append(cb, document.createTextNode(" 永久删除（不可恢复）"));
    // 二次确认：勾选永久删除后要输入讨论室名称才能点删除
    const again = el("div", "confirm-again hidden");
    again.appendChild(el("p", "confirm-line", `请输入讨论室名称「${r.name}」以确认永久删除：`));
    const name = el("input", "confirm-name"); name.autocomplete = "off";
    again.appendChild(name);
    const sync = () => {
      permanent = cb.checked;
      body.textContent = "";
      (permanent ? permanentLines() : recoverable()).forEach((l) => body.appendChild(el("p", "confirm-line", l)));
      dlg.classList.toggle("permanent", permanent);
      again.classList.toggle("hidden", !permanent);
      okBtn.textContent = permanent ? "永久删除" : "删除";
      okBtn.disabled = permanent && name.value.trim() !== r.name.trim();
    };
    cb.onchange = () => { sync(); if (cb.checked) name.focus(); };
    name.oninput = sync;
    dlg.append(box, again);
  });
  if (!ok) return;
  let res;
  try {
    res = await api(`/api/rooms/${r.id}?${ident}${permanent ? "&permanent=true" : ""}`, { method: "DELETE" });
    if (!res.deleted) { alert("删除未完成"); return; }
  } catch (err) { alert("删除失败：" + err.message); return; }
  if (r.id === currentRoom) closeRoom();
  loadRooms().catch((err) => alert("刷新讨论室列表失败：" + err.message));
  alert(res.permanent ? `讨论室「${r.name}」已永久删除`
    : `讨论室「${r.name}」已移入回收站，可在左侧「回收站」恢复。\n位置：${res.trash}`);
}

function connectWs(id, tok) {
  const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/rooms/${id}`);
  ws = sock;
  sock.onmessage = (e) => { if (tok === roomTok) onEvent(JSON.parse(e.data)); };
  sock.onclose = (e) => {
    if (tok !== roomTok || ws !== sock) return;  // 已切换讨论室：不重连
    if (e.code === 1012) { resetWorkspace(null); return; }  // 工作区已切换（没收到 workspace_changed 时的兜底）
    $("#procs").textContent = "已断开";
    setTimeout(() => {
      if (tok !== roomTok || ws !== sock) return;
      connectWs(id, tok);  // 先连上再补消息，两者之间的消息按 id 去重
      catchUp(tok).then(refreshState, () => {});
    }, 1000);
  };
}

// 补消息（首次打开、重新同步、断线重连都走这里）：
// 从「最早仍在输出的行」之前开始拉，这样断线期间完成的回复也能原位刷新
async function catchUp(tok) {
  let after = lastId;
  msgEls.forEach((d, id) => { if (d.classList.contains("streaming")) after = Math.min(after, id - 1); });
  for (;;) {
    const batch = await api(`/api/rooms/${currentRoom}/messages?after=${after}`);
    if (tok !== roomTok) return;
    batch.forEach(renderMessage);
    if (batch.length < 1000) break;  // 一次最多 1000 条
    after = batch[batch.length - 1].id;
  }
  await Promise.all([loadAgents(tok), loadStatus(tok)]);
}

async function openRoom(id) {
  const tok = ++roomTok;
  currentRoom = id;
  Dropdown.close();
  clearChat();
  showView("chat");
  if (ws) { ws.onclose = null; ws.close(); }
  connectWs(id, tok);  // 先连 WebSocket 再拉历史，按消息 id 去重
  loadRooms().catch(() => {});
  try { await catchUp(tok); } catch (err) { if (tok === roomTok) $("#messages").appendChild(el("div", "sys", "加载失败：" + err.message)); }
}

async function loadStatus(tok = roomTok) {
  const s = await api(`/api/rooms/${currentRoom}/status`);
  if (tok !== roomTok) return;
  discussing = s.discussion; updateHint();
}

// 模型标签
async function loadAgents(tok = roomTok) {
  if (!currentRoom) return;
  const agents = await api(`/api/rooms/${currentRoom}/agents`);
  if (tok !== roomTok) return;
  const bar = $("#agents-bar"); bar.textContent = "";
  agents.forEach((a) => {
    const c = el("button", "chip" + (a.busy ? " busy" : ""), `${a.name} · ${a.model || "默认模型"}${a.effort ? " · " + a.effort : ""} ▾`);
    c.type = "button";
    c.dataset.agent = a.id;
    c.style.color = `var(--${a.id})`;
    c.onclick = () => openModelMenu(c, a);
    bar.appendChild(c);
  });
}

// 模型下拉：「默认」+ 模型列表；选中的模型若支持推理强度，下方列出强度按钮。点选即生效。
async function openModelMenu(chip, a) {
  const dd = Dropdown.open(chip, "model-menu");
  if (!dd) return;
  const tok = roomTok, room = currentRoom;
  dd.body.appendChild(el("div", "dropdown-note", "加载中…"));
  let res;
  try { res = await api(`/api/rooms/${room}/models/${a.id}`); }
  catch (err) { if (!dd.closed) { dd.body.textContent = ""; dd.body.appendChild(el("div", "error", "加载失败：" + err.message)); } return; }
  if (dd.closed || tok !== roomTok) return;
  let cur = { model: a.model, effort: a.effort };

  async function apply(model, effort) {
    try {
      const info = await api(`/api/rooms/${room}/agents/${a.id}`, { method: "PUT", body: { model, effort } });
      cur = { model: info.model, effort: info.effort };
    } catch (err) { alert("切换模型失败：" + err.message); }
    if (tok !== roomTok) return;
    loadAgents().catch(() => {});
    if (!dd.closed) draw();
  }

  function draw() {
    dd.body.textContent = "";
    dd.body.appendChild(el("div", "dropdown-label", `${a.name} 模型${res.cached ? "（缓存）" : ""}`));
    if (res.error) dd.body.appendChild(el("div", "error", res.error));
    dd.body.appendChild(Dropdown.item("默认", () => apply(null, null), { selected: !cur.model }));
    res.models.forEach((m) =>
      dd.body.appendChild(Dropdown.item(m.name || m.id, () => apply(m.id, null), { selected: cur.model === m.id, title: m.id })));
    if (!res.models.length) dd.body.appendChild(el("div", "dropdown-note", "没有可选模型"));
    const sel = res.models.find((m) => m.id === cur.model);
    if (sel && sel.efforts && sel.efforts.length) {
      dd.body.appendChild(el("div", "dropdown-label", "推理强度"));
      const row = el("div", "effort-row");
      [null, ...sel.efforts].forEach((ef) => {
        const b = el("button", "effort" + (cur.effort === ef ? " selected" : ""), ef || "默认");
        b.type = "button";
        b.onclick = () => apply(cur.model, ef);
        row.appendChild(b);
      });
      dd.body.appendChild(row);
    }
    dd.reposition();
  }
  draw();
}

// 消息渲染
function undoLink(label, done, action) {
  const u = el("a", "", label); u.href = "#";
  u.onclick = async (e) => {
    e.preventDefault();
    if (u.dataset.busy) return;
    u.dataset.busy = "1"; u.textContent = "处理中…";
    try { await action(); u.replaceWith(el("span", "muted", done)); }
    catch (err) { u.textContent = label; delete u.dataset.busy; alert(label + "失败：" + err.message); }
  };
  return u;
}

// 一条记忆操作（{action, agent, id, content, old?}）及撤销 / 恢复按钮
function memoryLine(r) {
  const verb = { add: "记住了", update: "更新了", delete: "删除了" }[r.action] || r.action;
  const d = el("div", "mem"); d.appendChild(el("span", "", `${NAMES[r.agent] || r.agent} ${verb}：${r.content}`));
  const path = `/api/memory/${r.agent}/${r.id}`;
  if (r.action === "add") d.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "DELETE" })));
  else if (r.action === "delete") d.appendChild(undoLink("恢复", "已恢复", () => api(path + "/restore", { method: "POST" })));
  else if (r.action === "update" && typeof r.old === "string")
    d.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "PUT", body: { content: r.old } })));
  return d;
}

function trackDiscussion(m) {
  if (m.kind === "round" && m.content.startsWith("结构化讨论开始")) discussing = true;
  else if (m.kind === "system" && /结论已保存|讨论已停止|结论未保存|讨论结束/.test(m.content)) discussing = false;
  else return;
  updateHint();
}

function buildMessage(m) {
  const isAgent = AGENT_IDS.includes(m.author);
  const meta = m.meta || {};
  let d;
  if (m.kind === "chat") {
    const streaming = m.status === "streaming";
    d = el("div", "msg " + (m.author === "user" ? "mine" : "ai") + " " + m.author + (streaming ? " streaming" : ""));
    if (isAgent) d.dataset.agent = m.author;
    d.appendChild(el("div", "who", (NAMES[m.author] || m.author) + (streaming ? " · 正在输出…" : "")));
    d.appendChild(el("div", "msg-body", m.content));
    if (streaming) d.appendChild(el("div", "msg-tools"));
    const extra = el("div", "msg-meta");
    if (meta.error) extra.appendChild(el("div", "error", "出错：" + meta.error));
    (meta.memory || []).forEach((r) => extra.appendChild(memoryLine(r)));
    if (extra.childNodes.length) d.appendChild(extra);
  } else if (m.kind === "memory") {
    let r = null;
    try { r = JSON.parse(m.content); } catch { /* 非 JSON：按提示显示 */ }
    d = r ? memoryLine(r) : el("div", "sys", m.content);
  } else if (m.kind === "round") {
    d = el("div", "round", m.content);
  } else {
    // 系统提示；AI 的错误 / 没有回复行 author 仍是该 AI
    const name = NAMES[m.author];
    const text = isAgent && !m.content.startsWith(name) ? `${name}：${m.content}` : m.content;
    d = el("div", "sys", text);
    if (isAgent) d.dataset.agent = m.author;
  }
  d.dataset.id = m.id;
  return d;
}

// 新消息按 id 顺序插入；已有的预留行收到完成后的内容时原位替换
function renderMessage(m) {
  const box = $("#messages"), stick = nearBottom(box);
  const old = msgEls.get(m.id);
  if (old) {
    // 已完成的行不会再变；仍在输出的行只接受完成后的版本（避免补拉的空行盖掉已收到的增量）
    if (!old.classList.contains("streaming") || m.status === "streaming") return;
    const d = buildMessage(m);
    old.replaceWith(d); msgEls.set(m.id, d);
  } else {
    const d = buildMessage(m);
    let next = null;
    if (m.id < lastId) for (const [id, e] of msgEls) if (id > m.id && (!next || id < +next.dataset.id)) next = e;
    box.insertBefore(d, next);
    msgEls.set(m.id, d);
    lastId = Math.max(lastId, m.id);
    trackDiscussion(m);
  }
  if (stick) box.scrollTop = box.scrollHeight;
}

function streamingEl(id) {
  const d = msgEls.get(id);
  return d && d.classList.contains("streaming") ? d : null;
}

function onEvent(ev) {
  const box = $("#messages");
  if (ev.type === "message" || ev.type === "message_update") {
    renderMessage(ev.message);
  } else if (ev.type === "resync") {
    catchUp(roomTok).catch(() => {});
  } else if (ev.type === "workspace_changed") {
    resetWorkspace(ev.workspace);
  } else if (ev.type === "room_deleted") {
    // 讨论室被删除（可能是别的标签页删的）：离开它并刷新列表
    if (ev.room_id === currentRoom) closeRoom();
    loadRooms().catch(() => {});
  } else if (ev.type === "turn_start") {
    loadAgents().catch(() => {});
  } else if (ev.type === "delta") {
    const d = streamingEl(ev.message_id); if (!d) return;
    const stick = nearBottom(box);
    d.querySelector(".msg-body").textContent += ev.text;
    if (stick) box.scrollTop = box.scrollHeight;
  } else if (ev.type === "tool") {
    const d = streamingEl(ev.message_id); if (!d) return;
    d.querySelector(".msg-tools").appendChild(el("div", "tool", "[工具] " + ev.text));
  } else if (ev.type === "turn_end") {
    loadAgents().catch(() => {}); loadStatus().catch(() => {}); refreshState();
  }
}

// 输入
async function send() {
  const input = $("#input");
  const text = input.value.trim(); if (!text || !currentRoom) return;
  input.value = ""; updateHint();
  try { await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text } }); }
  catch (err) { input.value = text; updateHint(); alert("发送失败：" + err.message); }
}
$("#composer").onsubmit = (e) => { e.preventDefault(); send(); };
attachAutocomplete($("#input"), { onSubmit: send, onChange: updateHint });
$("#stop").onclick = () => currentRoom && api(`/api/rooms/${currentRoom}/stop`, { method: "POST" }).catch((err) => alert("停止失败：" + err.message));
function updateHint() {
  const hint = $("#hint");
  if (!roomList.length) { hint.textContent = "还没有讨论室：先点左侧「+ 新建讨论室」"; return; }
  if (discussing) { hint.textContent = "讨论进行中：发送的内容作为插话（并入下一轮）"; return; }
  const t = $("#input").value.trim();
  const m = [...t.matchAll(/(?<![\w.])@([A-Za-z]+|全部)/g)].map((x) => x[1].toLowerCase());
  const map = { claude: "Claude", codex: "Codex", agy: "Antigravity", gemini: "Antigravity", antigravity: "Antigravity" };
  let to = m.includes("全部") || m.includes("all") ? "全部" : [...new Set(m.map((x) => map[x]).filter(Boolean))].join("、");
  if (t.startsWith("/讨论")) to = "结构化讨论（三方）";
  hint.textContent = "将发给：" + (to || (settings.random_mode === "single" ? "随机 1 位" : "随机 1–3 位"));
}
$("#input").addEventListener("input", updateHint);

// 其他页面
function showView(name) {
  viewTok++;
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + name).classList.remove("hidden");
  const fail = (err) => $("#view-" + name).appendChild(el("p", "muted", "加载失败：" + err.message));
  if (name === "memory") renderMemory().catch(fail);
  if (name === "conclusions") renderConclusions().catch(fail);
  if (name === "settings") renderSettings().catch(fail);
  if (name === "trash") { trashNotice = null; renderTrash().catch(fail); }
}
document.querySelectorAll(".nav").forEach((b) => (b.onclick = () => showView(b.dataset.view)));

// 改动类接口需带当前工作区，服务端对不上就拒绝（409）
function wsQuery() { return "workspace=" + encodeURIComponent(workspace || ""); }
function fmtTime(sec) { return sec ? new Date(sec * 1000).toLocaleString() : "时间未知"; }

async function act(fn, what) { try { await fn(); } catch (err) { alert(what + "失败：" + err.message); } }

async function renderMemory() {
  const tok = ++viewTok;
  const [data, trash] = await Promise.all([api("/api/memory"), api("/api/memory/trash")]);
  if (tok !== viewTok) return;
  const v = $("#view-memory"); v.innerHTML = "<h3>记忆面板</h3>";
  const cols = el("div", "cols");
  Object.entries(data).forEach(([agent, items]) => {
    const col = el("div"); col.appendChild(el("h4", "", NAMES[agent]));
    items.forEach((m) => {
      const c = el("div", "card", `${m.content}\n`);
      c.appendChild(el("div", "muted", `${m.type} · ${m.room} · ${new Date(m.created * 1000).toLocaleString()}`));
      const edit = el("button", "", "修改"); edit.onclick = async () => {
        const t = prompt("修改记忆", m.content); if (t === null) return;
        await act(() => api(`/api/memory/${agent}/${m.id}`, { method: "PUT", body: { content: t } }), "修改");
        renderMemory().catch(() => {}); };
      const del = el("button", "", "删除"); del.onclick = async () => {
        await act(() => api(`/api/memory/${agent}/${m.id}`, { method: "DELETE" }), "删除"); renderMemory().catch(() => {}); };
      c.append(edit, del); col.appendChild(c);
    });
    cols.appendChild(col);
  });
  v.appendChild(cols);
  v.appendChild(el("h4", "", "回收区（30 天后自动清理）"));
  trash.forEach((m) => {
    const c = el("div", "card", `[${NAMES[m.agent]}] ${m.content}`);
    const r = el("button", "", "恢复"); r.onclick = async () => {
      await act(() => api(`/api/memory/${m.agent}/${m.id}/restore`, { method: "POST" }), "恢复"); renderMemory().catch(() => {}); };
    c.appendChild(r); v.appendChild(c);
  });
}

function roomLink(roomId) {
  const room = roomList.find((r) => r.id === roomId);
  if (!room) return null;
  const a = el("a", "", `回到讨论室「${room.name}」`); a.href = "#";
  a.onclick = (e) => { e.preventDefault(); e.stopPropagation(); openRoom(room.id); };
  return a;
}

async function renderConclusions() {
  const tok = ++viewTok;
  const [list, rooms] = await Promise.all([api("/api/conclusions"), api("/api/rooms")]);
  if (tok !== viewTok) return;
  roomList = rooms;
  const v = $("#view-conclusions"); v.innerHTML = "<h3>讨论结论</h3>";
  if (!list.length) v.appendChild(el("p", "muted", "还没有结论。在讨论室发送 /讨论 你的问题 开始。"));
  list.forEach((c) => {
    const b = el("div", "card", `${c.title}\n`); b.appendChild(el("span", "muted", `${c.name} · ${new Date(c.mtime * 1000).toLocaleString()} `));
    const link = roomLink(c.room_id); if (link) b.appendChild(link);
    b.appendChild(conclusionDeleteButton(c.name, c.title, tok));
    b.style.cursor = "pointer";
    b.onclick = () => showConclusion(c.name).catch((err) => alert("打开失败：" + err.message));
    v.appendChild(b);
  });
}

async function showConclusion(name) {
  const tok = ++viewTok;
  const d = await api(`/api/conclusions/${encodeURIComponent(name)}`);
  if (tok !== viewTok) return;
  const v = $("#view-conclusions"); v.innerHTML = "<h3>讨论结论</h3>";
  const nav = el("div", "row");
  const back = el("a", "", "← 返回结论列表"); back.href = "#";
  back.onclick = (e) => { e.preventDefault(); renderConclusions().catch(() => {}); };
  nav.appendChild(back);
  const link = roomLink(d.room_id); if (link) nav.appendChild(link);
  const heading = /^#\s+(.+)$/m.exec(d.content);
  nav.appendChild(conclusionDeleteButton(d.name, heading ? heading[1].trim() : d.name, tok));
  v.append(nav, el("pre", "", d.content));
}

// 结论的「删除」按钮：默认移入回收站；勾「永久删除」需再确认一次。删除后回到结论列表
function conclusionDeleteButton(name, title, tok) {
  const del = el("button", "conclusion-del", "删除");
  del.type = "button";
  del.onclick = async (e) => {
    e.stopPropagation();
    const recoverable = [`结论文件：${name}`, "将移入「回收站」，可在那里恢复。"];
    const permanentLines = [`结论文件：${name}`, "将直接永久删除，不进回收站，无法恢复。"];
    let permanent = false;
    const ok = await confirmDialog(`删除结论「${title}」？`, recoverable, "删除", (dlg, okBtn) => {
      const body = dlg.querySelector(".confirm-body");
      const box = el("label", "confirm-permanent");
      const cb = el("input"); cb.type = "checkbox";
      box.append(cb, document.createTextNode(" 永久删除（不可恢复）"));
      cb.onchange = () => {
        permanent = cb.checked;
        body.textContent = "";
        (permanent ? permanentLines : recoverable).forEach((l) => body.appendChild(el("p", "confirm-line", l)));
        dlg.classList.toggle("permanent", permanent);
        okBtn.textContent = permanent ? "永久删除" : "删除";
      };
      dlg.appendChild(box);
    });
    if (!ok) return;
    if (permanent && !(await confirmDialog("再次确认永久删除", [`结论「${title}」（${name}）将被永久删除，无法恢复。`], "永久删除"))) return;
    del.disabled = true;
    try {
      await api(`/api/conclusions/${encodeURIComponent(name)}?${wsQuery()}&permanent=${permanent}`, { method: "DELETE" });
    } catch (err) { del.disabled = false; alert("删除结论失败：" + err.message); return; }
    if (tok === viewTok) renderConclusions().catch((err) => alert("刷新结论列表失败：" + err.message));
  };
  return del;
}

// 回收站
const TRASH_AGENT_STATUS = { moved: "已移入回收站", archived: "Codex 已归档", missing: "未找到", none: "无会话", error: "出错", deleted: "已删除" };
const CODEX_RESTORE_STATUS = { unarchived: "已取消归档", none: "无会话", error: "出错" };
const CODEX_PURGE_STATUS = { deleted: "已删除", none: "无会话", error: "出错" };
let trashNotice = null;  // 最近一次操作的结果面板，重画列表时保留在顶部

// 结果面板：lines 为字符串或元素；error=true 显示为错误样式
function makeNotice(title, lines, error = false) {
  const box = el("div", "trash-notice" + (error ? " error-notice" : ""));
  const head = el("div", "trash-notice-head");
  head.appendChild(el("strong", "", title));
  const x = el("button", "trash-notice-close", "×"); x.type = "button"; x.title = "关闭";
  x.onclick = () => { box.remove(); if (trashNotice === box) trashNotice = null; };
  head.appendChild(x);
  box.appendChild(head);
  lines.forEach((l) => box.appendChild(typeof l === "string" ? el("div", "trash-notice-line", l) : l));
  return box;
}

function restoreNotice(res, name) {
  const lines = [];
  if (res.room) {
    const row = el("div", "trash-notice-line");
    row.appendChild(document.createTextNode(`讨论室：「${res.room.name}」 `));
    const a = el("a", "", "打开"); a.href = "#";
    a.onclick = (e) => { e.preventDefault(); openRoom(res.room.id); };
    row.appendChild(a);
    lines.push(row);
  }
  const f = res.files || {};
  lines.push(`对话记录文件：恢复 ${(f.restored || []).length} 个`);
  (f.conflicts || []).forEach((c) => lines.push(el("div", "trash-notice-line error",
    `冲突：${NAMES[c.agent] || c.agent} ${c.path}${c.detail ? " — " + c.detail : ""}`)));
  (f.errors || []).forEach((c) => lines.push(el("div", "trash-notice-line error",
    `错误：${NAMES[c.agent] || c.agent} ${c.path}${c.detail ? " — " + c.detail : ""}`)));
  const cx = res.codex || {};
  if (cx.status) lines.push(el("div", "trash-notice-line" + (cx.status === "error" ? " error" : ""),
    `Codex 会话：${CODEX_RESTORE_STATUS[cx.status] || cx.status}${cx.detail ? "（" + cx.detail + "）" : ""}`));
  lines.push(`工作室消息：写回 ${res.messages || 0} 条${res.messages_backed_up === false ? "（工作室消息未备份）" : ""}`);
  if (res.memories_restored || res.memories_missing)
    lines.push(`记忆：恢复 ${res.memories_restored || 0} 条` + (res.memories_missing ? `，${res.memories_missing} 条已不在记忆回收区` : ""));
  (res.notes || []).forEach((n) => lines.push(n));
  if (res.trash_kept) lines.push(el("div", "trash-notice-line error", "回收项已保留，可处理冲突后重试"));
  const ok = res.room && !res.trash_kept;
  return makeNotice(ok ? `已恢复讨论室「${name}」` : `讨论室「${name}」恢复未完成`, lines, !ok);
}

async function renderTrash() {
  const tok = ++viewTok;
  const data = await api("/api/trash");
  if (tok !== viewTok) return;
  const v = $("#view-trash"); v.textContent = "";
  v.appendChild(el("h3", "", "回收站"));
  v.appendChild(el("p", "muted", "只显示当前工作区；回收站不会自动清空。"));
  if (trashNotice) v.appendChild(trashNotice);

  // 执行一个回收站操作：期间禁用这一条的按钮；结束后（仍在本页时）显示结果并重画
  const run = async (item, fn) => {
    item.querySelectorAll("button").forEach((b) => (b.disabled = true));
    let notice;
    try { notice = await fn(); } catch (err) { notice = makeNotice("操作失败", [err.message], true); }
    if (tok !== viewTok) return;
    trashNotice = notice;
    renderTrash().catch((err) => v.appendChild(el("p", "muted", "刷新失败：" + err.message)));
  };

  v.appendChild(el("h4", "", "已删除的讨论室"));
  if (!data.rooms.length) v.appendChild(el("p", "muted trash-empty", "没有已删除的讨论室。在左侧讨论室上点「删除」（不勾永久删除）后会出现在这里。"));
  data.rooms.forEach((r) => {
    const item = el("div", "trash-item");
    item.dataset.id = r.id;
    const head = el("div", "trash-title");
    head.appendChild(el("span", "trash-name", "# " + r.room_name));
    if (!r.messages_backed_up) head.appendChild(el("span", "trash-badge", "工作室消息未备份"));
    if (r.restored_room != null) head.appendChild(el("span", "trash-badge", "上次恢复未完成"));
    item.appendChild(head);
    item.appendChild(el("div", "muted", `删除于 ${fmtTime(r.deleted_at)} · 消息 ${r.messages} 条 · 记忆 ${r.memories} 条`));
    const agents = el("div", "trash-agents muted");
    agents.textContent = AGENT_IDS.filter((a) => r.agents && r.agents[a])
      .map((a) => {
        const label = TRASH_AGENT_STATUS[r.agents[a]] || r.agents[a];
        return label.startsWith(NAMES[a]) ? label : `${NAMES[a]}：${label}`;  // 「Codex 已归档」不再重复前缀
      }).join(" · ");
    item.appendChild(agents);
    const acts = el("div", "trash-actions");
    const restore = el("button", "trash-restore", "恢复"), purge = el("button", "danger trash-purge", "彻底删除");
    restore.type = purge.type = "button";
    restore.onclick = () => run(item, async () => {
      const res = await api(`/api/trash/rooms/${encodeURIComponent(r.id)}/restore?${wsQuery()}`, { method: "POST" });
      await loadRooms(false).catch(() => {});
      return restoreNotice(res, r.room_name);
    });
    purge.onclick = async () => {
      const ok = await confirmDialog(`彻底删除「${r.room_name}」？`, [
        "将删除这个回收项里的工作室消息备份和各 AI 的对话记录文件，无法恢复。",
        "Codex 已归档的对话也会一并删除。",
      ], "彻底删除");
      if (!ok) return;
      run(item, async () => {
        const res = await api(`/api/trash/rooms/${encodeURIComponent(r.id)}?${wsQuery()}`, { method: "DELETE" });
        const cx = res.codex || {};
        return makeNotice(`已彻底删除讨论室「${r.room_name}」`,
          [`Codex 会话：${CODEX_PURGE_STATUS[cx.status] || cx.status || "无会话"}${cx.detail ? "（" + cx.detail + "）" : ""}`],
          cx.status === "error");
      });
    };
    acts.append(restore, purge);
    item.appendChild(acts);
    v.appendChild(item);
  });

  v.appendChild(el("h4", "", "已删除的结论"));
  if (!data.conclusions.length) v.appendChild(el("p", "muted trash-empty", "没有已删除的结论。在「讨论结论」里点「删除」（不勾永久删除）后会出现在这里。"));
  data.conclusions.forEach((c) => {
    const item = el("div", "trash-item");
    item.dataset.name = c.name;
    const head = el("div", "trash-title");
    head.appendChild(el("span", "trash-name", c.title || c.name));
    item.appendChild(head);
    item.appendChild(el("div", "muted", `${c.name} · 删除于 ${fmtTime(c.deleted_at)}`));
    const acts = el("div", "trash-actions");
    const restore = el("button", "trash-restore", "恢复"), purge = el("button", "danger trash-purge", "彻底删除");
    restore.type = purge.type = "button";
    restore.onclick = () => run(item, async () => {
      const res = await api(`/api/trash/conclusions/${encodeURIComponent(c.name)}/restore?${wsQuery()}`, { method: "POST" });
      return makeNotice(`已恢复结论「${c.title || c.name}」`,
        [res.renamed ? `已有同名结论，恢复为 ${res.name}` : `文件：${res.name}`]);
    });
    purge.onclick = async () => {
      const ok = await confirmDialog(`彻底删除结论「${c.title || c.name}」？`, [`结论文件：${c.name}`, "彻底删除后无法恢复。"], "彻底删除");
      if (!ok) return;
      run(item, async () => {
        await api(`/api/trash/conclusions/${encodeURIComponent(c.name)}?${wsQuery()}`, { method: "DELETE" });
        return makeNotice(`已彻底删除结论「${c.title || c.name}」`, []);
      });
    };
    acts.append(restore, purge);
    item.appendChild(acts);
    v.appendChild(item);
  });
}

async function renderSettings() {
  const tok = ++viewTok;
  const s = await api("/api/settings");
  if (tok !== viewTok) return;
  settings = s;
  const v = $("#view-settings"); v.innerHTML = "<h3>设置</h3>";
  const fields = [
    ["summarizer", "整理结论的 AI", "select", AGENT_IDS],
    ["discussion_rounds", "讨论轮数上限", "number"],
    ["max_ai_hops", "AI 互相 @ 上限", "number"],
    ["random_mode", "随机分配", "select", ["multi", "single"]],
    ["turn_timeout_sec", "单次回复超时（秒）", "number"],
    ["idle_close_min", "闲置自动关闭（分钟）", "number"],
  ];
  // 每个字段：get 取当前显示值，patch(值) 生成要提交的设置
  const rows = fields.map(([key, label, type, opts]) => {
    let input;
    if (type === "select") { input = el("select"); opts.forEach((o) => { const op = el("option", "", NAMES[o] || ({ multi: "随机 1–3 位", single: "只随机 1 位" })[o]); op.value = o; input.appendChild(op); }); }
    else { input = el("input"); input.type = "number"; input.min = "1"; }
    return { label, input, read: () => s[key], patch: (x) => ({ [key]: type === "number" ? +x : x }) };
  });
  AGENT_IDS.forEach((a) => {
    [["default_models", "默认模型"], ["default_efforts", "默认推理强度"]].forEach(([key, what]) => {
      const input = el("input"); input.placeholder = "留空 = CLI 默认";
      rows.push({ label: `${NAMES[a]} ${what}`, input, read: () => (s[key] || {})[a] || "",
        patch: (x) => ({ [key]: { ...(s[key] || {}), [a]: x.trim() || null } }) });
    });
  });
  rows.forEach(({ label, input, read, patch }) => {
    const row = el("div", "row"), err = el("span", "error");
    row.appendChild(el("label", "", label));
    input.value = read();
    input.onchange = async () => {
      err.textContent = "";
      try { Object.assign(s, await api("/api/settings", { method: "PUT", body: patch(input.value) })); settings = s; updateHint(); }
      catch (e) { err.textContent = e.message; }
      input.value = read();  // 成功时显示规范化后的值，失败时恢复原值
    };
    row.append(input, err); v.appendChild(row);
  });
}

refreshState(); loadRooms().catch(() => { $("#procs").textContent = "已断开"; }); updateHint();
