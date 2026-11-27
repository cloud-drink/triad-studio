const NAMES = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", user: "你", system: "系统" };
const $ = (s) => document.querySelector(s);
let currentRoom = null, ws = null, live = {}, seen = new Set();

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

// 顶栏
async function refreshState() {
  const s = await api("/api/state");
  $("#workspace").textContent = "工作区：" + s.workspace;
  $("#procs").textContent = "运行中 " + s.processes.length;
  $("#web-toggle").checked = !!s.settings.web_search;
}
$("#web-toggle").onchange = (e) => api("/api/settings", { method: "PUT", body: { web_search: e.target.checked } });
$("#stop-all").onclick = async () => { await api("/api/stop-all", { method: "POST" }); refreshState(); };
setInterval(refreshState, 5000);

// 讨论室
async function loadRooms() {
  const rooms = await api("/api/rooms");
  const ul = $("#rooms"); ul.innerHTML = "";
  rooms.forEach((r) => {
    const li = el("li", r.id === currentRoom ? "active" : "", "# " + r.name);
    li.onclick = () => openRoom(r.id);
    ul.appendChild(li);
  });
  if (!currentRoom && rooms.length) openRoom(rooms[0].id);
}
$("#new-room").onclick = async () => {
  const name = prompt("讨论室名称", "新讨论室"); if (!name) return;
  const r = await api("/api/rooms", { method: "POST", body: { name } });
  await loadRooms(); openRoom(r.id);
};

async function openRoom(id) {
  currentRoom = id; live = {}; seen = new Set(); showView("chat"); loadRooms();
  $("#messages").innerHTML = "";
  // 先连 WebSocket 再拉历史，按消息 id 去重，两者之间的消息不会丢也不会重复
  if (ws) ws.close();
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/rooms/${id}`);
  ws.onmessage = (e) => { if (currentRoom === id) onEvent(JSON.parse(e.data)); };
  (await api(`/api/rooms/${id}/messages`)).forEach(renderMessage);
  loadAgents();
}

// 模型标签
async function loadAgents() {
  const agents = await api(`/api/rooms/${currentRoom}/agents`);
  const bar = $("#agents-bar"); bar.innerHTML = "";
  agents.forEach((a) => {
    const c = el("span", "chip" + (a.busy ? " busy" : ""), `${a.name} · ${a.model || "默认模型"}${a.effort ? " · " + a.effort : ""}`);
    c.style.color = `var(--${a.id})`;
    c.onclick = () => pickModel(a);
    bar.appendChild(c);
  });
}
async function pickModel(a) {
  const res = await api(`/api/rooms/${currentRoom}/models/${a.id}`);
  const list = res.models.map((m, i) => `${i + 1}. ${m.name} (${m.id})`).join("\n");
  const pick = prompt(`${a.name} 可选模型${res.cached ? "（缓存）" : ""}：\n${list}\n\n输入序号或模型 ID（留空=默认）`, "");
  if (pick === null) return;
  const m = /^\d+$/.test(pick) ? res.models[+pick - 1] : res.models.find((x) => x.id === pick) || (pick ? { id: pick, efforts: [] } : null);
  let effort = null;
  if (m && m.efforts && m.efforts.length) effort = prompt(`推理强度（${m.efforts.join(" / ")}，留空=默认）`, "") || null;
  await api(`/api/rooms/${currentRoom}/agents/${a.id}`, { method: "PUT", body: { model: m ? m.id : null, effort } });
  loadAgents();
}

// 消息渲染
function renderMessage(m) {
  if (seen.has(m.id)) return;
  seen.add(m.id);
  const box = $("#messages");
  if (m.kind === "chat") {
    const d = el("div", "msg " + m.author);
    d.appendChild(el("div", "who", NAMES[m.author] || m.author));
    d.appendChild(el("div", "", m.content));
    box.appendChild(d);
  } else if (m.kind === "memory") {
    let r;
    try { r = JSON.parse(m.content); } catch { box.appendChild(el("div", "sys", m.content)); return; }
    const verb = { add: "记住了", update: "更新了记忆", delete: "删除了记忆" }[r.action];
    const d = el("div", "mem"); d.appendChild(el("span", "", `${NAMES[r.agent]} ${verb}：${r.content}`));
    if (r.action !== "delete") {
      const u = el("a", "", "撤销"); u.href = "#";
      u.onclick = async (e) => { e.preventDefault(); await api(`/api/memory/${r.agent}/${r.id}`, { method: "DELETE" }); u.textContent = "已撤销"; };
      d.appendChild(u);
    }
    box.appendChild(d);
  } else {
    box.appendChild(el("div", m.kind === "round" ? "round" : "sys", m.content));
  }
  box.scrollTop = box.scrollHeight;
}

function onEvent(ev) {
  const box = $("#messages");
  if (ev.type === "message") {
    if (live[ev.message.author]) { live[ev.message.author].remove(); delete live[ev.message.author]; }
    renderMessage(ev.message);
  } else if (ev.type === "turn_start") {
    const d = el("div", "msg " + ev.agent);
    d.appendChild(el("div", "who", NAMES[ev.agent] + " · 正在输出…"));
    d.appendChild(el("div", "body", ""));
    live[ev.agent] = d; box.appendChild(d); loadAgents();
  } else if (ev.type === "delta" && live[ev.agent]) {
    live[ev.agent].querySelector(".body").textContent += ev.text; box.scrollTop = box.scrollHeight;
  } else if (ev.type === "tool" && live[ev.agent]) {
    live[ev.agent].appendChild(el("div", "tool", "[工具] " + ev.text));
  } else if (ev.type === "turn_end") {
    if (live[ev.agent]) { live[ev.agent].remove(); delete live[ev.agent]; }
    loadAgents(); refreshState();
  }
}

// 输入
$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#input").value.trim(); if (!text || !currentRoom) return;
  $("#input").value = ""; updateHint();
  await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text } });
};
$("#stop").onclick = () => currentRoom && api(`/api/rooms/${currentRoom}/stop`, { method: "POST" });
function updateHint() {
  const t = $("#input").value;
  const m = [...t.matchAll(/(?<![\w.])@([A-Za-z]+|全部)/g)].map((x) => x[1].toLowerCase());
  const map = { claude: "Claude", codex: "Codex", agy: "Antigravity", gemini: "Antigravity", antigravity: "Antigravity" };
  let to = m.includes("全部") || m.includes("all") ? "全部" : [...new Set(m.map((x) => map[x]).filter(Boolean))].join("、");
  if (t.startsWith("/讨论")) to = "结构化讨论（三方）";
  $("#hint").textContent = "将发给：" + (to || "随机 1–3 位");
}
$("#input").oninput = updateHint;

// 其他页面
function showView(name) {
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + name).classList.remove("hidden");
  if (name === "memory") renderMemory();
  if (name === "conclusions") renderConclusions();
  if (name === "settings") renderSettings();
}
document.querySelectorAll(".nav").forEach((b) => (b.onclick = () => showView(b.dataset.view)));

async function renderMemory() {
  const v = $("#view-memory"); v.innerHTML = "<h3>记忆面板</h3>";
  const data = await api("/api/memory");
  const cols = el("div", "cols");
  Object.entries(data).forEach(([agent, items]) => {
    const col = el("div"); col.appendChild(el("h4", "", NAMES[agent]));
    items.forEach((m) => {
      const c = el("div", "card", `${m.content}\n`);
      c.appendChild(el("div", "muted", `${m.type} · ${m.room} · ${new Date(m.created * 1000).toLocaleString()}`));
      const edit = el("button", "", "修改"); edit.onclick = async () => {
        const t = prompt("修改记忆", m.content); if (t === null) return;
        await api(`/api/memory/${agent}/${m.id}`, { method: "PUT", body: { content: t } }); renderMemory(); };
      const del = el("button", "", "删除"); del.onclick = async () => { await api(`/api/memory/${agent}/${m.id}`, { method: "DELETE" }); renderMemory(); };
      c.append(edit, del); col.appendChild(c);
    });
    cols.appendChild(col);
  });
  v.appendChild(cols);
  v.appendChild(el("h4", "", "回收区（30 天后自动清理）"));
  (await api("/api/memory/trash")).forEach((m) => {
    const c = el("div", "card", `[${NAMES[m.agent]}] ${m.content}`);
    const r = el("button", "", "恢复"); r.onclick = async () => { await api(`/api/memory/${m.agent}/${m.id}/restore`, { method: "POST" }); renderMemory(); };
    c.appendChild(r); v.appendChild(c);
  });
}

async function renderConclusions() {
  const v = $("#view-conclusions"); v.innerHTML = "<h3>讨论结论</h3>";
  const list = await api("/api/conclusions");
  if (!list.length) v.appendChild(el("p", "muted", "还没有结论。在讨论室发送 /讨论 你的问题 开始。"));
  list.forEach((c) => {
    const b = el("div", "card", `${c.title}\n`); b.appendChild(el("span", "muted", `${c.name} · ${new Date(c.mtime * 1000).toLocaleString()}`));
    b.style.cursor = "pointer";
    b.onclick = async () => { const d = await api(`/api/conclusions/${encodeURIComponent(c.name)}`); v.innerHTML = "<h3>讨论结论</h3>"; v.appendChild(el("pre", "", d.content)); };
    v.appendChild(b);
  });
}

async function renderSettings() {
  const v = $("#view-settings"); v.innerHTML = "<h3>设置</h3>";
  const s = await api("/api/settings");
  const fields = [
    ["summarizer", "整理结论的 AI", "select", ["claude", "codex", "antigravity"]],
    ["discussion_rounds", "讨论轮数上限", "number"],
    ["max_ai_hops", "AI 互相 @ 上限", "number"],
    ["random_mode", "随机分配", "select", ["multi", "single"]],
    ["turn_timeout_sec", "单次回复超时（秒）", "number"],
    ["idle_close_min", "闲置自动关闭（分钟）", "number"],
  ];
  fields.forEach(([key, label, type, opts]) => {
    const row = el("div", "row"); row.appendChild(el("label", "", label));
    let input;
    if (type === "select") { input = el("select"); opts.forEach((o) => { const op = el("option", "", NAMES[o] || ({ multi: "随机 1–3 位", single: "只随机 1 位" })[o]); op.value = o; input.appendChild(op); }); }
    else { input = el("input"); input.type = "number"; }
    input.value = s[key];
    input.onchange = () => api("/api/settings", { method: "PUT", body: { [key]: type === "number" ? +input.value : input.value } });
    row.appendChild(input); v.appendChild(row);
  });
}

refreshState(); loadRooms(); updateHint();
