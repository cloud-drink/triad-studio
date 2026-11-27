const NAMES = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", user: "你", system: "系统" };
const AGENT_IDS = ["claude", "codex", "antigravity"];
const $ = (s) => document.querySelector(s);
// roomTok：每次切换讨论室 +1，await 之后发现它变了就放弃（防止旧讨论室的结果画到新讨论室里）
// viewTok：每次切换 / 重画页面 +1，作用相同
let currentRoom = null, roomTok = 0, viewTok = 0, ws = null;
let live = {}, seen = new Set(), lastId = 0, discussing = false, settings = {}, roomList = [];

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-Studio": "1" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function nearBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 80; }

// 顶栏
async function refreshState() {
  try {
    const s = await api("/api/state");
    $("#workspace").textContent = "工作区：" + s.workspace;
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

// 讨论室
async function loadRooms() {
  roomList = await api("/api/rooms");
  const ul = $("#rooms"); ul.innerHTML = "";
  roomList.forEach((r) => {
    const li = el("li", r.id === currentRoom ? "active" : "", "# " + r.name);
    li.onclick = () => openRoom(r.id);
    ul.appendChild(li);
  });
  $("#input").disabled = !roomList.length;
  updateHint();
  if (!currentRoom && roomList.length) openRoom(roomList[0].id);
}
$("#new-room").onclick = async () => {
  const name = prompt("讨论室名称", "新讨论室"); if (!name) return;
  try {
    const r = await api("/api/rooms", { method: "POST", body: { name } });
    await loadRooms(); openRoom(r.id);
  } catch (err) { alert("新建失败：" + err.message); }
};

function clearLive() { Object.values(live).forEach((d) => d.remove()); live = {}; }

function connectWs(id, tok) {
  const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/rooms/${id}`);
  ws = sock;
  sock.onmessage = (e) => { if (tok === roomTok) onEvent(JSON.parse(e.data)); };
  sock.onclose = () => {
    if (tok !== roomTok || ws !== sock) return;  // 已切换讨论室：不重连
    $("#procs").textContent = "已断开";
    setTimeout(() => {
      if (tok !== roomTok || ws !== sock) return;
      connectWs(id, tok);  // 先连上再补消息，两者之间的消息按 id 去重
      catchUp(tok).then(refreshState, () => {});
    }, 1000);
  };
}

// 补上 lastId 之后的消息（首次打开、重新同步、断线重连都走这里）
async function catchUp(tok) {
  clearLive();
  for (;;) {
    const batch = await api(`/api/rooms/${currentRoom}/messages?after=${lastId}`);
    if (tok !== roomTok) return;
    batch.forEach(renderMessage);
    if (batch.length < 1000) break;  // 一次最多 1000 条
  }
  await Promise.all([loadAgents(tok), loadStatus(tok)]);
}

async function openRoom(id) {
  const tok = ++roomTok;
  currentRoom = id; live = {}; seen = new Set(); lastId = 0; discussing = false;
  showView("chat");
  $("#messages").innerHTML = "";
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
  const bar = $("#agents-bar"); bar.innerHTML = "";
  agents.forEach((a) => {
    const c = el("span", "chip" + (a.busy ? " busy" : ""), `${a.name} · ${a.model || "默认模型"}${a.effort ? " · " + a.effort : ""}`);
    c.style.color = `var(--${a.id})`;
    c.onclick = () => pickModel(a);
    bar.appendChild(c);
  });
}
async function pickModel(a) {
  const tok = roomTok, room = currentRoom;
  try {
    const res = await api(`/api/rooms/${room}/models/${a.id}`);
    if (tok !== roomTok) return;
    const list = res.models.map((m, i) => `${i + 1}. ${m.name} (${m.id})`).join("\n");
    const pick = prompt(`${a.name} 可选模型${res.cached ? "（缓存）" : ""}：\n${list}\n\n输入序号或模型 ID（留空=默认）`, "");
    if (pick === null) return;
    const m = /^\d+$/.test(pick) ? res.models[+pick - 1] : res.models.find((x) => x.id === pick) || (pick ? { id: pick, efforts: [] } : null);
    let effort = null;
    if (m && m.efforts && m.efforts.length) effort = prompt(`推理强度（${m.efforts.join(" / ")}，留空=默认）`, "") || null;
    await api(`/api/rooms/${room}/agents/${a.id}`, { method: "PUT", body: { model: m ? m.id : null, effort } });
  } catch (err) { alert("切换模型失败：" + err.message); }
  loadAgents().catch(() => {});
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

function trackDiscussion(m) {
  if (m.kind === "round" && m.content.startsWith("结构化讨论开始")) discussing = true;
  else if (m.kind === "system" && /结论已保存|讨论已停止|结论未保存|讨论结束/.test(m.content)) discussing = false;
  else return;
  updateHint();
}

function renderMessage(m) {
  if (seen.has(m.id)) return;
  seen.add(m.id);
  lastId = Math.max(lastId, m.id);
  trackDiscussion(m);
  const box = $("#messages"), stick = nearBottom(box);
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
    const path = `/api/memory/${r.agent}/${r.id}`;
    if (r.action === "add") d.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "DELETE" })));
    else if (r.action === "delete") d.appendChild(undoLink("恢复", "已恢复", () => api(path + "/restore", { method: "POST" })));
    else if (r.action === "update" && typeof r.old === "string")
      d.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "PUT", body: { content: r.old } })));
    box.appendChild(d);
  } else {
    box.appendChild(el("div", m.kind === "round" ? "round" : "sys", m.content));
  }
  if (stick) box.scrollTop = box.scrollHeight;
}

function onEvent(ev) {
  const box = $("#messages");
  if (ev.type === "message") {
    if (live[ev.message.author]) { live[ev.message.author].remove(); delete live[ev.message.author]; }
    renderMessage(ev.message);
  } else if (ev.type === "resync") {
    catchUp(roomTok).catch(() => {});
  } else if (ev.type === "turn_start") {
    if (live[ev.agent]) live[ev.agent].remove();
    const stick = nearBottom(box);
    const d = el("div", "msg " + ev.agent);
    d.appendChild(el("div", "who", NAMES[ev.agent] + " · 正在输出…"));
    d.appendChild(el("div", "body", ""));
    live[ev.agent] = d; box.appendChild(d);
    if (stick) box.scrollTop = box.scrollHeight;
    loadAgents().catch(() => {});
  } else if (ev.type === "delta" && live[ev.agent]) {
    const stick = nearBottom(box);
    live[ev.agent].querySelector(".body").textContent += ev.text;
    if (stick) box.scrollTop = box.scrollHeight;
  } else if (ev.type === "tool" && live[ev.agent]) {
    live[ev.agent].appendChild(el("div", "tool", "[工具] " + ev.text));
  } else if (ev.type === "turn_end") {
    if (live[ev.agent]) { live[ev.agent].remove(); delete live[ev.agent]; }
    loadAgents().catch(() => {}); loadStatus().catch(() => {}); refreshState();
  }
}

// 输入
$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#input").value.trim(); if (!text || !currentRoom) return;
  $("#input").value = ""; updateHint();
  try { await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text } }); }
  catch (err) { $("#input").value = text; updateHint(); alert("发送失败：" + err.message); }
};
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
$("#input").oninput = updateHint;

// 其他页面
function showView(name) {
  viewTok++;
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + name).classList.remove("hidden");
  const fail = (err) => $("#view-" + name).appendChild(el("p", "muted", "加载失败：" + err.message));
  if (name === "memory") renderMemory().catch(fail);
  if (name === "conclusions") renderConclusions().catch(fail);
  if (name === "settings") renderSettings().catch(fail);
}
document.querySelectorAll(".nav").forEach((b) => (b.onclick = () => showView(b.dataset.view)));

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
  v.append(nav, el("pre", "", d.content));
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
