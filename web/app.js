const NAMES = { claude: "Claude", codex: "Codex", antigravity: "Antigravity", user: "你", system: "系统" };
const AGENT_IDS = ["claude", "codex", "antigravity"];
const VIEW_NAMES = { chat: "讨论室", coding: "代码协作", extensions: "扩展中心", memory: "记忆面板", conclusions: "讨论结论", trash: "回收站", settings: "设置" };
const SVG_NS = "http://www.w3.org/2000/svg";
const $ = (s) => document.querySelector(s);
// roomTok：每次切换讨论室 +1，await 之后发现它变了就放弃（防止旧讨论室的结果画到新讨论室里）
// viewTok：每次切换 / 重画页面 +1，作用相同
let currentRoom = null, roomTok = 0, viewTok = 0, ws = null;
// msgEls：消息 id → 页面元素（含正在输出的预留行），按 id 原位更新
const PAGE_SIZE = 120;
let msgEls = new Map(), lastId = 0, oldestId = 0, hasMoreHistory = false, loadingOlder = false;
let discussing = false, codingRunning = false, settings = {}, roomList = [], workspace = null, resetFor = null;
let workspaceVersion = 0;
let discussionStart = null, discussionRound = null, discussionEnd = 0, summaryId = 0;
let displayedRound = "", agentRequest = 0, roomsRequest = 0;
const replyBuffers = new WeakMap();
const roomAgents = new Map(), modelWrites = new Map();
const MENTION_AGENTS = { claude: "claude", codex: "codex", agy: "antigravity", gemini: "antigravity", antigravity: "antigravity" };
let composerAgent = "antigravity";

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-Studio": "1" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText || "HTTP " + r.status);
  return r.json();
}

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function nearBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 80; }

function icon(name, cls = "icon") {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(SVG_NS, "use");
  use.setAttribute("href", "assets/icons.svg?v=2#" + name);
  svg.appendChild(use);
  return svg;
}

function _svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

let _brandSvgSeq = 0;

const _CLAUDE_MARK_D = "M39.3 34.4 C40.4 30.6 40.4 24.2 41.3 20 C41.6 18.3 42.5 17.5 43.5 17.6 C44.9 17.7 45.4 19 45.1 20.7 L43.2 32.1 C43 33.2 43.6 33.5 44.3 32.7 C47.3 29.4 49.4 24 52.2 22.6 C53.8 21.6 55.3 22.0 56.1 23.3 C57.1 24.9 56.1 26.2 55.3 27.4 L49.1 35.8 C48.6 36.5 49 37.3 50 37.2 L59.8 35.2 C61.3 34.9 62.6 35.5 62.5 36.7 C62.4 37.8 61.7 38.2 60.4 38.5 L48.8 40.8 C47.9 41 47.7 41.6 48.8 41.7 L59.7 42.7 C61.4 42.9 62.6 44.1 62.6 45.2 C62.5 46.7 60.8 46.9 59.3 46.6 L48.4 44.4 C47.4 44.2 47 44.9 47.9 45.6 L56.6 53.3 C57.6 54.2 58.0 55.1 57.4 55.7 C56.9 56.3 55.9 55.9 55.1 55.2 L48 49.2 C47.3 48.6 46.9 49.1 47.3 49.9 L51.6 56.4 C52.4 57.7 52.2 59 51.4 59.5 C50.4 60.2 49.4 59.7 48.5 58.5 L42.7 49.7 C42.2 48.8 41.6 48.8 41.4 49.8 L40.2 60.9 C40 62.5 39.3 63.2 38.4 63.1 C37.3 63.1 36.5 62.3 36.7 60.6 L38.5 48 C38.6 47.3 38 47.1 37.6 47.7 L29.1 58.7 C28.5 59.6 27.5 60 26.9 59.5 C26.2 59 26.4 58 27.1 57.1 L34.7 47.5 C35.5 46.5 34.8 45.8 33.9 46.4 L24.1 52.6 C22.9 53.4 21.8 53.3 21.2 52.5 C20.7 51.7 21.4 50.7 22.4 49.9 L33.5 43.1 C34.2 42.6 34 42.1 33 42 L18.3 41.3 C16.9 41.2 16 40.6 16 39.7 C16.1 38.7 17.1 38.3 18.5 38.4 L33 39.6 C34.2 39.7 34 38.9 33.3 38.3 L21.3 30 C19.8 29 19.4 27.5 20.1 26.4 C20.7 25.4 22 25.1 23.4 26 L32.7 33.8 C33.5 34.5 34 34 33.5 33.1 C31.2 29.1 28.3 24.3 27.2 21.2 C26.5 19.5 27.1 17.6 28.7 17 C30.4 16.4 31.7 17.3 32.5 18.9 L38.6 34.2 C38.8 34.7 39.1 34.8 39.3 34.4 Z";

const _CLAUDE_RAYS = [
  ["M40 41 L-26.94 20.53 L-7.74 -10.19 Z", "-5.60px", "-3.50px"],
  ["M40 41 L-7.74 -10.19 L30.26 -28.32 Z", "-2.84px", "-5.96px"],
  ["M40 41 L30.26 -28.32 L69.58 -22.44 Z", "0.98px", "-6.53px"],
  ["M40 41 L69.58 -22.44 L103.44 11.42 Z", "4.67px", "-4.67px"],
  ["M40 41 L103.44 11.42 L109.96 43.44 Z", "6.47px", "-1.32px"],
  ["M40 41 L109.96 43.44 L101.22 74.94 Z", "6.36px", "1.76px"],
  ["M40 41 L101.22 74.94 L85.92 93.83 Z", "5.13px", "4.15px"],
  ["M40 41 L85.92 93.83 L56.93 108.92 Z", "3.05px", "5.85px"],
  ["M40 41 L56.93 108.92 L21.88 108.61 Z", "-0.06px", "6.60px"],
  ["M40 41 L21.88 108.61 L-7.74 92.19 Z", "-3.20px", "5.77px"],
  ["M40 41 L-7.74 92.19 L-27.61 59.12 Z", "-5.66px", "3.40px"],
  ["M40 41 L-27.61 59.12 L-26.94 20.53 Z", "-6.60px", "-0.12px"],
];

const _CODEX_MARK_D = "M54.0593 52.4423V44.7925C54.0593 44.1482 54.3011 43.6649 54.8645 43.3432L70.2451 34.4855C72.3387 33.2777 74.835 32.7143 77.4114 32.7143C87.0741 32.7143 93.1945 40.2032 93.1945 48.1748C93.1945 48.7383 93.1945 49.3826 93.1137 50.0269L77.1698 40.6859C76.2036 40.1225 75.237 40.1225 74.2708 40.6859L54.0593 52.4423ZM89.9731 82.2365V63.9572C89.9731 62.8296 89.4896 62.0243 88.5236 61.4608L68.3121 49.7043L74.9151 45.9194C75.4786 45.5977 75.9619 45.5977 76.5255 45.9194L91.9059 54.7771C96.3351 57.3542 99.3141 62.8296 99.3141 68.1438C99.3141 74.2635 95.6908 79.9005 89.9731 82.2359V82.2365ZM49.3084 66.1318L42.7054 62.2668C42.142 61.9451 41.9002 61.4616 41.9002 60.8174V43.1022C41.9002 34.4864 48.5032 27.9634 57.4416 27.9634C60.824 27.9634 63.9638 29.091 66.6218 31.1041L50.7585 40.2841C49.7926 40.8475 49.3092 41.6527 49.3092 42.7805V66.1325L49.3084 66.1318ZM63.5211 74.345L54.0593 69.0306V57.7576L63.5211 52.4432L72.9823 57.7576V69.0306L63.5211 74.345ZM69.6006 98.8248C66.2183 98.8248 63.0786 97.6972 60.4206 95.6843L76.2837 86.5041C77.2498 85.9407 77.7331 85.1355 77.7331 84.0077V60.6557L84.417 64.5207C84.9804 64.8424 85.2222 65.3257 85.2222 65.9702V83.6854C85.2222 92.3012 78.5384 98.8241 69.6006 98.8241V98.8248ZM50.5162 80.8679L35.1356 72.0104C30.7064 69.4332 27.7274 63.958 27.7274 58.6436C27.7274 52.4432 31.4316 46.8871 37.1485 44.5517V62.9111C37.1485 64.0387 37.632 64.8439 38.598 65.4075L58.7294 77.0831L52.1265 80.8679C51.5631 81.1897 51.0796 81.1897 50.5162 80.8679ZM49.6309 94.0739C40.5316 94.0739 33.8479 87.2293 33.8479 78.7742C33.8479 78.1299 33.9286 77.4857 34.0087 76.8414L49.8719 86.0214C50.8379 86.585 51.8047 86.585 52.7707 86.0214L72.9823 74.3459V81.9957C72.9823 82.64 72.7406 83.1233 72.177 83.445L56.7966 92.3027C54.7029 93.5105 52.2065 94.0739 49.6301 94.0739H49.6309ZM69.6006 103.656C79.3442 103.656 87.4767 96.731 89.3295 87.551C98.3481 85.2156 104.146 76.7605 104.146 68.1447C104.146 62.5077 101.73 57.0325 97.382 53.0866C97.7846 51.3955 98.0262 49.7043 98.0262 48.014C98.0262 36.4992 88.6852 27.8825 77.8948 27.8825C75.7211 27.8825 73.6274 28.2043 71.5336 28.9294C67.9095 25.3862 62.9169 23.1317 57.4416 23.1317C47.6981 23.1317 39.5656 30.0563 37.7129 39.2364C28.6942 41.5718 22.8965 50.0269 22.8965 58.6427C22.8965 64.2797 25.312 69.7549 29.6604 73.7008C29.2578 75.3919 29.0161 77.0831 29.0161 78.7735C29.0161 90.2883 38.3571 98.9048 49.1474 98.9048C51.3212 98.9048 53.415 98.5831 55.5088 97.858C59.132 101.401 64.1246 103.656 69.6006 103.656Z";

const _CODEX_RIBBON_D = "M71.534 28.929 C67.91 25.386 62.917 23.132 57.442 23.132 C46.15 23.132 37.149 32.31 37.149 43.102 V62.911 C37.149 64.039 37.632 64.844 38.598 65.408 L62.52 79.28 L67.30 76.52 L42.705 62.267 C42.142 61.945 41.900 61.462 41.900 60.817 V43.102 C41.900 34.486 48.503 27.963 57.442 27.963 C60.824 27.963 63.964 29.091 66.622 31.104 Z";

const _CODEX_PETALS = [
  [0, "-5.20px", "-9.01px"],
  [60, "5.20px", "-9.01px"],
  [120, "10.40px", "0.00px"],
  [180, "5.20px", "9.01px"],
  [240, "-5.20px", "9.01px"],
  [300, "-10.40px", "0.00px"],
];

const _GEMINI_OUTLINE_D = "M57.8647 29.0109C52.865 26.8587 48.4905 23.9061 44.7393 20.1567C40.99 16.4074 38.0373 12.031 35.8851 7.03132C35.0589 5.11516 34.395 3.14552 33.886 1.12608C33.72 0.465846 33.128 0.00109863 32.4475 0.00109863C31.7669 0.00109863 31.1749 0.465846 31.009 1.12608C30.4999 3.14552 29.836 5.11332 29.0098 7.03132C26.8576 12.031 23.905 16.4074 20.1556 20.1567C16.4063 23.9061 12.0299 26.8587 7.03022 29.0109C5.11406 29.8371 3.14442 30.501 1.12498 31.0101C0.464747 31.176 0 31.768 0 32.4486C0 33.1291 0.464747 33.7211 1.12498 33.8871C3.14442 34.3961 5.11222 35.06 7.03022 35.8862C12.0299 38.0384 16.4045 40.9911 20.1556 44.7404C23.9068 48.4897 26.8576 52.8661 29.0098 57.8658C29.836 59.782 30.4999 61.7516 31.009 63.771C31.1749 64.4313 31.7669 64.896 32.4475 64.896C33.128 64.896 33.72 64.4313 33.886 63.771C34.395 61.7516 35.0589 59.7838 35.8851 57.8658C38.0373 52.8661 40.99 48.4916 44.7393 44.7404C48.4886 40.9911 52.865 38.0384 57.8647 35.8862C59.7809 35.06 61.7505 34.3961 63.7699 33.8871C64.4302 33.7211 64.8949 33.1291 64.8949 32.4486C64.8949 31.768 64.4302 31.176 63.7699 31.0101C61.7505 30.501 59.7827 29.8371 57.8647 29.0109Z";

const _GEMINI_MASK_D = "M32.4473 0C33.1278 0 33.7197 0.464783 33.8857 1.125C34.3947 3.14441 35.0586 5.11414 35.8848 7.03027C38.0369 12.0299 40.99 16.406 44.7393 20.1553C48.4903 23.9045 52.8647 26.8576 57.8643 29.0098C59.7821 29.8359 61.7502 30.4998 63.7695 31.0088C64.4297 31.1748 64.8944 31.7668 64.8945 32.4473C64.8945 33.1278 64.4298 33.7198 63.7695 33.8857C61.7502 34.3947 59.7803 35.0586 57.8643 35.8848C52.8646 38.037 48.4885 40.99 44.7393 44.7393C40.99 48.4904 38.037 52.8646 35.8848 57.8643C35.0586 59.7822 34.3947 61.7502 33.8857 63.7695C33.7198 64.4298 33.1278 64.8945 32.4473 64.8945C31.7668 64.8944 31.1748 64.4297 31.0088 63.7695C30.4998 61.7502 29.8359 59.7803 29.0098 57.8643C26.8576 52.8647 23.9063 48.4885 20.1553 44.7393C16.4041 40.99 12.0299 38.0369 7.03027 35.8848C5.1123 35.0586 3.14441 34.3947 1.125 33.8857C0.464783 33.7197 0 33.1278 0 32.4473C8.67651e-05 31.7668 0.464826 31.1748 1.125 31.0088C3.14442 30.4998 5.11413 29.836 7.03027 29.0098C12.03 26.8575 16.406 23.9046 20.1553 20.1553C23.9046 16.406 26.8575 12.03 29.0098 7.03027C29.836 5.11229 30.4998 3.14442 31.0088 1.125C31.1748 0.464826 31.7668 8.67651e-05 32.4473 0Z";

const _GEMINI_FILTERS = [
  [1, "-19.8236", "13.1523", "39.2739", "43.2171", "2.45965"],
  [2, "-15.001", "-40.257", "84.8677", "85.6878", "11.8911"],
  [3, "-20.7758", "11.9273", "79.454", "90.9166", "10.1086"],
  [4, "-20.7758", "11.9273", "79.454", "90.9166", "10.1086"],
  [5, "-19.8449", "15.459", "79.7306", "81.5048", "10.1086"],
  [6, "29.8324", "-11.5524", "75.1172", "73.7582", "9.60613"],
  [7, "-38.5827", "-16.2526", "78.1352", "78.7578", "8.70591"],
  [8, "8.1068", "-5.96578", "78.877", "77.5394", "7.77473"],
  [9, "13.5873", "-18.4881", "56.2718", "51.8102", "6.95694"],
  [10, "-15.5259", "-31.297", "70.8565", "69.3059", "5.87598"],
  [11, "-14.1676", "20.9644", "55.5015", "51.5714", "7.27253"],
];

const _GEMINI_BLOBS = [
  [1, "ellipse", { cx: "14.4072", cy: "16.9504", rx: "14.4072", ry: "16.9504", transform: "matrix(0.942341 0.334654 -0.334652 0.942342 -8.09058 13.9664)", fill: "#FFE432" }],
  [2, "ellipse", { cx: "27.4329", cy: "2.5869", rx: "18.6516", ry: "19.0617", fill: "#FC413D" }],
  [3, "ellipse", { cx: "18.9512", cy: "57.3856", rx: "19.4934", ry: "25.2529", transform: "rotate(-2.79865 18.9512 57.3856)", fill: "#00B95C" }],
  [4, "ellipse", { cx: "18.9512", cy: "57.3856", rx: "19.4934", ry: "25.2529", transform: "rotate(-2.79865 18.9512 57.3856)", fill: "#00B95C" }],
  [5, "ellipse", { cx: "20.0204", cy: "56.2114", rx: "19.1065", ry: "21.0345", transform: "rotate(-31.3178 20.0204 56.2114)", fill: "#00B95C" }],
  [6, "ellipse", { cx: "67.391", cy: "25.3267", rx: "18.3463", ry: "17.6668", fill: "#3186FF" }],
  [7, "ellipse", { cx: "21.222", cy: "22.3842", rx: "21.222", ry: "22.3842", transform: "matrix(0.795985 0.605316 -0.605314 0.795987 -2.85815 -7.53723)", fill: "#FBBC04" }],
  [8, "ellipse", { cx: "24.4687", cy: "22.6039", rx: "24.4687", ry: "22.6039", transform: "matrix(0.824033 0.566542 -0.566539 0.824035 40.1882 0.315002)", fill: "#3186FF" }],
  [9, "path", { d: "M54.9838 -2.33625C57.8168 1.51558 54.1765 9.00477 46.8529 14.3913C39.5293 19.7779 31.2957 21.022 28.4627 17.1702C25.6296 13.3184 29.27 5.82919 36.5935 0.442635C43.9171 -4.94392 52.1507 -6.18807 54.9838 -2.33625Z", fill: "#749BFF" }],
  [10, "ellipse", { cx: "19.9023", cy: "3.35597", rx: "27.9712", ry: "17.3877", transform: "rotate(-42.848 19.9023 3.35597)", fill: "#FC413D" }],
  [11, "ellipse", { cx: "13.5831", cy: "46.7501", rx: "14.9887", ry: "8.71667", transform: "rotate(35.592 13.5831 46.7501)", fill: "#FFEE48" }],
];

function agentAvatar(agent) {
  const uid = ++_brandSvgSeq;
  const wrap = el("span", "agent-avatar brand-avatar");
  wrap.dataset.agent = agent;
  wrap.setAttribute("aria-hidden", "true");
  const svg = _svgEl("svg", { viewBox: "0 0 80 80", class: `brand-svg brand-${agent}` });
  const defs = _svgEl("defs");

  if (agent === "claude") {
    // Claude 透明底橙黄渐变星芒：回复时旋转 + 12 瓣径向拆分重组
    const gradId = `c-org-${uid}`;
    const markId = `c-mrk-${uid}`;
    const grad = _svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
    grad.append(
      _svgEl("stop", { "stop-color": "#d97757" }),
      _svgEl("stop", { offset: ".91", "stop-color": "#da6945" }),
      _svgEl("stop", { offset: "1", "stop-color": "#df6d47" }),
    );
    defs.append(grad, _svgEl("path", { id: markId, fill: `url(#${gradId})`, d: _CLAUDE_MARK_D }));
    _CLAUDE_RAYS.forEach(([clipD], idx) => {
      const cp = _svgEl("clipPath", { id: `c-ray-${uid}-${idx}` });
      cp.appendChild(_svgEl("path", { d: clipD }));
      defs.appendChild(cp);
    });
    svg.appendChild(defs);

    const spin = _svgEl("g", { class: "mark-spin" });
    const whole = _svgEl("g", { class: "whole", transform: "translate(-7.2 -7.2) scale(1.18)" });
    whole.appendChild(_svgEl("use", { href: `#${markId}` }));
    const parts = _svgEl("g", { class: "parts" });
    _CLAUDE_RAYS.forEach(([, dx, dy], idx) => {
      const piece = _svgEl("g", { class: "piece", style: `--dx:${dx};--dy:${dy};--twist:0deg` });
      const inner = _svgEl("g", { transform: "translate(-7.2 -7.2) scale(1.18)" });
      inner.appendChild(_svgEl("use", { href: `#${markId}`, "clip-path": `url(#c-ray-${uid}-${idx})` }));
      piece.appendChild(inner);
      parts.appendChild(piece);
    });
    spin.append(whole, parts);
    svg.appendChild(spin);
  } else if (agent === "codex") {
    // Codex ChatGPT Blossom 六瓣花结：浅色黑、深色白，回复时旋转 + 六瓣独立展开再扣合
    const markId = `g-mrk-${uid}`;
    const ribId = `g-rib-${uid}`;
    defs.append(
      _svgEl("path", { id: markId, d: _CODEX_MARK_D }),
      _svgEl("path", { id: ribId, d: _CODEX_RIBBON_D }),
    );
    svg.appendChild(defs);

    const spin = _svgEl("g", { class: "mark-spin" });
    const whole = _svgEl("g", { class: "whole", fill: "currentColor", transform: "translate(-2.94 -2.86) scale(.676)" });
    whole.appendChild(_svgEl("use", { href: `#${markId}` }));
    const parts = _svgEl("g", { class: "parts", fill: "currentColor" });
    _CODEX_PETALS.forEach(([deg, dx, dy]) => {
      const piece = _svgEl("g", { class: "piece", style: `--dx:${dx};--dy:${dy};--twist:-7deg` });
      const inner = _svgEl("g", { transform: "translate(-2.94 -2.86) scale(.676)" });
      inner.appendChild(_svgEl("use", { href: `#${ribId}`, transform: `rotate(${deg} 63.521 63.394)` }));
      piece.appendChild(inner);
      parts.appendChild(piece);
    });
    spin.append(whole, parts);
    svg.appendChild(spin);
  } else {
    // Antigravity 标准 Gemini 四色星芒：旋转时斜向高光扫过
    const outId = `a-out-${uid}`;
    const clipId = `a-clp-${uid}`;
    const maskId = `a-msk-${uid}`;
    const g12Id = `a-g12-${uid}`;
    const glossId = `a-gls-${uid}`;

    defs.appendChild(_svgEl("path", { id: outId, d: _GEMINI_OUTLINE_D }));
    const glossClip = _svgEl("clipPath", { id: clipId });
    glossClip.appendChild(_svgEl("use", { href: `#${outId}` }));
    defs.appendChild(glossClip);

    const mask = _svgEl("mask", {
      id: maskId, style: "mask-type:alpha", maskUnits: "userSpaceOnUse",
      x: "0", y: "0", width: "65", height: "65",
    });
    mask.append(
      _svgEl("path", { d: _GEMINI_MASK_D, fill: "black" }),
      _svgEl("path", { d: _GEMINI_MASK_D, fill: `url(#${g12Id})` }),
    );
    defs.appendChild(mask);

    _GEMINI_FILTERS.forEach(([idx, x, y, w, h, std]) => {
      const flt = _svgEl("filter", {
        id: `a-flt-${uid}-${idx}`, x, y, width: w, height: h,
        filterUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
      });
      flt.append(
        _svgEl("feFlood", { "flood-opacity": "0", result: "BackgroundImageFix" }),
        _svgEl("feBlend", { mode: "normal", in: "SourceGraphic", in2: "BackgroundImageFix", result: "shape" }),
        _svgEl("feGaussianBlur", { stdDeviation: std, result: "blur" }),
      );
      defs.appendChild(flt);
    });

    const g12 = _svgEl("linearGradient", { id: g12Id, x1: "18.4474", y1: "43.4202", x2: "52.1528", y2: "15.0035", gradientUnits: "userSpaceOnUse" });
    g12.append(
      _svgEl("stop", { "stop-color": "#4893FC" }),
      _svgEl("stop", { offset: "0.27", "stop-color": "#4893FC" }),
      _svgEl("stop", { offset: "0.776981", "stop-color": "#969DFF" }),
      _svgEl("stop", { offset: "1", "stop-color": "#BD99FE" }),
    );
    const gloss = _svgEl("linearGradient", { id: glossId, gradientUnits: "userSpaceOnUse", x1: "10", y1: "0", x2: "48", y2: "9" });
    gloss.append(
      _svgEl("stop", { offset: ".12", "stop-color": "#fff", "stop-opacity": "0" }),
      _svgEl("stop", { offset: ".50", "stop-color": "#fff", "stop-opacity": ".69" }),
      _svgEl("stop", { offset: ".88", "stop-color": "#fff", "stop-opacity": "0" }),
    );
    defs.append(g12, gloss);
    svg.appendChild(defs);

    const spin = _svgEl("g", { class: "mark-spin" });
    const stage = _svgEl("g", { transform: "translate(12.4 12.4) scale(.85)" });
    stage.appendChild(_svgEl("use", { href: `#${outId}`, fill: "#fff" }));
    const colorLayer = _svgEl("g", { mask: `url(#${maskId})` });
    _GEMINI_BLOBS.forEach(([idx, tag, attrs]) => {
      const grp = _svgEl("g", { filter: `url(#a-flt-${uid}-${idx})` });
      grp.appendChild(_svgEl(tag, attrs));
      colorLayer.appendChild(grp);
    });
    const shineWrap = _svgEl("g", { "clip-path": `url(#${clipId})` });
    shineWrap.appendChild(_svgEl("rect", { class: "shine", x: "7", y: "-6", width: "44", height: "77", fill: `url(#${glossId})` }));
    stage.append(colorLayer, shineWrap);
    spin.appendChild(stage);
    svg.appendChild(spin);
  }

  wrap.appendChild(svg);
  return wrap;
}

// 轻量悬浮通知（替代阻塞式的 alert）
function showToast(message, kind = "info") {
  const region = $("#toast-region");
  if (!region) { alert(message); return; }
  const toast = el("div", "toast");
  toast.dataset.kind = kind;
  toast.setAttribute("role", kind === "error" ? "alert" : "status");
  const body = el("div", "toast-body", message);
  const close = el("button", "toast-close");
  close.type = "button";
  close.title = "关闭";
  close.setAttribute("aria-label", "关闭提示");
  close.appendChild(icon("close"));
  const dismiss = () => toast.remove();
  close.onclick = dismiss;
  toast.append(body, close);
  region.appendChild(toast);
  while (region.children.length > 4) region.firstElementChild.remove();
  setTimeout(dismiss, kind === "error" ? 6500 : 4200);
}

// 主题切换（Obsidian Prism 四主题：暖白画册 / 白昼冷晶 / 哑光石墨 / 深空黑曜）
const PRISM_THEMES = [
  { id: "light", label: "暖白画册", desc: "暖石灰岩与徽墨，日间长文阅读", bg: "#f6f5f0", accent: "#b55233" },
  { id: "crystal", label: "白昼冷晶", desc: "冷瓷光透与冰钛描边，极净高对比", bg: "#eef3f8", accent: "#0f6e8c" },
  { id: "dark", label: "哑光石墨", desc: "哑光石墨与暖钛金，低眩光暗调", bg: "#181a1e", accent: "#c4b092" },
  { id: "obsidian", label: "深空黑曜", desc: "Obsidian Prism 光学冷曜与冰青微光", bg: "#090d16", accent: "#5cd4e6" },
];
const DARK_THEMES = new Set(["dark", "obsidian"]);

function currentTheme() {
  const explicit = document.documentElement.dataset.theme;
  if (PRISM_THEMES.some((t) => t.id === explicit)) return explicit;
  return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
function syncThemeButton() {
  const btn = $("#theme-toggle");
  if (!btn) return;
  const cur = currentTheme();
  const meta = PRISM_THEMES.find((t) => t.id === cur) || PRISM_THEMES[0];
  const label = `主题配色：${meta.label}（点击切换）`;
  btn.title = label;
  btn.setAttribute("aria-label", label);
  btn.dataset.themeMode = DARK_THEMES.has(cur) ? "dark" : "light";
}
if ($("#theme-toggle")) {
  $("#theme-toggle").onclick = () => {
    const btn = $("#theme-toggle");
    const dd = Dropdown.open(btn, "theme-menu");
    if (!dd) return;
    dd.body.appendChild(el("div", "dropdown-label", "外观配色 · Obsidian Prism"));
    const list = el("div", "dropdown-options");
    const cur = currentTheme();
    PRISM_THEMES.forEach((t) => {
      const swatch = el("span", "theme-swatch");
      swatch.style.setProperty("--swatch-bg", t.bg);
      swatch.style.setProperty("--swatch-accent", t.accent);
      list.appendChild(Dropdown.item(t.label, () => {
        document.documentElement.dataset.theme = t.id;
        try { localStorage.setItem("studio-theme", t.id); } catch {}
        syncThemeButton();
        dd.close();
      }, { selected: t.id === cur, detail: t.desc, leading: swatch }));
    });
    dd.body.appendChild(list);
    // 材质：液态玻璃（默认）/ 实色
    dd.body.appendChild(el("div", "dropdown-label", "材质"));
    const mats = el("div", "dropdown-options");
    const curMat = document.documentElement.dataset.material === "solid" ? "solid" : "glass";
    [["glass", "液态玻璃", "半透明毛玻璃、背景极光与棱镜光缘"], ["solid", "实色", "不透明表面，最省电、对比最稳"]].forEach(([id, label, detail]) => {
      mats.appendChild(Dropdown.item(label, () => {
        document.documentElement.dataset.material = id;
        try { localStorage.setItem("studio-material", id); } catch {}
        dd.close();
      }, { selected: id === curMat, detail }));
    });
    dd.body.appendChild(mats);
    dd.reposition();
  };
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", syncThemeButton);
  syncThemeButton();
}

// 液态玻璃棱镜光缘：指针悬停的玻璃卡片按指针位置点亮描边（每帧最多写一次，离开即熄灭）
(() => {
  const SEL = ".composer-shell, .mode-card, .msg.ai";
  let lit = null, pending = null;
  const flush = () => {
    const ev = pending; pending = null;
    if (!ev) return;
    const target = document.documentElement.dataset.material === "glass" ? ev.target.closest?.(SEL) : null;
    if (target !== lit) { lit?.classList.remove("glass-lit"); lit = target; lit?.classList.add("glass-lit"); }
    if (!lit) return;
    const r = lit.getBoundingClientRect();
    lit.style.setProperty("--mx", `${ev.clientX - r.left}px`);
    lit.style.setProperty("--my", `${ev.clientY - r.top}px`);
  };
  document.addEventListener("pointermove", (ev) => {
    if (ev.pointerType !== "mouse") return;
    if (!pending) requestAnimationFrame(flush);
    pending = ev;
  }, { passive: true });
  document.addEventListener("pointerleave", () => { lit?.classList.remove("glass-lit"); lit = null; });
})();

// 上下文窗口与 Token 计量（Obsidian Prism 液位瓶 + 侧栏光学进度条）
const DEFAULT_CONTEXT_WINDOWS = { claude: 200000, codex: 272000, antigravity: 1000000 };
const AGENT_MENTION_ALIAS = { claude: "@claude", codex: "@codex", antigravity: "@agy" };

function formatTokens(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  if (v >= 1_000_000) {
    const s = (v / 1_000_000).toFixed(2).replace(/\.?0+$/, "");
    return s + "M";
  }
  if (v >= 10_000) return `${Math.round(v / 1000)}k`;
  if (v >= 1000) {
    const s = (v / 1000).toFixed(1).replace(/\.0$/, "");
    return s + "k";
  }
  return String(v);
}

let inspCtxAgent = "antigravity";

function agentUsageInfo(id) {
  const info = roomAgents.get(id) || {};
  const u = info.usage || {};
  const limit = Math.max(1000, Number(u.limit ?? u.context_window) || DEFAULT_CONTEXT_WINDOWS[id] || 200000);
  const used = Math.max(0, Number(u.used ?? u.context_used) || 0);
  const pct = Math.min(100, Math.max(0, Number(u.pct ?? u.percent) || (used / limit) * 100));
  const level = u.level || (pct >= 90 ? "critical" : pct >= 75 ? "high" : pct >= 55 ? "warm" : "calm");
  const remaining = u.remaining != null ? Math.max(0, Number(u.remaining)) : Math.max(0, limit - used);
  const srcKey = u.source || (used > 0 ? "estimated" : "idle");
  const hasUsage = srcKey !== "idle" || used > 0 || Number(u.total_tokens) > 0;
  return {
    used,
    limit,
    pct,
    level,
    remaining,
    hasUsage,
    estimated: srcKey === "estimated",
    turns: Number(u.turns) || 0,
    input: Number(u.input_tokens) || 0,
    cached: Number(u.cache_read_tokens ?? u.cached_input_tokens) || 0,
    cacheWrite: Number(u.cache_creation_tokens) || 0,
    output: Number(u.output_tokens) || 0,
    source: srcKey === "exact" ? "CLI 实测" : srcKey === "estimated" ? "字符估算" : "未开始",
  };
}

function renderAgentContext(id) {
  const row = $(`#agents-bar [data-agent="${id}"]`);
  if (row) {
    const u = agentUsageInfo(id);
    const pctEl = row.querySelector(".agent-ctx-badge");
    if (pctEl) {
      pctEl.dataset.level = u.level;
      pctEl.textContent = `${Math.round(u.pct)}%`;
      pctEl.title = `${NAMES[id]} 上下文：${formatTokens(u.used)} / ${formatTokens(u.limit)}（${u.pct.toFixed(1)}%）`;
    }
  }
  if (id === inspCtxAgent) renderContextInspector(id);
}

function renderContextInspector(agent = inspCtxAgent) {
  if (!AGENT_IDS.includes(agent)) agent = "antigravity";
  inspCtxAgent = agent;
  const panel = $("#insp-ctx-panel");
  if (!panel) return;
  document.querySelectorAll("#insp-ctx-tabs [data-ctx-agent]").forEach((btn) => {
    const on = btn.dataset.ctxAgent === agent;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", String(on));
  });
  document.querySelectorAll("#agents-bar .agent-row").forEach((row) => {
    row.classList.toggle("is-focused", row.dataset.agent === agent);
  });

  const u = agentUsageInfo(agent);
  panel.dataset.level = u.level;
  panel.dataset.agent = agent;
  $("#insp-ctx-pct").textContent = `${Math.round(u.pct)}% 已用`;
  $("#insp-ctx-ratio").textContent = `${formatTokens(u.used)} / ${formatTokens(u.limit)}`;

  let inTok = u.input, cacheWriteTok = u.cacheWrite, cacheTok = u.cached, outTok = u.output;
  if (u.used > 0 && inTok + cacheWriteTok + cacheTok + outTok === 0) inTok = u.used;
  const inPct = Math.min(100, (inTok / u.limit) * 100);
  const cwPct = Math.min(100 - inPct, (cacheWriteTok / u.limit) * 100);
  const cachePct = Math.min(100 - inPct - cwPct, (cacheTok / u.limit) * 100);
  const outPct = Math.min(100 - inPct - cwPct - cachePct, (outTok / u.limit) * 100);
  $("#insp-seg-input").style.width = `${inPct.toFixed(2)}%`;
  if ($("#insp-seg-cache-write")) $("#insp-seg-cache-write").style.width = `${cwPct.toFixed(2)}%`;
  $("#insp-seg-cache").style.width = `${cachePct.toFixed(2)}%`;
  $("#insp-seg-output").style.width = `${outPct.toFixed(2)}%`;

  const rowsBox = $("#insp-ctx-rows");
  rowsBox.replaceChildren();
  const addRow = (dotCls, label, val, pctText, title = "") => {
    const r = el("div", "insp-ctx-row");
    if (title) r.title = title;
    const left = el("span", "insp-ctx-label");
    left.append(el("span", "insp-ctx-dot " + dotCls), el("span", "", label));
    r.append(left, el("span", "insp-ctx-val", val), el("span", "insp-ctx-share", pctText));
    rowsBox.appendChild(r);
  };
  const pctOf = (v) => `${((v / u.limit) * 100).toFixed(1)}%`;
  const totalInputTok = inTok + cacheWriteTok + cacheTok;
  const hitRate = totalInputTok > 0 && cacheTok > 0 ? Math.round((cacheTok / totalInputTok) * 100) : null;
  addRow("dot-input", "新增输入", formatTokens(inTok), pctOf(inTok), "未命中 Prompt Cache 的新增输入 token");
  if (cacheWriteTok > 0) {
    addRow("dot-cache-write", "缓存写入", formatTokens(cacheWriteTok), pctOf(cacheWriteTok), "本轮首次写入 Prompt Cache 的前缀 token");
  }
  addRow(
    "dot-cache",
    "缓存读取",
    formatTokens(cacheTok),
    pctOf(cacheTok),
    hitRate != null ? `Prompt Cache 命中率约 ${hitRate}%（${formatTokens(cacheTok)} / ${formatTokens(totalInputTok)} 输入）` : "",
  );
  addRow("dot-output", "模型输出", formatTokens(outTok), pctOf(outTok));
  rowsBox.appendChild(el("div", "insp-ctx-sep"));
  addRow("dot-free", "剩余空间", formatTokens(u.remaining), pctOf(u.remaining));
  addRow("dot-src", "计量来源", u.source, hitRate != null ? `命中 ${hitRate}%` : `${u.turns} 轮`, `已累计 ${u.turns} 轮`);

  $("#insp-ctx-hint").textContent = u.pct >= 75
    ? "占用偏高，建议压缩"
    : `剩余 ${formatTokens(u.remaining)} 可用`;
}

async function refreshInspectorSummary() {
  try {
    const s = await api("/api/workspace/summary");
    if ($("#insp-ws-name")) $("#insp-ws-name").textContent = s.name || workspaceName(s.workspace);
    if ($("#insp-ws-parent")) $("#insp-ws-parent").textContent = s.parent || "";
    const git = s.git || {};
    if ($("#insp-git-branch")) {
      $("#insp-git-branch").textContent = git.is_git && !git.error ? (git.branch || "HEAD") : "非 Git 目录";
    }
    if ($("#insp-git-state")) {
      const st = $("#insp-git-state");
      if (!git.is_git || git.error) {
        st.textContent = "";
        st.dataset.state = "none";
      } else {
        st.textContent = git.dirty ? "有改动" : "干净";
        st.dataset.state = git.dirty ? "dirty" : "clean";
      }
    }
    if ($("#insp-ext-meta") && s.extensions) {
      $("#insp-ext-meta").textContent = `项目 ${s.extensions.project || 0} · 全局 ${s.extensions.global || 0}`;
    }
    const rulesRow = $("#insp-rules-row");
    if (rulesRow && s.rules) {
      const files = s.rules.files || [];
      const over = s.rules.over_limit || [];
      const warn = s.rules.warn_files || [];
      const baks = s.rules.backups || [];
      rulesRow.classList.remove("hidden");
      const lbl = $("#insp-rules-label");
      const badge = $("#insp-rules-badge");
      if (over.length) {
        lbl.textContent = `${over[0].rel_path} 超限`;
        badge.textContent = `${over[0].kb} KB`;
        badge.dataset.state = "over";
      } else if (warn.length) {
        lbl.textContent = `${warn[0].rel_path} 偏大`;
        badge.textContent = `${warn[0].kb} KB`;
        badge.dataset.state = "warn";
      } else if (files.length) {
        lbl.textContent = files[0].rel_path;
        badge.textContent = `${files[0].kb} KB` + (baks.length ? ` · ${baks.length}备份` : "");
        badge.dataset.state = "ok";
      } else {
        lbl.textContent = "规则文件";
        badge.textContent = "未配置";
        badge.dataset.state = "ok";
      }
    }
    const conclBox = $("#insp-conclusions");
    if (conclBox) {
      conclBox.replaceChildren();
      const list = s.conclusions || [];
      if (!list.length) {
        conclBox.appendChild(el("div", "insp-empty-line", "暂无讨论结论（用 /讨论 生成）"));
      } else {
        list.slice(0, 4).forEach((c) => {
          const btn = el("button", "insp-output-item");
          btn.type = "button";
          btn.title = c.title || c.name;
          btn.append(icon("file"), el("span", "insp-output-name", c.name));
          btn.onclick = () => {
            showView("conclusions");
            showConclusion(c.name).catch((err) => showToast("打开失败：" + err.message, "error"));
          };
          conclBox.appendChild(btn);
        });
      }
    }
    const ch = s.changes || {};
    if ($("#insp-changes-files")) {
      $("#insp-changes-files").textContent = ch.files ? `${ch.files} 个文件` : "";
    }
    const diffBox = $("#insp-diff-stat");
    if (diffBox) {
      diffBox.replaceChildren();
      if (ch.files) {
        const btn = el("button", "insp-diff-pill");
        btn.type = "button";
        btn.title = "点击展开实时代码改动 Diff 抽屉";
        btn.append(
          el("span", "diff-plus", `+${ch.added || 0}`),
          el("span", "diff-minus", `-${ch.deleted || 0}`),
        );
        btn.onclick = () => openWorkspaceDiffDrawer();
        diffBox.appendChild(btn);
      } else {
        diffBox.appendChild(el("span", "insp-empty-line", git.is_git ? "工作区干净" : "非 Git 仓库"));
      }
    }
  } catch {
    // 忽略静默轮询错误
  }
}

let activeDiffDrawer = null;
function closeWorkspaceDiffDrawer() {
  if (!activeDiffDrawer) return;
  const d = activeDiffDrawer;
  activeDiffDrawer = null;
  document.removeEventListener("keydown", d.onKey);
  d.layer.remove();
}

let activeNativeMemDrawer = null;
function closeNativeMemoryDrawer() {
  if (!activeNativeMemDrawer) return;
  const d = activeNativeMemDrawer;
  activeNativeMemDrawer = null;
  document.removeEventListener("keydown", d.onKey);
  d.layer.remove();
}

let activeRulesDrawer = null;
function closeRulesDrawer() {
  if (!activeRulesDrawer) return;
  const d = activeRulesDrawer;
  activeRulesDrawer = null;
  document.removeEventListener("keydown", d.onKey);
  d.layer.remove();
}

async function openRulesDrawer() {
  closeRulesDrawer();
  closeNativeMemoryDrawer();
  closeWorkspaceDiffDrawer();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.closeDrawer();

  const layer = el("div", "ext-drawer-layer");
  const backdrop = el("div", "ext-drawer-backdrop");
  const drawer = el("aside", "ext-drawer nm-drawer");
  drawer.setAttribute("role", "dialog");
  drawer.setAttribute("aria-modal", "true");
  drawer.setAttribute("aria-label", "规则文件体积体检与自动拆分备份");

  const head = el("div", "ext-drawer-head");
  const ident = el("div", "ext-drawer-ident");
  const titleCol = el("div", "ext-drawer-title-col");
  const badges = el("div", "ext-drawer-badges");
  badges.append(el("span", "nm-badge is-project", "阈值 20 KB"), el("span", "nm-badge", "无损拆分 · 保留备份"));
  titleCol.append(el("h2", "ext-drawer-title", "规则文件体检与备份"), badges);
  ident.append(icon("file"), titleCol);

  const closeBtn = el("button", "icon-button ext-drawer-close");
  closeBtn.type = "button";
  closeBtn.title = "关闭";
  closeBtn.appendChild(icon("close"));
  closeBtn.onclick = closeRulesDrawer;
  head.append(ident, closeBtn);

  const body = el("div", "ext-drawer-body");
  body.appendChild(el("p", "muted", "正在检查项目规则文件…"));
  drawer.append(head, body);
  layer.append(backdrop, drawer);
  document.body.appendChild(layer);

  backdrop.onclick = closeRulesDrawer;
  const onKey = (e) => {
    if (e.key === "Escape" && !$("#confirm-dialog")?.open && !$("#studio-dropdown")) {
      e.preventDefault();
      closeRulesDrawer();
    }
  };
  document.addEventListener("keydown", onKey);
  const state = { layer, onKey };
  activeRulesDrawer = state;

  async function renderRulesBody() {
    try {
      const data = await api("/api/workspace/rules");
      if (activeRulesDrawer !== state) return;
      body.replaceChildren();

      const banner = el("div", "nm-banner");
      banner.append(
        icon("shield"),
        el("span", "", `Antigravity 在 ~22KB 截断、Codex 在 32KiB 截断、Claude 每次改动都会整份重追加。开启自动拆分后，规则文件超 ${data.threshold_kb} KB 会自动无损拆分为精简主文件 + docs/*-status.md + docs/*-history.md，原文完整备份在 .studio/backups/ 可一键还原。`),
      );
      body.appendChild(banner);

      const listTitle = el("div", "nm-toolbar");
      listTitle.append(
        el("span", "coding-roster-title", `当前工作区规则文件（${(data.files || []).length} 个）`),
        el("span", "nm-badge", data.auto_split_rules ? "自动拆分：已开启" : "自动拆分：已关闭"),
      );
      body.appendChild(listTitle);

      const fileList = el("div", "nm-list");
      if (!(data.files || []).length) {
        fileList.appendChild(el("p", "muted", "当前项目未发现 AGENTS.md / CLAUDE.md / GEMINI.md。"));
      } else {
        data.files.forEach((f) => {
          const card = el("div", "nm-card");
          const top = el("div", "nm-card-title-row");
          const stBadge = el("span", "nm-badge" + (f.level === "ok" ? "" : " is-project"),
            f.level === "over" ? `超限 · ${f.kb} KB` : f.level === "warn" ? `偏大 · ${f.kb} KB` : `正常 · ${f.kb} KB`);
          top.append(el("span", "nm-card-title", f.rel_path), stBadge);
          if (f.level !== "ok") {
            const splitBtn = el("button", "insp-action-btn", "立即拆分");
            splitBtn.type = "button";
            splitBtn.style.marginLeft = "auto";
            splitBtn.onclick = async () => {
              splitBtn.disabled = true;
              try {
                const res = await api("/api/workspace/rules/split", {
                  method: "POST",
                  body: { rel_path: f.rel_path, force: true, workspace },
                });
                const sp = (res.splits || [])[0];
                if (sp) {
                  showToast(`已拆分 ${sp.rel_path}（${(sp.orig_bytes / 1024).toFixed(1)}KB → ${(sp.new_bytes / 1024).toFixed(1)}KB）`, "success");
                } else {
                  showToast("文件无需进一步拆分", "info");
                }
                refreshInspectorSummary();
                renderRulesBody();
              } catch (err) {
                splitBtn.disabled = false;
                showToast("拆分失败：" + err.message, "error");
              }
            };
            top.appendChild(splitBtn);
          }
          card.appendChild(top);
          if (f.impacts?.length) {
            card.appendChild(el("div", "nm-card-desc", "影响：" + f.impacts.join(" · ")));
          }
          fileList.appendChild(card);
        });
      }
      body.appendChild(fileList);

      const baks = data.backups || [];
      if (baks.length) {
        const bakHead = el("div", "nm-toolbar");
        bakHead.append(
          el("span", "coding-roster-title", `自动拆分备份记录（${baks.length} 份）`),
          el("span", "nm-badge", ".studio/backups/"),
        );
        body.appendChild(bakHead);

        const bakList = el("div", "nm-list");
        baks.forEach((b) => {
          const card = el("div", "nm-card");
          const top = el("div", "nm-card-title-row");
          top.append(
            el("span", "nm-card-title", b.rel_path),
            el("span", "nm-badge", `${(b.orig_bytes / 1024).toFixed(1)}KB → ${(b.new_bytes / 1024).toFixed(1)}KB`),
            el("span", "nm-badge", `迁出 ${b.moved_count} 节`),
          );
          const restoreBtn = el("button", "insp-action-btn", "一键还原");
          restoreBtn.type = "button";
          restoreBtn.style.marginLeft = "auto";
          restoreBtn.onclick = async () => {
            const ok = await confirmDialog(`还原 ${b.rel_path}？`, [
              `将从备份 ${b.backup_name} 恢复完整原文件（${(b.orig_bytes / 1024).toFixed(1)} KB）。`,
              "注意：若「自动拆分超 20KB 规则文件」仍开启，下次发消息时可能再次触发拆分，可先在设置中关闭。",
            ], "确认还原");
            if (!ok) return;
            try {
              await api("/api/workspace/rules/restore", {
                method: "POST",
                body: { backup_id: b.id || b.backup_name, workspace },
              });
              showToast(`已从备份还原 ${b.rel_path}`, "success");
              refreshInspectorSummary();
              renderRulesBody();
            } catch (err) {
              showToast("还原失败：" + err.message, "error");
            }
          };
          top.appendChild(restoreBtn);
          card.append(top, el("div", "nm-card-desc", `${fmtTime(b.created)} · 归档：${b.history_path} / ${b.status_path}`));
          bakList.appendChild(card);
        });
        body.appendChild(bakList);
      }
    } catch (err) {
      if (activeRulesDrawer !== state) return;
      body.replaceChildren(el("p", "error", "加载规则体检失败：" + err.message));
    }
  }
  renderRulesBody();
}

function updateNativeMemBadge(st) {
  const meta = $("#insp-native-mem-meta");
  if (!meta) return;
  if (!currentRoom || !st) {
    meta.textContent = "未选择讨论室";
    meta.classList.remove("is-active");
    return;
  }
  const active = Number(st.active_count || 0);
  const total = Number(st.counts?.total || 0);
  const proj = Number(st.counts?.project || 0);
  if (st.enabled && active > 0) {
    meta.textContent = `已导入 ${active} 条`;
    meta.classList.add("is-active");
  } else if (proj > 0) {
    meta.textContent = `未导入 · 本项目 ${proj} 条`;
    meta.classList.remove("is-active");
  } else if (total > 0) {
    meta.textContent = `未导入 · 发现 ${total} 条`;
    meta.classList.remove("is-active");
  } else {
    meta.textContent = "未发现";
    meta.classList.remove("is-active");
  }
}

async function refreshRoomNativeMemory(tok = roomTok) {
  if (!currentRoom) { updateNativeMemBadge(null); return; }
  try {
    const st = await api(`/api/rooms/${currentRoom}/native-memory`);
    if (tok !== roomTok) return;
    updateNativeMemBadge(st);
  } catch {
    // 忽略静默刷新失败
  }
}

async function openNativeMemoryDrawer() {
  if (!currentRoom) { showToast("请先打开或新建一个讨论室", "info"); return; }
  closeNativeMemoryDrawer();
  closeWorkspaceDiffDrawer();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.closeDrawer();

  const roomObj = roomList.find((r) => r.id === currentRoom);
  const roomName = roomObj ? roomObj.name : `#${currentRoom}`;
  const rid = currentRoom;

  const layer = el("div", "ext-drawer-layer");
  const backdrop = el("div", "ext-drawer-backdrop");
  const drawer = el("aside", "ext-drawer nm-drawer");
  drawer.setAttribute("role", "dialog");
  drawer.setAttribute("aria-modal", "true");
  drawer.setAttribute("aria-label", "当前讨论室原生记忆（只读）");

  const head = el("div", "ext-drawer-head");
  const ident = el("div", "ext-drawer-ident");
  const titleCol = el("div", "ext-drawer-title-col");
  const title = el("h2", "ext-drawer-title", `原生记忆（只读）`);
  const sub = el("div", "ext-drawer-badges");
  sub.append(el("span", "nm-badge is-project", `讨论室：${roomName}`), el("span", "nm-badge", "只读 · 绝不回写"));
  titleCol.append(title, sub);
  ident.append(icon("lock"), titleCol);

  const closeBtn = el("button", "icon-button ext-drawer-close");
  closeBtn.type = "button";
  closeBtn.title = "关闭";
  closeBtn.setAttribute("aria-label", "关闭原生记忆抽屉");
  closeBtn.appendChild(icon("close"));
  closeBtn.onclick = closeNativeMemoryDrawer;
  head.append(ident, closeBtn);

  const body = el("div", "ext-drawer-body");
  body.appendChild(el("p", "muted", "正在扫描三家 CLI 原生记忆目录（只读）…"));

  const foot = el("div", "nm-drawer-foot");
  const footHint = el("span", "nm-foot-hint", "仅对当前讨论室生效");
  const saveBtn = el("button", "primary", "应用到当前讨论室");
  saveBtn.type = "button";
  saveBtn.disabled = true;
  foot.append(footHint, saveBtn);

  drawer.append(head, body, foot);
  layer.append(backdrop, drawer);
  document.body.appendChild(layer);

  backdrop.onclick = closeNativeMemoryDrawer;
  const onKey = (e) => {
    if (e.key === "Escape" && !$("#confirm-dialog")?.open && !$("#studio-dropdown")) {
      e.preventDefault();
      closeNativeMemoryDrawer();
    }
  };
  document.addEventListener("keydown", onKey);
  const state = { layer, onKey };
  activeNativeMemDrawer = state;

  try {
    const data = await api(`/api/rooms/${rid}/native-memory`);
    if (activeNativeMemDrawer !== state) return;
    updateNativeMemBadge(data);

    let enabled = Boolean(data.enabled);
    const picked = new Set(data.item_ids || []);
    const items = data.items || [];

    body.replaceChildren();
    const banner = el("div", "nm-banner");
    banner.append(
      icon("lock"),
      el("span", "", "仅以只读方式将选中的原生记忆注入本讨论室上下文；绝不会写入或修改 Claude / Codex / Antigravity 原生记忆目录。项目内 AGENTS.md / CLAUDE.md 等规则文件保持原样。"),
    );
    body.appendChild(banner);

    const toolbar = el("div", "nm-toolbar");
    const toggleLabel = el("label", "nm-toggle");
    const toggleCb = el("input");
    toggleCb.type = "checkbox";
    toggleCb.checked = enabled;
    toggleLabel.append(toggleCb, el("span", "", "本讨论室启用原生记忆只读导入"));

    const quick = el("div", "nm-quick-acts");
    const pickProjBtn = el("button", "insp-action-btn", "选本项目");
    pickProjBtn.type = "button";
    const clearBtn = el("button", "insp-action-btn insp-action-ghost", "全不选");
    clearBtn.type = "button";
    quick.append(pickProjBtn, clearBtn);
    toolbar.append(toggleLabel, quick);
    body.appendChild(toolbar);

    const listBox = el("div", "nm-list");
    body.appendChild(listBox);

    const syncUI = () => {
      const activeCount = enabled ? picked.size : 0;
      footHint.textContent = enabled
        ? (picked.size ? `已选 ${picked.size} 条（仅本讨论室可读，下一条消息生效）` : "已开启但未勾选条目")
        : "已关闭（本讨论室不注入外部原生记忆）";
      saveBtn.disabled = false;
      listBox.querySelectorAll(".nm-card").forEach((card) => {
        const id = card.dataset.nmId;
        const cb = card.querySelector('input[type="checkbox"]');
        if (cb) {
          cb.checked = picked.has(id);
          cb.disabled = !enabled;
        }
        card.classList.toggle("is-checked", enabled && picked.has(id));
        card.classList.toggle("is-disabled", !enabled);
      });
      pickProjBtn.disabled = !items.some((x) => x.matches_workspace);
      clearBtn.disabled = picked.size === 0;
      return activeCount;
    };

    if (!items.length) {
      listBox.appendChild(el("p", "muted", "当前项目及本机未发现可导入的 Claude / Codex / Antigravity 原生记忆文件。"));
      toggleCb.disabled = true;
    } else {
      items.forEach((it) => {
        const card = el("div", "nm-card");
        card.dataset.nmId = it.id;

        const rowHead = el("label", "nm-card-head");
        const cb = el("input");
        cb.type = "checkbox";
        cb.checked = picked.has(it.id);
        cb.onchange = () => {
          if (cb.checked) {
            picked.add(it.id);
            if (!enabled) { enabled = true; toggleCb.checked = true; }
          } else {
            picked.delete(it.id);
          }
          syncUI();
        };

        const meta = el("div", "nm-card-meta");
        const titleRow = el("div", "nm-card-title-row");
        titleRow.append(
          el("span", "nm-card-title", it.title),
          el("span", "nm-badge", it.provider_name || it.provider),
          el("span", "nm-badge" + (it.matches_workspace ? " is-project" : ""), it.matches_workspace ? "本项目" : "全局"),
          el("span", "nm-badge", `${it.size} 字`),
        );
        meta.append(titleRow, el("div", "nm-card-desc", it.description || it.filename));
        rowHead.append(cb, meta);
        card.appendChild(rowHead);

        const det = el("details", "nm-preview");
        det.append(el("summary", "", `只读预览原文（${it.filename}）`), el("pre", "", it.content));
        card.appendChild(det);
        listBox.appendChild(card);
      });
    }

    toggleCb.onchange = () => {
      enabled = toggleCb.checked;
      if (enabled && picked.size === 0) {
        items.filter((x) => x.matches_workspace).forEach((x) => picked.add(x.id));
      }
      syncUI();
    };
    pickProjBtn.onclick = () => {
      enabled = true;
      toggleCb.checked = true;
      picked.clear();
      items.filter((x) => x.matches_workspace).forEach((x) => picked.add(x.id));
      syncUI();
    };
    clearBtn.onclick = () => {
      picked.clear();
      syncUI();
    };

    saveBtn.onclick = async () => {
      saveBtn.disabled = true;
      try {
        const res = await api(`/api/rooms/${rid}/native-memory`, {
          method: "PUT",
          body: { enabled, item_ids: Array.from(picked), workspace },
        });
        updateNativeMemBadge(res);
        showToast(
          res.enabled && res.active_count
            ? `已为当前讨论室只读导入 ${res.active_count} 条原生记忆（下轮对话生效）`
            : "已关闭当前讨论室的原生记忆导入",
          "success",
        );
        closeNativeMemoryDrawer();
      } catch (err) {
        saveBtn.disabled = false;
        showToast("保存失败：" + err.message, "error");
      }
    };

    syncUI();
  } catch (err) {
    if (activeNativeMemDrawer !== state) return;
    body.replaceChildren(el("p", "error", "扫描原生记忆失败：" + err.message));
  }
}

async function openWorkspaceDiffDrawer() {
  closeWorkspaceDiffDrawer();
  closeNativeMemoryDrawer();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.closeDrawer();
  const layer = el("div", "ext-drawer-layer");
  const backdrop = el("div", "ext-drawer-backdrop");
  const drawer = el("aside", "ext-drawer diff-drawer");
  drawer.setAttribute("role", "dialog");
  drawer.setAttribute("aria-modal", "true");
  drawer.setAttribute("aria-label", "工作区代码改动 Diff");

  const head = el("div", "ext-drawer-head");
  const ident = el("div", "ext-drawer-ident");
  const titleCol = el("div", "ext-drawer-title-col");
  const title = el("h2", "ext-drawer-title", "工作区代码改动");
  const sub = el("div", "ext-drawer-badges");
  titleCol.append(title, sub);
  ident.append(icon("git-branch"), titleCol);

  const headActs = el("div", "diff-drawer-head-acts");
  const refreshBtn = el("button", "insp-action-btn");
  refreshBtn.type = "button";
  refreshBtn.append(icon("restore"), el("span", "", "刷新"));
  const reviewBtn = el("button", "insp-action-btn");
  reviewBtn.type = "button";
  reviewBtn.textContent = "发起 /评审";
  const closeBtn = el("button", "icon-button ext-drawer-close");
  closeBtn.type = "button";
  closeBtn.title = "关闭";
  closeBtn.setAttribute("aria-label", "关闭代码改动抽屉");
  closeBtn.appendChild(icon("close"));
  closeBtn.onclick = closeWorkspaceDiffDrawer;
  headActs.append(refreshBtn, reviewBtn, closeBtn);
  head.append(ident, headActs);

  const body = el("div", "ext-drawer-body");
  drawer.append(head, body);
  layer.append(backdrop, drawer);
  document.body.appendChild(layer);

  backdrop.onclick = closeWorkspaceDiffDrawer;
  const onKey = (e) => {
    if (e.key === "Escape" && !$("#confirm-dialog")?.open && !$("#studio-dropdown")) {
      e.preventDefault();
      closeWorkspaceDiffDrawer();
    }
  };
  document.addEventListener("keydown", onKey);
  const state = { layer, onKey };
  activeDiffDrawer = state;

  reviewBtn.onclick = async () => {
    closeWorkspaceDiffDrawer();
    if (!currentRoom) return;
    try {
      await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text: "/评审" } });
      showToast("已发起当前工作区改动只读评审", "info");
    } catch (err) {
      showToast("发送失败：" + err.message, "error");
    }
  };

  async function loadDiff() {
    body.replaceChildren(el("p", "muted", "正在加载工作区 Diff…"));
    try {
      const res = await api("/api/workspace/diff");
      if (activeDiffDrawer !== state) return;
      sub.replaceChildren();
      if (res.branch) sub.appendChild(el("span", "git-pill", res.branch));
      if (res.head) sub.appendChild(el("span", "coding-branch-code", res.head.slice(0, 7)));
      body.replaceChildren();
      if (res.error) {
        body.appendChild(el("p", "muted", res.error));
      } else if (!res.has_changes) {
        body.appendChild(el("p", "muted", "当前工作区干净，没有未提交的代码改动。"));
      } else {
        body.appendChild(CodingUI.renderDiff(res.diff_text, res.files, { defaultOpenMax: 4 }));
      }
      refreshInspectorSummary();
    } catch (err) {
      if (activeDiffDrawer !== state) return;
      body.replaceChildren(el("p", "error", "加载 Diff 失败：" + err.message));
    }
  }
  refreshBtn.onclick = loadDiff;
  loadDiff();
}

// 左右侧边栏拖拽调宽与折叠控制（持久化至 localStorage）
function initSidebars() {
  const root = document.documentElement;
  const syncButtons = () => {
    const lc = root.dataset.leftCollapsed === "true";
    const rc = root.dataset.rightCollapsed === "true";
    const lBtn = $("#toggle-left-rail");
    const rBtn = $("#toggle-right-rail");
    if (lBtn) {
      lBtn.setAttribute("aria-pressed", String(lc));
      lBtn.title = lc ? "展开左侧导航栏" : "折叠左侧导航栏";
    }
    if (rBtn) {
      rBtn.setAttribute("aria-pressed", String(rc));
      rBtn.title = rc ? "展开右侧信息栏" : "折叠右侧信息栏";
    }
  };

  if ($("#toggle-left-rail")) {
    $("#toggle-left-rail").onclick = () => {
      const next = root.dataset.leftCollapsed !== "true";
      if (next) root.dataset.leftCollapsed = "true";
      else delete root.dataset.leftCollapsed;
      try { localStorage.setItem("studio-left-collapsed", next ? "1" : "0"); } catch {}
      syncButtons();
    };
  }
  if ($("#toggle-right-rail")) {
    $("#toggle-right-rail").onclick = () => {
      const next = root.dataset.rightCollapsed !== "true";
      if (next) root.dataset.rightCollapsed = "true";
      else delete root.dataset.rightCollapsed;
      try { localStorage.setItem("studio-right-collapsed", next ? "1" : "0"); } catch {}
      syncButtons();
    };
  }

  function bindResizer(handle, { side, cssVar, storageKey, min, max }) {
    if (!handle) return;
    handle.ondblclick = () => {
      root.style.removeProperty(cssVar);
      try { localStorage.removeItem(storageKey); } catch {}
    };
    handle.onpointerdown = (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      handle.classList.add("dragging");
      document.body.classList.add("is-resizing");
      const panel = handle.parentElement;
      const startX = e.clientX;
      const startW = panel ? panel.getBoundingClientRect().width : min;
      let latest = startW;

      const onMove = (ev) => {
        const dx = ev.clientX - startX;
        const raw = side === "left" ? startW + dx : startW - dx;
        latest = Math.round(Math.max(min, Math.min(max, raw)));
        root.style.setProperty(cssVar, latest + "px");
      };
      const onUp = (ev) => {
        try { handle.releasePointerCapture(ev.pointerId); } catch {}
        handle.classList.remove("dragging");
        document.body.classList.remove("is-resizing");
        handle.removeEventListener("pointermove", onMove);
        handle.removeEventListener("pointerup", onUp);
        handle.removeEventListener("pointercancel", onUp);
        try { localStorage.setItem(storageKey, String(latest)); } catch {}
      };
      handle.addEventListener("pointermove", onMove);
      handle.addEventListener("pointerup", onUp);
      handle.addEventListener("pointercancel", onUp);
    };
  }

  bindResizer($("#resize-left"), {
    side: "left", cssVar: "--left-width", storageKey: "studio-left-width", min: 180, max: 440,
  });
  bindResizer($("#resize-right"), {
    side: "right", cssVar: "--right-width", storageKey: "studio-right-width", min: 230, max: 520,
  });
  syncButtons();

  const layoutBtn = $("#layout-toggle");
  const syncLayoutBtn = () => {
    if (!layoutBtn) return;
    const cols = root.dataset.chatLayout === "columns";
    layoutBtn.setAttribute("aria-pressed", String(cols));
    layoutBtn.title = cols ? "当前：三列并排布局（点击切回流式单列）" : "当前：流式单列布局（点击切换为三列并排）";
  };
  if (layoutBtn) {
    layoutBtn.onclick = () => {
      const next = root.dataset.chatLayout === "columns" ? "stream" : "columns";
      if (next === "columns") root.dataset.chatLayout = "columns";
      else delete root.dataset.chatLayout;
      try { localStorage.setItem("studio-chat-layout", next); } catch {}
      syncLayoutBtn();
      syncChatLayout();
      showToast(next === "columns" ? "已切换为三列并排布局（多位 AI 回复竖向并列）" : "已切换为流式单列布局", "info");
    };
    syncLayoutBtn();
  }
}
initSidebars();

function refreshComposerVial(agent = composerModelAgent()) {
  const vial = $("#context-vial");
  if (!vial) return;
  const u = agentUsageInfo(agent);
  vial.dataset.level = u.level;
  vial.dataset.agent = agent;
  const arc = vial.querySelector(".prism-ring-arc");
  if (arc) {
    const circ = 47.12;
    const clamped = u.used > 0 ? Math.max(4, Math.min(100, u.pct)) : 0;
    arc.style.strokeDashoffset = String((circ * (1 - clamped / 100)).toFixed(2));
  }
  const pct = vial.querySelector(".prism-vial-pct");
  if (pct) pct.textContent = `${Math.round(u.pct)}%`;
  vial.title = `${NAMES[agent]} 上下文窗口：${formatTokens(u.used)} / ${formatTokens(u.limit)}（${u.pct.toFixed(1)}%，${u.source}）— 点击查看三方限额`;
}

function openContextPopover(anchor, focusAgent = null) {
  if (!currentRoom) return;
  const dd = Dropdown.open(anchor, "prism-ctx-menu", { preferAbove: anchor.id === "context-vial" });
  if (!dd) return;
  const head = el("div", "prism-ctx-head");
  const titleWrap = el("div", "prism-ctx-title-wrap");
  titleWrap.append(icon("vial"), el("span", "prism-ctx-title", "上下文窗口与 Token 限额"));
  const reportBtn = el("button", "prism-ctx-mini", "发 /上下文");
  reportBtn.type = "button";
  reportBtn.onclick = async () => {
    dd.close();
    try { await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text: "/上下文" } }); }
    catch (err) { showToast("发送失败：" + err.message, "error"); }
  };
  head.append(titleWrap, reportBtn);
  dd.body.appendChild(head);

  const list = el("div", "prism-ctx-list");
  AGENT_IDS.forEach((id) => {
    const u = agentUsageInfo(id);
    const modelDesc = ModelMenu.describe(id, readAgentModel(id));
    const card = el("div", "prism-ctx-card" + (focusAgent === id ? " is-focus" : ""));
    card.dataset.agent = id;
    card.dataset.level = u.level;

    const top = el("div", "prism-ctx-top");
    const ident = el("div", "prism-ctx-ident");
    ident.append(agentAvatar(id), el("strong", "", NAMES[id]), el("span", "prism-ctx-model", modelDesc.name));
    const right = el("div", "prism-ctx-right");
    const src = el("span", "prism-ctx-src", u.source);
    const pct = el("span", "prism-ctx-pct", `${u.pct.toFixed(1)}%`);
    right.append(src, pct);
    top.append(ident, right);

    const track = el("div", "prism-ctx-track");
    const bar = el("span", "prism-ctx-bar");
    bar.style.width = `${Math.min(100, u.pct)}%`;
    track.appendChild(bar);

    const grid = el("div", "prism-ctx-grid");
    const cacheVal = u.cacheWrite > 0
      ? `${formatTokens(u.cached)} / 写 ${formatTokens(u.cacheWrite)}`
      : formatTokens(u.cached);
    [
      ["当前占用", `${formatTokens(u.used)} / ${formatTokens(u.limit)}`],
      [u.cacheWrite > 0 ? "缓存读 / 写" : "缓存读取", cacheVal],
      ["最近输出", formatTokens(u.output)],
      ["剩余空间", formatTokens(u.remaining)],
    ].forEach(([k, v]) => {
      const cell = el("div", "prism-ctx-cell");
      cell.append(el("span", "prism-ctx-k", k), el("span", "prism-ctx-v", v));
      grid.appendChild(cell);
    });

    const acts = el("div", "prism-ctx-actions");
    const compactBtn = el("button", "prism-ctx-btn", "压缩 (/compact)");
    compactBtn.type = "button";
    compactBtn.onclick = async () => {
      dd.close();
      try {
        await api(`/api/rooms/${currentRoom}/messages`, {
          method: "POST",
          body: { text: `/压缩 ${AGENT_MENTION_ALIAS[id]}` },
        });
        showToast(`已请求 ${NAMES[id]} 压缩上下文`, "info");
      } catch (err) {
        showToast("压缩失败：" + err.message, "error");
      }
    };
    const clearBtn = el("button", "prism-ctx-btn danger", "重置 (/clear)");
    clearBtn.type = "button";
    clearBtn.onclick = async () => {
      dd.close();
      try {
        await api(`/api/rooms/${currentRoom}/reset`, { method: "POST", body: { agents: [id] } });
        await loadAgents();
        showToast(`已清空 ${NAMES[id]} 的会话上下文与窗口计数`, "success");
      } catch (err) {
        showToast("重置失败：" + err.message, "error");
      }
    };
    acts.append(compactBtn, clearBtn);

    card.append(top, track, grid, acts);
    list.appendChild(card);
  });
  dd.body.appendChild(list);
  dd.reposition();
}

async function loadDynamicCommands() {
  try {
    const res = await api("/api/commands");
    if (typeof setDynamicCommands === "function") setDynamicCommands(res.builtin, res.skills);
  } catch {
    // 使用内置默认命令表
  }
}

// 通用确认框：lines 为若干行文字；setup(body, ok) 可往正文里加控件（如复选框）并控制确定按钮。返回 Promise<boolean>
function confirmDialog(title, lines, okLabel = "确定", { setup, primary = false, wide = false } = {}) {
  const dlg = $("#confirm-dialog");
  if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(confirm([title, ...lines].join("\n")));
  dlg.textContent = "";
  dlg.classList.remove("permanent", "wide");
  if (wide) dlg.classList.add("wide");
  const heading = el("h2", "confirm-title", title);
  heading.id = "confirm-title";
  dlg.appendChild(heading);
  const body = el("div", "confirm-body");
  lines.forEach((l) => body.appendChild(el("p", "confirm-line", l)));
  dlg.appendChild(body);
  const row = el("div", "confirm-actions");
  const cancel = el("button", "", "取消"), ok = el("button", primary ? "primary" : "danger", okLabel);
  cancel.type = ok.type = "button";
  row.append(cancel, ok);
  if (setup) setup(dlg, ok);
  dlg.appendChild(row);
  return new Promise((resolve) => {
    // Esc 走 cancel 事件而不是 close：close 事件是异步派发的，连续弹两个确认框时
    // 上一个的 close 会落到下一个身上把它直接取消
    const done = (v) => { Dropdown.close(); dlg.oncancel = null; if (dlg.open) dlg.close(); resolve(v); };
    cancel.onclick = () => done(false);
    ok.onclick = () => done(true);
    dlg.oncancel = (e) => {
      e.preventDefault();
      if ($("#studio-dropdown")) { Dropdown.close(); return; }
      done(false);
    };
    dlg.showModal();
    (dlg.querySelector("[autofocus]") || cancel).focus();
  });
}

function workspaceName(path) {
  return path.split(/[\\/]/).filter(Boolean).at(-1) || path;
}

function formatShortAge(ts) {
  if (!ts) return "";
  const sec = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (sec < 60) return "刚刚";
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h`;
  const day = Math.floor(hr / 24);
  if (day < 30) return `${day}d`;
  const mo = Math.floor(day / 30);
  return `${mo}mo`;
}

let collapsedProjects = new Set();
try {
  const raw = JSON.parse(localStorage.getItem("studio-collapsed-projects") || "[]");
  if (Array.isArray(raw)) collapsedProjects = new Set(raw);
} catch {}
function saveCollapsedProjects() {
  try { localStorage.setItem("studio-collapsed-projects", JSON.stringify([...collapsedProjects])); } catch {}
}
let projectsCache = [];

// 顶栏
async function refreshState() {
  try {
    const s = await api("/api/state");
    if (workspace && s.workspace !== workspace) { resetWorkspace(s.workspace); return; }  // 别处切换了工作区
    workspace = s.workspace;
    if ($("#workspace-name")) $("#workspace-name").textContent = workspaceName(s.workspace);
    if ($("#workspace")) $("#workspace").title = `切换工作区：${s.workspace}`;
    const procs = $("#procs");
    const cap = s.settings?.max_resident_procs || 3;
    const processLabel = `常驻 ${s.processes.length}/${cap}`;
    procs.dataset.state = s.processes.length ? "active" : "idle";
    procs.title = `全局活跃 AI 进程 ${s.processes.length} / 上限 ${cap}（空闲 ${s.settings?.idle_close_min || 15} 分钟自动休眠）`;
    if (procs.textContent !== processLabel) {
      procs.textContent = processLabel;
      loadAgents().catch(() => {});
      loadProjectsTree({ autoOpen: false }).catch(() => {});
    }
    settings = s.settings;
    $("#web-toggle").checked = !!s.settings.web_search;
    syncPermissionPill(s.settings.permission_mode);
    updateHint();
  } catch {
    $("#procs").textContent = "已断开";
    $("#procs").dataset.state = "offline";
  }
}

const PERMISSION_META = {
  "read-only": { label: "只读", title: "只读模式", desc: "仅读取与搜索代码，禁止修改文件与运行写命令" },
  edit: { label: "修改", title: "修改模式", desc: "允许编辑工作区文件与运行测试命令（隔离外部 MCP）" },
  full: { label: "完全", title: "完全权限", desc: "无沙箱限制执行文件改动与系统命令（高自主模式）" },
};

function syncPermissionPill(mode) {
  const perm = Object.hasOwn(PERMISSION_META, mode) ? mode : "read-only";
  const btn = $("#perm-btn");
  if (!btn) return;
  btn.dataset.permission = perm;
  $("#perm-label").textContent = PERMISSION_META[perm].label;
  btn.title = `对话权限：${PERMISSION_META[perm].title}（点击切换）`;
  btn.setAttribute("aria-label", `对话权限：${PERMISSION_META[perm].title}`);
}

if ($("#perm-btn")) {
  $("#perm-btn").onclick = () => {
    const btn = $("#perm-btn");
    const dd = Dropdown.open(btn, "perm-menu");
    if (!dd) return;
    dd.body.appendChild(el("div", "dropdown-label", "对话权限级别"));
    const list = el("div", "dropdown-options");
    const cur = settings.permission_mode || "read-only";
    for (const [key, meta] of Object.entries(PERMISSION_META)) {
      list.appendChild(Dropdown.item(meta.title, async () => {
        dd.close();
        if (key === cur) return;
        if (key === "full") {
          const ok = await confirmDialog("切换为「完全权限」？", [
            "完全权限下，AI 可以无沙箱限制地修改文件并执行系统命令。",
            "仅建议在可信的本地仓库中临时开启；随时可从顶栏切回「只读」或「修改」。",
          ], "开启完全权限");
          if (!ok) return;
        }
        try {
          settings = await api("/api/settings", { method: "PUT", body: { permission_mode: key } });
          syncPermissionPill(settings.permission_mode);
          showToast(`已切换为「${meta.title}」，下一条消息起生效`, "success");
          if ($("main").dataset.view === "settings") renderSettings().catch(() => {});
        } catch (err) {
          showToast("切换权限失败：" + err.message, "error");
        }
      }, { selected: key === cur, detail: meta.desc, leading: icon("shield") }));
    }
    dd.body.appendChild(list);
    dd.reposition();
  };
}
$("#web-toggle").onchange = async (e) => {
  try { settings = await api("/api/settings", { method: "PUT", body: { web_search: e.target.checked } }); }
  catch (err) { e.target.checked = !e.target.checked; showToast("保存失败：" + err.message, "error"); }
};
$("#stop-all").onclick = async () => {
  try {
    await api("/api/stop-all", { method: "POST" });
    showToast("已停止全部 AI 进程", "success");
  } catch (err) { showToast("停止失败：" + err.message, "error"); }
  refreshState();
  loadAgents().catch(() => {});
};
setInterval(refreshState, 5000);

// Projects 树管理（热切换，不中断其他项目后台回复）
async function pickAndAddProject() {
  let res;
  try { res = await api("/api/workspace/pick", { method: "POST" }); }
  catch (err) { showToast("无法选择文件夹：" + err.message, "error"); return; }
  if (res.path) {
    collapsedProjects.delete(res.path);
    saveCollapsedProjects();
    await switchWorkspace(res.path);
  }
}

if ($("#add-project-btn")) $("#add-project-btn").onclick = pickAndAddProject;
if ($("#projects-collapse-btn")) {
  $("#projects-collapse-btn").onclick = () => {
    const nonActive = projectsCache.filter((p) => !p.active).map((p) => p.path);
    const anyExpanded = nonActive.some((p) => !collapsedProjects.has(p));
    if (anyExpanded) nonActive.forEach((p) => collapsedProjects.add(p));
    else projectsCache.forEach((p) => collapsedProjects.delete(p.path));
    saveCollapsedProjects();
    renderProjectsTree();
  };
}

let pendingRoomAfterSwitch = null;

async function switchWorkspace(path, targetRoomId = null) {
  if (path === workspace) {
    if (targetRoomId != null) openRoom(targetRoomId);
    return;
  }
  pendingRoomAfterSwitch = targetRoomId;
  try {
    const res = await api("/api/workspace", { method: "POST", body: { path } });
    resetWorkspace(res.current, targetRoomId);
  } catch (err) {
    pendingRoomAfterSwitch = null;
    showToast("切换项目失败：" + err.message, "error");
  }
}

async function removeProject(proj) {
  const ok = await confirmDialog("从列表移除项目", [
    `将「${proj.name}」从左侧 Projects 列表移除并释放其常驻 AI 进程。`,
    "项目文件、讨论记录与结论文件均保留在磁盘上，随时可重新添加。",
  ], "移除");
  if (!ok) return;
  try {
    const res = await api("/api/projects", { method: "DELETE", body: { path: proj.path } });
    collapsedProjects.delete(proj.path);
    saveCollapsedProjects();
    if (res.current && res.current !== workspace) {
      resetWorkspace(res.current);
    } else {
      await loadProjectsTree({ autoOpen: false });
      refreshState();
    }
    showToast(`已移除项目「${proj.name}」`, "info");
  } catch (err) {
    showToast("移除失败：" + err.message, "error");
  }
}

// 工作区已切换：热切视图（旧项目保持热驻留），拉取目标项目的房间与状态
function resetWorkspace(newWs, targetRoomId = pendingRoomAfterSwitch) {
  if (newWs && newWs === resetFor && targetRoomId == null) return;
  resetFor = newWs || null;
  pendingRoomAfterSwitch = null;
  workspace = newWs || null;
  workspaceVersion++;
  ModelMenu.reset();
  roomTok++;
  Dropdown.close();
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  currentRoom = null; roomList = [];
  clearChat();
  showView("chat");
  refreshState();
  loadProjectsTree({ autoOpen: true, targetRoomId }).catch(() => { $("#procs").textContent = "已断开"; });
  CodingUI.refreshBadgeAndRoomCard();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.refreshBadge();
  loadDynamicCommands();
  refreshInspectorSummary();
  if (typeof WorkbenchUI !== "undefined") {
    WorkbenchUI.refreshFiles("");
    WorkbenchUI.refreshQuotas();
  }
}

function clearChat() {
  msgEls = new Map(); lastId = 0; oldestId = 0; hasMoreHistory = false; loadingOlder = false; discussing = false; codingRunning = false;
  roomAgents.clear();
  modelWrites.clear();
  composerAgent = "antigravity";
  discussionStart = discussionRound = null;
  discussionEnd = summaryId = 0;
  $("#messages").replaceChildren($("#room-welcome").content.cloneNode(true));
  $("#agents-bar").textContent = "";
  $("#participants-toggle").setAttribute("aria-expanded", "false");
  updateDiscussionDisplay();
}

function renderProjectsTree() {
  const tree = $("#projects-tree");
  if (!tree) return;
  tree.replaceChildren();
  const activeWs = workspace;
  projectsCache.forEach((proj) => {
    const isActiveProj = proj.active || proj.path === activeWs;
    const isCollapsed = collapsedProjects.has(proj.path);
    const group = el("div", "project-group" + (isActiveProj ? " is-active" : "") + (isCollapsed ? " is-collapsed" : ""));
    group.dataset.project = proj.path;

    const head = el("div", "project-head");
    const toggleBtn = el("button", "project-toggle");
    toggleBtn.type = "button";
    toggleBtn.title = proj.path;
    toggleBtn.setAttribute("aria-expanded", String(!isCollapsed));
    toggleBtn.append(
      icon("folder", "icon project-folder-icon"),
      el("span", "project-name", proj.name),
    );
    if (proj.busy_count > 0) {
      const spin = el("span", "act-spinner project-busy-spin");
      spin.title = `${proj.busy_count} 位 AI 正在后台回复`;
      toggleBtn.appendChild(spin);
    } else if (proj.running_count > 0) {
      const dot = el("span", "project-warm-dot");
      dot.title = `${proj.running_count} 个常驻进程待命`;
      toggleBtn.appendChild(dot);
    }
    toggleBtn.onclick = () => {
      if (collapsedProjects.has(proj.path)) collapsedProjects.delete(proj.path);
      else collapsedProjects.add(proj.path);
      saveCollapsedProjects();
      renderProjectsTree();
    };

    const actions = el("div", "project-actions");
    const addBtn = el("button", "icon-button project-act-btn");
    addBtn.type = "button";
    addBtn.title = `在「${proj.name}」中新建讨论室`;
    addBtn.setAttribute("aria-label", `在「${proj.name}」中新建讨论室`);
    addBtn.appendChild(icon("plus"));
    addBtn.onclick = async (e) => {
      e.stopPropagation();
      collapsedProjects.delete(proj.path);
      saveCollapsedProjects();
      if (proj.path !== workspace) {
        await switchWorkspace(proj.path);
      }
      newRoom();
    };
    actions.appendChild(addBtn);

    if (projectsCache.length > 1) {
      const rmBtn = el("button", "icon-button project-act-btn project-rm-btn");
      rmBtn.type = "button";
      rmBtn.title = `从列表移除「${proj.name}」`;
      rmBtn.setAttribute("aria-label", `从列表移除项目「${proj.name}」`);
      rmBtn.appendChild(icon("close"));
      rmBtn.onclick = (e) => { e.stopPropagation(); removeProject(proj); };
      actions.appendChild(rmBtn);
    }

    head.append(toggleBtn, actions);
    group.appendChild(head);

    if (!isCollapsed) {
      const ul = el("ul", "project-rooms");
      if (!proj.rooms || !proj.rooms.length) {
        const empty = el("li", "project-empty", "暂无讨论室");
        empty.onclick = async () => {
          if (proj.path !== workspace) await switchWorkspace(proj.path);
          newRoom();
        };
        ul.appendChild(empty);
      } else {
        proj.rooms.forEach((r) => {
          const active = isActiveProj && r.id === currentRoom;
          const isBusy = Array.isArray(r.busy) && r.busy.length > 0;
          const li = el("li", "room project-room" + (active ? " active" : "") + (isBusy ? " is-busy" : ""));
          li.dataset.id = r.id;
          li.dataset.project = proj.path;

          const open = el("button", "room-name");
          open.type = "button";
          open.title = `${proj.name} / ${r.name}`;
          open.appendChild(el("span", "project-room-title", r.name));
          if (isBusy) {
            const busySpin = el("span", "act-spinner room-busy-spin");
            busySpin.title = `${r.busy.map((a) => NAMES[a] || a).join("、")} 正在回复`;
            open.appendChild(busySpin);
          } else {
            const age = formatShortAge(r.last_activity || r.created);
            if (age) open.appendChild(el("span", "project-room-age", age));
          }
          open.onclick = () => {
            if (proj.path !== workspace) switchWorkspace(proj.path, r.id);
            else openRoom(r.id);
          };
          open.ondblclick = (e) => {
            if (proj.path !== workspace) return;
            e.preventDefault();
            startRename(open.querySelector(".project-room-title"), r.id, r.name);
          };

          const del = el("button", "room-del icon-button");
          del.type = "button";
          del.title = "删除讨论室";
          del.setAttribute("aria-label", `删除讨论室「${r.name}」`);
          del.appendChild(icon("trash"));
          del.onclick = async (e) => {
            e.stopPropagation();
            if (proj.path !== workspace) await switchWorkspace(proj.path);
            deleteRoom(r);
          };
          li.append(open, del);
          ul.appendChild(li);
        });
      }
      group.appendChild(ul);
    }
    tree.appendChild(group);
  });
  updateNavigation();
}

async function loadProjectsTree({ autoOpen = true, targetRoomId = null } = {}) {
  const request = ++roomsRequest;
  const data = await api("/api/projects");
  if (request !== roomsRequest) return;
  if (data.current) workspace = data.current;
  projectsCache = Array.isArray(data.projects) ? data.projects : [];
  const activeProj = projectsCache.find((p) => p.active || p.path === workspace);
  roomList = activeProj ? (activeProj.rooms || []) : [];
  if (activeProj) collapsedProjects.delete(activeProj.path);
  renderProjectsTree();
  if (currentRoom && !roomList.some((r) => r.id === currentRoom)) closeRoom();
  if (targetRoomId != null && roomList.some((r) => r.id === targetRoomId)) {
    openRoom(targetRoomId);
  } else if (autoOpen && !currentRoom && roomList.length) {
    openRoom(roomList[0].id);
  }
  updateHeading();
  updateNavigation();
  updateComposer();
}

// 兼容旧调用入口
async function loadRooms(autoOpen = true) {
  return loadProjectsTree({ autoOpen });
}
async function newRoom() {
  let nativeProjectIds = [];
  try {
    const nm = await api("/api/native-memory");
    nativeProjectIds = (nm.items || []).filter((x) => x.matches_workspace).map((x) => x.id);
  } catch {
    nativeProjectIds = [];
  }
  const name = el("input", "confirm-name");
  name.autocomplete = "off";
  name.placeholder = "新讨论室";
  name.autofocus = true;
  let importNative = false;
  const ok = await confirmDialog("新建讨论室", [], "新建", {
    primary: true,
    setup(dialog, submit) {
      const body = dialog.querySelector(".confirm-body");
      const label = el("label", "form-label", "讨论室名称");
      label.appendChild(name);
      body.appendChild(label);
      if (nativeProjectIds.length) {
        const nmLabel = el("label", "nm-newroom-check");
        const nmCb = el("input");
        nmCb.type = "checkbox";
        nmCb.onchange = () => { importNative = nmCb.checked; };
        nmLabel.append(
          nmCb,
          el("span", "", `只读导入本项目原生记忆（发现 ${nativeProjectIds.length} 条，仅读不写）`),
        );
        body.appendChild(nmLabel);
      }
      name.onkeydown = (e) => {
        if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
          e.preventDefault();
          submit.click();
        }
      };
    },
  });
  if (!ok) return;
  try {
    const body = { name: name.value.trim() };
    if (importNative && nativeProjectIds.length) {
      body.native_memory = { enabled: true, item_ids: nativeProjectIds };
    }
    const r = await api("/api/rooms", { method: "POST", body });
    await loadRooms(false);
    openRoom(r.id);
  } catch (err) { showToast("新建失败：" + err.message, "error"); }
}
if ($("#new-room")) $("#new-room").onclick = newRoom;
if ($("#empty-new-room")) $("#empty-new-room").onclick = newRoom;

// 当前讨论室已不存在：回到空白状态
function closeRoom() {
  roomTok++;
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  currentRoom = null;
  closeNativeMemoryDrawer();
  clearChat();
  updateNativeMemBadge(null);
  updateHeading();
  updateNavigation();
  updateComposer();
}

const AGENT_STATUS = { exists: "找到了", moved: "已移入回收区", archived: "已归档", deleted: "已删除", missing: "没有找到", none: "没有会话" };
async function deleteRoom(r) {
  // 带上讨论室名、创建时间和当前工作区：服务端对不上就拒绝（409），不会删错讨论室
  const ident = `name=${encodeURIComponent(r.name)}&created=${encodeURIComponent(r.created)}`
    + `&workspace=${encodeURIComponent(workspace || "")}`;
  let p;
  try { p = await api(`/api/rooms/${r.id}/delete-preview?${ident}`); }
  catch (err) { showToast("无法删除讨论室：" + err.message, "error"); return; }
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
  const ok = await confirmDialog(`删除讨论室「${r.name}」？`, recoverable(), "删除", { setup(dlg, okBtn) {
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
  } });
  if (!ok) return;
  let res;
  try {
    res = await api(`/api/rooms/${r.id}?${ident}${permanent ? "&permanent=true" : ""}`, { method: "DELETE" });
    try { localStorage.removeItem(draftKey(r.id)); } catch {}
    if (!res.deleted) { showToast("删除未完成", "error"); return; }
  } catch (err) { showToast("删除失败：" + err.message, "error"); return; }
  if (r.id === currentRoom) closeRoom();
  loadRooms().catch((err) => showToast("刷新讨论室列表失败：" + err.message, "error"));
  showToast(res.permanent ? `讨论室「${r.name}」已永久删除`
    : `讨论室「${r.name}」已移入回收站，可在左侧「回收站」恢复。`, "success");
}

function connectWs(id, tok, { onOpen } = {}) {
  const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/rooms/${id}`);
  ws = sock;
  if (onOpen) {
    sock.onopen = () => { if (tok === roomTok && ws === sock) onOpen(); };
  }
  sock.onmessage = (e) => { if (tok === roomTok) onEvent(JSON.parse(e.data)); };
  sock.onclose = (e) => {
    if (tok !== roomTok || ws !== sock) return;  // 已切换讨论室：不重连
    if (e.code === 1012) { resetWorkspace(null); return; }  // 工作区已切换（没收到 workspace_changed 时的兜底）
    $("#procs").textContent = "已断开";
    $("#procs").dataset.state = "offline";
    setTimeout(() => {
      if (tok !== roomTok || ws !== sock) return;
      // 等 WebSocket 握手成功后，再从断线前的位置补拉，避免握手前的空窗漏消息
      connectWs(id, tok, {
        onOpen: () => { catchUp(tok).then(refreshState, () => {}); },
      });
    }, 1000);
  };
}

function syncHistoryBanner() {
  const box = $("#messages");
  if (!box) return;
  let btn = $("#load-older-btn");
  if (!hasMoreHistory) {
    btn?.remove();
    return;
  }
  if (!btn) {
    btn = el("button", "load-older-btn", "加载更早消息");
    btn.id = "load-older-btn";
    btn.type = "button";
    btn.onclick = () => loadOlderMessages(roomTok).catch(() => {});
    box.prepend(btn);
  }
  btn.disabled = loadingOlder;
  btn.textContent = loadingOlder ? "正在加载更早消息…" : "加载更早消息";
}

async function loadOlderMessages(tok) {
  if (!currentRoom || !hasMoreHistory || loadingOlder || !oldestId) return;
  loadingOlder = true;
  syncHistoryBanner();
  const box = $("#messages");
  const prevHeight = box.scrollHeight;
  const prevTop = box.scrollTop;
  try {
    const batch = await api(`/api/rooms/${currentRoom}/messages?before=${oldestId}&limit=${PAGE_SIZE}`);
    if (tok !== roomTok) return;
    if (batch.length < PAGE_SIZE) hasMoreHistory = false;
    if (batch.length) {
      oldestId = Math.min(oldestId, batch[0].id);
      batch.forEach((message) => renderMessage(message, false, { preserveScroll: true, deferLayout: true }));
      syncChatLayout();
      box.scrollTop = prevTop + (box.scrollHeight - prevHeight);
    }
  } finally {
    if (tok === roomTok) {
      loadingOlder = false;
      syncHistoryBanner();
    }
  }
}

// 补消息（首次打开分页拉最近一屏；重新同步与断线重连从断线点增量补拉）：
// 从「最早仍在输出的行」之前开始拉，这样断线期间完成的回复也能原位刷新
async function catchUp(tok, { initial = false } = {}) {
  if (initial && lastId === 0) {
    const batch = await api(`/api/rooms/${currentRoom}/messages?limit=${PAGE_SIZE}`);
    if (tok !== roomTok) return;
    if (batch.length) {
      oldestId = batch[0].id;
      hasMoreHistory = batch.length >= PAGE_SIZE;
      batch.forEach((message) => renderMessage(message, false, { deferLayout: true }));
      syncChatLayout();
      syncHistoryBanner();
    }
    await Promise.all([loadAgents(tok), loadStatus(tok)]);
    return;
  }
  let after = lastId;
  msgEls.forEach((d, id) => { if (d.classList.contains("streaming")) after = Math.min(after, id - 1); });
  for (;;) {
    const batch = await api(`/api/rooms/${currentRoom}/messages?after=${after}`);
    if (tok !== roomTok) return;
    batch.forEach((message) => renderMessage(message, false, { deferLayout: true }));
    if (batch.length < 1000) break;  // 一次最多 1000 条
    after = batch[batch.length - 1].id;
  }
  syncChatLayout();
  await Promise.all([loadAgents(tok), loadStatus(tok)]);
}

async function openRoom(id) {
  if (currentRoom === id) { showView("chat"); return; }
  const tok = ++roomTok;
  currentRoom = id;
  Dropdown.close();
  clearChat();
  showView("chat");
  if (ws) { ws.onclose = null; ws.close(); }
  connectWs(id, tok);  // 先连 WebSocket 再拉最近一屏历史，按消息 id 去重
  restoreDraft();
  CodingUI.refreshBadgeAndRoomCard();
  refreshRoomNativeMemory(tok);
  // 打开讨论室时按配置静默预热默认主理 AI（已存活则仅刷新活跃时间）
  api(`/api/rooms/${id}/prewarm`, { method: "POST", body: {} }).catch(() => {});
  try { await catchUp(tok, { initial: true }); } catch (err) { if (tok === roomTok) $("#messages").appendChild(el("div", "sys", "加载失败：" + err.message)); }
}

async function loadStatus(tok = roomTok) {
  const start = discussionStart, end = discussionEnd;
  const s = await api(`/api/rooms/${currentRoom}/status`);
  if (tok !== roomTok || start !== discussionStart || end !== discussionEnd) return;
  discussing = s.discussion;
  codingRunning = !!s.coding;
  updateDiscussionDisplay();
}

// 模型标签
async function loadAgents(tok = roomTok) {
  if (!currentRoom) return;
  const request = ++agentRequest;
  const agents = await api(`/api/rooms/${currentRoom}/agents`);
  if (tok !== roomTok || request !== agentRequest) return;
  for (const a of agents) {
    if (!AGENT_IDS.includes(a.id)) continue;
    roomAgents.set(a.id, a);
    let row = $(`#agents-bar [data-agent="${a.id}"]`);
    if (!row) {
      row = el("div", "agent-row");
      row.dataset.agent = a.id;
      row.onclick = (e) => {
        if (e.target.closest(".chip")) return;
        renderContextInspector(a.id);
      };
      const info = el("div", "agent-info");
      const head = el("div", "agent-head");
      const button = el("button", "chip");
      button.type = "button";
      button.dataset.agent = a.id;
      button.setAttribute("aria-expanded", "false");
      button.append(el("span", "model-label"), icon("chevron", "icon chevron"));
      const ctxBadge = el("span", "agent-ctx-badge", "0%");
      ctxBadge.dataset.level = "calm";
      head.append(el("div", "agent-name", a.name), el("span", "agent-status"), ctxBadge);
      info.append(head, button);
      row.append(agentAvatar(a.id), info);
      $("#agents-bar").appendChild(row);
    }
    const button = row.querySelector(".chip");
    renderAgentModel(a.id);
    renderAgentContext(a.id);
    button.onclick = (e) => { e.stopPropagation(); openModelMenu(button, a.id); };
    const status = row.querySelector(".agent-status");
    row.classList.toggle("busy", a.busy);
    status.classList.toggle("busy", a.busy);
    status.dataset.state = a.busy ? "busy" : a.running ? "idle" : "off";
    status.textContent = a.busy ? "回复中" : a.running ? "空闲" : "待机";
  }
  // 液态玻璃背景极光只在有 AI 回复时流动，空闲时静止（避免模糊外壳每帧重绘）
  document.documentElement.toggleAttribute("data-ai-busy", agents.some((a) => a.busy));
  renderContextInspector(inspCtxAgent);
  refreshComposerModel();
}

function readAgentModel(id) {
  return roomAgents.get(id) || { model: null, effort: null };
}

function renderAgentModel(id) {
  const button = $(`#agents-bar .chip[data-agent="${id}"]`);
  if (!button) return;
  const { name, effort } = ModelMenu.describe(id, readAgentModel(id));
  const label = [name, effort].filter(Boolean).join(" · ");
  button.querySelector(".model-label").textContent = label;
  button.title = label;
  button.setAttribute("aria-label", `${NAMES[id]} 模型：${label}`);
}

function openModelMenu(anchor, agent = null) {
  if (!currentRoom) return;
  const tok = roomTok, room = currentRoom;
  ModelMenu.open(anchor, agent || composerModelAgent(), {
    switchAgent: agent ? null : (id) => { composerAgent = id; refreshComposerModel(); },
    load: (id) => api(`/api/rooms/${room}/models/${id}`),
    read: readAgentModel,
    onCatalog: (id) => { renderAgentModel(id); refreshComposerModel(); },
    save: (id, { model, effort }) => {
      const previous = modelWrites.get(id) || Promise.resolve();
      const task = previous.catch(() => {}).then(async () => {
        if (tok !== roomTok) throw new Error("讨论室已切换");
        const info = await api(`/api/rooms/${room}/agents/${id}`, { method: "PUT", body: { model, effort } });
        if (tok !== roomTok) return;
        agentRequest++;
        roomAgents.set(id, info);
        renderAgentModel(id);
        refreshComposerModel();
      });
      modelWrites.set(id, task);
      return task;
    },
  });
}

// 消息渲染
function undoLink(label, done, action) {
  const u = el("a", "", label); u.href = "#";
  u.onclick = async (e) => {
    e.preventDefault();
    if (u.dataset.busy) return;
    u.dataset.busy = "1"; u.textContent = "处理中…";
    try { await action(); u.replaceWith(el("span", "muted", done)); }
    catch (err) { u.textContent = label; delete u.dataset.busy; showToast(label + "失败：" + err.message, "error"); }
  };
  return u;
}

// 一条记忆操作（{action, agent, id, content, old?}）及展开 / 撤销 / 恢复按钮
function memoryLine(r) {
  const verb = { add: "记住了", update: "更新了", delete: "删除了" }[r.action] || r.action;
  const d = el("div", "mem");
  const main = el("div", "mem-main");
  const tag = el("span", "mem-tag");
  tag.append(icon("layers"), el("span", "", `${NAMES[r.agent] || r.agent} ${verb}`));
  const text = String(r.content || "").trim();
  const body = el("span", "mem-text", text);
  main.append(tag, body);
  d.appendChild(main);

  const acts = el("div", "mem-actions");
  if (text.length > 64 || text.includes("\n")) {
    d.classList.add("is-clamped");
    const toggle = el("button", "mem-toggle", "展开");
    toggle.type = "button";
    toggle.onclick = () => {
      const open = !d.classList.contains("is-expanded");
      d.classList.toggle("is-expanded", open);
      toggle.textContent = open ? "收起" : "展开";
    };
    acts.appendChild(toggle);
  }
  const path = `/api/memory/${r.agent}/${r.id}`;
  if (r.action === "add") acts.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "DELETE" })));
  else if (r.action === "delete") acts.appendChild(undoLink("恢复", "已恢复", () => api(path + "/restore", { method: "POST" })));
  else if (r.action === "update" && typeof r.old === "string")
    acts.appendChild(undoLink("撤销", "已撤销", () => api(path, { method: "PUT", body: { content: r.old } })));
  if (acts.childNodes.length) d.appendChild(acts);
  return d;
}

function trackDiscussion(m) {
  if (m.kind === "round" && m.author === "system") {
    const start = m.content.startsWith("结构化讨论开始") && m.content.match(/（最多 (\d+) 轮）$/);
    const round = m.content.match(/^── 第 (\d+) 轮 ·/);
    if (start && m.id > (discussionStart?.id || 0)) {
      discussionStart = { id: m.id, total: Number(start[1]) };
      if (m.id > discussionEnd) discussing = true;
    } else if (round && m.id > (discussionRound?.id || 0)) {
      discussionRound = { id: m.id, current: Number(round[1]) };
    } else if (m.content.startsWith("── 整理结论")) {
      summaryId = Math.max(summaryId, m.id);
    } else return;
  } else if (m.kind === "system" && m.author === "system" &&
      /^(结论已保存|讨论已停止|整理结论失败，结论未保存|没有 AI 给出方案，讨论结束)/.test(m.content)) {
    discussionEnd = Math.max(discussionEnd, m.id);
    if (m.id > (discussionStart?.id || 0)) discussing = false;
  } else return;
  updateDiscussionDisplay();
}

function updateDiscussionDisplay() {
  const total = discussing ? discussionStart?.total || 0 : 0;
  const current = discussionRound?.id > discussionStart?.id ? Math.min(total, discussionRound.current) : 0;
  const summary = summaryId > (discussionStart?.id || 0);
  const key = `${current}/${total}/${summary}`;
  if (key !== displayedRound) {
    displayedRound = key;
    $("#discussion-progress").classList.toggle("hidden", !total);
    const steps = $("#progress-steps");
    const showSteps = total <= 10;
    steps.classList.toggle("hidden", !showSteps);
    steps.replaceChildren();
    for (let n = 1; showSteps && n <= total; n++) {
      const step = el("li", n < current ? "complete" : n === current ? "current" : "");
      const marker = el("span", "step-marker");
      step.setAttribute("aria-label", `第 ${n} 轮${n < current ? "，已完成" : ""}`);
      if (n < current) marker.appendChild(icon("check"));
      if (n === current) step.setAttribute("aria-current", "step");
      step.appendChild(marker);
      steps.appendChild(step);
    }
    $("#progress-caption").textContent = summary ? "正在整理结论…" : current ? `第 ${current} 轮 / 共 ${total} 轮` : `准备开始 · 共 ${total} 轮`;
  }
  updateHeading();
  updateHint();
}

function activityPanel(live) {
  const panel = el("details", "activity-panel" + (live ? " is-live" : " is-done"));
  const summary = el("summary");
  const feed = el("ol", "activity-feed");
  feed.setAttribute("role", "list");
  const headIcon = el("span", "activity-head-icon");
  if (live) {
    headIcon.appendChild(el("span", "act-spinner"));
  } else {
    const chk = el("span", "act-check");
    chk.appendChild(icon("check"));
    headIcon.appendChild(chk);
  }
  summary.append(headIcon, el("span", "activity-title", live ? "正在思考与执行" : "思考与活动"));
  if (live) summary.appendChild(el("span", "activity-live", "进行中"));
  summary.appendChild(el("span", "activity-preview", live ? "等待模型响应" : ""));
  summary.appendChild(icon("chevron", "icon activity-chevron"));
  panel.append(summary, feed);
  if (live) panel.open = true;
  summary.addEventListener("click", () => { panel.dataset.manual = "true"; });
  return panel;
}

const activityStates = { pending: "等待中", running: "进行中", done: "完成", failed: "失败",
  declined: "已拒绝", interrupted: "已中断" };
const activityIcons = { "运行命令": "terminal", "修改文件": "file", "写入文件": "file",
  "读取文件": "file", "删除文件": "file", "移动文件": "file" };

function syncActivityNode(entry, status) {
  if (!entry || entry.dataset.nodeStatus === status) return;
  entry.dataset.nodeStatus = status;
  let node = entry.querySelector(":scope > .activity-node");
  if (!node) {
    node = el("span", "activity-node");
    node.setAttribute("aria-hidden", "true");
    entry.prepend(node);
  }
  node.replaceChildren();
  if (status === "running") {
    node.appendChild(el("span", "act-spinner"));
  } else if (status === "done") {
    const chk = el("span", "act-check");
    chk.appendChild(icon("check"));
    node.appendChild(chk);
  } else if (status === "failed") {
    const fail = el("span", "act-fail");
    fail.appendChild(icon("close"));
    node.appendChild(fail);
  } else {
    node.appendChild(el("span", "act-dot"));
  }
}

function syncActivityFeedNodes(feed, live) {
  const items = [...feed.children];
  items.forEach((entry, idx) => {
    const isLast = idx === items.length - 1;
    const isTool = entry.classList.contains("tool");
    const st = entry.dataset.state || "";
    if (isTool && (st === "failed" || st === "declined" || st === "interrupted")) {
      syncActivityNode(entry, "failed");
      entry.removeAttribute("aria-current");
    } else if (live && (isLast || (isTool && (st === "running" || st === "pending")))) {
      syncActivityNode(entry, "running");
      if (isLast) entry.setAttribute("aria-current", "step");
      else entry.removeAttribute("aria-current");
    } else {
      syncActivityNode(entry, "done");
      entry.removeAttribute("aria-current");
    }
  });
}

function showActivity(row, index, item = {}) {
  const { kind, text, action, state, detail, revision = 0 } = item;
  if (typeof text !== "string" || !["phase", "status", "summary", "commentary", "tool"].includes(kind) ||
      !Number.isInteger(index) || index < 0) return;
  const panel = row.querySelector(".activity-panel");
  if (!panel) return;
  const feed = panel.querySelector(".activity-feed");
  const stick = nearBottom(feed);
  let entry = feed.querySelector(`[data-index="${index}"]`);
  if (!entry) {
    entry = el("li", "activity-entry " + kind);
    entry.dataset.index = index;
    const node = el("span", "activity-node");
    node.setAttribute("aria-hidden", "true");
    entry.appendChild(node);
    if (kind === "tool") {
      const operation = el("span", "activity-operation");
      operation.append(el("span", "activity-action"), el("span", "activity-state"));
      entry.append(operation, el("span", "activity-text"), el("span", "activity-detail"));
    } else {
      if (kind === "summary") entry.appendChild(el("span", "activity-label", "模型摘要"));
      if (kind === "commentary") entry.appendChild(el("span", "activity-label", "进度说明"));
      entry.appendChild(el("span", "activity-text"));
    }
    const next = [...feed.children].find((item) => Number(item.dataset.index) > index);
    feed.insertBefore(entry, next || null);
  }
  const value = entry.querySelector(".activity-text");
  const live = row.classList.contains("streaming");
  if (kind === "tool") {
    // 状态和标题可以缩短，以活动版本判断先后。
    if (entry.dataset.revision !== undefined && revision <= Number(entry.dataset.revision)) return;
    entry.dataset.revision = revision;
    entry.dataset.state = state || "";
    const label = action || "工具";
    entry.querySelector(".activity-action").replaceChildren(icon(activityIcons[label] || "spark"), label);
    entry.querySelector(".activity-state").textContent = !live && ["pending", "running"].includes(state)
      ? "结果未报告" : activityStates[state] || "";
    value.textContent = text === label ? "" : text;
    entry.querySelector(".activity-detail").textContent = detail || "";
  } else if (text.length > value.textContent.length) {
    // 实时事件和补拉快照可能交错，累计文本只接受更长的版本。
    value.textContent = text;
  }
  syncActivityFeedNodes(feed, live);
  const latest = feed.lastElementChild;
  if (live && latest) {
    const status = row.querySelector(".reply-status");
    const stage = latest.matches(".summary") ? "正在分析"
      : latest.matches(".commentary") ? "正在汇报进度"
      : latest.matches(".tool") ? latest.querySelector(".activity-action").textContent : latest.querySelector(".activity-text").textContent;
    if (status && status.textContent !== stage) status.textContent = stage;
    if (stick) feed.scrollTop = feed.scrollHeight;
  }
  const actions = new Map();
  if (!live) for (const element of feed.querySelectorAll(".activity-action")) {
    const action = element.textContent;
    actions.set(action, (actions.get(action) || 0) + 1);
  }
  const best = live ? latest : feed.querySelector(".commentary, .summary") || latest;
  const totalSteps = feed.children.length;
  const preview = !live && actions.size
    ? `${totalSteps} 步 · ` + [...actions].map(([action, count]) => `${action} ${count} 次`).join(" · ")
    : (!live && totalSteps > 1 ? `已完成 ${totalSteps} 步 · ` : "") + (best ? (best.querySelector(".activity-text").textContent || best.textContent).replace(/\s+/g, " ") : "");
  panel.querySelector(".activity-preview").textContent = preview;
}

function applyActivity(row, entries) {
  if (Array.isArray(entries)) {
    entries.forEach((entry, index) => { if (entry) showActivity(row, index, entry); });
  }
}

function appendReply(row, text) {
  const buffer = replyBuffers.get(row);
  if (!buffer) return;
  buffer.text += text;
  if (buffer.scheduled) return;
  buffer.scheduled = true;
  setTimeout(() => {
    buffer.scheduled = false;
    if (!row.isConnected) return;
    const box = $("#messages"), stick = nearBottom(box);
    renderMarkdown(row.querySelector(".msg-body"), buffer.text, true);
    if (stick) box.scrollTop = box.scrollHeight;
  }, 55);
}

function buildMessage(m) {
  const isAgent = AGENT_IDS.includes(m.author);
  const meta = m.meta || {};
  let d;
  if (m.kind === "chat") {
    const streaming = m.status === "streaming";
    d = el("div", "msg " + (m.author === "user" ? "mine" : "ai") + " " + m.author + (streaming ? " streaming" : ""));
    if (isAgent) {
      d.dataset.agent = m.author;
      d.appendChild(agentAvatar(m.author));
    }
    const heading = el("div", "msg-heading");
    if (isAgent) {
      const colAv = agentAvatar(m.author);
      colAv.classList.add("col-avatar");
      heading.appendChild(colAv);
    }
    heading.appendChild(el("span", "who", NAMES[m.author] || m.author));
    if (streaming) heading.appendChild(el("span", "reply-status", "等待模型响应"));
    else if (m.created) {
      const date = new Date(m.created * 1000);
      const time = el("time", "msg-time", date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
      time.dateTime = date.toISOString();
      time.title = date.toLocaleString();
      heading.appendChild(time);
    }
    if (isAgent && !streaming && m.content) {
      heading.appendChild(copyButton(m.content, "", "复制回复"));
    }
    d.appendChild(heading);
    if (streaming || meta.activity?.length) d.appendChild(activityPanel(streaming));
    const body = el("div", isAgent ? "msg-body markdown-content" : "msg-body");
    if (isAgent) renderMarkdown(body, m.content, streaming);
    else body.textContent = m.content;
    d.appendChild(body);
    if (streaming) replyBuffers.set(d, { text: m.content, scheduled: false });
    const extra = el("div", "msg-meta");
    if (meta.error) extra.appendChild(el("div", "error", "出错：" + meta.error));
    (meta.memory || []).forEach((r) => extra.appendChild(memoryLine(r)));
    if (extra.childNodes.length) d.appendChild(extra);
  } else if (m.kind === "bus") {
    const f = meta.flight || { from_agent: m.author, summary: m.content, status: "delivered", scope: "studio" };
    d = typeof WorkbenchUI !== "undefined" ? WorkbenchUI.buildBusFlightCard(f) : el("div", "sys", m.content);
  } else if (m.kind === "mode") {
    d = buildModeCard(m);
  } else if (m.kind === "memory") {
    let r = null;
    try { r = JSON.parse(m.content); } catch { /* 非 JSON：按提示显示 */ }
    d = r ? memoryLine(r) : el("div", "sys", m.content);
  } else if (m.kind === "round") {
    d = el("div", "round");
    d.appendChild(el("span", "", m.content.replace(/^──\s*|\s*──$/g, "")));
  } else {
    // 系统提示；多行或带 Markdown 语法的命令结果（如 /帮助 /上下文 /状态 /diff）按富文本卡片渲染
    const name = NAMES[m.author];
    const text = isAgent && !m.content.startsWith(name) ? `${name}：${m.content}` : m.content;
    const isRich = text.includes("\n") || /\*\*|`|^\s*[-|]/m.test(text);
    if (isRich || meta.diff?.diff_text) {
      d = el("div", "sys sys-rich");
      if (meta.diff?.diff_text && typeof CodingUI?.renderDiff === "function") {
        const files = meta.diff.files || [];
        const headLine = el("div", "sys-diff-head");
        headLine.append(
          icon("git-branch"),
          el("strong", "", `分支 ${meta.diff.branch || "HEAD"} 未提交改动`),
        );
        d.append(headLine, CodingUI.renderDiff(meta.diff.diff_text, files, { defaultOpenMax: 2 }));
      } else {
        const body = el("div", "sys-body markdown-content");
        renderMarkdown(body, text);
        d.appendChild(body);
      }
    } else {
      d = el("div", "sys", text);
    }
    if (isAgent) d.dataset.agent = m.author;
    if (meta.activity?.length) d.appendChild(activityPanel(false));
  }
  d.dataset.id = m.id;
  applyActivity(d, meta.activity);
  return d;
}

// 主理 AI 在自由对话中自主切换协作模式（结构化讨论 / 协作写代码）时的过场卡片
const MODE_STATUS = {
  queued: ["即将开始", "warm"], pending: ["即将开始", "warm"], running: ["进行中", "active"],
  merging: ["合并中", "active"], awaiting_review: ["待你审阅", "warm"], ready: ["待你审阅", "warm"],
  done: ["已完成", "ok"], completed: ["已完成", "ok"], merged: ["已合并", "ok"],
  stopped: ["已停止", "muted"], cancelled: ["已取消", "muted"], discarded: ["已放弃", "muted"],
  error: ["出错", "danger"], failed: ["失败", "danger"],
};
const CODING_MODE_LABEL = { serial: "串行流水线", leader: "领导模式", parallel: "并行分支" };

function buildModeCard(m) {
  const info = m.meta?.mode || {};
  const kind = info.kind === "coding" ? "coding" : "discussion";
  const status = info.status || "queued";
  const card = el("div", "mode-card");
  card.dataset.kind = kind;
  card.dataset.status = status;
  if (info.task_id) card.dataset.taskId = info.task_id;
  card.setAttribute("role", "status");

  const head = el("div", "mode-card-head");
  const origin = AGENT_IDS.includes(info.origin) ? info.origin : m.author;
  if (AGENT_IDS.includes(origin)) head.appendChild(agentAvatar(origin));
  const label = kind === "coding" ? `协作写代码 · ${CODING_MODE_LABEL[info.coding_mode] || "串行流水线"}` : "结构化讨论";
  const line = el("span", "mode-card-line");
  line.append(el("span", "mode-card-who", `${NAMES[origin] || origin} 切换到`), el("strong", "mode-card-kind", label));
  head.appendChild(line);
  const [stLabel, tone] = MODE_STATUS[status] || [status, "muted"];
  const pill = el("span", "mode-card-pill", stLabel);
  pill.dataset.tone = tone;
  head.appendChild(pill);

  const title = el("div", "mode-card-title", m.content);
  card.append(head, title);
  if (info.reason) card.appendChild(el("div", "mode-card-reason", info.reason));

  const foot = el("div", "mode-card-foot");
  const roster = el("div", "mode-card-roster");
  (info.agents || []).forEach((a, i) => {
    if (!AGENT_IDS.includes(a)) return;
    const chip = el("span", "mode-card-member");
    chip.style.setProperty("--i", String(i));
    chip.dataset.agent = a;
    chip.append(agentAvatar(a), el("span", "", NAMES[a] || a));
    roster.appendChild(chip);
  });
  foot.appendChild(roster);
  const metaTxt = kind === "coding" ? (info.rounds ? `最多 ${info.rounds} 轮` : "") : (info.rounds ? `最多 ${info.rounds} 轮互评` : "");
  if (metaTxt) foot.appendChild(el("span", "mode-card-meta", metaTxt));
  if (kind === "discussion" && info.conclusion) {
    const btn = el("button", "mode-card-action", "查看结论");
    btn.type = "button";
    btn.onclick = () => showConclusion(info.conclusion).catch((e) => showToast(e.message, "error"));
    foot.appendChild(btn);
  } else if (kind === "coding" && info.task_id && typeof CodingUI?.openTask === "function") {
    const btn = el("button", "mode-card-action", "打开协作面板");
    btn.type = "button";
    btn.onclick = () => CodingUI.openTask(info.task_id);
    foot.appendChild(btn);
  }
  card.appendChild(foot);
  card.appendChild(el("span", "mode-card-sheen"));
  return card;
}

// 新的模式开始时，让被召集的 AI 在左侧参与者面板依次亮起
function summonAgents(agents) {
  (agents || []).forEach((a, i) => {
    const row = $(`#agents-bar [data-agent="${a}"]`);
    if (!row) return;
    setTimeout(() => {
      row.classList.remove("is-summoned");
      void row.offsetWidth;
      row.classList.add("is-summoned");
      setTimeout(() => row.classList.remove("is-summoned"), 1700);
    }, i * 140);
  });
}

// 根据当前布局模式（stream 单列 / columns 三列并排）对连续多位不同 AI 回复分组或还原，保留原 DOM 与滚动状态
function syncChatLayout() {
  const box = $("#messages");
  if (!box) return;
  const stick = nearBottom(box);
  const columns = document.documentElement.dataset.chatLayout === "columns";
  const ordered = [...msgEls.entries()].sort((a, b) => a[0] - b[0]).map(([, node]) => node);
  if (!ordered.length) {
    box.querySelectorAll(".ai-columns-row").forEach((r) => r.remove());
    return;
  }

  const plan = [];
  if (!columns) {
    ordered.forEach((node) => plan.push({ type: "single", node }));
  } else {
    let i = 0;
    while (i < ordered.length) {
      const cur = ordered[i];
      if (cur.classList.contains("msg") && cur.classList.contains("ai") && cur.dataset.agent) {
        const group = [cur];
        const seen = new Set([cur.dataset.agent]);
        let j = i + 1;
        while (j < ordered.length && group.length < AGENT_IDS.length) {
          const nxt = ordered[j];
          if (nxt.classList.contains("msg") && nxt.classList.contains("ai") && nxt.dataset.agent && !seen.has(nxt.dataset.agent)) {
            group.push(nxt);
            seen.add(nxt.dataset.agent);
            j++;
          } else {
            break;
          }
        }
        if (group.length >= 2) {
          group.sort((a, b) => AGENT_IDS.indexOf(a.dataset.agent) - AGENT_IDS.indexOf(b.dataset.agent));
          plan.push({ type: "group", nodes: group });
          i = j;
          continue;
        }
      }
      plan.push({ type: "single", node: cur });
      i++;
    }
  }

  const desiredTop = [];
  const usedRows = new Set();
  for (const item of plan) {
    if (item.type === "single") {
      desiredTop.push(item.node);
    } else {
      // 尽量复用已有包裹行，避免重排时闪烁或重置思考面板展开态
      let row = item.nodes.map((n) => n.parentElement).find((p) => p && p.classList.contains("ai-columns-row") && !usedRows.has(p));
      if (!row) row = el("div", "ai-columns-row");
      usedRows.add(row);
      row.dataset.cols = String(item.nodes.length);
      row.style.setProperty("--ai-cols", String(item.nodes.length));
      const sameKids = row.children.length === item.nodes.length
        && item.nodes.every((n, idx) => row.children[idx] === n);
      if (!sameKids) {
        item.nodes.forEach((n) => row.appendChild(n));
      }
      desiredTop.push(row);
    }
  }

  const loadBtn = $("#load-older-btn");
  let cursor = loadBtn && loadBtn.parentElement === box ? loadBtn.nextSibling : box.firstChild;
  for (const node of desiredTop) {
    while (cursor && (cursor.classList?.contains("room-welcome") || cursor.id === "load-older-btn")) {
      cursor = cursor.nextSibling;
    }
    if (cursor === node) {
      cursor = cursor.nextSibling;
    } else {
      box.insertBefore(node, cursor);
    }
  }
  box.querySelectorAll(".ai-columns-row").forEach((r) => {
    if (!usedRows.has(r)) r.remove();
  });
  if (stick) box.scrollTop = box.scrollHeight;
}

// 新消息按 id 顺序插入；已有的预留行收到完成后的内容时原位替换
function renderMessage(m, live = false, { preserveScroll = false, deferLayout = false } = {}) {
  const box = $("#messages"), stick = !preserveScroll && nearBottom(box);
  const old = msgEls.get(m.id);
  if (old) {
    // 跨端总线卡片状态变化（queued -> processing -> delivered / replied）允许原位刷新
    if (m.kind === "bus" || m.kind === "mode") {
      const d = buildMessage(m);
      old.replaceWith(d);
      msgEls.set(m.id, d);
      if (stick) box.scrollTop = box.scrollHeight;
      return;
    }
    // 已完成的行不会再变；仍在输出的行只接受完成后的版本（避免补拉的空行盖掉已收到的增量）
    if (!old.classList.contains("streaming")) return;
    if (m.status === "streaming") {
      applyActivity(old, m.meta?.activity);
      if (stick) box.scrollTop = box.scrollHeight;
      return;
    }
    const d = buildMessage(m);
    const previousPanel = old.querySelector(".activity-panel");
    const nextPanel = d.querySelector(".activity-panel");
    if (nextPanel && previousPanel?.dataset.manual) {
      nextPanel.open = previousPanel.open;
      nextPanel.dataset.manual = "true";
    } else if (nextPanel?.querySelector(".activity-entry.summary")) {
      nextPanel.open = true;
    }
    const keepPanelFocus = previousPanel?.querySelector("summary") === document.activeElement;
    old.replaceWith(d); msgEls.set(m.id, d);
    if (keepPanelFocus) nextPanel?.querySelector("summary").focus({ preventScroll: true });
  } else {
    const d = buildMessage(m);
    if (live && m.kind === "chat") d.classList.add("arriving");
    if (live && (m.kind === "bus" || m.kind === "mode")) d.classList.add("arriving");
    if (live && m.kind === "bus" && typeof WorkbenchUI?.animateHandoff === "function") {
      const f = m.meta?.flight || {};
      WorkbenchUI.animateHandoff(f.from_agent || m.author, f.to_agent);
    }
    if (live && m.kind === "mode") summonAgents(m.meta?.mode?.agents);
    let next = null;
    if (m.id < lastId) for (const [id, e] of msgEls) if (id > m.id && (!next || id < +next.dataset.id)) next = e;
    const anchor = next && next.parentElement !== box ? next.parentElement : next;
    box.insertBefore(d, anchor);
    msgEls.set(m.id, d);
    lastId = Math.max(lastId, m.id);
    trackDiscussion(m);
    if (!deferLayout) syncChatLayout();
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
    renderMessage(ev.message, true);
  } else if (ev.type === "resync") {
    catchUp(roomTok).catch(() => {});
  } else if (ev.type === "workspace_changed") {
    resetWorkspace(ev.workspace);
  } else if (ev.type === "room_renamed") {
    const r = roomList.find((x) => x.id === ev.room_id);
    if (r) r.name = ev.name;
    updateHeading();
    loadProjectsTree({ autoOpen: false }).catch(() => {});
  } else if (ev.type === "room_deleted") {
    try { localStorage.removeItem(draftKey(ev.room_id)); } catch {}
    // 讨论室被删除（可能是别的标签页删的）：离开它并刷新列表
    if (ev.room_id === currentRoom) closeRoom();
    loadRooms().catch(() => {});
  } else if (ev.type === "turn_start") {
    loadAgents().catch(() => {});
    loadProjectsTree({ autoOpen: false }).catch(() => {});
  } else if (ev.type === "delta") {
    const d = streamingEl(ev.message_id); if (!d) return;
    appendReply(d, ev.text);
  } else if (ev.type === "activity") {
    const d = streamingEl(ev.message_id); if (!d) return;
    const stick = nearBottom(box);
    showActivity(d, ev.index, ev);
    if (stick) box.scrollTop = box.scrollHeight;
  } else if (ev.type === "coding_update") {
    if (ev.task && ev.task.room_id === currentRoom) {
      codingRunning = ev.task.status === "running";
      updateHint();
      updateHeading();
    }
    CodingUI.onTaskEvent(ev.task);
    refreshInspectorSummary();
  } else if (ev.type === "room_native_memory") {
    updateNativeMemBadge(ev);
  } else if (ev.type === "usage") {
    if (AGENT_IDS.includes(ev.agent)) {
      const prev = roomAgents.get(ev.agent) || { id: ev.agent, name: NAMES[ev.agent] };
      roomAgents.set(ev.agent, { ...prev, usage: ev.usage });
      renderAgentContext(ev.agent);
      refreshComposerVial();
    }
  } else if (ev.type === "turn_end") {
    loadAgents().catch(() => {}); loadStatus().catch(() => {}); refreshState(); refreshInspectorSummary();
    loadProjectsTree({ autoOpen: false }).catch(() => {});
  }
}

function syncScrollButton() {
  const box = $("#messages");
  $("#jump-latest").classList.toggle("hidden", !currentRoom || nearBottom(box));
  if (currentRoom && hasMoreHistory && !loadingOlder && box.scrollTop < 100) {
    loadOlderMessages(roomTok).catch(() => {});
  }
}
$("#messages").addEventListener("scroll", syncScrollButton, { passive: true });
new ResizeObserver(syncScrollButton).observe($("#messages"));
$("#jump-latest").onclick = () => {
  const box = $("#messages");
  box.scrollTo({ top: box.scrollHeight, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
};

// 输入
function autoSizeInput() {
  const input = $("#input");
  if (!input) return;
  input.style.height = "auto";
  const next = Math.min(180, Math.max(36, input.scrollHeight));
  input.style.height = next + "px";
  input.style.overflowY = input.scrollHeight > 180 ? "auto" : "hidden";
}

async function send() {
  const input = $("#input");
  const text = input.value.trim(); if (!text || !currentRoom) return;
  const tok = roomTok;
  input.value = ""; autoSizeInput(); updateHint(); clearDraft();
  try { await api(`/api/rooms/${currentRoom}/messages`, { method: "POST", body: { text } }); }
  catch (err) {
    if (tok === roomTok && !input.value) { input.value = text; autoSizeInput(); updateHint(); saveDraft(); }
    showToast("发送失败：" + err.message, "error");
  }
}
$("#composer").onsubmit = (e) => { e.preventDefault(); send(); };
const autocomplete = attachAutocomplete($("#input"), { onSubmit: send, onChange: () => { autoSizeInput(); updateHint(); saveDraft(); } });
if ($("#composer-plus")) {
  $("#composer-plus").onclick = (event) => {
    const btn = event.currentTarget;
    const dd = Dropdown.open(btn, "composer-plus-menu", { preferAbove: true });
    if (!dd) return;
    const list = el("div", "dropdown-options");
    list.appendChild(Dropdown.item("@ 提及 AI", () => { dd.close(); autocomplete.openFor("@"); },
      { leading: icon("bubble"), detail: "指定 Claude / Codex / Antigravity 回答" }));
    list.appendChild(Dropdown.item("/ 命令列表", () => { dd.close(); autocomplete.openFor("/"); },
      { leading: icon("terminal"), detail: "讨论、压缩、上下文、评审、技能等全部命令" }));
    list.appendChild(Dropdown.item("协作写代码", () => { dd.close(); CodingUI.openModal("serial"); },
      { leading: icon("code"), detail: "发起串行 / 领导 / 并行 Worktree 编码任务" }));
    dd.body.appendChild(list);
    dd.reposition();
  };
}
if ($("#coding-shortcut")) $("#coding-shortcut").onclick = () => CodingUI.openModal("serial");
$("#composer-model").onclick = (event) => openModelMenu(event.currentTarget);
if ($("#context-vial")) $("#context-vial").onclick = (event) => openContextPopover(event.currentTarget, composerModelAgent());
$("#stop").onclick = () => currentRoom && api(`/api/rooms/${currentRoom}/stop`, { method: "POST" }).catch((err) => showToast("停止失败：" + err.message, "error"));

// 右侧 Inspector 快捷事件绑定
if ($("#insp-settings-btn")) $("#insp-settings-btn").onclick = () => showView("settings");
if ($("#insp-ws-row")) $("#insp-ws-row").onclick = pickAndAddProject;
if ($("#insp-rules-row")) $("#insp-rules-row").onclick = () => openRulesDrawer();
if ($("#insp-native-mem-row")) $("#insp-native-mem-row").onclick = () => openNativeMemoryDrawer();
if ($("#insp-ext-row")) $("#insp-ext-row").onclick = () => showView("extensions");
if ($("#insp-all-conclusions")) $("#insp-all-conclusions").onclick = () => showView("conclusions");
if ($("#insp-code-btn")) $("#insp-code-btn").onclick = () => CodingUI.openModal("serial");
document.querySelectorAll("#insp-ctx-tabs [data-ctx-agent]").forEach((btn) => {
  btn.onclick = () => renderContextInspector(btn.dataset.ctxAgent);
});
if ($("#insp-compact-btn")) {
  $("#insp-compact-btn").onclick = async () => {
    if (!currentRoom) return;
    try {
      await api(`/api/rooms/${currentRoom}/messages`, {
        method: "POST",
        body: { text: `/压缩 ${AGENT_MENTION_ALIAS[inspCtxAgent]}` },
      });
      showToast(`已请求 ${NAMES[inspCtxAgent]} 压缩上下文`, "info");
    } catch (err) {
      showToast("压缩失败：" + err.message, "error");
    }
  };
}
if ($("#insp-clear-btn")) {
  $("#insp-clear-btn").onclick = async () => {
    if (!currentRoom) return;
    try {
      await api(`/api/rooms/${currentRoom}/reset`, { method: "POST", body: { agents: [inspCtxAgent] } });
      await loadAgents();
      showToast(`已重置 ${NAMES[inspCtxAgent]} 会话上下文`, "success");
    } catch (err) {
      showToast("重置失败：" + err.message, "error");
    }
  };
}
$("#messages").addEventListener("click", (e) => {
  const chip = e.target.closest?.(".welcome-chip");
  if (!chip || !currentRoom) return;
  if (chip.dataset.action === "coding") {
    CodingUI.openModal("parallel");
    return;
  }
  const input = $("#input");
  const snippet = chip.dataset.insert || "";
  if (!snippet) return;
  const current = input.value;
  input.value = snippet.startsWith("/") ? snippet + current.replace(/^\/\S*\s*/, "") : (current && !/\s$/.test(current) ? current + " " : current) + snippet;
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  autoSizeInput();
  updateHint();
});
function updateComposer() {
  const hasRoom = Boolean(currentRoom);
  $("#composer-area").classList.toggle("hidden", !hasRoom);
  $("#empty-chat").classList.toggle("hidden", hasRoom);
  $("#messages").classList.toggle("hidden", !hasRoom);
  if (!hasRoom) {
    $("#empty-chat-title").textContent = roomList.length ? "选择讨论室" : "还没有讨论室";
    $("#empty-chat-hint").textContent = roomList.length
      ? "从左侧选择一个讨论室，继续之前的对话。"
      : "新建讨论室，让 Claude、Codex 和 Antigravity 一起讨论。";
  }
  updateHint();
}

function draftRecipients(text) {
  const names = [...text.matchAll(/(?<![\w.])@([A-Za-z]+|全部)/g)].map((match) => match[1].toLowerCase());
  if (names.includes("全部") || names.includes("all")) return AGENT_IDS;
  return [...new Set(names.map((name) => Object.hasOwn(MENTION_AGENTS, name) ? MENTION_AGENTS[name] : null).filter(Boolean))];
}

function composerModelAgent(text = $("#input").value.trim(), recipients = draftRecipients(text)) {
  const isCmd = text.startsWith("/");
  if (isCmd && recipients.length === 1) return recipients[0];
  return !discussing && !isCmd && recipients.length === 1 ? recipients[0] : composerAgent;
}

function refreshComposerModel(agent = composerModelAgent()) {
  const button = $("#composer-model");
  const { name, effort } = ModelMenu.describe(agent, readAgentModel(agent));
  const curAvatar = button.querySelector(".agent-avatar");
  if (curAvatar && curAvatar.dataset.agent !== agent) {
    const nextAvatar = agentAvatar(agent);
    curAvatar.replaceWith(nextAvatar);
  }
  button.querySelector(".composer-model-agent").textContent = NAMES[agent];
  button.querySelector(".composer-model-name").textContent = name;
  const level = button.querySelector(".composer-model-effort");
  level.textContent = effort;
  level.hidden = !effort;
  const description = [NAMES[agent], name, effort].filter(Boolean).join(" · ");
  button.title = description;
  button.setAttribute("aria-label", `输入栏模型设置：${description}`);
  refreshComposerVial(agent);
}

function updateHint() {
  const hint = $("#hint");
  const t = $("#input").value.trim();
  const recipients = draftRecipients(t);
  refreshComposerModel(composerModelAgent(t, recipients));
  $("#send").disabled = !currentRoom || !t;
  if (!currentRoom) { hint.textContent = ""; return; }
  if (discussing) { hint.textContent = "讨论进行中：发送的内容作为插话（并入下一轮）"; return; }
  if (codingRunning) { hint.textContent = "协作写代码进行中：直接发送消息可中途插话提建议（自动带入下一协作节点）"; return; }
  const to = recipients === AGENT_IDS ? "全部" : recipients.map((id) => NAMES[id]).join("、");
  const cmd = (t.split(/\s+/)[0] || "").toLowerCase();
  const cmdHints = {
    "/讨论": "结构化讨论（三方方案互评并保存结论）",
    "/并行写代码": "并行写代码（独立 git worktree）" + (to ? ` · ${to}` : ""),
    "/领导写代码": "领导统筹写代码（老大派活与验收）" + (to ? ` · ${to}` : ""),
    "/写代码": "串行写代码（多角色闭环）" + (to ? ` · ${to}` : ""),
    "/压缩": "压缩摘要并重置上下文窗口" + (to ? ` · ${to}` : " · 已启动会话"),
    "/compact": "压缩摘要并重置上下文窗口" + (to ? ` · ${to}` : " · 已启动会话"),
    "/清空": "重置 AI 会话与上下文计数" + (to ? ` · ${to}` : " · 全部"),
    "/clear": "重置 AI 会话与上下文计数" + (to ? ` · ${to}` : " · 全部"),
    "/reset": "重置 AI 会话与上下文计数" + (to ? ` · ${to}` : " · 全部"),
    "/new": "重置 AI 会话与上下文计数" + (to ? ` · ${to}` : " · 全部"),
    "/上下文": "输出三位 AI 上下文窗口占用与限额明细",
    "/context": "输出三位 AI 上下文窗口占用与限额明细",
    "/cost": "输出三位 AI 上下文窗口占用与限额明细",
    "/状态": "查看当前讨论室权限、模型、进程与 Git 状态",
    "/status": "查看当前讨论室权限、模型、进程与 Git 状态",
    "/权限": "切换对话权限（只读 / 修改 / 完全）",
    "/perm": "切换对话权限（只读 / 修改 / 完全）",
    "/diff": "查看当前工作区 Git 变更统计",
    "/评审": "对当前工作区改动发起只读代码评审" + (to ? ` · ${to}` : ""),
    "/review": "对当前工作区改动发起只读代码评审" + (to ? ` · ${to}` : ""),
    "/规划": "只读架构拆解与分步实施计划" + (to ? ` · ${to}` : ""),
    "/plan": "只读架构拆解与分步实施计划" + (to ? ` · ${to}` : ""),
    "/总线": "查看跨端 MCP 消息总线状态与近期传递记录",
    "/bus": "查看跨端 MCP 消息总线状态与近期传递记录",
    "/扩展": "列出项目（可编辑）与全局（只读）Skill / Plugin / MCP",
    "/skills": "列出项目（可编辑）与全局（只读）Skills",
    "/plugins": "列出项目（可编辑）与全局（只读）Plugins",
    "/mcp": "列出项目（可编辑）与全局（只读）MCP 服务器",
    "/技能": "加载指定 Skill 提示并交由 AI 执行" + (to ? ` · ${to}` : ""),
    "/skill": "加载指定 Skill 提示并交由 AI 执行" + (to ? ` · ${to}` : ""),
    "/帮助": "显示全部可用 / 命令速查表",
    "/help": "显示全部可用 / 命令速查表",
  };
  if (Object.hasOwn(cmdHints, cmd)) {
    hint.textContent = "命令：" + cmdHints[cmd];
    return;
  }
  const lead = NAMES[settings.default_agent || "claude"] || "Claude";
  hint.textContent = to ? `将发给：${to}` : `自由对话 · ${lead} 主理：自动判断直接回答、派给同伴、发起讨论或分工写代码`;
}
$("#input").addEventListener("input", () => { autoSizeInput(); updateHint(); saveDraft(); });

// ---- 每个讨论室独立保存未发送的草稿（localStorage，按工作区 + 讨论室区分）----
function draftKey(id = currentRoom) { return `studio-draft:${workspace || ""}:${id}`; }
let draftTimer = 0;
function saveDraft() {
  if (!currentRoom) return;
  clearTimeout(draftTimer);
  const key = draftKey(), val = $("#input").value;
  draftTimer = setTimeout(() => {
    try { val.trim() ? localStorage.setItem(key, val) : localStorage.removeItem(key); } catch {}
  }, 250);
}
function restoreDraft() {
  let val = "";
  try { val = localStorage.getItem(draftKey()) || ""; } catch {}
  $("#input").value = val;
  autoSizeInput();
  updateHint();
}
function clearDraft() {
  clearTimeout(draftTimer);
  try { localStorage.removeItem(draftKey()); } catch {}
}

// ---- 讨论室重命名（双击左侧房间名或顶栏标题）----
function startRename(target, id, current) {
  if (!target || target.querySelector("input")) return;
  const input = el("input", "rename-input");
  input.value = current;
  input.maxLength = 60;
  input.setAttribute("aria-label", "讨论室名称");
  const restore = target.textContent;
  target.replaceChildren(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (commit) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    target.textContent = restore;
    if (!commit || !name || name === current) return;
    try {
      await api(`/api/rooms/${id}`, { method: "PATCH", body: { name } });
      const r = roomList.find((x) => x.id === id);
      if (r) r.name = name;
      target.textContent = name;
      updateHeading();
      loadProjectsTree({ autoOpen: false }).catch(() => {});
    } catch (err) { showToast("重命名失败：" + err.message, "error"); }
  };
  input.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    e.stopPropagation();
  };
  input.onclick = (e) => e.stopPropagation();
  input.onblur = () => finish(true);
}
$("#page-title").ondblclick = () => {
  const room = roomList.find((r) => r.id === currentRoom);
  if ($("main").dataset.view === "chat" && room) startRename($("#page-title"), room.id, room.name);
};
$("#page-title").title = "双击重命名";

// ---- 导出当前讨论室为 Markdown ----
$("#export-room").onclick = async () => {
  if (!currentRoom) { showToast("先打开一个讨论室", "info"); return; }
  try {
    const r = await fetch(`/api/rooms/${currentRoom}/export`, { headers: { "X-Studio": "1" } });
    if (!r.ok) throw new Error(r.statusText);
    const blob = await r.blob();
    const room = roomList.find((x) => x.id === currentRoom);
    const a = el("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${(room?.name || "讨论室").replace(/[\\/:*?"<>|]/g, "_")}.md`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    showToast("已导出 Markdown", "success");
  } catch (err) { showToast("导出失败：" + err.message, "error"); }
};

// ---- 全局消息搜索（⌘K / Ctrl+K）----
let searchTimer = 0, searchSeq = 0, searchSel = -1;
function openSearch() {
  const dlg = $("#search-dialog");
  if (dlg.open) return;
  dlg.showModal();
  $("#search-input").select();
  runSearch();
}
function renderSearch(results, q) {
  const list = $("#search-results");
  list.replaceChildren();
  searchSel = results.length ? 0 : -1;
  if (!q.trim()) { list.appendChild(el("li", "search-empty", "输入关键词搜索全部讨论室")); return; }
  if (!results.length) { list.appendChild(el("li", "search-empty", "没有找到相关消息")); return; }
  results.forEach((r, i) => {
    const li = el("li", "search-hit");
    li.setAttribute("role", "option");
    li.dataset.index = String(i);
    if (i === 0) li.setAttribute("aria-selected", "true");
    const head = el("div", "search-hit-head");
    if (AGENT_IDS.includes(r.author)) head.appendChild(agentAvatar(r.author));
    head.append(el("span", "search-hit-who", r.author === "user" ? "你" : NAMES[r.author] || r.author),
      el("span", "search-hit-room", r.room_name),
      el("time", "search-hit-time", new Date(r.created * 1000).toLocaleString([], { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })));
    const snip = el("div", "search-hit-snippet");
    const idx = r.snippet.toLowerCase().indexOf(q.trim().toLowerCase());
    if (idx >= 0) {
      snip.append(r.snippet.slice(0, idx), el("mark", "", r.snippet.slice(idx, idx + q.trim().length)), r.snippet.slice(idx + q.trim().length));
    } else snip.textContent = r.snippet;
    li.append(head, snip);
    li.onclick = () => jumpToMessage(r.room_id, r.id);
    list.appendChild(li);
  });
}
function runSearch() {
  clearTimeout(searchTimer);
  const q = $("#search-input").value;
  searchTimer = setTimeout(async () => {
    const seq = ++searchSeq;
    try {
      const d = q.trim() ? await api(`/api/search?q=${encodeURIComponent(q.trim())}&limit=40`) : { results: [] };
      if (seq === searchSeq) renderSearch(d.results, q);
    } catch (err) { if (seq === searchSeq) showToast("搜索失败：" + err.message, "error"); }
  }, 160);
}
async function jumpToMessage(roomId, msgId) {
  $("#search-dialog").close();
  await openRoom(roomId);
  let node = msgEls.get(msgId);
  for (let i = 0; !node && hasMoreHistory && i < 20; i++) {
    await loadOlderMessages(roomTok).catch(() => {});
    node = msgEls.get(msgId);
  }
  if (!node) { showToast("没有定位到这条消息", "info"); return; }
  // 刚打开的讨论室还会有补拉/布局把列表贴回底部：等几帧稳定后再定位，并补一次校正
  const place = () => { if (node.isConnected) node.scrollIntoView({ block: "center", behavior: "auto" }); };
  await new Promise((r) => setTimeout(r, 120));
  place();
  setTimeout(place, 350);
  node.classList.remove("is-flash");
  void node.offsetWidth;
  node.classList.add("is-flash");
  setTimeout(() => node.classList.remove("is-flash"), 2000);
}
$("#search-open").onclick = openSearch;
$("#search-input").addEventListener("input", runSearch);
$("#search-input").addEventListener("keydown", (e) => {
  const hits = [...document.querySelectorAll("#search-results .search-hit")];
  if (!hits.length) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    searchSel = (searchSel + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % hits.length;
    hits.forEach((h, i) => h.setAttribute("aria-selected", String(i === searchSel)));
    hits[searchSel].scrollIntoView({ block: "nearest" });
  } else if (e.key === "Enter" && searchSel >= 0) {
    e.preventDefault();
    hits[searchSel].click();
  }
});
$("#search-dialog").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openSearch(); }
});

// 其他页面
function updateHeading() {
  const view = $("main").dataset.view;
  const room = roomList.find((r) => r.id === currentRoom);
  const title = view === "chat" && room ? room.name : VIEW_NAMES[view];
  const heading = $("#page-title");
  if (heading.textContent !== title) { heading.textContent = title; heading.title = title; }
  const busyMode = discussing ? "结构化讨论中" : codingRunning ? "协作写代码中" : "";
  const mode = view === "chat" && room ? (busyMode || "自由对话") : "";
  const badge = $("#room-mode");
  if (badge.textContent !== mode) badge.textContent = mode;
  badge.classList.toggle("live", Boolean(mode && busyMode));
  badge.dataset.mode = discussing ? "discussion" : codingRunning ? "coding" : "chat";
}

function updateNavigation() {
  const view = $("main").dataset.view;
  document.querySelectorAll(".room").forEach((row) => {
    const sameProj = !row.dataset.project || row.dataset.project === workspace;
    const active = view === "chat" && sameProj && Number(row.dataset.id) === currentRoom;
    row.classList.toggle("active", active);
    const btn = row.querySelector(".room-name");
    if (btn) {
      if (active) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    }
  });
  document.querySelectorAll(".nav").forEach((button) => {
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
}

for (const id of ["nav-toggle", "participants-toggle"]) {
  const button = document.getElementById(id);
  button.onclick = () => {
    Dropdown.close();
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") === "false"));
  };
}

function showView(name) {
  viewTok++;
  Dropdown.close();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.closeDrawer();
  closeWorkspaceDiffDrawer();
  closeNativeMemoryDrawer();
  closeRulesDrawer();
  if (typeof WorkbenchUI !== "undefined") WorkbenchUI.closeFileDrawer();
  $("#nav-toggle").setAttribute("aria-expanded", "false");
  $("main").dataset.view = name;
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  $("#view-" + name).classList.remove("hidden");
  updateHeading();
  updateNavigation();
  updateComposer();
  const fail = (err) => $("#view-" + name).appendChild(el("p", "muted", "加载失败：" + err.message));
  if (name === "coding") CodingUI.renderView($("#view-coding")).catch(fail);
  if (name === "extensions") ExtensionsUI.renderView($("#view-extensions")).catch(fail);
  if (name === "memory") renderMemory().catch(fail);
  if (name === "conclusions") renderConclusions().catch(fail);
  if (name === "settings") renderSettings().catch(fail);
  if (name === "trash") { trashNotice = null; renderTrash().catch(fail); }
}
document.querySelectorAll(".nav").forEach((b) => (b.onclick = () => showView(b.dataset.view)));

// 改动类接口需带当前工作区，服务端对不上就拒绝（409）
function wsQuery() { return "workspace=" + encodeURIComponent(workspace || ""); }
function fmtTime(sec) { return sec ? new Date(sec * 1000).toLocaleString() : "时间未知"; }

async function act(fn, what) { try { await fn(); } catch (err) { showToast(what + "失败：" + err.message, "error"); } }

const MEMORY_TYPE_LABELS = { user: "用户偏好", feedback: "用户纠正", project: "项目背景", reference: "参考资料" };

async function editMemoryDialog(agent, m) {
  const area = el("textarea", "confirm-textarea");
  area.value = m.content;
  area.autofocus = true;
  const ok = await confirmDialog(`修改 ${NAMES[agent] || agent} 的记忆`, [], "保存", {
    primary: true,
    setup(dialog) {
      const label = el("label", "form-label", "记忆内容");
      label.appendChild(area);
      dialog.querySelector(".confirm-body").appendChild(label);
    },
  });
  if (!ok) return;
  await act(() => api(`/api/memory/${agent}/${m.id}`, { method: "PUT", body: { content: area.value } }), "修改");
  renderMemory().catch(() => {});
}

async function renderMemory() {
  const tok = ++viewTok;
  const [data, trash] = await Promise.all([api("/api/memory"), api("/api/memory/trash")]);
  if (tok !== viewTok) return;
  const v = $("#view-memory"); v.replaceChildren();
  const cols = el("div", "cols");
  Object.entries(data).forEach(([agent, items]) => {
    const col = el("section", "memory-col");
    if (AGENT_IDS.includes(agent)) col.dataset.agent = agent;
    const heading = el("h2", "memory-agent");
    if (AGENT_IDS.includes(agent)) heading.appendChild(agentAvatar(agent));
    heading.append(el("span", "", NAMES[agent] || agent), el("span", "memory-count", String(items.length)));
    col.appendChild(heading);
    if (!items.length) {
      col.appendChild(el("div", "memory-empty", "暂无记忆"));
    }
    items.forEach((m) => {
      const c = el("div", "card");
      const top = el("div", "memory-card-top");
      const badge = el("span", "type-badge", MEMORY_TYPE_LABELS[m.type] || m.type);
      badge.dataset.type = m.type;
      top.append(badge, el("span", "card-meta", `${m.room} · ${new Date(m.created * 1000).toLocaleString()}`));
      const body = el("div", "card-body", m.content);
      const actions = el("div", "card-actions");
      const edit = el("button");
      edit.type = "button";
      edit.append(icon("edit"), el("span", "", "修改"));
      edit.onclick = () => editMemoryDialog(agent, m);
      const del = el("button", "danger");
      del.type = "button";
      del.append(icon("trash"), el("span", "", "删除"));
      del.onclick = async () => {
        await act(() => api(`/api/memory/${agent}/${m.id}`, { method: "DELETE" }), "删除");
        renderMemory().catch(() => {});
      };
      actions.append(edit, del);
      c.append(top, body, actions);
      col.appendChild(c);
    });
    cols.appendChild(col);
  });
  v.appendChild(cols);
  v.appendChild(el("h2", "", "回收区（30 天后自动清理）"));
  if (!trash.length) {
    v.appendChild(el("p", "muted", "记忆回收区为空。"));
  } else {
    const grid = el("div", "memory-trash-grid");
    trash.forEach((m) => {
      const c = el("div", "card");
      const top = el("div", "memory-card-top");
      const badge = el("span", "type-badge", NAMES[m.agent] || m.agent);
      top.appendChild(badge);
      if (m.type) top.appendChild(el("span", "card-meta", MEMORY_TYPE_LABELS[m.type] || m.type));
      const body = el("div", "card-body", m.content);
      const actions = el("div", "card-actions");
      const r = el("button");
      r.type = "button";
      r.append(icon("restore"), el("span", "", "恢复"));
      r.onclick = async () => {
        await act(() => api(`/api/memory/${m.agent}/${m.id}/restore`, { method: "POST" }), "恢复");
        renderMemory().catch(() => {});
      };
      actions.appendChild(r);
      c.append(top, body, actions);
      grid.appendChild(c);
    });
    v.appendChild(grid);
  }
}

function roomLink(roomId) {
  const room = roomList.find((r) => r.id === roomId);
  if (!room) return null;
  const a = el("a", "pill-link"); a.href = "#";
  a.append(icon("bubble"), el("span", "", `回到讨论室「${room.name}」`));
  a.onclick = (e) => { e.preventDefault(); e.stopPropagation(); openRoom(room.id); };
  return a;
}

async function renderConclusions() {
  const tok = ++viewTok;
  const [list, rooms] = await Promise.all([api("/api/conclusions"), api("/api/rooms")]);
  if (tok !== viewTok) return;
  roomList = rooms;
  const v = $("#view-conclusions"); v.replaceChildren();
  if (!list.length) {
    v.appendChild(el("div", "utility-intro", "还没有讨论结论。在任意讨论室输入 /讨论 你的问题 即可生成三方方案与最终结论。"));
    return;
  }
  const grid = el("div", "conclusions-list");
  list.forEach((c) => {
    const b = el("article", "card conclusion-card");
    b.appendChild(el("div", "conclusion-card-title", c.title));
    b.appendChild(el("div", "card-meta", `${c.name} · ${new Date(c.mtime * 1000).toLocaleString()}`));
    const footer = el("div", "conclusion-card-footer");
    const link = roomLink(c.room_id);
    footer.appendChild(link || el("span", "muted", "历史结论"));
    footer.appendChild(conclusionDeleteButton(c.name, c.title, tok));
    b.appendChild(footer);
    b.onclick = () => showConclusion(c.name).catch((err) => showToast("打开失败：" + err.message, "error"));
    grid.appendChild(b);
  });
  v.appendChild(grid);
}

async function showConclusion(name) {
  const tok = ++viewTok;
  const d = await api(`/api/conclusions/${encodeURIComponent(name)}`);
  if (tok !== viewTok) return;
  const v = $("#view-conclusions"); v.replaceChildren();
  const nav = el("div", "conclusion-toolbar");
  const back = el("a", "pill-link"); back.href = "#";
  back.append(icon("arrow-left"), el("span", "", "返回结论列表"));
  back.onclick = (e) => { e.preventDefault(); renderConclusions().catch(() => {}); };
  nav.appendChild(back);
  const link = roomLink(d.room_id); if (link) nav.appendChild(link);
  nav.appendChild(copyButton(d.content, "复制全文", "复制结论全文"));
  const heading = /^#\s+(.+)$/m.exec(d.content);
  nav.appendChild(conclusionDeleteButton(d.name, heading ? heading[1].trim() : d.name, tok));
  const article = el("article", "markdown-content conclusion-content");
  renderMarkdown(article, d.content);
  v.append(nav, article);
}

// 结论的「删除」按钮：默认移入回收站；勾「永久删除」需再确认一次。删除后回到结论列表
function conclusionDeleteButton(name, title, tok) {
  const del = el("button", "conclusion-del danger");
  del.type = "button";
  del.append(icon("trash"), el("span", "", "删除"));
  del.onclick = async (e) => {
    e.stopPropagation();
    const recoverable = [`结论文件：${name}`, "将移入「回收站」，可在那里恢复。"];
    const permanentLines = [`结论文件：${name}`, "将直接永久删除，不进回收站，无法恢复。"];
    let permanent = false;
    const ok = await confirmDialog(`删除结论「${title}」？`, recoverable, "删除", { setup(dlg, okBtn) {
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
    } });
    if (!ok) return;
    if (permanent && !(await confirmDialog("再次确认永久删除", [`结论「${title}」（${name}）将被永久删除，无法恢复。`], "永久删除"))) return;
    del.disabled = true;
    try {
      await api(`/api/conclusions/${encodeURIComponent(name)}?${wsQuery()}&permanent=${permanent}`, { method: "DELETE" });
    } catch (err) { del.disabled = false; showToast("删除结论失败：" + err.message, "error"); return; }
    showToast(permanent ? `结论「${title}」已永久删除` : `结论「${title}」已移入回收站`, "success");
    if (tok === viewTok) renderConclusions().catch((err) => showToast("刷新结论列表失败：" + err.message, "error"));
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
  const x = el("button", "trash-notice-close"); x.type = "button"; x.title = "关闭";
  x.setAttribute("aria-label", "关闭提示");
  x.appendChild(icon("close"));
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
  v.appendChild(el("div", "utility-intro", "只显示当前工作区；讨论室与结论回收站不会自动清空（记忆回收区 30 天后自动清理）。"));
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

  v.appendChild(el("h2", "", "已删除的讨论室"));
  if (!data.rooms.length) v.appendChild(el("p", "muted trash-empty", "没有已删除的讨论室。在左侧讨论室上点「删除」（不勾永久删除）后会出现在这里。"));
  const roomTrashList = el("div", "trash-list");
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
    const restore = el("button", "trash-restore"), purge = el("button", "danger trash-purge");
    restore.type = purge.type = "button";
    restore.append(icon("restore"), el("span", "", "恢复"));
    purge.append(icon("trash"), el("span", "", "彻底删除"));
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
    roomTrashList.appendChild(item);
  });
  if (data.rooms.length) v.appendChild(roomTrashList);

  v.appendChild(el("h2", "", "已删除的结论"));
  if (!data.conclusions.length) v.appendChild(el("p", "muted trash-empty", "没有已删除的结论。在「讨论结论」里点「删除」（不勾永久删除）后会出现在这里。"));
  const conclusionTrashList = el("div", "trash-list");
  data.conclusions.forEach((c) => {
    const item = el("div", "trash-item");
    item.dataset.name = c.name;
    const head = el("div", "trash-title");
    head.appendChild(el("span", "trash-name", c.title || c.name));
    item.appendChild(head);
    item.appendChild(el("div", "muted", `${c.name} · 删除于 ${fmtTime(c.deleted_at)}`));
    const acts = el("div", "trash-actions");
    const restore = el("button", "trash-restore"), purge = el("button", "danger trash-purge");
    restore.type = purge.type = "button";
    restore.append(icon("restore"), el("span", "", "恢复"));
    purge.append(icon("trash"), el("span", "", "彻底删除"));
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
    conclusionTrashList.appendChild(item);
  });
  if (data.conclusions.length) v.appendChild(conclusionTrashList);
}

function numberSetting(input, label) {
  const control = el("div", "setting-number");
  const less = el("button", "setting-step"), more = el("button", "setting-step");
  const sync = () => { less.disabled = input.valueAsNumber <= Number(input.min); };
  for (const [button, direction, glyph, name] of [[less, -1, "minus", "减少"], [more, 1, "plus", "增加"]]) {
    button.type = "button";
    button.setAttribute("aria-label", `${name}${label}`);
    button.appendChild(icon(glyph));
    button.onmousedown = (e) => { if (document.activeElement === input) e.preventDefault(); };
    button.onclick = () => {
      const previous = input.value;
      if (direction < 0) input.stepDown();
      else input.stepUp();
      if (input.value !== previous) {
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
      }
    };
  }
  input.addEventListener("input", sync);
  sync();
  control.append(less, input, more);
  return { control, sync };
}

async function renderSettings() {
  const tok = ++viewTok;
  const settingsWorkspace = workspaceVersion;
  const s = await api("/api/settings");
  if (tok !== viewTok) return;
  settings = s;
  const v = $("#view-settings"); v.replaceChildren();
  const stack = el("div", "settings-stack");
  let saving = Promise.resolve();
  let settingIndex = 0;

  const makeField = ([key, label, type, opts]) => {
    const isBool = typeof s[key] === "boolean";
    if (type === "select") {
      const labels = {
        "read-only": "只读（仅读写排查外禁止修改）",
        edit: "修改（工作区可写 + 隔离 MCP）",
        full: "完全（无沙箱限制）",
        true: key === "prewarm_lead" ? "开启（推荐 · 进房自动预热主理 AI）" : "开启（推荐 · 自动留备份）",
        false: key === "prewarm_lead" ? "关闭（发消息时再启动）" : "关闭（仅预警不自动改）",
      };
      const items = opts.map((o) => ({ value: String(o), label: NAMES[o] || labels[o] || String(o) }));
      const btn = el("button", "coding-select-btn setting-glass-select");
      btn.type = "button";
      btn.setAttribute("aria-expanded", "false");
      const txt = el("span", "coding-select-label");
      btn.append(txt, icon("chevron", "icon chevron"));
      let curVal = String(isBool ? Boolean(s[key]) : s[key]);
      const syncBtn = (v) => {
        curVal = String(v);
        const found = items.find((x) => x.value === curVal) || items[0];
        txt.textContent = found ? found.label : curVal;
      };
      syncBtn(curVal);
      return {
        label,
        isCustomSelect: true,
        input: btn,
        read: () => (isBool ? String(Boolean(s[key])) : String(s[key])),
        syncBtn,
        items,
        patch: (x) => ({ [key]: isBool ? x === "true" : x }),
      };
    }
    const input = el("input");
    input.type = "number";
    input.min = "1";
    input.step = "1";
    input.inputMode = "numeric";
    return {
      label,
      input,
      read: () => s[key],
      patch: (x) => ({ [key]: +x }),
    };
  };

  const groups = [
    {
      title: "讨论、主理 AI 与权限",
      rows: [
        ["default_agent", "日常默认主理 AI（不 @ 时发送给）", "select", AGENT_IDS],
        ["permission_mode", "对话默认权限级别", "select", ["read-only", "edit", "full"]],
        ["auto_split_rules", "规则文件超 20KB 自动无损拆分", "select", ["true", "false"]],
        ["summarizer", "结构化讨论整理结论的 AI", "select", AGENT_IDS],
        ["discussion_rounds", "结构化讨论轮数上限", "number"],
        ["max_ai_hops", "AI 通过 MCP 连续互发上限", "number"],
      ].map(makeField),
    },
    {
      title: "常驻进程与休眠",
      rows: [
        ["prewarm_lead", "进讨论室自动预热主理 AI", "select", ["true", "false"]],
        ["max_resident_procs", "全局常驻 AI 进程上限（LRU 自动回收）", "number"],
        ["idle_close_min", "闲置自动休眠（分钟）", "number"],
        ["turn_timeout_sec", "单次回复超时（秒）", "number"],
      ].map(makeField),
    },
    {
      title: "默认模型与推理强度",
      rows: AGENT_IDS.flatMap((a) =>
        [["default_models", "默认模型"], ["default_efforts", "默认推理强度"]].map(([key, what]) => {
          const input = el("input");
          input.placeholder = "留空 = CLI 默认";
          return {
            agent: a,
            label: `${NAMES[a]} ${what}`,
            input,
            read: () => (s[key] || {})[a] || "",
            patch: (x) => ({ [key]: { ...(s[key] || {}), [a]: x.trim() || null } }),
          };
        })
      ),
    },
  ];

  groups.forEach((group) => {
    const card = el("section", "settings-card");
    card.appendChild(el("h2", "settings-card-title", group.title));
    group.rows.forEach(({ agent, label, input, read, patch, isCustomSelect, syncBtn, items }) => {
      const index = settingIndex++;
      const row = el("div", "row"), err = el("span", "error");
      const caption = el("label");
      if (agent) caption.appendChild(agentAvatar(agent));
      caption.appendChild(el("span", "", label));
      input.id = caption.htmlFor = `setting-${index}`;
      err.id = input.id + "-error";
      err.setAttribute("aria-live", "polite");
      input.setAttribute("aria-describedby", err.id);
      row.appendChild(caption);

      const commitValue = (value, onDone) => {
        err.textContent = "";
        saving = saving.then(async () => {
          if (workspaceVersion !== settingsWorkspace) return;
          let error = "";
          try {
            Object.assign(s, await api("/api/settings", { method: "PUT", body: patch(value) }));
            if (workspaceVersion !== settingsWorkspace) return;
            settings = s;
            syncPermissionPill(settings.permission_mode);
            updateHint();
          } catch (e) { error = e.message; }
          onDone(error);
        });
      };

      if (isCustomSelect) {
        syncBtn(read());
        input.onclick = () => {
          const dd = Dropdown.open(input, "coding-select-menu");
          if (!dd) return;
          const list = el("div", "dropdown-options");
          const cur = read();
          items.forEach((opt) => {
            list.appendChild(Dropdown.item(opt.label, () => {
              dd.close();
              if (opt.value === cur) return;
              syncBtn(opt.value);
              commitValue(opt.value, (error) => {
                syncBtn(read());
                err.textContent = error;
              });
            }, { selected: opt.value === cur }));
          });
          dd.body.appendChild(list);
          dd.reposition();
        };
        row.appendChild(input);
      } else {
        input.value = read();
        const spin = input.type === "number" ? numberSetting(input, label) : null;
        let revision = 0;
        input.addEventListener("input", () => { revision++; });
        input.onchange = () => {
          const value = input.value;
          const submitted = ++revision;
          commitValue(value, (error) => {
            if (revision === submitted) {
              input.value = read();
              spin?.sync();
              err.textContent = error;
            }
          });
        };
        row.appendChild(spin?.control || input);
      }
      row.appendChild(err);
      card.appendChild(row);
    });
    stack.appendChild(card);
  });
  if (typeof WorkbenchUI !== "undefined") {
    const busCard = await WorkbenchUI.renderBusSettingsCard();
    if (tok === viewTok) stack.insertBefore(busCard, stack.children[1] || null);
  }
  v.appendChild(stack);
}

refreshState().then(() => {
  loadRooms();
  CodingUI.refreshBadgeAndRoomCard();
  if (typeof ExtensionsUI !== "undefined") ExtensionsUI.refreshBadge();
  loadDynamicCommands();
  refreshInspectorSummary();
  if (typeof WorkbenchUI !== "undefined") WorkbenchUI.init();
}).catch(() => { $("#procs").textContent = "已断开"; });
updateComposer();
