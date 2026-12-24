// KVM Scope Web UI（ui-kit 4.0，無框架）。所有資料走 daemon API。
// 5 個分頁：總覽／工作台（畫面＋log＋Console）／紀錄（UART log＋AI 活動）／記憶／設定。
// 頁首的「目前 SUT」是全頁共用的：工作台的 log、Console、鍵鼠都送到這台。
"use strict";

const $ = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const headers = { "X-Toolbox-Request": "1", ...(opts.headers || {}) };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { ...opts, headers });
  let payload = null;
  try { payload = await res.json(); } catch { /* empty or html */ }
  if (!res.ok || (payload && payload.ok === false)) {
    const err = (payload && payload.error) || { code: "HTTP_" + res.status, message: "請求失敗" };
    throw new Error(`${err.code}: ${err.message}`);
  }
  return payload.result;
}
const get = (path) => api(path);
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body || {}) });
const enc = encodeURIComponent;

function pad(n, w = 2) { return String(n).padStart(w, "0"); }
function fmtClock(ms) { if (!ms) return ""; const d = new Date(ms); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; }
function fmtLogTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}
function fmtDate(ms) {
  const d = new Date(ms), now = new Date();
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  return diff === 0 ? "今天" : diff === 1 ? "昨天" : `${d.getMonth() + 1}/${d.getDate()}`;
}
function fmtStamp(ms) { return ms ? `${fmtDate(ms)} ${fmtClock(ms)}` : ""; }
function fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB"]; let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 && i ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
}
function fmtUptime(sec) {
  sec = Math.floor(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h} 小時 ${m} 分` : `${m} 分`;
}
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function badge(text, kind) { return el("span", "tb-badge" + (kind ? " tb-badge--" + kind : ""), text); }
function icon(name, size) {
  const i = el("i"); i.dataset.tbIcon = name; if (size) i.dataset.size = String(size);
  return i;
}
function btn(label, cls, fn, ic) {
  const b = el("button", "tb-btn " + (cls || ""));
  b.type = "button";
  if (ic) b.append(icon(ic));
  if (label) b.append(document.createTextNode(label));
  if (fn) b.addEventListener("click", fn);
  return b;
}
function renderIcons(root) { if (window.TbIcons) TbIcons.render(root); }
function toast(msg, kind, ttl, action) { if (window.tbToast) { tbToast(msg, { kind: kind || "info", ttl, action }); toastHome(); } }
function toastHome() {            // 全螢幕只畫得出全螢幕那個元素裡的東西
  const area = document.querySelector(".tb-toast-area"), home = document.fullscreenElement || document.body;
  if (area && area.parentElement !== home) home.append(area);
}
function fail(err) { toast(String(err.message || err), "danger"); }
function lsGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function lsSet(k, v) { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch { /* 無痕 */ } }

const PERM_LABEL = { readonly: "只讀", console_hid: "可操作", power: "可操作＋電源", flash: "可操作＋燒錄" };
const TOPO_LABEL = { log_only: "只收 log", shared_uart: "同一條線", separate_uart: "分開兩條線", kvm_only: "只要畫面＋鍵鼠" };
const canOperate = (p) => !!p && p !== "readonly";
const LOG_RULES = [
  { re: /\b(ERROR|ERR|FAIL(?:ED|URE)?|ASSERT|PANIC|CRASH|EXCEPTION|BUG:)/i, cls: "err" },
  { re: /\b(WARN(?:ING)?|DEPRECATED)\b/i, cls: "warn" },
  { re: /\b(INFO|NOTICE)\b/, cls: "info" },
];
const fmtLine = (l) => `${fmtLogTime(l.t_ms)}  ${l.text}`;

/* ---------- 共用狀態 ---------- */
let suts = [];          // /api/suts
let lastState = null;   // /api/state
let sutId = lsGet("ba.sut") || "";
let health = {};

const curSut = () => suts.find((d) => d.sut_id === sutId) || null;
const sutName = (d) => (d ? d.name || d.sut_id : "");
const activeSession = (d, kind) => d && d.sessions ? d.sessions.find((s) => s.state === "active" && (!kind || s.kind === kind)) : null;
function portLabel(p) { return p ? (p.current_device || p.device_hint || (p.configured_key ? "未接上" : "—")) : "—"; }
function sutStatus(d) {
  if (!d) return "";
  if (activeSession(d)) return "ok";
  if (d.ports && d.ports.log && d.ports.log.present === false) return "danger";
  return "warn";
}

/* =====================================================================
 * 分頁（hash：#overview #bench #records #memory #settings；舊網址自動導向）
 * ===================================================================== */
const PAGES = ["overview", "bench", "records", "memory", "settings"];
const LEGACY = { log: ["records", "rec-log"], activity: ["records", "rec-ai"], console: ["bench"], video: ["bench"],
                 suts: ["settings", "set-sut"], reserved: ["settings", "set-modules"] };
let curPage = null;
let recTabs = null, setNav = null;

function route() {
  let name = location.hash.replace("#", "") || lsGet("ba.page") || "overview";
  if (LEGACY[name]) {
    const [page, sub] = LEGACY[name];
    history.replaceState(null, "", "#" + page);
    name = page;
    if (sub && sub.startsWith("rec-") && recTabs) recTabs.select(sub);
    if (sub && sub.startsWith("set-") && setNav) setNav.select(sub);
  }
  if (!PAGES.includes(name)) name = "overview";
  const prev = curPage;
  curPage = name;
  lsSet("ba.page", name);
  for (const p of PAGES) $(p).hidden = p !== name;
  document.querySelectorAll("#page-tabs .tb-tab").forEach((a) => {
    const on = a.dataset.page === name;
    a.setAttribute("aria-selected", on ? "true" : "false");
    a.classList.toggle("is-active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  if (prev === "bench" && name !== "bench") benchLeave();
  if (prev === "records" && name !== "records") hist.stop();
  if (name === "overview") renderOverview();
  if (name === "bench" && prev !== "bench") benchEnter();
  if (name === "records") recordsEnter();
  if (name === "memory") memRefresh(true);
  if (name === "settings") settingsEnter();
}
window.addEventListener("hashchange", route);

function go(page, opts = {}) {
  if (opts.sut && opts.sut !== sutId) setSut(opts.sut);
  if (opts.set && setNav) setNav.select(opts.set);
  if (opts.rec && recTabs) recTabs.select(opts.rec);
  if (location.hash === "#" + page) route(); else location.hash = "#" + page;
}
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-go]");
  if (!t) return;
  e.preventDefault();
  go(t.dataset.go, { set: t.dataset.set, rec: t.dataset.rec });
});

/* ---------- 深淺色 ---------- */
function syncThemeIcon() {
  const cur = window.TbTheme && TbTheme.get();
  const b = $("theme-toggle");
  if (!cur || !window.TbIcons) return;
  b.innerHTML = TbIcons.svg(cur.resolved === "dark" ? "sun" : "moon");
}
$("theme-toggle").addEventListener("click", () => {
  const cur = window.TbTheme && TbTheme.get();
  if (cur) TbTheme.set(cur.resolved === "dark" ? "light" : "dark");
  syncThemeIcon();
});
document.addEventListener("tb-theme-change", syncThemeIcon);

/* =====================================================================
 * 目前 SUT（頁首）
 * ===================================================================== */
function fillCtx() {
  const sel = $("ctx");
  if (document.activeElement === sel) return;  // 使用者正在選，不要重畫
  if (!suts.length) {
    sel.replaceChildren(el("option", "", "還沒有 SUT"));
    sel.options[0].value = "";
    $("ctx-dot").className = "tb-dot";
    if (sutId) setSut("");
    return;
  }
  if (!suts.some((d) => d.sut_id === sutId)) setSut(suts[0].sut_id, true);
  sel.replaceChildren(...suts.map((d) => {
    // A kvm_only SUT has no wire, so "未收集" would be a lie; say what it is instead.
    const o = el("option", "", `${sutName(d)}（${d.topology === "kvm_only" ? "畫面＋鍵鼠"
      : `${portLabel(d.ports.log)}${activeSession(d) ? "" : "，未收集"}`}）`);
    o.value = d.sut_id;
    return o;
  }));
  sel.value = sutId;
  const st = sutStatus(curSut());
  $("ctx-dot").className = "tb-dot" + (st ? " tb-dot--" + st : "");
}
$("ctx").addEventListener("change", () => setSut($("ctx").value));

function setSut(id, quiet) {
  if (id === sutId) return;
  kvmWant(null);
  if (kvmActive) kvmStop("sut_changed");
  sutId = id || "";
  lsSet("ba.sut", sutId || null);
  conTarget = null;
  if (!quiet) fillCtx();
  if (curPage === "bench") { benchSync(true); refreshConsoleTarget(); }
  if (curPage === "overview") renderOverview();
  const act = $("act-sut");
  if (act && sutId && [...act.options].some((o) => o.value === sutId)) { act.value = sutId; if (curPage === "records") refreshActivity(true); }
}

/* =====================================================================
 * 輪詢：服務狀態、SUT
 * ===================================================================== */
async function pollState() {
  try {
    const before = lastState && lastState.service.pid;
    lastState = await get("/api/state");
    if (before && before !== lastState.service.pid && curPage === "settings") setTimeout(settingsEnter);   // 服務重開過，頁面上的狀態是舊的
    suts = await get("/api/suts");
    guardNote();
    bootKeyNote();
    $("svc-dot").className = "tb-dot tb-dot--ok";
    $("svc-text").textContent = "服務正常";
    $("svc").title = `背景服務 ${location.host}`;
  } catch (err) {
    $("svc-dot").className = "tb-dot tb-dot--danger";
    $("svc-text").textContent = "連不到服務";
    $("svc").title = String(err.message || err);
    return;
  }
  fillCtx();
  fillActivitySutSelect();
  if (curPage === "overview") renderOverview();
  if (curPage === "bench") { benchSync(false); updateConsoleUi(); }
  if (curPage === "settings") renderSutTable(false);
}

/* =====================================================================
 * 總覽
 * ===================================================================== */
let ovEventsAt = 0;
function renderOverview() {
  const st = lastState;
  if (!st) return;
  const caps = st.captures.filter((c) => c.state === "running" || c.state === "reconnecting");
  const names = [...new Set(caps.map((c) => sutName(suts.find((d) => d.sut_id === c.sut_id)) || c.sut_id))];
  const video = st.service.video_opened;
  $("ov-sub").textContent = (names.length ? `${names.join("、")} 正在收集 UART log` : "目前沒有在收集 UART log")
    + (video ? "，擷取畫面已開啟。" : "。");

  // 開始使用（全部完成或按過「先隱藏」就不顯示）
  const steps = [
    { title: "註冊 SUT", done: suts.length > 0, desc: suts.length ? `${suts.map(sutName).join("、")} 已註冊` : "接上序列埠後到設定新增", go: ["settings", "set-sut"], act: "到設定新增" },
    { title: "收集 UART log", done: caps.length > 0, desc: caps.length ? names.join("、") : "在設定 › SUT 按「開始收集」", go: ["settings", "set-sut"], act: "去開始收集" },
    { title: "開啟擷取畫面", done: !!video || lsGet("ba.vidEverOpened") === "1", desc: video ? "擷取卡已開啟" : "工作台按「開啟畫面」", go: ["bench"], act: "打開工作台" },
    { title: "給 AI 權限", done: suts.some((d) => canOperate(d.effective_permission)), desc: "讓 AI 能送 Console 指令和鍵鼠", go: ["settings", "set-sut"], act: "到設定調整" },
  ];
  const doneN = steps.filter((s) => s.done).length;
  const showGuide = doneN < steps.length && lsGet("ba.guideHidden") !== "1";
  $("guide").hidden = !showGuide;
  if (showGuide) {
    $("guide-count").textContent = `${doneN}／${steps.length} 完成`;
    const firstTodo = steps.findIndex((s) => !s.done);
    $("guide-steps").replaceChildren(...steps.map((s, i) => {
      const li = el("li", "tb-step" + (s.done ? " is-done" : i === firstTodo ? " is-current" : ""));
      const box = el("div");
      box.append(el("div", "tb-step__title", s.title));
      const desc = el("div", "tb-step__desc");
      if (!s.done && i === firstTodo) {
        const a = el("a", "", s.act + " →"); a.href = "#" + s.go[0];
        a.dataset.go = s.go[0]; if (s.go[1]) a.dataset.set = s.go[1];
        desc.append(a);
      } else desc.textContent = s.desc;
      box.append(desc); li.append(box);
      return li;
    }));
  }

  const setMetric = (id, value, sub, kind) => {
    const m = $(id);
    m.className = "tb-metric" + (kind ? " tb-metric--" + kind : "");
    m.querySelector(".tb-metric__value").textContent = value;
    m.querySelector(".tb-metric__sub").textContent = sub;
  };
  setMetric("m-cap", caps.length, names.join("、") || "沒有在收集", caps.length ? "ok" : "");
  const offline = suts.filter((d) => d.ports.log && d.ports.log.present === false).length;
  setMetric("m-sut", suts.length, suts.length ? (offline ? `${offline} 台找不到序列埠` : "序列埠都接得上") : "還沒有註冊", offline ? "warn" : "");
  setMetric("m-video", video ? "開啟中" : "關閉", video ? "到工作台看畫面" : "到工作台開啟", video ? "ok" : "");
  const tasks = (st.tasks || []).filter((t) => t.state === "running");
  setMetric("m-task", tasks.length, "等 log 出現特定內容", tasks.length ? "accent" : "");

  const list = $("ov-captures");
  const rows = st.captures.filter((c) => c.state !== "stopped" && c.state !== "error");
  if (!rows.length) list.replaceChildren(el("div", "ba-empty", "目前沒有進行中的收集。到 設定 › SUT 按「開始收集」。"));
  else list.replaceChildren(...rows.map((c) => {
    const d = suts.find((x) => x.sut_id === c.sut_id);
    const sess = d && d.sessions.find((s) => s.session_id === c.session_id);
    const item = el("div", "tb-list__item");
    item.append(el("span", "tb-dot tb-dot--" + (c.state === "running" ? "ok" : "warn")));
    const main = el("div", "tb-list__main");
    main.append(el("div", "tb-list__title", `${sutName(d) || c.sut_id} · ${sess && sess.kind === "console" ? "Console" : "UART log"}${c.state === "running" ? "" : "（重新連線中）"}`));
    main.append(el("div", "tb-list__sub tb-mono", `${sess ? sess.port.device : ""} · ${fmtBytes(c.bytes_captured)}` + (c.gaps ? ` · 中斷 ${c.gaps} 次` : "") + (c.tx_count ? ` · 送出 ${c.tx_count} 次` : "")));
    item.append(main,
      btn("打開工作台", "tb-btn--sm", () => go("bench", { sut: c.sut_id })),
      btn("停止", "tb-btn--sm tb-btn--danger", () => stopCapture(c.session_id, sutName(d) || c.sut_id)));
    return item;
  }));
  renderIcons(list);

  if (Date.now() - ovEventsAt > 4000) { ovEventsAt = Date.now(); refreshOverviewEvents(); }
}

async function stopCapture(sessionId, name) {
  const ok = await tbConfirm({ title: "停止收集？", message: `${name} 的 UART log 會停止收集，已收到的內容會保留。`, accept: "停止", danger: true });
  if (!ok) return;
  try { await post("/api/captures/stop", { session_id: sessionId }); toast("已停止收集", "ok"); pollState(); } catch (err) { fail(err); }
}

async function refreshOverviewEvents() {
  const targets = [...suts.map((d) => d.sut_id), "mcp"].slice(0, 6);
  const all = [];
  for (const d of targets) {
    try {
      const ev = await get(`/api/events?sut_id=${enc(d)}&limit=8&tail=1`);
      for (const e of ev.events) all.push({ ...e, sut_id: d });
    } catch { /* sut may vanish mid-poll */ }
  }
  all.sort((a, b) => (b.t || 0) - (a.t || 0));
  renderTimeline($("ov-events"), all.slice(0, 10), "還沒有事件。");
}

/* ---------- 事件 → 時間線 ---------- */
function eventCategory(type) {
  if (type === "mcp.tool_call") return "tool";
  if (type.startsWith("capture.")) return "capture";
  if (type.startsWith("console.") || type.startsWith("kvm.") || type.startsWith("hid.")) return "console";
  if (type.startsWith("permission.")) return "perm";
  return "other";
}
function eventView(e) {
  const d = e.data || {};
  const who = sutName(suts.find((x) => x.sut_id === e.sut_id)) || (e.sut_id === "mcp" ? "" : e.sut_id || "");
  const T = {
    "mcp.tool_call": [`AI 呼叫 ${d.tool || "工具"}`, d.outcome && d.outcome !== "ok" ? "danger" : "accent"],
    "capture.started": ["開始收集", "ok"], "capture.stopped": ["停止收集", ""], "capture.port_open": ["序列埠已開啟", "ok"],
    "capture.gap": ["log 中斷了一段", "warn"], "capture.reconnect_wait": ["序列埠斷線，等它接回來", "warn"],
    "capture.interrupted": ["收集被中斷", "warn"], "capture.error": ["收集出錯", "danger"],
    "console.tx": ["送出 Console 指令", "accent"], "permission.changed": [`權限改成「${PERM_LABEL[d.level] || d.level}」`, ""],
    "kvm.start": ["開始操作鍵鼠", "accent"], "kvm.stop": ["結束操作鍵鼠", ""], "kvm.special": [`送出特殊鍵 ${d.name || ""}`, "accent"],
    "kvm.auto_release": ["自動放開所有按鍵", "warn"], "hid.key": [`AI 按鍵 ${d.key || d.keys || ""}`, "accent"],
    "hid.type": ["AI 輸入文字", "accent"], "hid.mouse": ["AI 操作滑鼠", "accent"],
    "guard.key_blocked": [`擋下 AI 按 ${[].concat(d.keys || []).join("、")}`, "warn"], "guard.stuck": ["AI 操作後畫面都沒變，已停下", "warn"],
    "guard.released": ["讓 AI 繼續操作", ""],
    "boot.key": [`AI 開機連按 ${d.key || ""} ${d.presses || 0} 次：${{ reached: d.screen === "boot_menu" ? "進到開機選單" : "進到 BIOS Setup", booted: "沒趕上，系統已開機", unclear: "停下，分不清是 BIOS Setup 還是開機選單", timeout: "時間到", cancelled: "被停止" }[d.reason] || "中斷"}`, d.reason === "reached" ? "ok" : "warn"],
    "sut.registered": ["新增 SUT", "ok"], "sut.updated": ["修改 SUT", ""], "sut.removed": ["移除 SUT", "warn"],
    "dut.registered": ["新增 SUT", "ok"], "dut.updated": ["修改 SUT", ""], "dut.removed": ["移除 SUT", "warn"],  // 0.7.0 and older
  };
  const [title, kind] = T[e.type] || [e.type, e.type.includes("error") ? "danger" : ""];
  const bits = [who, d.outcome && d.outcome !== "ok" ? `結果：${d.outcome}` : "", d.message ? String(d.message).slice(0, 80) : ""].filter(Boolean);
  return { title, kind, sub: bits.join(" · ") };
}
function renderTimeline(ol, events, emptyText) {
  if (!events.length) { ol.replaceChildren(el("li", "ba-empty", emptyText)); return; }
  const out = [];
  let group = null;
  for (const e of events) {
    const g = fmtDate(e.t || 0);
    if (g !== group) { group = g; out.push(el("li", "tb-timeline__group", g)); }
    const v = eventView(e);
    const li = el("li", "tb-timeline__item" + (v.kind ? " tb-timeline__item--" + v.kind : ""));
    li.append(el("span", "tb-timeline__time", fmtClock(e.t)), el("span", "tb-timeline__dot"));
    const box = el("div");
    box.append(el("div", "tb-timeline__title", v.title));
    if (v.sub) box.append(el("div", "tb-timeline__sub", v.sub));
    if (e.data && Object.keys(e.data).length) {
      const det = el("details");
      det.append(el("summary", "", "原始事件"), el("pre", "", `${e.type} ${JSON.stringify(e.data)}`.slice(0, 2000)));
      box.append(det);
    }
    li.append(box);
    out.push(li);
  }
  ol.replaceChildren(...out);
}

/* =====================================================================
 * 工作台：log 面板＋Console
 * ===================================================================== */
let benchSrc = "log";       // log | console（只有「分開兩條線」才有 console）
let liveSid = null;         // 目前面板在看的 session
let conTarget = null;       // /api/console/target
let conOpts = { hex: false, newline: lsGet("ba.conNewline") !== "0" };

/* log 檢視器的 stop() 不會收回已經送出的讀取。重新開始前呼叫 renew()，之前的回應就丟掉，
   不然同一段 log 會寫進畫面兩次，換紀錄時也會混到上一份。 */
function freshOnly(read) {
  let round = 0;
  const dropped = new Promise(() => {});
  return {
    renew() { round += 1; },
    async fetch(cursor) {
      const mine = round;
      try {
        const res = await read(cursor);
        return mine === round ? res : dropped;
      } catch (err) {
        if (mine === round) throw err;
        return dropped;
      }
    },
  };
}

const liveFeed = freshOnly(async (cursor) => {
  if (!liveSid) return { lines: [], status: "" };
  const res = await get(`/api/log/tail?session_id=${enc(liveSid)}&max_bytes=32768` + (cursor == null ? "" : `&cursor=${cursor}`));
  return { lines: res.lines.map(fmtLine), cursor: res.cursor, status: res.dropped ? `跳過 ${fmtBytes(res.dropped)}` : "" };
});
const live = tbLogView("#bench-log", {
  key: "ba.live", interval: 1000, rules: LOG_RULES, lineNumbers: false, autoStart: false,
  emptyText: "這台還沒有在收集 UART log。",
  fetch: liveFeed.fetch,
});

function benchWantedSid() {
  const d = curSut();
  if (!d) return null;
  if (benchSrc === "console" && d.topology === "separate_uart") {
    const s = activeSession(d, "console");
    return s ? s.session_id : null;
  }
  const s = activeSession(d, "log") || activeSession(d);
  return s ? s.session_id : null;
}
function benchSync(force) {
  const d = curSut();
  const sep = d && d.topology === "separate_uart";
  $("bench-src").classList.toggle("tb-hidden", !sep);
  if (!sep) benchSrc = "log";
  $("bench-title").classList.toggle("tb-hidden", !!sep);
  const sid = benchWantedSid();
  const sess = d && d.sessions.find((s) => s.session_id === sid);
  $("bench-sub").textContent = d ? `${sutName(d)} · ${sess ? sess.port.device : "沒有在收集"}` : "還沒有 SUT";
  let capBtn = $("bench-cap");
  if (d && !sid) {
    if (!capBtn) {
      capBtn = btn("開始收集", "tb-btn--sm tb-btn--primary", () => startCapture(sutId, benchSrc === "console" ? "console" : "log"), "play");
      capBtn.id = "bench-cap";
      $("bench-sub").after(capBtn);
      renderIcons(capBtn);
    }
  } else if (capBtn) capBtn.remove();
  if (force || sid !== liveSid) {
    live.stop(); liveFeed.renew(); live.clear();
    liveSid = sid;
    if (sid && curPage === "bench") live.start();
  }
}
document.querySelectorAll("#bench-src [data-src]").forEach((b) => b.addEventListener("click", () => {
  benchSrc = b.dataset.src;
  document.querySelectorAll("#bench-src [data-src]").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
  benchSync(true);
}));

/* 右側：Log 或「畫面解析」（AI 的 read_screen 看到的樣子）。 */
var scrView = localStorage.getItem("bench.view") === "screen" ? "screen" : "log";
var scrBusy = false, scrSeq = 0, scrTimer = null;
var SCR_KIND = { bios: "BIOS Setup", boot_menu: "開機選單", unclear: "分不清是 BIOS Setup 還是開機選單", uefi_shell: "UEFI Shell", post: "開機畫面", os: "作業系統", unknown: "認不出來的畫面" };
function scrSetView(view) {
  scrView = view;
  localStorage.setItem("bench.view", view);
  $("bench-aside").classList.toggle("is-screen", view === "screen");
  for (const b of $("aside-view").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.view === view ? "true" : "false");
  if (view === "screen") scrRead(true);
}
for (const b of $("aside-view").querySelectorAll("button")) b.addEventListener("click", () => scrSetView(b.dataset.view));
function scrEmpty(msg) {
  $("scr-empty").textContent = msg;
  $("scr-empty").classList.remove("tb-hidden");
  $("scr-body").classList.add("tb-hidden");
  $("scr-state").classList.add("tb-hidden");
  $("scr-case").disabled = true;
}
function scrShow(r) {
  if (!r) return;
  scrSeq = r.seq;
  $("scr-case").disabled = false;
  $("scr-empty").classList.add("tb-hidden");
  $("scr-body").classList.remove("tb-hidden");
  const unsure = r.kind === "bios" && r.confidence < 0.5;
  const st = $("scr-state");
  st.textContent = r.stalled ? "畫面沒有更新" : !r.stable ? "畫面還在變" : unsure ? "不太確定" : "已穩定";
  st.className = "tb-badge " + (!r.stable || unsure ? "tb-badge--warn" : "tb-badge--ok");
  const bios = r.kind === "bios";
  $("scr-summary").textContent = bios ? `${SCR_KIND.bios}（${r.style === "graphical" ? "圖形化" : "文字模式"}）${r.page ? ` · 頁 ${r.page}` : ""}` : SCR_KIND[r.kind] || r.kind;
  const meta = [];
  if (bios && r.focus) meta.push(`焦點 ${r.focus}`);
  if (r.changes != null) meta.push(`變更 ${r.changes} 項`);
  if (bios) meta.push(`信心 ${r.confidence}`);
  const part = r.ocr_mode === "partial" ? `（只讀有變的 ${r.ocr_regions.length} 塊）`
    : r.ocr_mode === "same" ? "（畫面沒變，沿用）" : "";
  meta.push(`辨識 ${r.ocr_ms} ms${part}`);
  $("scr-meta").textContent = meta.join(" · ");
  const rows = (r.options || []).map((o) => {
    const tr = el("tr", o.kind === "section" ? "is-section" : o.focused ? "is-focus" : "");
    if (o.kind === "section") { const td = el("td", "", o.label); td.colSpan = 2; tr.append(td); }
    else tr.append(el("td", "", (o.focused ? "▶ " : "") + o.label), el("td", "", (o.value != null ? o.value : o.choices ? "看不出選了哪個" : "—") + (o.disabled ? "（灰色，不能改）" : "")));
    if (o.choices) tr.title = "可選：" + o.choices.join("、");
    return tr;
  });
  $("scr-opts").replaceChildren(...rows);
  $("scr-table").classList.toggle("tb-hidden", !rows.length);
  const list = (title, items) => {
    if (!items.length) return [];
    const out = [el("span", "tb-muted", title + "：")];
    items.forEach((m, k) => { if (k) out.push(" · "); out.push(el("span", m.selected ? "ba-scr-sel" : "", m.name)); });
    const div = el("div", "");
    div.append(...out);
    return [div];
  };
  const extra = [...list("左側選單", r.menu || []), ...list("分頁", r.tabs || [])];
  if ((r.buttons || []).length) { const div = el("div", ""); div.append(el("span", "tb-muted", "底部按鈕："), r.buttons.join(" · ")); extra.push(div); }
  $("scr-menu").replaceChildren(...extra);
  $("scr-keys").textContent = (r.keys || []).length ? "按鍵說明：" + r.keys.join(" · ") : "";
  const showText = !bios || unsure;
  $("scr-text").classList.toggle("tb-hidden", !showText);
  $("scr-text").textContent = showText ? (r.text || "").split("\n").slice(0, 40).join("\n") : "";
}
async function scrRead(force) {
  if (scrBusy || scrView !== "screen" || curPage !== "bench") return;
  if (!vidLast || vidLast.state !== "running") { scrEmpty("先開啟畫面。"); return; }
  scrBusy = true;
  try {
    scrShow(await post("/api/screen/read", force ? { settle_ms: 400, full: true }
      : !scrSeq ? { settle_ms: 400 } : { settle_ms: 400, since: scrSeq }));
  } catch (err) {
    const m = err.message;
    scrEmpty(/^OCR_NOT_INSTALLED/.test(m) ? "還沒安裝文字辨識（OCR）：到 設定 › 模組狀態 安裝後就能用。"
      : /^VIDEO_/.test(m) ? "先開啟畫面。" : "解析失敗：" + m.replace(/^[A-Z_]+: /, ""));
  } finally { scrBusy = false; }
}
$("scr-read").addEventListener("click", () => scrRead(true));

/* 存成測試案例：存的就是上面顯示的那張畫面（用影格序號指定），不是按下時的新畫面。 */
let scrCase = null;       // 剛存的案例，捲動頁可以接著加下一張
async function scrSave(next) {
  const b = $(next ? "scr-case-next" : "scr-case");
  b.disabled = true;
  try {
    scrCase = await post("/api/cases/save", { seq: scrSeq, sut_id: sutId || "", ...(next && scrCase ? { case_id: scrCase.id } : {}) });
    $("scr-saved-text").textContent = `已存成測試案例「${scrCase.name}」，共 ${scrCase.frames} 張畫面。`
      + (scrCase.not_steady ? "有畫面停住或還在變，會照這個狀態記下來。" : "")
      + "到 紀錄 › 測試案例 標正確答案。";
    $("scr-saved").classList.remove("tb-hidden");
  } catch (err) {
    fail(/^ROUTE_NOT_FOUND/.test(err.message) ? new Error("服務還是舊版，重新啟動 KVM Scope 後才能存。") : new Error(err.message.replace(/^[A-Z_]+: /, "")));
  } finally { b.disabled = false; }
}
$("scr-case").addEventListener("click", () => scrSave(false));
$("scr-case-next").addEventListener("click", () => scrSave(true));
$("scr-case-close").addEventListener("click", () => $("scr-saved").classList.add("tb-hidden"));
scrTimer = setInterval(() => { if ($("scr-auto").checked) scrRead(false); }, 1000);
setTimeout(() => scrSetView(scrView), 0);   // vidLast 在下面才宣告

async function startCapture(sutId, kind) {
  try { await post("/api/captures/start", { sut_id: sutId, kind }); toast("開始收集", "ok"); await pollState(); } catch (err) { fail(err); }
}

async function refreshConsoleTarget() {
  const d = curSut();
  if (!d || d.topology === "log_only") { conTarget = null; updateConsoleUi(); return; }
  try { conTarget = await get(`/api/console/target?sut_id=${enc(d.sut_id)}`); } catch { conTarget = null; }
  updateConsoleUi();
}
function updateConsoleUi() {
  const d = curSut();
  const input = $("con-text");
  let why = "";
  if (!d) why = "還沒有 SUT";
  else if (d.topology === "log_only") why = `${sutName(d)} 只收 log，不能送指令`;
  else if (!canOperate(d.effective_permission)) why = `${sutName(d)} 只讀，到設定改成「可操作」`;
  else if (conTarget && !conTarget.connected) why = `${sutName(d)} 還沒開始收集，連上後才能送`;
  input.disabled = !!why;
  $("con-send").disabled = !!why;
  input.placeholder = why || `Console 輸入，Enter 送出（${conOpts.hex ? "hex" : "文字"}${conOpts.newline ? "，自動加換行" : ""}）`;
}
const conMenu = tbMenu("#con-opts", [], { align: "end" });
function buildConMenu() {
  conMenu.setItems([
    { label: "用 hex 輸入", checked: conOpts.hex, onClick: () => { conOpts.hex = !conOpts.hex; buildConMenu(); updateConsoleUi(); } },
    { label: "送出時加換行（\\n）", checked: conOpts.newline, onClick: () => { conOpts.newline = !conOpts.newline; lsSet("ba.conNewline", conOpts.newline ? "1" : "0"); buildConMenu(); updateConsoleUi(); } },
  ]);
}
buildConMenu();
$("con-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const value = $("con-text").value;
  if (!sutId || !value) return;
  const body = { sut_id: sutId, newline: conOpts.newline };
  if (conOpts.hex) body.data = value.replace(/\s+/g, ""); else body.text = value;
  try {
    const res = await post("/api/console/send", body);
    $("con-text").value = "";
    toast(`已送出 ${res.bytes_sent} bytes`, "ok", 1500);
  } catch (err) {
    fail(String(err.message).includes("PERMISSION_DENIED") ? new Error("沒有權限：到 設定 › SUT 改成「可操作」") : err);
  }
});

function benchEnter() {
  benchSync(true);
  refreshConsoleTarget();
  videoEnter();
}
function benchLeave() {
  live.stop();
  videoLeave();
}

/* =====================================================================
 * 影像（UVC 擷取，手動開關：開了就一直開著，直到按「關閉」）
 * ===================================================================== */
let vidTimer = null;
let vidOpenInFlight = false;
let vidFmtRows = [];
let vidLast = null;

function vidIndex() {
  const n = parseInt($("vid-device").value, 10);
  return Number.isNaN(n) ? null : n;
}
function vidButtons(state) {
  const live = state && state !== "closed" && (state !== "lost" || (vidLast && vidLast.auto_reconnect));
  $("vid-open").classList.toggle("tb-hidden", !!live);
  $("vid-close").classList.toggle("tb-hidden", !state || state === "closed");
}
const vidReconnecting = (st) => st.state === "reconnecting" || (st.state === "lost" && !!st.auto_reconnect);
const vidSilent = (st) => st.state === "running" && !!st.last_frame_utc_ms && Date.now() - st.last_frame_utc_ms > 2000;
function vidShowStatus(st) {
  vidLast = st;
  const f = st.format || {};
  const dot = $("vid-chip-dot"), text = $("vid-chip-text");
  const chip = $("vid-chip");
  const full = [];
  if (vidSilent(st)) {
    dot.className = "tb-dot tb-dot--warn"; text.textContent = "沒有新畫面";
    full.push("擷取卡開著，但沒有送來新畫面：SUT 可能關機、睡眠或正在重開。恢復後會自動接上。");
  } else if (st.state === "running") {
    dot.className = "tb-dot tb-dot--ok";
    const p = f.height ? `${f.height}p` : "開啟中";
    text.replaceChildren(document.createTextNode(p),
      el("span", "ba-vmore", `${Math.round(f.fps || 0)} · ${st.measured_fps} fps · ${f.jpeg ? "高畫質" : f.fourcc}`));
    full.push(`${st.device_name}`, `${f.fourcc} ${f.width}×${f.height} @ ${Math.round((f.fps || 0) * 100) / 100}`, `實際 ${st.measured_fps} fps`);
    if (f.jpeg) full.push(`這台電腦壓 JPEG，品質 ${f.quality}`);
    if (st.encoder && st.encoder.encode_ms) full.push(`每張壓縮 ${st.encoder.encode_ms} ms`);
  } else if (vidReconnecting(st)) {
    dot.className = "tb-dot tb-dot--busy"; text.textContent = "重連中…";
  } else if (st.state === "lost") {
    dot.className = "tb-dot tb-dot--danger"; text.textContent = "訊號中斷";
  } else if (st.state === "closed") {
    dot.className = "tb-dot"; text.textContent = st.available === false ? "這台電腦不能用" : "未開啟";
  } else {
    dot.className = "tb-dot tb-dot--busy"; text.textContent = st.state === "closing" ? "關閉中…" : "開啟中…";
  }
  if (st.last_error) full.push(`問題：${st.last_error}`);
  if (st.available === false) full.push("這台電腦無法使用 Media Foundation");
  chip.title = full.join("\n");
  // 設定 › 擷取卡
  const kv = $("vid-kv");
  const rows = [["狀態", { running: "開啟中", closed: "關閉", lost: "訊號中斷", reconnecting: "重連中…", opening: "開啟中…", closing: "關閉中…" }[st.state] || st.state]];
  if (st.device_name) rows.push(["裝置", st.device_name]);
  if (st.state === "running") {
    rows.push(["影像格式", `${f.fourcc} · ${f.width}×${f.height} · ${Math.round((f.fps || 0) * 100) / 100} fps`]);
    rows.push(["實際更新率", `${st.measured_fps} fps · 已收 ${st.frames} 張`]);
    if (f.jpeg) rows.push(["壓縮", `這台電腦壓 JPEG，品質 ${f.quality}`]);
  }
  if (st.last_error) rows.push(["最近的問題", st.last_error]);
  if (st.available === false) rows.push(["說明", "這台電腦無法使用 Media Foundation，看不到擷取畫面"]);
  kv.replaceChildren(...rows.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
}

async function vidLoadDevices() {
  const sel = $("vid-device");
  const keep = sel.value;
  try {
    const devices = await get("/api/video/devices");
    if (!devices.length) {
      const none = el("option", "", "（找不到擷取卡）");
      none.value = "";
      sel.replaceChildren(none);
      vidButtons("closed");
      return;
    }
    sel.replaceChildren(...devices.map((d) => {
      const opt = el("option", "", `${d.name}${d.is_open ? "（開啟中）" : ""}`);
      opt.value = String(d.index);
      return opt;
    }));
    const st = await get("/api/video/status");
    if (st.state !== "closed") sel.value = String(st.device_index);
    else if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
    vidButtons(st.state);
    vidShowStatus(st);
  } catch (err) {
    const none = el("option", "", "（讀不到擷取卡）");
    none.value = "";
    sel.replaceChildren(none);
    vidShowStatus({ state: "closed", available: false, last_error: err.message });
  }
}
function vidFpsKey(fps) { return String(Math.round(fps * 100) / 100); }

// refresh=false：只讀服務記下的格式（不碰裝置）；refresh=true 只在按「重新讀取」時用。
async function vidLoadFormats(refresh) {
  const rows = $("vid-format-rows");
  const keepCc = $("vid-fourcc").value, keepRes = $("vid-res").value, keepFps = $("vid-fps").value;
  const idx = vidIndex();
  vidFmtRows = [];
  const out = [];
  if (idx != null) {
    try { vidFmtRows = await get(`/api/video/formats?index=${idx}${refresh === true ? "&refresh=1" : ""}`); }
    catch (err) { const td = el("td", "tb-muted", err.message); td.colSpan = 5; const tr = el("tr"); tr.append(td); out.push(tr); }
  }
  for (const t of vidFmtRows) {
    const tr = el("tr");
    tr.append(el("td", "", "#" + t.index), el("td", "", t.fourcc), el("td", "", `${t.width}×${t.height}`),
              el("td", "", vidFpsKey(t.fps)), el("td", "tb-muted", t.chosen ? "使用中" : ""));
    out.push(tr);
  }
  if (!out.length) { const td = el("td", "tb-muted", "還沒讀過格式：開一次畫面，或在影像設定按重新讀取。"); td.colSpan = 5; const tr = el("tr"); tr.append(td); out.push(tr); }
  rows.replaceChildren(...out);
  const chosen = vidFmtRows.find((t) => t.chosen);
  vidFillFourccs(chosen ? chosen.fourcc : keepCc);
  vidFillRes(chosen ? `${chosen.width}x${chosen.height}` : keepRes);
  vidFillFps(chosen ? vidFpsKey(chosen.fps) : keepFps);
}
function vidFillFourccs(keep) {
  const sel = $("vid-fourcc");
  const ccs = [...new Set(vidFmtRows.map((t) => t.fourcc))].sort((a, b) =>
    (a === "MJPG" ? -1 : 0) - (b === "MJPG" ? -1 : 0) || a.localeCompare(b));
  const opts = ccs.map((cc) => {
    const o = el("option", "", cc === "MJPG" ? "MJPG（建議）" : cc === "NV12" ? "NV12（高畫質：這台電腦壓 JPEG）" : cc + "（無法預覽）");
    o.value = cc; return o;
  });
  if (!opts.length) { const o = el("option", "", "自動"); o.value = ""; opts.push(o); }
  sel.replaceChildren(...opts);
  if (ccs.includes(keep)) sel.value = keep;
  vidShowQuality();
}
$("vid-quality").value = lsGet("ba.vidQuality") || "92";
function vidShowQuality() { $("vid-quality-field").hidden = $("vid-fourcc").value !== "NV12"; }
$("vid-quality").addEventListener("change", () => lsSet("ba.vidQuality", $("vid-quality").value));
function vidFillRes(keep) {
  const sel = $("vid-res");
  const cc = $("vid-fourcc").value;
  const sizes = [...new Set(vidFmtRows.filter((t) => !cc || t.fourcc === cc).map((t) => `${t.width}x${t.height}`))]
    .sort((a, b) => { const [aw, ah] = a.split("x").map(Number); const [bw, bh] = b.split("x").map(Number); return bw * bh - aw * ah; });
  const auto = el("option", "", "自動（1080p 以下最好的）"); auto.value = "";
  sel.replaceChildren(auto, ...sizes.map((s) => { const o = el("option", "", s.replace("x", "×")); o.value = s; return o; }));
  if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
}
function vidFillFps(keep) {
  const sel = $("vid-fps");
  const cc = $("vid-fourcc").value, res = $("vid-res").value;
  const [w, h] = (res || "").split("x").map(Number);
  const list = [...new Set(vidFmtRows.filter((t) => (!cc || t.fourcc === cc) && (!res || (t.width === w && t.height === h)))
    .map((t) => vidFpsKey(t.fps)))].sort((a, b) => b - a);
  const auto = el("option", "", "自動"); auto.value = "";
  sel.replaceChildren(auto, ...list.map((f) => { const o = el("option", "", f); o.value = f; return o; }));
  if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
}
function vidFormatBody() {
  const body = {};
  const idx = vidIndex();
  if (idx != null) body.index = idx;
  const cc = $("vid-fourcc").value, res = $("vid-res").value, fps = $("vid-fps").value;
  if (cc) body.fourcc = cc;
  if (cc === "NV12") body.quality = parseInt($("vid-quality").value, 10) || 92;
  if (res) { const [w, h] = res.split("x").map(Number); body.width = w; body.height = h; }
  if (fps) body.fps = parseFloat(fps);
  return body;
}
$("vid-fourcc").addEventListener("change", () => { vidShowQuality(); vidFillRes(); vidFillFps(); });
$("vid-res").addEventListener("change", () => vidFillFps());
$("vid-device").addEventListener("change", () => vidLoadFormats(false));
$("vid-refresh").addEventListener("click", () => { vidLoadDevices().then(() => vidLoadFormats(true)); });

// 影像設定對話框：取消時還原；套用時畫面開著就關掉重開一次（擷取中改格式不會自己重開）
const VID_FIELDS = ["vid-device", "vid-fourcc", "vid-res", "vid-fps", "vid-quality"];
let vidSnap = null;
const vidDlg = tbDialog("#dlg-video", {
  onAccept: () => {
    vidSnap = null;
    if (vidLast && (vidLast.state === "running" || vidLast.state === "opening")) vidTryOpen(true, "套用新格式…");
    else toast("下次開啟畫面時會用這個格式");
    return true;
  },
  beforeClose: (reason) => {
    if (reason !== "accept" && vidSnap) {
      const s = vidSnap; vidSnap = null;
      $("vid-device").value = s[0]; $("vid-fourcc").value = s[1]; vidShowQuality(); vidFillRes(s[2]); vidFillFps(s[3]); $("vid-quality").value = s[4];
    }
    return true;
  },
});
async function openVideoDialog() {
  await vidLoadDevices();
  await vidLoadFormats(false);
  vidSnap = VID_FIELDS.map((id) => $(id).value);
  vidDlg.open();
}
$("vid-settings").addEventListener("click", openVideoDialog);
$("vid-settings-2").addEventListener("click", openVideoDialog);

/* =====================================================================
 * 即時預覽播放器：自己讀 multipart 串流，一律只畫最新一張。
 * <img src="/api/video/stream"> 由瀏覽器排隊：它一張一張解、一張一張畫，
 * 只要有一瞬間畫得比送來的慢，那個差就留在那裡了，越看越久（用過 1～3 秒）。
 * 這裡讓新影格蓋掉還沒畫的舊影格：寧可掉格，也不排隊，延遲就不會累積。
 * 每張影格帶著 X-Captured-Utc-Ms（daemon 收到擷取卡的時刻），所以畫面旁邊
 * 能直接報「延遲幾 ms」，不用靠感覺。
 * ===================================================================== */
var vidPlayer = null;
var vidRetryAt = 0;
var vidImgStream = false;
const VID_BOUNDARY = "--vbframe";

function vidStreamFps() {
  const v = parseInt($("vid-rate").value, 10);
  return Number.isNaN(v) ? "" : v;
}
$("vid-rate").value = lsGet("ba.vidStreamFps") ?? "60";
$("vid-rate").addEventListener("change", () => {
  lsSet("ba.vidStreamFps", $("vid-rate").value);
  if (vidPlayer) { vidPlayerStop(); vidTick(); }    // 下一張畫面就換新速率
});

function vidCanStream() {
  return !!window.fetch && !!window.ReadableStream && !!window.createImageBitmap;
}
function vidShowSurface(which) {
  $("vid-canvas").classList.toggle("tb-hidden", which !== "canvas");
  $("vid-img").classList.toggle("tb-hidden", which !== "img");
  vidApplyView();
}

function vidPlayerStop() {
  if (!vidPlayer) return;
  const p = vidPlayer;
  vidPlayer = null;
  p.stopped = true;
  try { p.abort.abort(); } catch (err) { /* 已經結束了 */ }
  if (vidImgStream) { $("vid-img").removeAttribute("src"); vidImgStream = false; }
}
function vidPlayerDied(reason) {
  if (!vidPlayer) return;
  vidPlayerStop();
  vidRetryAt = Date.now() + 1500;                   // 別在 vidTick 每秒的迴圈裡空轉重連
  $("vid-img").removeAttribute("src"); vidImgStream = false;
  vidShowSurface("none");
  $("vid-empty").classList.remove("tb-hidden");
  $("vid-empty-title").textContent = "串流中斷";
  $("vid-empty-hint").textContent = "還在擷取的話會自動接回。" + (reason ? `（${reason}）` : "");
}

function vidOffer(p, head, body) {
  const m = /X-Captured-Utc-Ms:\s*(\d+)/.exec(head);
  const s = /X-Frame-Seq:\s*(\d+)/.exec(head);
  p.latest = { bytes: body, sent: m ? Number(m[1]) : null, seq: s ? Number(s[1]) : 0 };
  if (stutterRec && stutterRec.received.length < 20000) stutterRec.received.push([p.latest.seq, stutterNow()]);
}

/* 一張影格＝ boundary + 標頭 + 本體，本體長度寫在標頭裡，所以收齊 Content-Length
   個位元組就是一張完整的圖：不必等下一張的 boundary（那會白等一張的時間），也不去
   影格內容裡找 boundary（JPEG 是任意位元組，內容撞上 boundary 字樣時只能靠長度判）。
   真的對不上協定才退回掃描找回同步。latin1 讓字元與位元組一一對應，字串索引可直接
   當位元組偏移用；標頭只在前面一小段視窗內解，不會每來一個 chunk 就整包重解。 */
const VID_HEAD_MAX = 1024;      // 標頭區 1 KB 還收不到 \r\n\r\n 就是協定不對

function vidPump(p, latin) {
  for (;;) {
    if (!p.part) {
      if (p.buf.length < VID_BOUNDARY.length) return;
      if (p.buf[0] === 13 && p.buf[1] === 10) { p.buf = p.buf.subarray(2); continue; }  // 上一張後面的 \r\n
      if (latin.decode(p.buf.subarray(0, VID_BOUNDARY.length)) !== VID_BOUNDARY) { vidResync(p, latin); return; }
      const win = latin.decode(p.buf.subarray(0, Math.min(p.buf.length, VID_HEAD_MAX)));
      const sep = win.indexOf("\r\n\r\n");
      if (sep < 0) {
        if (p.buf.length >= VID_HEAD_MAX) { vidResync(p, latin); return; }
        return;                                                    // 標頭還沒收齊
      }
      const head = win.slice(VID_BOUNDARY.length, sep);
      const len = /Content-Length:\s*(\d+)/i.exec(head);
      if (!len) { vidResync(p, latin); return; }
      p.part = { head: head, len: Number(len[1]), from: sep + 4 };
    }
    const need = p.part.from + p.part.len;
    if (p.buf.length < need) return;                               // 本體還沒收齊
    const part = p.part;
    p.part = null;
    vidOffer(p, part.head, p.buf.subarray(part.from, need));
    p.buf = p.buf.subarray(need);                                  // 後面那 \r\n 下一輪跳過
  }
}

/* 協定對不上（被中途改寫的代理、斷線殘渣）：丟掉手上這團，從下一個 boundary 重新接。
   寧可掉幾張，也不要從此黑在那裡。 */
function vidResync(p, latin) {
  const at = latin.decode(p.buf).indexOf(VID_BOUNDARY, 1);
  p.part = null;
  p.resyncs = (p.resyncs || 0) + 1;
  p.badRun = (p.badRun || 0) + 1;
  p.buf = at < 0 ? new Uint8Array(0) : p.buf.subarray(at);
}

function vidReader(p) {
  const latin = new TextDecoder("latin1");
  const url = "/api/video/stream" + (vidStreamFps() ? "?fps=" + vidStreamFps() : "");
  const step = (value) => {
    if (p.stopped) return;
    if (value && value.length) {
      const merged = new Uint8Array(p.buf.length + value.length);
      merged.set(p.buf); merged.set(value, p.buf.length);
      p.buf = merged;
      vidPump(p, latin);
    }
  };
  fetch(url, { signal: p.abort.signal }).then((res) => {
    if (!res.ok || !res.body) throw new Error("HTTP " + res.status);
    const reader = res.body.getReader();
    const loop = () => reader.read().then((got) => {
      if (p.stopped) return;
      if (got.done) { vidPlayerDied("connection closed"); return; }
      step(got.value);
      return loop();
    });
    return loop();
  }).catch((err) => {
    if (!p.stopped) vidPlayerDied(err && err.message ? err.message : err);
  });
}

function vidPainter(p) {
  const canvas = $("vid-canvas");
  const ctx = canvas.getContext("2d");
  const frame = () => {
    if (p.stopped || vidPlayer !== p) return;
    // 一直要靠丟棄資料找回同步＝這條串流的格式不對（例如代理改寫了 boundary）：
    // 重連有機會換掉那條路，比一直黑著好。靜止畫面不會走到這裡（那是沒資料，不是格式錯）。
    if (p.badRun >= 30) { vidPlayerDied("影格格式讀不通"); return; }
    const shot = p.latest;
    if (!shot) { setTimeout(frame, 6); return; }
    p.latest = null;                                // 中間積下來的舊影格就此丟掉
    const decodeAt = performance.now();
    createImageBitmap(new Blob([shot.bytes], { type: "image/jpeg" })).then((bmp) => {
      if (p.stopped || vidPlayer !== p) { bmp.close(); return; }
      if (bmp.width !== canvas.width || bmp.height !== canvas.height) {
        canvas.width = bmp.width; canvas.height = bmp.height; vidApplyView();
      }
      ctx.drawImage(bmp, 0, 0);
      bmp.close();
      if (stutterRec && stutterRec.drawn.length < 20000)
        stutterRec.drawn.push([shot.seq, stutterNow(), Math.round(performance.now() - decodeAt)]);
      p.drawn++;
      p.badRun = 0;                                 // 畫得出來，之前的小錯不算
      p.sentMs = shot.sent;
      p.ageMs = shot.sent ? Date.now() - shot.sent : null;
      frame();
    }).catch(() => frame());                        // 解不了的影格丟掉，不要停
  };
  frame();
}

function vidPlayerStart() {
  if (vidPlayer) return true;
  if (!vidCanStream()) return false;
  const p = { abort: new AbortController(), stopped: false, buf: new Uint8Array(0), part: null,
              latest: null, drawn: 0, badRun: 0, resyncs: 0, ageMs: null, sentMs: null,
              seenDrawn: 0, stuck: 0,
              statDrawn: 0, statAt: performance.now() };
  vidPlayer = p;
  if (vidImgStream) { $("vid-img").removeAttribute("src"); vidImgStream = false; }
  $("vid-empty").classList.add("tb-hidden");
  vidShowSurface("canvas");
  vidReader(p);
  vidPainter(p);
  return true;
}

/* 擷取端一直有新畫面，這一頁卻沒跟上（沒畫新的，或畫的是積在連線裡的舊畫面）：
   換一條新連線，從最新一張開始。頁面被凍結、電腦剛喚醒、解碼卡住都會走到這裡。
   畫布留著最後一張，重接時不會閃黑。 */
const VID_STUCK_TICKS = 3, VID_LATE_MS = 1500;
function vidRestartPlayer() {
  if (!vidPlayer) return;
  vidPlayerStop();
  vidPlayerStart();
}
function vidCheckStuck(st) {
  const p = vidPlayer;
  if (!p) return;
  const moved = p.drawn !== p.seenDrawn;
  p.seenDrawn = p.drawn;
  if (document.hidden || vidSilent(st)) { p.stuck = 0; return; }
  p.stuck = !moved || (p.ageMs !== null && p.ageMs > VID_LATE_MS) ? p.stuck + 1 : 0;
  if (p.stuck >= VID_STUCK_TICKS) vidRestartPlayer();
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) vidRestartPlayer(); });

/* 延遲報成數字：這是「影格到瀏覽器」加「瀏覽器自己畫出來」的時間，
   擷取卡本身從 HDMI 進到 USB 出的延遲不在裡面（那一段量不到）。 */
function vidShowDelay() {
  const chip = $("vid-delay");
  if (!vidPlayer) { chip.classList.add("tb-hidden"); kvmShowDelay(""); return; }
  const now = performance.now();
  const p = vidPlayer, span = now - p.statAt;
  const fps = span > 0 ? Math.round((p.drawn - p.statDrawn) * 10000 / span) / 10 : null;
  p.statDrawn = p.drawn; p.statAt = now;
  const age = p.ageMs === null ? "—" : Math.round(p.ageMs);
  // 這一秒一張都沒畫：「延遲」是上一張當時的數字，不能拿來當現況，改報畫面停了多久。
  const stopped = !fps && p.sentMs ? `畫面停在 ${Math.max(1, Math.round((Date.now() - p.sentMs) / 1000))} 秒前` : "";
  $("vid-delay-text").textContent = stopped || `延遲 ${age} ms · 顯示 ${fps === null ? "—" : fps.toFixed(1)} fps`;
  kvmShowDelay(stopped || `${fps === null ? "—" : Math.round(fps)} fps · ${age} ms`);
  chip.classList.remove("tb-hidden");
}

async function vidTick() {
  let st;
  try { st = await get("/api/video/status"); }
  catch (err) { vidShowStatus({ state: "closed", last_error: err.message }); return; }
  vidShowStatus(st);
  vidButtons(st.state);
  recShow(st.record, st.state);
  listenShow(st.audio, st.state);
  kvmShowBars();
  if (curPage !== "bench") return;
  kvmRefresh();
  const img = $("vid-img");
  const showEmpty = (title, hint) => {
    vidPlayerStop();
    img.removeAttribute("src"); vidImgStream = false;
    vidShowSurface("none"); $("vid-empty").classList.remove("tb-hidden");
    $("vid-empty-title").textContent = title; $("vid-empty-hint").textContent = hint;
  };
  if (st.state !== "running") {
    if (st.available === false) showEmpty("看不到擷取畫面", "這台電腦無法使用 Media Foundation。");
    else if (st.state === "closed") showEmpty("畫面未開啟", st.last_stop ? `${st.last_stop.reason}。確認後按「開啟畫面」。` : "按「開啟畫面」開始擷取；開了會一直開著，直到按「關閉」。");
    else if (vidReconnecting(st)) showEmpty("畫面中斷，自動重連中…", `${st.last_error || ""} 接回訊號源或擷取卡後會自己恢復；不想等就按「關閉」。`);
    else if (st.state === "lost") showEmpty("訊號中斷", `${st.last_error || ""} 接回訊號源或擷取卡後，按「開啟畫面」。`);
    else if (st.state === "closing") showEmpty("關閉中…", "");
    else showEmpty("等待畫面…", "已開啟，等第一張畫面（HDMI 可能沒有訊號源）。");
    return;
  }
  if (st.format && st.format.fourcc && st.format.fourcc !== "MJPG" && !st.format.jpeg) {
    showEmpty(`${st.format.fourcc} 無法預覽`, "這是未壓縮格式，瀏覽器顯示不了。到影像設定改選 MJPG 或 NV12（高畫質）。");
    return;
  }
  $("vid-empty").classList.add("tb-hidden");
  if ($("vid-live").checked) {
    if (Date.now() < vidRetryAt) { vidShowDelay(); return; }     // 剛斷線：等一秒再接，別空轉
    // 不支援串流讀取的瀏覽器才退回 <img>（那種寫法會排隊，延遲會累積）
    if (!vidPlayerStart()) {
      vidShowSurface("img");
      if (!vidImgStream) { img.src = "/api/video/stream"; vidImgStream = true; }
    }
    vidCheckStuck(st);
  } else {
    vidPlayerStop();
    vidShowSurface("img");
    img.src = `/api/video/frame?ts=${Date.now()}`;
    vidImgStream = false;
  }
  vidShowDelay();
}

async function vidTryOpen(retry, label) {
  if (vidOpenInFlight) return;
  vidOpenInFlight = true;
  const body = vidFormatBody();
  const t = tbToast(label || "開啟中…", { kind: "load", ttl: 0 });
  try {
    if (retry) { try { await post("/api/video/close", {}); } catch { /* 清不掉也要試開啟 */ } }
    const st = await post("/api/video/open", body);
    lsSet("ba.vidEverOpened", "1");
    vidShowStatus(st);
    vidButtons(st.state);
    vidLoadFormats();
    vidTick();
    t.update("畫面已開啟，會一直開著直到按「關閉」", { kind: "ok", ttl: 2500 });
  } catch (err) {
    t.update(`開不起來：${err.message}`, { kind: "danger", ttl: 6000 });
  } finally {
    vidOpenInFlight = false;
  }
}
$("vid-img").addEventListener("error", () => {
  const was = vidImgStream;
  vidImgStream = false;
  if (curPage !== "bench") return;
  vidShowSurface("none");
  $("vid-empty").classList.remove("tb-hidden");
  $("vid-empty-title").textContent = was ? "串流中斷" : "還沒有畫面";
  $("vid-empty-hint").textContent = was ? "還在擷取的話會自動接回。" : "HDMI 沒有訊號源時，MJPG 可能不會送出畫面。";
});
function videoEnter() {
  kvmRefresh();
  vidLoadDevices().then(() => vidLoadFormats(false));
  vidTick();
  if (!vidTimer) vidTimer = setInterval(vidTick, 1000);
}
function videoLeave() {
  if (kvmActive) kvmStop("leave_page");
  if (vidTimer) { clearInterval(vidTimer); vidTimer = null; }
  $("vid-img").removeAttribute("src");   // 不然離開後服務還在對看不到的畫面推影格
  vidPlayerStop();
  vidImgStream = false;
  vidShowDelay();
}
$("vid-open").addEventListener("click", async () => {
  let st = null;
  try { st = await get("/api/video/status"); } catch { /* 交給 open 回報 */ }
  vidTryOpen(!!st && st.state === "lost", "開啟中…");
});
$("vid-close").addEventListener("click", async () => {
  try {
    const r = await post("/api/video/close", {});
    if (r.state === "abandoned") toast(r.hint || "驅動卡住了：接回訊號源或重插擷取卡後再開。", "warn", 8000);
    await vidLoadDevices();
    vidTick();
  } catch (err) { fail(err); }
});
/* 操作中的截圖：複製成圖片，可以直接貼上；瀏覽器不讓複製時改存成檔案。 */
async function shotPng() {
  const res = await fetch(`/api/video/frame?ts=${Date.now()}`, { headers: { "X-Toolbox-Request": "1" } });
  if (!res.ok) throw new Error("抓不到畫面");
  const pic = await createImageBitmap(await res.blob());
  const c = document.createElement("canvas"); c.width = pic.width; c.height = pic.height;
  c.getContext("2d").drawImage(pic, 0, 0);
  return new Promise((ok, no) => c.toBlob((b) => (b ? ok(b) : no(new Error("轉不成圖片"))), "image/png"));
}
for (const btn of document.querySelectorAll("[data-shot]")) btn.addEventListener("click", async () => {
  const label = btn.querySelector("span"), png = shotPng();
  png.catch(() => {});
  label.textContent = "複製中…"; btn.disabled = true;
  let done = "已複製";
  try {
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    toast("已複製截圖，可以直接貼上", "ok", 5000, { label: "存成檔案", onClick: vidSaveFile });
  } catch {
    try { await png; } catch (err) { fail(err); done = ""; }      // 沒有畫面可以存
    if (done) { vidSaveFile(); done = "已存檔"; toast("這裡不能直接複製圖片，已改存成檔案", "ok", 5000); }
  }
  btn.disabled = false;
  label.textContent = done || "截圖";                                    // 結果也寫在按鈕上，不用找通知
  setTimeout(() => { label.textContent = "截圖"; }, 1500);
});
$("vid-save").addEventListener("click", vidSaveFile);
function vidSaveFile() {
  const a = document.createElement("a");
  a.href = `/api/video/frame?ts=${Date.now()}`;
  a.download = `${sutId || "frame"}_${fmtLogTime(Date.now()).replace(/[:.]/g, "")}.jpg`;
  a.click();
}
function toggleFullscreen() {
  if (document.fullscreenElement) { document.exitFullscreen(); return; }
  $("vid-box").requestFullscreen().catch(() => toast("瀏覽器不讓這頁全螢幕", "warn"));
}
for (const id of ["vid-fs", "kvm-fs", "fs-exit"]) $(id).addEventListener("click", toggleFullscreen);
$("vid-live").addEventListener("change", () => {
  vidPlayerStop();
  $("vid-img").removeAttribute("src");
  vidImgStream = false; vidRetryAt = 0;
  vidTick();
});

// 顯示大小（記住）：fit＝縮小放進框內、不放大；1to1＝扣掉 Windows 縮放後一個影像像素對一個螢幕像素。
// 全螢幕另外記：fill＝放大或縮小到貼齊螢幕（比例不變）；1to1 最清楚，但螢幕比畫面大時四邊會有黑邊。
function setView(v) {
  lsSet("ba.vidView", v);
  document.querySelectorAll("#bench-bar [data-view]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === v ? "true" : "false"));
  vidApplyView();
}
document.querySelectorAll("#bench-bar [data-view]").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
const vidView = () => (lsGet("ba.vidView") === "1to1" ? "1to1" : "fit");
function vidNaturalSize(node) {
  return node.tagName === "CANVAS" ? [node.width, node.height] : [node.naturalWidth, node.naturalHeight];
}
function vidApplyView() {
  const box = $("vid-box");
  const full = document.fullscreenElement === box, fill = full && lsGet("ba.vidFsView") !== "1to1";
  const oneToOne = full ? !fill : vidView() === "1to1";
  box.classList.toggle("is-1to1", oneToOne);
  document.querySelectorAll("#fs-bar [data-fs-view]").forEach((b) => b.setAttribute("aria-pressed", (b.dataset.fsView === "fill") === fill ? "true" : "false"));
  for (const node of [$("vid-img"), $("vid-canvas")]) {
    const [nw, nh] = vidNaturalSize(node);
    node.style.width = !nw ? "" : fill ? `${Math.floor(nw * Math.min(window.innerWidth / nw, window.innerHeight / nh))}px`
      : oneToOne ? `${nw / (window.devicePixelRatio || 1)}px` : "";
  }
}
document.querySelectorAll("#fs-bar [data-fs-view]").forEach((b) => b.addEventListener("click", () => { lsSet("ba.vidFsView", b.dataset.fsView); vidApplyView(); }));
window.addEventListener("resize", vidApplyView);
document.addEventListener("fullscreenchange", vidApplyView);
$("vid-img").addEventListener("load", vidApplyView);
setView(vidView());

/* =====================================================================
 * Web KVM：開始操作後，畫面上的滑鼠（0..4095）與整頁鍵盤（KeyboardEvent.code）送到目前 SUT。
 * 一次只有一個請求在路上；滑鼠移動只留最新一筆；失焦／切分頁／離開一律全部放開；
 * 按住任何鍵時每秒送心跳，服務超過 3 秒沒收到就自動放開。
 * ===================================================================== */
var kvmActive = false;
var kvmKeysOnly = false;   // 只用畫面上的按鍵按鈕：不接管這台電腦的鍵盤和滑鼠
const kvmGrab = () => kvmActive && !kvmKeysOnly;
var kvmQueue = [];
var kvmSending = false;
var kvmHeld = new Set();
var kvmButtons = 0;
var kvmHbTimer = null;
var kvmRcptTimer = null;
var kvmRcptSeq = 0;
var kvmRcptRows = [];
var kvmLocked = false;
var kvmAway = false;   // 鍵鼠模組暫時不在：輸入直接丟掉，不排隊補送
var kvmErr = "";       // 上一次操作為什麼結束
var kvmSynthMods = new Set();
var kvmTapped = new Set();       // 用連按送出的實體鍵，放開時不用再送一次放開
var KVM_SKIP_CODES = new Set(["", "Unidentified", "Fn", "FnLock"]);

/* ---------- 設定 › 模組狀態：OCR 套件與 USB 轉串口驅動 ---------- */
const MB = (n) => Math.round(n / 1e6) + " MB";
const OCR_STEPS = [["check", "檢查磁碟空間"], ["download", "下載"], ["copy", "讀取 ZIP"], ["verify", "驗證檔案"], ["extract", "解壓縮"], ["test", "讀一張測試圖"]];
var ocrState = null, ocrTimer = 0, ocrUpload = null, ocrFromFile = false;
async function sendZip(path, file, signal) {
  const res = await fetch(path, { method: "POST", body: file, signal, headers: { "X-Toolbox-Request": "1", "Content-Type": "application/zip" } });
  const out = await res.json().catch(() => null);
  if (!res.ok || !out || out.ok === false) throw new Error((out && out.error && out.error.message) || "檔案傳送失敗");
  return out.result;
}
async function ocrRefresh() {
  clearTimeout(ocrTimer);
  const wasRunning = ocrState && ocrState.job.state === "running";
  try { ocrState = await get("/api/ocr/status"); }
  catch { ocrState = null; }
  ocrShow();
  if (!ocrState) return;
  if (ocrState.job.state === "running") ocrTimer = setTimeout(ocrRefresh, 500);
  // 引擎還沒載入：頁面開著時自己更新，載入後才會顯示「正在用顯示卡」。
  else if (ocrState.accel && ocrState.accel.wanted !== "cpu" && !ocrState.accel.used && $("acc-row").offsetParent) ocrTimer = setTimeout(ocrRefresh, 3000);
  else if (wasRunning && ocrState.job.state === "done") { ocrDlg.close(); toast("OCR 裝好了，可以用「畫面轉文字」", "ok", 4000); ocrAskLegacy(); }
  else if (wasRunning && ocrState.job.state === "failed" && !ocrDlg.el.open) toast("OCR 沒有裝好：" + ocrState.job.error, "danger", 8000);
}
async function ocrAskLegacy() {
  if (!ocrState.legacy_left) return;
  const ok = await tbConfirm({ title: "刪除舊的 OCR？", message: "新套件已經可以使用。舊的安裝約佔 320 MB，不會再用到。", accept: "刪除" });
  if (!ok) return;
  try { await post("/api/ocr/remove", { legacy_only: true }); toast("已刪除舊的 OCR", "ok"); } catch (err) { fail(err); }
  ocrRefresh();
}
function accShow() {
  const s = ocrState, row = $("acc-row");
  row.hidden = !s || !s.accel || !s.installed;
  if (row.hidden) return;
  const a = s.accel, mode = $("acc-mode");
  if (document.activeElement !== mode) mode.value = a.wanted;
  $("acc-sub").textContent = a.gpu_package === false
    ? (s.state === "ready" ? "這個 OCR 套件沒有顯示卡版的引擎，只能用 CPU"
      : `${a.wanted === "gpu" ? "目前先用 CPU。" : ""}要用顯示卡，請先按上面「畫面文字辨識（OCR）」的「更新…」，裝 ${s.package.version} 版`)
    : a.note ? a.note
    : a.used === "gpu" ? "正在用顯示卡，大約比 CPU 快 3 倍"
    : a.wanted !== "cpu" ? "已設定用顯示卡（重開後也一樣），下次讀畫面時載入"
    : "用 CPU 讀。有獨立顯示卡的話改成「顯示卡」通常快 2～3 倍";
}
$("acc-mode").addEventListener("change", async () => {
  try { await post("/api/ocr/accel", { mode: $("acc-mode").value }); toast("下次讀畫面時生效", "ok"); }
  catch (err) { fail(err); }
  ocrRefresh();
});
function ocrShow() {
  accShow();
  const s = ocrState, badge = $("mod-ocr"), sub = $("mod-ocr-sub"), open = $("ocr-open"), more = $("ocr-more");
  if (!s) {
    badge.textContent = "讀不到"; badge.className = "tb-badge tb-badge--warn";
    sub.textContent = "背景服務沒有回應，或還是舊版：從 Hub 重開 KVM Scope"; open.hidden = more.hidden = true;
    return;
  }
  const { job, installed: now, package: pkg } = s, running = job.state === "running";
  const sizes = `下載 ${MB(pkg.size)}，安裝後約 ${MB(pkg.unpacked)}`;
  const [text, kind, about, button] = {
    none: ["未安裝", "warn", `選用元件：${sizes}`, "安裝…"],
    legacy: ["已安裝", "ok", "舊的安裝方式，仍可使用；換成新套件後不再需要電腦上的 Python", "更新…"],
    outdated: ["需要更新", "warn", `目前 ${now && now.version}，這一版需要 ${pkg.version}`, "更新…"],
    update: ["可更新", "ok", `目前 ${now && now.version}，仍可使用；建議版本 ${pkg.version}`, "更新…"],
    ready: ["已安裝", "ok", now && `套件 ${now.version} · ${now.engine} · ${MB(now.bytes)}`, ""],
  }[s.state];
  const step = (OCR_STEPS.find((n) => n[0] === job.step) || ["", "準備中"])[1];
  badge.textContent = running ? "安裝中" : text;
  badge.className = "tb-badge tb-badge--" + (running ? "running" : kind);
  sub.textContent = running ? step + (job.total ? `：${MB(job.done)} / ${MB(job.total)}` : "…")
    : job.state === "failed" ? `上次沒有裝好：${job.error}` : about;
  open.hidden = !running && !button;
  open.textContent = running ? "看進度" : button;
  open.classList.toggle("tb-btn--primary", !running && kind === "warn");
  more.hidden = running || !now;

  $("ocr-pick").hidden = running; $("ocr-run").hidden = !running;
  $("ocr-go").hidden = running; $("ocr-cancel").hidden = !running;
  $("ocr-close").textContent = running ? "在背景執行" : "取消";
  $("ocr-online-sub").textContent = `從 GitHub 下載 OCR 套件 ${pkg.version}（${MB(pkg.size)}，安裝後約 ${MB(pkg.unpacked)}）`;
  $("ocr-file-sub").textContent = `選已經下載好的 ${pkg.file}`;
  $("ocr-err").hidden = running || job.state !== "failed";
  $("ocr-err").textContent = job.error || "";
  if (!running) return;
  if (job.step === "copy") ocrFromFile = true;
  if (job.step === "download") ocrFromFile = false;
  const steps = OCR_STEPS.filter((n) => n[0] !== (ocrFromFile ? "download" : "copy"));
  if (ocrFromFile) steps.sort((a, b) => (b[0] === "copy") - (a[0] === "copy"));
  const at = steps.findIndex((n) => n[0] === job.step);
  $("ocr-steps").innerHTML = steps.map((n, i) => `<li class="${i < at ? "is-done" : i === at ? "is-now" : ""}"><span>${n[1]}</span>`
    + `<span class="tb-muted">${i === at && job.total ? `${MB(job.done)} / ${MB(job.total)}` : ""}</span></li>`).join("");
  $("ocr-bar").classList.toggle("tb-progress--indeterminate", !job.total);
  $("ocr-bar").firstElementChild.style.width = job.total ? (100 * job.done / job.total) + "%" : "";
}
// 真的開始裝之前，先列出會換掉什麼。
function ocrConfirm(source) {
  const { installed: now, package: pkg, state } = ocrState;
  const from = !now ? "還沒安裝" : state === "legacy" ? "舊的安裝方式（沒有版本號）" : now.version;
  const rows = [["目前", from], ["裝完", pkg.version + (now && now.version === pkg.version ? "（重新安裝同一版）" : "")],
    ...(pkg.notes ? [["這版的改變", pkg.notes]] : []), ["來源", source],
    ["空間", `安裝後約 ${MB(pkg.unpacked)}`],
    ["安裝期間", now ? "新的測試通過才會換過去；失敗或取消時，目前的照常使用" : "失敗或取消時不會留下東西"]];
  return tbConfirm({ title: now ? "更新 OCR 套件？" : "安裝 OCR 套件？", accept: now ? "更新" : "安裝", size: "md",
    html: `<dl class="tb-kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` });
}
const ocrDlg = tbDialog("#dlg-ocr", { onAccept: () => {
  if (document.querySelector("[name=ocr-src]:checked").value === "file") { $("ocr-file").value = ""; $("ocr-file").click(); }
  else ocrOnline();
  return false;
} });
async function ocrOnline() {
  if (!ocrState || !await ocrConfirm(`從 GitHub 下載 ${ocrState.package.file}（${MB(ocrState.package.size)}）`)) return;
  ocrFromFile = false; $("ocr-go").disabled = true;
  post("/api/ocr/install").catch(fail).finally(() => { $("ocr-go").disabled = false; ocrRefresh(); });
}
async function ocrOpen() { await ocrRefresh(); if (ocrState) ocrDlg.open(); else toast("背景服務還是舊版：從 Hub 重開 KVM Scope 後再試", "warn", 6000); }
$("ocr-open").addEventListener("click", ocrOpen);
$("ocr-file").addEventListener("change", async () => {
  const file = $("ocr-file").files[0], pkg = ocrState && ocrState.package;
  if (!file || !pkg) return;
  if (file.size !== pkg.size) {          // 不必先傳一百多 MB 才知道選錯
    $("ocr-err").textContent = `這不是這一版需要的檔案，或檔案不完整。請選 ${pkg.file}。`; $("ocr-err").hidden = false;
    return;
  }
  $("ocr-err").hidden = true;
  if (!await ocrConfirm(`${file.name}（${MB(file.size)}）`)) return;
  ocrFromFile = true; ocrUpload = new AbortController(); $("ocr-go").disabled = true;
  setTimeout(ocrRefresh, 150);
  try { await sendZip("/api/ocr/upload", file, ocrUpload.signal); }
  catch (err) { if (err.name !== "AbortError") fail(err); }
  ocrUpload = null; $("ocr-go").disabled = false; ocrRefresh();
});
$("ocr-cancel").addEventListener("click", async () => {
  try { await post("/api/ocr/cancel"); } catch (err) { fail(err); }
  if (ocrUpload) ocrUpload.abort();
  ocrRefresh();
});
$("ocr-copy").addEventListener("click", (e) => { e.preventDefault(); if (ocrState) TbKit.copy(ocrState.package.url); });
tbMenu("#ocr-more", [
  { label: "重新安裝…", icon: "refresh-cw", onClick: ocrOpen },
  { label: "移除", icon: "trash-2", danger: true, onClick: async () => {
    const ok = await tbConfirm({ title: "移除 OCR？", message: "「畫面轉文字」和 AI 讀畫面文字會停用，之後可以再安裝。", accept: "移除", danger: true });
    if (!ok) return;
    try { await post("/api/ocr/remove"); toast("已移除 OCR", "ok"); } catch (err) { fail(err); }
    ocrRefresh();
  } },
], { align: "end" });

var drvState = null;
async function drvRefresh() {
  try { drvState = await get("/api/usb_driver/status"); } catch { drvState = null; }
  const s = drvState, badge = $("mod-drv"), miss = s ? s.missing : [], ready = s ? s.ready : [];
  const names = [...new Set(miss.map((d) => `${d.maker} ${d.chip}`))].join("、");
  badge.textContent = !s ? "讀不到" : miss.length ? "缺驅動" : ready.length ? "正常" : "沒有裝置";
  badge.className = "tb-badge" + (!s || miss.length ? " tb-badge--warn" : ready.length ? " tb-badge--ok" : "");
  $("mod-drv-sub").textContent = !s ? "背景服務沒有回應，或還是舊版：從 Hub 重開 KVM Scope"
    : miss.length ? `找到 ${miss.length} 個沒有驅動的裝置：${names}`
    : ready.length ? ready.map((d) => `${d.port}：${d.maker} 驅動 ${d.version || ""}`.trim()).join("、")
    : "沒有接上 FTDI 或 WCH 的 USB 轉串口裝置";
  $("drv-open").hidden = !miss.length;
  $("drv-list").innerHTML = [...new Map(miss.map((d) => [d.url, d])).values()].map((d) =>
    `<p class="tb-dialog__msg">${esc(d.maker)} ${esc(d.chip)}：<a href="${esc(d.url)}" target="_blank" rel="noopener">開啟原廠下載頁</a></p>`).join("");
}
const drvDlg = tbDialog("#dlg-drv", { onAccept: () => { $("drv-file").value = ""; $("drv-file").click(); return false; } });
$("drv-open").addEventListener("click", () => { $("drv-err").hidden = true; drvDlg.open(); });
$("drv-file").addEventListener("change", async () => {
  const file = $("drv-file").files[0];
  if (!file) return;
  $("drv-err").hidden = true; $("drv-go").disabled = true; $("drv-go").textContent = "安裝中…";
  try {
    const out = await sendZip("/api/usb_driver/install", file);
    drvDlg.close();
    if (out.restart) toast("驅動裝好了，Windows 需要重新開機才會生效", "warn", 8000);
    else if (out.missing.length) toast("Windows 已加入驅動，但裝置還沒就緒：拔掉再插上試試", "warn", 8000);
    else toast("驅動裝好了", "ok");
    refreshPorts();
  } catch (err) { $("drv-err").textContent = String(err.message || err); $("drv-err").hidden = false; }
  $("drv-go").disabled = false; $("drv-go").textContent = "選擇 ZIP…";
  drvRefresh();
});

async function kvmRefresh() {
  try {
    const st = await get("/api/kvm/status");
    const fake = st.hid.backend === "fake";
    kvmCanText = st.text_input === true;
    // usb_connected false with a real backend means the chip answers us but the
    // target has not enumerated it yet (usually the SUT is off), so keys go nowhere.
    const chip = st.hid.chip;
    const away = !fake && st.hid.ready === false;   // 拔線或晶片沒回應，服務會自己重連
    const ready = !fake && !away && !(chip && chip.usb_connected === false);
    $("mod-hid").textContent = fake ? "模擬" : away ? "未連上" : ready ? "已連接" : "待列舉";
    $("mod-hid").className = "tb-badge " + (ready ? "tb-badge--ok" : "tb-badge--warn");
    $("mod-hid-sub").textContent = fake ? "CH9329 還沒接，目前用模擬裝置（只記錄，不會真的送到 SUT）"
      : away ? st.hid.reason
      : chip && chip.usb_connected === false ? "CH9329 有連上電腦，但 SUT 尚未列舉（SUT 可能關機），按鍵不會生效"
      : `介面：${st.hid.backend}${chip && chip.version ? ` ${chip.version}` : ""}`;
    const note = $("kvm-note");
    if (st.active && !kvmActive) { note.textContent = `${st.sut_id} 正在被其他分頁操作。`; note.classList.remove("tb-hidden"); }
    else if (kvmActive) {
      kvmAway = away;
      // SUT 重開、模組斷線或 AI 動過滑鼠：游標不在原來的地方了
      if (away || (chip && chip.usb_connected === false) || st.ai_mouse !== kvmAiMouse) { kvmAiMouse = st.ai_mouse; kvmRel.lost(); }
      note.classList.add("tb-hidden");
      kvmCaps = !!(chip && chip.caps_lock);
      if (away) kvmShowState("鍵鼠未連上，自動重連中", st.hid.reason);
      else if (fake) kvmShowState("操作中（模擬）", "按鍵不會送到 SUT。到 設定 › 鍵盤滑鼠 選 CH9329。");
      else if (chip && chip.usb_connected === false) kvmShowState("SUT 沒有認到鍵鼠", "SUT 可能關機，或模組的 USB 沒插在 SUT 上。");
      else kvmShowState("操作中", "");
      const size = kvmRelFrameSize().join("x");
      if (size !== kvmAutoSize) { kvmAutoSize = size; kvmMouseAuto(); }      // 開機換解析度：可能從 BIOS 進了系統
    } else if (kvmErr) { note.textContent = kvmErr; note.classList.remove("tb-hidden"); }
    else note.classList.add("tb-hidden");
    kvmResume(st.active);
    const idle = !kvmActive && !st.active && !!curSut() && canOperate(curSut().effective_permission);
    for (const id of ["vid-img", "vid-canvas"]) $(id).title = idle ? "點一下畫面就開始操作" : "";
  } catch { /* 下次再試 */ }
}
/* 操作中只留一排：控制列取代工具列。畫面沒開（關閉、中斷）時兩排都在，才按得到「開啟畫面」。 */
function kvmShowBars() {
  const videoOn = !!vidLast && ["running", "opening", "reconnecting"].includes(vidLast.state);
  $("kvm-bar").classList.toggle("tb-hidden", !kvmGrab());
  $("bench-bar").classList.toggle("tb-hidden", kvmGrab() && videoOn);
}
/* 控制列固定一排：放不下時照順序先縮短文字，再把較少用的按鈕收進「更多」；變寬就恢復。
   short＝只留圖示，hide＝藏起來（只有數字），more＝收進選單。 */
const BAR_FIT = {
  "bench-bar": { more: "bench-more", steps: [["short", "#vid-settings"], ["more", "[data-rec=recent]"], ["more", "[data-listen]"], ["more", "#vid-settings"], ["hide", "#vid-delay"], ["short", "#bench-keys"],
    ["more", "#vid-text"], ["more", "#vid-save"], ["more", "[data-rec=toggle]"], ["hide", "#vid-chip"], ["more", "#vid-fs"]] },
  "kvm-bar": { more: "kvm-more", steps: [["more", "[data-rec=recent]"], ["more", "[data-listen]"], ["hide", "#kvm-delay"], ["more", "[data-rec=toggle]"], ["more", "#kvm-text"],
    ["more", "#kvm-paste"], ["hide", "#kvm-state"], ["more", "[data-shot]"], ["more", "#kvm-fs"], ["more", "#kvm-recenter"]] },
};
const barMenus = {};
function barFit(id) {
  const bar = $(id), more = $(BAR_FIT[id].more);
  if (!bar.offsetWidth) return;
  for (const el of bar.querySelectorAll(".ba-fit-off")) el.classList.remove("ba-fit-off");
  more.classList.add("ba-fit-off");
  bar.classList.remove("ba-fit-wrap");
  const inMenu = [];
  for (const [how, sel] of BAR_FIT[id].steps) {
    if (bar.scrollWidth <= bar.clientWidth) break;
    const el = bar.querySelector(sel);
    if (!el || !el.offsetWidth) continue;   // 這時本來就沒顯示
    if (how === "short") { el.querySelector(".ba-lbl").classList.add("ba-fit-off"); continue; }
    el.classList.add("ba-fit-off");
    if (how === "more") { more.classList.remove("ba-fit-off"); inMenu.push(el); }
  }
  // 窄到連必要的按鈕都放不下（約 600px 以下）才換行，總比切掉「結束操作」好。
  bar.classList.toggle("ba-fit-wrap", bar.scrollWidth > bar.clientWidth);
  // 錄影按鈕被收起來時，「更多」變紅，才看得出還在錄。
  more.classList.toggle("tb-btn--danger", recOn && inMenu.some((el) => el.dataset.rec === "toggle"));
  barMenus[id].setItems(inMenu.map((el) => ({ label: el.getAttribute("aria-label") || el.textContent.trim(), onClick: () => el.click() })));
}
for (const id of Object.keys(BAR_FIT)) {
  barMenus[id] = tbMenu($(BAR_FIT[id].more), [], { align: "end" });
  let queued = 0;
  const later = () => { if (!queued) queued = requestAnimationFrame(() => { queued = 0; barFit(id); watch.takeRecords(); }); };
  // 文字變長（錄影秒數、狀態）、按鈕出現或消失時也要重算；自己改的 class 由 takeRecords 丟掉。
  const watch = new MutationObserver(later);
  watch.observe($(id), { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class"] });
  new ResizeObserver(later).observe($(id));
}
/* 操作狀態寫在控制列上；有問題時全螢幕的控制列會自己出現。 */
function kvmShowState(title, why) {
  const bad = !!why;
  $("kvm-title").textContent = title;
  $("kvm-why").textContent = why;
  $("fs-why").textContent = why ? `${title}：${why}` : "";
  for (const id of ["kvm-dot", "fs-dot"]) $(id).className = "tb-dot " + (bad ? "tb-dot--warn" : "tb-dot--ok");
  $("kvm-bar").classList.toggle("is-warn", bad);
  $("kvm-bar").classList.toggle("is-away", kvmAway);
  $("fs-bar").classList.toggle("is-away", kvmAway);
  $("fs-bar").classList.toggle("is-pinned", bad);
  if (kvmKeysOnly) {          // 這時沒有控制列，問題寫在下面那行
    $("kvm-note").textContent = why ? `${title}：${why}` : "";
    $("kvm-note").classList.toggle("tb-hidden", !why);
  }
  $("kvm-keypanel").classList.toggle("is-away", kvmAway);      // 斷線時留著面板，連上就能接著按
}
function kvmShowDelay(text) { $("kvm-delay").textContent = text; $("fs-delay").textContent = text; }
function kvmShowKeys(on) {
  $("kvm-keypanel").classList.toggle("tb-hidden", !on);
  for (const id of ["kvm-keys", "fs-keys"]) $(id).setAttribute("aria-expanded", on ? "true" : "false");
}
/* 按鍵面板可以拆下來浮在畫面上，拖到哪裡、有沒有拆都記住。
 * 位置記的是使用者放的地方；視窗變小或換頁後放不下時只是暫時往內推，不改記住的位置。 */
var kvmFloat = { on: false, x: null, y: null };
try { Object.assign(kvmFloat, JSON.parse(lsGet("kvm.keysFloat") || "{}")); } catch { /* 用預設 */ }
var kvmDrag = null;
const kvmFloating = () => kvmFloat.on || document.fullscreenElement === $("vid-box");   // 全螢幕時一律浮著
function kvmFloatClamp(x, y, w, h, vw, vh) {
  const pad = 8, fit = (v, size, room) => Math.round(Math.max(pad, Math.min(v, room - size - pad)));
  return [fit(x, w, vw), fit(y, h, vh)];
}
function kvmFloatPlace() {
  const p = $("kvm-keypanel");
  if (!kvmFloating() || !p.offsetWidth) return;
  if (kvmFloat.x == null) {                     // 第一次：影像的右下角
    const r = $("vid-box").getBoundingClientRect();
    kvmFloat.x = r.right - p.offsetWidth - 16; kvmFloat.y = r.bottom - p.offsetHeight - 16;
  }
  const [x, y] = kvmFloatClamp(kvmFloat.x, kvmFloat.y, p.offsetWidth, p.offsetHeight, window.innerWidth, window.innerHeight);
  p.style.left = x + "px"; p.style.top = y + "px";
}
/* 全螢幕只看得到影像框裡的東西，所以面板跟著搬進去；浮著時不能放在有特效的外框裡，不然會跟著外框定位。 */
function kvmPanelHome() {
  const p = $("kvm-keypanel"), full = document.fullscreenElement === $("vid-box");
  p.classList.toggle("is-float", kvmFloating());
  $("kvm-keys-float").textContent = kvmFloat.on ? "放回" : "拆下";
  $("kvm-keys-float").setAttribute("aria-pressed", kvmFloat.on ? "true" : "false");
  if (kvmFloating()) (full ? $("vid-box") : document.body).append(p);
  else { p.style.left = p.style.top = ""; $("kvm-bar").after(p); }
  // 滑鼠模式和通知也跟著搬，全螢幕才看得到、按得到
  for (const id of ["kvm-mouse", "kvm-recenter"]) $(id).classList.remove("ba-fit-off");
  if (full) $("fs-mouse").append($("kvm-mouse"), $("kvm-recenter"));
  else $("kvm-paste").before($("kvm-mouse"), $("kvm-recenter"));
  toastHome();
  kvmReleaseShow();
  kvmFloatPlace();
}
/* 面板上的「全部放開」：看不到控制列時才需要。 */
function kvmReleaseShow() { $("kvm-keys-release").classList.toggle("tb-hidden", !(kvmActive && (kvmKeysOnly || document.fullscreenElement))); }
function kvmFloatSave() { lsSet("kvm.keysFloat", JSON.stringify(kvmFloat)); }
$("kvm-keys-float").addEventListener("click", () => { kvmFloat.on = !kvmFloat.on; kvmFloatSave(); if (!kvmKeysOnly) lsSet(kvmKeysSlot(), "1"); kvmPanelHome(); });
$("kvm-keys-close").addEventListener("click", () => {
  if (kvmKeysOnly) { kvmStop("operator"); return; }
  lsSet(kvmKeysSlot(), null); kvmShowKeys(false);
});
{
  const head = $("kvm-keypanel").querySelector(".ba-khead"), panel = $("kvm-keypanel");
  head.addEventListener("pointerdown", (e) => {
    if (!kvmFloating() || e.button !== 0 || e.target.closest("button, input, label, .tb-seg")) return;
    const r = panel.getBoundingClientRect();
    kvmDrag = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    head.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  head.addEventListener("pointermove", (e) => {
    if (!kvmDrag) return;
    [kvmFloat.x, kvmFloat.y] = kvmFloatClamp(e.clientX - kvmDrag.dx, e.clientY - kvmDrag.dy, panel.offsetWidth, panel.offsetHeight, window.innerWidth, window.innerHeight);
    kvmFloatPlace();
  });
  const drop = () => { if (kvmDrag) { kvmDrag = null; kvmFloatSave(); } };
  head.addEventListener("pointerup", drop);
  head.addEventListener("pointercancel", drop);
  new ResizeObserver(kvmFloatPlace).observe(panel);         // 換頁、打開面板時大小會變
  window.addEventListener("resize", kvmFloatPlace);
}
/* 按鍵面板：只用按鈕時一定開著；完整操作時照上次的開關。全螢幕時面板會蓋住一部分畫面，所以另外記；拆下來的兩邊共用。 */
function kvmKeysSlot() { return document.fullscreenElement && !kvmFloat.on ? "kvm.keysOpenFull" : "kvm.keysOpen"; }
function kvmKeysWanted() { return kvmActive && (kvmKeysOnly || lsGet(kvmKeysSlot()) === "1"); }
function kvmSetUi(active) {
  kvmActive = active;
  $("vid-box").classList.toggle("is-kvm", kvmGrab());
  $("vid-box").classList.toggle("is-keys", active && kvmKeysOnly);
  $("kvm-start").classList.toggle("tb-hidden", kvmGrab());
  $("bench-keys").setAttribute("aria-pressed", active && kvmKeysOnly ? "true" : "false");
  kvmReleaseShow();
  $("kvm-phys-row").classList.toggle("tb-hidden", !kvmGrab());
  $("kvm-state").textContent = active ? sutName(curSut()) : "";
  $("kvm-bar").title = active ? "鍵盤和滑鼠會送到這台 SUT；切到別的視窗會自動放開按鍵" : "";
  if (active) kvmKeysTab(lsGet("kvm.keysTab." + sutId));
  kvmShowKeys(kvmKeysWanted());
  kvmShowBars();
  kvmShowState("操作中", "");
  if (active) $("kvm-note").classList.add("tb-hidden");
  else { kvmSysrqRun += 1; kvmPasteStop(); }
  kvmPressReset();
}
/* 離開工作台或重新整理後，回來自動接著操作；自己按結束、換 SUT 或出錯就不接。只記在這個分頁。 */
function kvmWant(v) {
  try { if (v) sessionStorage.setItem("kvm-want", v); else if (v === null) sessionStorage.removeItem("kvm-want"); return sessionStorage.getItem("kvm-want"); } catch { return null; }
}
var kvmStarting = false;
function kvmResume(busy) {
  const want = kvmWant(), d = curSut();
  if (!want || busy || kvmActive || kvmStarting || document.hidden || curPage !== "bench" || !d || !vidLast || vidLast.state !== "running") return;
  if (want.slice(5) !== d.sut_id || !canOperate(d.effective_permission)) return;
  kvmWant(null);                             // 接不回來就算了，不要每秒重試；成功時會再記住
  kvmStart(want.startsWith("keys:"));
}
async function kvmStart(keysOnly) {
  if (kvmStarting) return;
  kvmStarting = true;
  try { await kvmStartNow(keysOnly === true); } finally { kvmStarting = false; }
}
async function kvmStartNow(keysOnly) {
  const d = curSut();
  if (!d) { toast("先到設定新增 SUT", "warn"); return; }
  if (!canOperate(d.effective_permission)) { toast(`${sutName(d)} 是「只讀」：到 設定 › SUT 改成「可操作」`, "warn", 5000); return; }
  try { await post("/api/kvm/start", { sut_id: d.sut_id }); } catch (err) { fail(err); return; }
  kvmQueue = []; kvmHeld.clear(); kvmButtons = 0;
  kvmAway = false; kvmErr = "";
  kvmRelScaleLoad();
  kvmKeysOnly = keysOnly;
  kvmWant((keysOnly ? "keys:" : "full:") + d.sut_id);
  kvmSetUi(true);
  kvmMouseAuto();
  kvmRefresh();
  kvmRcptPoll();
  if (!kvmRcptTimer) kvmRcptTimer = setInterval(kvmRcptPoll, 500);
  kvmLockKeyboard();
}
async function kvmStop(reason) {
  if (reason !== "leave_page") kvmWant(null);
  if (!kvmActive) return;
  kvmKeysOnly = false;
  kvmSetUi(false);
  kvmQueue = []; kvmHeld.clear(); kvmButtons = 0;
  kvmStopHb();
  kvmUnlockKeyboard();
  try { await post("/api/kvm/stop", { reason: reason || "operator" }); } catch { /* 服務端可能已結束 */ }
  setTimeout(kvmRcptPoll, 200);
  if (kvmRcptTimer) { clearInterval(kvmRcptTimer); kvmRcptTimer = null; }
}
$("kvm-start").addEventListener("click", () => { kvmReleaseAll(); kvmStart(); });      // 只用按鈕時按下＝改成完整操作
$("bench-keys").addEventListener("click", () => { if (kvmActive) kvmStop("operator"); else kvmStart(true); });
$("kvm-stop").addEventListener("click", () => { kvmStop("operator"); toast("已結束操作，按鍵全部放開"); });
for (const id of ["kvm-release", "fs-release", "kvm-keys-release"]) $(id).addEventListener("click", () => { kvmSysrqRun += 1; kvmPasteStop(); kvmReleaseAll(); });

$("fs-start").addEventListener("click", () => { kvmReleaseAll(); kvmStart(); fsPeek(false); });
$("fs-stop").addEventListener("click", () => kvmStop("operator"));
$("fs-grab").addEventListener("click", () => fsPeek(true));
/* 按鍵面板：瀏覽器會攔下來的組合鍵走 special；單鍵按住 60 ms 再放，太短 BIOS 可能沒看到。 */
for (const id of ["kvm-keys", "fs-keys"]) $(id).addEventListener("click", () => {
  if (id === "fs-keys" && (!kvmActive || kvmKeysOnly)) { if (kvmActive) kvmStop("operator"); else kvmStart(true); return; }   // 和工具列的「按鍵」一樣
  const open = $("kvm-keypanel").classList.contains("tb-hidden");
  lsSet(kvmKeysSlot(), open ? "1" : null);
  kvmShowKeys(open);
});
/* 按鍵面板一次只顯示一頁，每台 SUT 各自記住上次看的那頁。 */
const KVM_TABS = ["common", "windows", "linux", "mine", "full"];
function kvmKeysTab(tab) {
  if (!KVM_TABS.includes(tab)) tab = "common";
  for (const b of $("kvm-keys-tabs").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.tab === tab ? "true" : "false");
  for (const set of $("kvm-keypanel").querySelectorAll("[data-keys-tab]")) set.classList.toggle("tb-hidden", set.dataset.keysTab !== tab);
  $("kvm-keypanel").dataset.tab = tab;
  kvmLatchClear();
}
$("kvm-keys-tabs").addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab]");
  if (!b) return;
  lsSet("kvm.keysTab." + sutId, b.dataset.tab); kvmKeysTab(b.dataset.tab);
});
/* 完整鍵盤：[code, 鍵面, 幾個鍵寬]；沒有 code 的是空格。 */
const KVM_FULL = (() => {
  const abc = (t) => [...t].map((c) => ["Key" + c, c]), f = (a) => [a, a + 1, a + 2, a + 3].map((n) => ["F" + n, "F" + n]);
  return [
    [[["Escape", "Esc"], [], ...f(1), ["", "", 0.5], ...f(5), ["", "", 0.5], ...f(9)],
      [["Backquote", "`"], ...[..."1234567890"].map((c) => ["Digit" + c, c]), ["Minus", "-"], ["Equal", "="], ["Backspace", "⌫", 2]],
      [["Tab", "Tab", 1.5], ...abc("QWERTYUIOP"), ["BracketLeft", "["], ["BracketRight", "]"], ["Backslash", "\\", 1.5]],
      [["CapsLock", "Caps", 1.75], ...abc("ASDFGHJKL"), ["Semicolon", ";"], ["Quote", "'"], ["Enter", "Enter", 2.25]],
      [["ShiftLeft", "Shift", 2.25], ...abc("ZXCVBNM"), ["Comma", ","], ["Period", "."], ["Slash", "/"], ["ShiftRight", "Shift", 2.75]],
      [["ControlLeft", "Ctrl", 1.25], ["MetaLeft", "Win", 1.25], ["AltLeft", "Alt", 1.25], ["Space", "空白", 6.25], ["AltRight", "Alt", 1.25], ["MetaRight", "Win", 1.25], ["ContextMenu", "Menu", 1.25], ["ControlRight", "Ctrl", 1.25]]],
    [[["PrintScreen", "PrtSc"], ["ScrollLock", "ScrLk"], ["Pause", "Pause"]], [["Insert", "Ins"], ["Home", "Home"], ["PageUp", "PgUp"]],
      [["Delete", "Del"], ["End", "End"], ["PageDown", "PgDn"]], [[], [], []], [[], ["ArrowUp", "↑"], []], [["ArrowLeft", "←"], ["ArrowDown", "↓"], ["ArrowRight", "→"]]],
  ];
})();
$("kvm-full").replaceChildren(...KVM_FULL.map((rows) => {
  const block = el("div", "");
  block.append(...rows.map((row) => {
    const line = el("div", "ba-krow");
    line.append(...row.map(([code, label, units]) => {
      const b = el(code ? "button" : "span", code ? "ba-key" : "", label || "");
      if (code) { b.type = "button"; b.dataset.key = code; b.setAttribute("aria-label", code); }
      if (units) b.style.setProperty("--u", units);
      return b;
    }));
    return line;
  }));
  return block;
}));
/* 完整鍵盤的 Ctrl、Shift、Alt、Win：點一下先記著，和下一個鍵一起送；再點一次取消。 */
var kvmLatch = new Set();
function kvmLatchShow() { for (const b of $("kvm-full").querySelectorAll("button")) if (kvmIsMod(b.dataset.key)) b.setAttribute("aria-pressed", kvmLatch.has(b.dataset.key) ? "true" : "false"); }
function kvmLatchClear() { if (kvmLatch && kvmLatch.size) { kvmLatch.clear(); kvmLatchShow(); } }
function kvmFullKey(b) {
  const code = b.dataset.key;
  if (kvmIsMod(code)) { if (!kvmLatch.delete(code)) kvmLatch.add(code); kvmLatchShow(); return; }
  const mods = [...kvmLatch], name = (c) => $("kvm-full").querySelector(`[data-key="${c}"]`).textContent;
  kvmLatchClear();
  kvmPress([...mods, code], { label: [...mods, code].map(name).join("+") });
}
$("kvm-keypanel").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b || b.closest(".ba-khead")) return;
  if (b.closest("#kvm-full")) { kvmFullKey(b); return; }
  if (b.dataset.special) kvmPress(KVM_SPECIAL[b.dataset.special], { special: b.dataset.special, label: b.dataset.label || b.textContent.trim() });
  else if (b.dataset.codes) kvmPress(b.dataset.codes.split("+"), { label: b.dataset.label });
  else if (b.dataset.key) kvmPress([b.dataset.key], { label: b.textContent.trim() });
  else if (b.dataset.sysrq) kvmSysrq(b.dataset.sysrq);
  else if (b.dataset.combo) {
    const c = kvmCombos.find((x) => x.id === b.dataset.combo);
    if (c) kvmPress(c.codes, { label: c.label, press: c.press, seconds: c.seconds });
  }
});

/* 按法：點一下／按住幾秒／按住不放。組合鍵可以自己固定「按住幾秒」或「連按幾秒」。
 * 按著的時候每秒送心跳；頁面關掉或斷線 3 秒，服務端就自己放開（STALE_RELEASE_SEC）。 */
var KVM_SPECIAL = {
  ctrl_alt_del: ["ControlLeft", "AltLeft", "Delete"], win: ["MetaLeft"], alt_tab: ["AltLeft", "Tab"],
  alt_f4: ["AltLeft", "F4"], f11: ["F11"], prtsc: ["PrintScreen"],
  sysrq_s: ["AltLeft", "PrintScreen", "KeyS"], sysrq_u: ["AltLeft", "PrintScreen", "KeyU"],
};
var kvmPressMode = { mode: "tap", sec: 2 };
try { Object.assign(kvmPressMode, JSON.parse(localStorage.getItem("kvm.press") || "{}")); } catch { /* 用預設 */ }
var kvmHoldRun = 0, kvmHolding = null;      // 正在「按住幾秒」或「連按」的那一個
var kvmToggled = new Map();                  // 「按住不放」按著的：key → { codes, label }
function kvmPressShow() {
  for (const b of $("kvm-press").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.press === kvmPressMode.mode ? "true" : "false");
  $("kvm-press-sec").classList.toggle("tb-hidden", kvmPressMode.mode !== "hold");
  $("kvm-press-sec").value = kvmPressMode.sec;
  $("kvm-press-sec-lbl").textContent = kvmPressMode.sec;
}
$("kvm-press").addEventListener("click", (e) => {
  const b = e.target.closest("[data-press]");
  if (!b) return;
  kvmPressMode.mode = b.dataset.press;
  localStorage.setItem("kvm.press", JSON.stringify(kvmPressMode));
  kvmPressShow();
});
$("kvm-press-sec").addEventListener("change", () => {
  const v = Math.round(Number($("kvm-press-sec").value) * 2) / 2;
  kvmPressMode.sec = Math.min(30, Math.max(0.5, v || 2));
  localStorage.setItem("kvm.press", JSON.stringify(kvmPressMode));
  kvmPressShow();
});
kvmPressShow();
/* 實體鍵盤長按時連按：平常按住就是按住，由 SUT 自己決定要不要重複。開機時 SUT 還沒認到鍵盤，
 * 先按住的鍵可能不算，要一直重新按才收得到。停頓 400 ms 才開始連按，正常打字不會多出字。 */
var kvmRepeats = new Map();                  // 正在連按的實體鍵：code → 這一次的記號
var KVM_NO_REPEAT = new Set(["CapsLock", "NumLock", "ScrollLock"]);
$("kvm-phys-repeat").checked = lsGet("kvm.physRepeat") === "1";
$("kvm-phys-repeat").addEventListener("change", () => { lsSet("kvm.physRepeat", $("kvm-phys-repeat").checked ? "1" : null); kvmReleaseAll(); });
async function kvmRepeatKey(code) {
  const mine = {}, alive = () => kvmRepeats.get(code) === mine && kvmActive && !kvmAway;
  kvmRepeats.clear();                        // 和一般鍵盤一樣，只有最後按的那個鍵會連按
  kvmRepeats.set(code, mine);
  await kvmTap([code], 60);
  for (let ms = 0; ms < 340 && alive(); ms += 20) await kvmSleep(20);
  while (alive()) { await kvmTap([code], 60); await kvmSleep(60); }
}
function kvmPressNote() {
  const parts = [];
  if (kvmHolding) parts.push(`${kvmHolding.repeat ? "連按" : "按住"} ${kvmHolding.label}，還有 ${Math.max(0, Math.ceil((kvmHolding.end - Date.now()) / 1000))} 秒`);
  for (const [word, again] of [["目前按著", false], ["連按中", true]]) {
    const names = [...kvmToggled.values()].filter((t) => !!t.again === again).map((t) => t.label);
    if (names.length) parts.push(`${word}：${names.join("、")}（再點一次或按「全部放開」停止）`);
  }
  $("kvm-press-note").textContent = parts.join("　");
  $("kvm-press-note").classList.toggle("tb-hidden", !parts.length);
  for (const b of $("kvm-keypanel").querySelectorAll("button[data-held]")) b.removeAttribute("data-held");
  for (const key of kvmToggled.keys()) {
    for (const b of $("kvm-keypanel").querySelectorAll(`button[data-press-key="${key}"]`)) b.dataset.held = "1";
  }
}
function kvmPressReset() {
  kvmLatchClear();
  if (!kvmToggled || !kvmRepeats) return;   // 頁面剛載入，還沒走到下面的宣告
  kvmHoldRun += 1; kvmHolding = null; kvmToggled.clear(); kvmRepeats.clear(); kvmTapped.clear();
  kvmPressNote();
}
async function kvmPress(codes, { special = "", label = "", press = "panel", seconds = 0 } = {}) {
  if (!kvmActive || kvmAway || !codes || !codes.length) return;
  const mode = press === "hold" || press === "repeat" ? press : kvmPressMode.mode;
  const key = codes.join("+");
  if (mode === "tap") { if (special) kvmPush({ t: "sp", name: special }); else kvmTap(codes, 60); return; }
  if (kvmToggled.has(key) && kvmToggled.get(key).again) { kvmToggled.delete(key); kvmPressNote(); return; }
  if (mode === "again") {
    const mine = { codes, label, again: true };
    kvmToggled.set(key, mine);
    kvmPressNote();
    while (kvmToggled.get(key) === mine && kvmActive && !kvmAway) { await kvmTap(codes, 60); await kvmSleep(60); }
    return;
  }
  if (mode === "toggle") {
    if (kvmToggled.has(key)) {
      kvmToggled.delete(key);
      for (const code of [...codes].reverse()) { kvmHeld.delete(code); kvmPush({ t: "ku", code }); }
    } else {
      kvmToggled.set(key, { codes, label });
      for (const code of codes) { kvmHeld.add(code); kvmPush({ t: "kd", code }); }
      kvmStartHb();
    }
    kvmPressNote();
    return;
  }
  if (kvmHolding) { toast(`還在${kvmHolding.repeat ? "連按" : "按住"} ${kvmHolding.label}，先等它結束或按「全部放開」`, "warn"); return; }
  const ms = (mode === "hold" && press !== "hold" ? kvmPressMode.sec : seconds || 2) * 1000;
  const run = ++kvmHoldRun;
  kvmHolding = { label, end: Date.now() + ms, repeat: mode === "repeat" };
  kvmPressNote();
  const tick = setInterval(kvmPressNote, 500);
  const alive = () => run === kvmHoldRun && kvmActive && !kvmAway;
  try {
    if (mode === "repeat") {
      while (alive() && Date.now() < kvmHolding.end) { await kvmTap(codes, 60); await kvmSleep(60); }
    } else {
      for (const code of codes) { kvmHeld.add(code); kvmPush({ t: "kd", code }); }
      kvmStartHb();
      while (alive() && Date.now() < kvmHolding.end) await kvmSleep(100);
      if (run === kvmHoldRun) for (const code of [...codes].reverse()) { kvmHeld.delete(code); kvmPush({ t: "ku", code }); }
    }
  } finally {
    clearInterval(tick);
    if (run === kvmHoldRun) kvmHolding = null;
    kvmPressNote();
  }
}

/* 我的組合鍵：存在服務端（這台電腦），每台 SUT 共用。右鍵編輯。 */
var kvmCombos = [];
var KVM_MOD_NAME = { ControlLeft: "Ctrl", ShiftLeft: "Shift", AltLeft: "Alt", MetaLeft: "Win" };
var KVM_MAIN_KEYS = ["", ...Array.from({ length: 12 }, (_, i) => "F" + (i + 1)), "Escape", "Enter", "Tab", "Space", "Backspace", "Delete", "Insert",
  "Home", "End", "PageUp", "PageDown", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PrintScreen", "Pause", "ContextMenu",
  ..."ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("").map((c) => "Key" + c), ..."0123456789".split("").map((d) => "Digit" + d)];
var KVM_KEY_SHOW = { Escape: "Esc", Delete: "Del", Insert: "Ins", PageUp: "PgUp", PageDown: "PgDn", ArrowUp: "↑", ArrowDown: "↓",
  ArrowLeft: "←", ArrowRight: "→", PrintScreen: "PrtSc", ContextMenu: "Menu", Backspace: "Bksp" };
function kvmKeyShow(code) {
  if (KVM_MOD_NAME[code]) return KVM_MOD_NAME[code];
  return KVM_KEY_SHOW[code] || code.replace(/^Key|^Digit/, "");
}
function kvmComboRender() {
  $("kvm-mine").replaceChildren(...kvmCombos.map((c) => {
    const b = el("button", "ba-key ba-key--mine", c.label);
    b.type = "button"; b.dataset.combo = c.id; b.dataset.pressKey = c.codes.join("+");
    b.title = `${c.codes.map(kvmKeyShow).join("+")}（右鍵可以編輯）`;
    if (c.press !== "panel") b.append(el("span", "tb-muted tb-small", `${c.press === "repeat" ? "連按" : "按"} ${c.seconds} 秒`));
    return b;
  }));
  for (const b of $("kvm-keypanel").querySelectorAll("button[data-key], button[data-special], button[data-codes]"))
    b.dataset.pressKey = b.dataset.key || b.dataset.codes || (KVM_SPECIAL[b.dataset.special] || []).join("+");
  kvmPressNote();
}
async function kvmComboLoad() {
  try { kvmCombos = (await get("/api/kvm/combos")).combos; } catch { kvmCombos = []; }
  kvmComboRender();
}
const comboEdit = { id: null, mods: new Set(), main: "" };
$("combo-main").replaceChildren(...KVM_MAIN_KEYS.map((c) => { const o = el("option", "", c ? kvmKeyShow(c) : "（只有修飾鍵）"); o.value = c; return o; }));
function comboCodes() { return [...["ControlLeft", "ShiftLeft", "AltLeft", "MetaLeft"].filter((m) => comboEdit.mods.has(m)), ...(comboEdit.main ? [comboEdit.main] : [])]; }
function comboShow(autoLabel) {
  const codes = comboCodes();
  const text = codes.map(kvmKeyShow).join(" + ");
  $("combo-show").textContent = text || "（還沒選）";
  for (const b of $("dlg-combo").querySelectorAll("[data-mod]")) b.setAttribute("aria-pressed", comboEdit.mods.has(b.dataset.mod) ? "true" : "false");
  $("combo-main").value = KVM_MAIN_KEYS.includes(comboEdit.main) ? comboEdit.main : "";
  if (autoLabel && (!$("combo-label").value || $("combo-label").dataset.auto === "1")) {
    $("combo-label").value = codes.map(kvmKeyShow).join("+"); $("combo-label").dataset.auto = "1";
  }
  const p = $("combo-press").value;
  for (const id of ["combo-sec", "combo-sec-unit"]) $(id).classList.toggle("tb-hidden", p === "panel");
}
$("combo-rec").addEventListener("keydown", (e) => {
  e.preventDefault(); e.stopPropagation();
  const code = kvmCodeOf(e);
  if (!code) return;
  const left = code.replace(/Right$/, "Left");
  if (KVM_MOD_NAME[left]) { comboEdit.mods.add(left); comboEdit.main = ""; }
  else {
    comboEdit.mods = new Set([["ctrlKey", "ControlLeft"], ["shiftKey", "ShiftLeft"], ["altKey", "AltLeft"], ["metaKey", "MetaLeft"]]
      .filter(([f]) => e[f]).map(([, m]) => m));
    comboEdit.main = code;
  }
  comboShow(true);
});
$("combo-rec").addEventListener("keyup", (e) => { e.preventDefault(); e.stopPropagation(); });
for (const b of $("dlg-combo").querySelectorAll("[data-mod]")) b.addEventListener("click", () => {
  if (comboEdit.mods.has(b.dataset.mod)) comboEdit.mods.delete(b.dataset.mod); else comboEdit.mods.add(b.dataset.mod);
  comboShow(true);
});
$("combo-main").addEventListener("change", () => { comboEdit.main = $("combo-main").value; comboShow(true); });
$("combo-press").addEventListener("change", () => comboShow(false));
$("combo-label").addEventListener("input", () => { $("combo-label").dataset.auto = $("combo-label").value ? "0" : "1"; });
async function comboSave(list, okText) {
  try { kvmCombos = (await post("/api/kvm/combos", { combos: list })).combos; }
  catch (err) { $("combo-err").textContent = err.message.replace(/^[A-Z_]+: /, ""); $("combo-err").hidden = false; return false; }
  kvmComboRender();
  if (okText) toast(okText, "ok");
  return true;
}
const comboDlg = tbDialog("#dlg-combo", {
  onAccept: () => {
    const codes = comboCodes();
    const err = !codes.length ? "先按下或選出要送的鍵。" : "";
    $("combo-err").textContent = err; $("combo-err").hidden = !err;
    if (err) return false;
    const item = { id: comboEdit.id || undefined, keys: codes.join("+"), label: $("combo-label").value.trim() || codes.map(kvmKeyShow).join("+"),
      press: $("combo-press").value, seconds: Number($("combo-sec").value) || 3 };
    const list = kvmCombos.map((c) => (c.id === comboEdit.id ? item : c));
    if (!comboEdit.id) list.push(item);
    comboSave(list, comboEdit.id ? "已更新組合鍵" : "已新增組合鍵").then((ok) => { if (ok) $("dlg-combo").close(); });
    return false;
  },
});
function comboOpen(c) {
  comboEdit.id = c ? c.id : null;
  comboEdit.mods = new Set(c ? c.codes.filter((x) => KVM_MOD_NAME[x]) : []);
  comboEdit.main = c ? c.codes.find((x) => !KVM_MOD_NAME[x]) || "" : "";
  $("combo-title").textContent = c ? "編輯組合鍵" : "新增組合鍵";
  $("combo-label").value = c ? c.label : ""; $("combo-label").dataset.auto = c ? "0" : "1";
  $("combo-press").value = c ? c.press : "panel";
  $("combo-sec").value = c && c.seconds ? c.seconds : 3;
  for (const id of ["combo-del", "combo-order"]) $(id).classList.toggle("tb-hidden", !c);
  $("combo-err").hidden = true;
  comboShow(false);
  comboDlg.open();
  setTimeout(() => $("combo-rec").focus(), 50);
}
$("kvm-mine-add").addEventListener("click", () => {
  if (kvmCombos.length >= 30) { toast("最多 30 個組合鍵", "warn"); return; }
  comboOpen(null);
});
$("kvm-mine").addEventListener("contextmenu", (e) => {
  const b = e.target.closest("[data-combo]");
  if (!b) return;
  e.preventDefault();
  comboOpen(kvmCombos.find((c) => c.id === b.dataset.combo));
});
$("combo-del").addEventListener("click", async () => {
  const c = kvmCombos.find((x) => x.id === comboEdit.id);
  if (!c || !(await tbConfirm({ title: `刪除「${c.label}」？`, message: "這個按鈕會從每台 SUT 的按鍵面板拿掉。", accept: "刪除", danger: true }))) return;
  if (await comboSave(kvmCombos.filter((x) => x.id !== c.id), "已刪除")) $("dlg-combo").close();
});
for (const [id, step] of [["combo-left", -1], ["combo-right", 1]]) $(id).addEventListener("click", () => {
  const i = kvmCombos.findIndex((x) => x.id === comboEdit.id), j = i + step;
  if (i < 0 || j < 0 || j >= kvmCombos.length) return;
  const list = kvmCombos.slice();
  [list[i], list[j]] = [list[j], list[i]];
  comboSave(list, "");
});
kvmComboLoad();

/* Linux 當掉時的重開。REISUB 每一步要留時間給系統收尾；「全部放開」或結束操作會停在目前這步。 */
var kvmSysrqRun = 0;
var KVM_SYSRQ_WAIT = { r: 1000, e: 5000, i: 2000, s: 3000, u: 2000, b: 0 };
async function kvmSysrq(steps) {
  const safe = steps.length > 1;
  const ok = await tbConfirm({ title: safe ? "安全重開 Linux？" : "立即重開 Linux？", danger: true, accept: "重開",
    message: safe ? "會先關掉 SUT 上所有程式、寫入磁碟，再重開，約 13 秒。途中按「全部放開」可以停下來。"
      : "不會存檔，也不會寫入磁碟，SUT 會馬上重開。" });
  if (!ok || !kvmActive) return;
  const run = ++kvmSysrqRun;
  for (const c of steps) {
    if (run !== kvmSysrqRun || !kvmActive || kvmAway) { toast("已停止，沒有重開", "warn"); return; }
    kvmPush({ t: "sp", name: "sysrq_" + c });
    await kvmSleep(KVM_SYSRQ_WAIT[c]);
  }
  toast("重開指令已送出。沒有反應的話，可能是 SUT 沒開放 SysRq", "", 6000);
}
async function kvmTap(codes, holdMs) {
  for (const code of codes) kvmPush({ t: "kd", code });
  await kvmQueueIdle(); await kvmSleep(holdMs);
  for (const code of [...codes].reverse()) kvmPush({ t: "ku", code });
  await kvmQueueIdle();
}

/* 貼上文字：照美式鍵盤打，一次送幾個字，等服務打完才送下一段，
 * 所以隨時可以用「全部放開」停下來；切到別的視窗、斷線、結束操作也會停。 */
var kvmCaps = false, kvmPasting = null, kvmCanText = false;
var KVM_PASTE_CHUNK = 8;
var KVM_PLAIN = { "-": "Minus", "=": "Equal", "[": "BracketLeft", "]": "BracketRight", "\\": "Backslash", ";": "Semicolon",
  "'": "Quote", "`": "Backquote", ",": "Comma", ".": "Period", "/": "Slash", " ": "Space", "\n": "Enter", "\t": "Tab" };
var KVM_SHIFTED = { "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9", ")": "0", "_": "-",
  "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "~": "`", "<": ",", ">": ".", "?": "/" };
function kvmCharCodes(ch) {
  if (/[a-z]/.test(ch)) return ["Key" + ch.toUpperCase()];
  if (/[A-Z]/.test(ch)) return ["ShiftLeft", "Key" + ch];
  if (/[0-9]/.test(ch)) return ["Digit" + ch];
  if (KVM_PLAIN[ch]) return [KVM_PLAIN[ch]];
  if (KVM_SHIFTED[ch]) return ["ShiftLeft", ...kvmCharCodes(KVM_SHIFTED[ch])];
  return null;
}
function kvmPasteStop() { if (kvmPasting) kvmPasting.stop = true; }
async function kvmPasteRun(text) {
  if (kvmPasting) return;
  const job = kvmPasting = { stop: false };
  const t = tbToast("輸入中…", { kind: "load", ttl: 0 });
  let n = 0;
  try {
    while (n < text.length && !job.stop && kvmActive && !kvmAway && !document.hidden) {
      const part = text.slice(n, n + KVM_PASTE_CHUNK);
      kvmPush({ t: "tx", text: part });
      await kvmQueueIdle();
      if (!kvmActive || kvmAway) break;
      n += part.length;
      t.update(`輸入中… ${n}／${text.length}（按「全部放開」可停止）`);
    }
  } finally {
    kvmPasting = null;
    if (n === text.length && !kvmAway) t.update(`已輸入 ${n} 個字`, { kind: "ok", ttl: 2500 });
    else t.update(`已停止，大約輸入了 ${n}／${text.length} 個字`, { kind: "warn", ttl: 6000 });
  }
}
const pasteDlg = tbDialog("#dlg-paste", {
  onAccept: () => {
    const text = $("paste-text").value.replace(/\r\n?/g, "\n");
    const bad = [...new Set([...text].filter((ch) => !kvmCharCodes(ch)))];
    const err = !text ? "先輸入文字。"
      : bad.length ? `這些字打不出來：${bad.slice(0, 8).join(" ")}`
      : kvmCaps ? "SUT 的 Caps Lock 開著，大小寫會相反。先關掉再輸入。" : "";
    $("paste-err").textContent = err; $("paste-err").hidden = !err;
    if (err) return false;
    $("paste-text").value = "";          // 可能是密碼，不留在頁面上
    kvmPasteRun(text);
    return true;
  },
  beforeClose: () => { $("paste-text").value = ""; return true; },
});
$("kvm-paste").addEventListener("click", () => {
  if (kvmPasting) { toast("還在輸入上一段文字", "warn"); return; }
  if (!kvmCanText) { toast("背景服務還是舊版：從 Hub 重開 KVM Scope 後再貼上", "warn", 6000); return; }
  kvmReleaseAll();
  $("paste-err").hidden = true;
  pasteDlg.open();
});

/* 畫面轉文字：在影像上拉一個框，後端只讀那一塊。選取時鍵盤和滑鼠都不送到 SUT。 */
const textDlg = tbDialog("#dlg-text", {
  // 在 Hub 的內嵌頁裡剪貼簿 API 可能被擋，所以先用選取再複製
  onAccept: () => {
    $("text-out").select();
    if (document.execCommand("copy")) toast("已複製", "ok", 1800); else TbKit.copy($("text-out").value);
    return true;
  },
});
var textSel = null;
function textSelEnd() {
  if (!textSel) return;
  textSel.el.remove(); textSel = null;
  window.removeEventListener("keydown", textSelKey, true);
  window.removeEventListener("keyup", textSelKey, true);
  window.removeEventListener("resize", textSelEnd);
}
function textSelKey(e) {
  e.preventDefault(); e.stopImmediatePropagation();
  if (e.type === "keydown" && e.key === "Escape") textSelEnd();
}
function textSelStart() {
  if (textSel) { textSelEnd(); return; }
  const node = $("vid-canvas").classList.contains("tb-hidden") ? $("vid-img") : $("vid-canvas");
  const [nw, nh] = vidNaturalSize(node);
  if (node.classList.contains("tb-hidden") || !nw) { toast("先開啟畫面", "warn"); return; }
  kvmReleaseAll();
  const r = node.getBoundingClientRect(), box = $("vid-box").getBoundingClientRect();
  const left = Math.max(r.left, box.left), top = Math.max(r.top, box.top);
  const right = Math.min(r.right, box.right), bottom = Math.min(r.bottom, box.bottom);
  const el = document.createElement("div"), mark = document.createElement("div");
  el.className = "ba-textsel"; mark.className = "ba-textsel__box";
  el.append(mark);
  Object.assign(el.style, { left: left + "px", top: top + "px", width: right - left + "px", height: bottom - top + "px" });
  document.body.append(el);
  textSel = { el };
  window.addEventListener("keydown", textSelKey, true);
  window.addEventListener("keyup", textSelKey, true);
  window.addEventListener("resize", textSelEnd);
  toast("拖曳框住要轉成文字的範圍，Esc 取消", "info", 3000);
  let from = null;
  const at = (e) => ({ x: Math.min(right, Math.max(left, e.clientX)), y: Math.min(bottom, Math.max(top, e.clientY)) });
  const rect = (a, b) => ({ x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(a.x - b.x), h: Math.abs(a.y - b.y) });
  el.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault(); el.setPointerCapture(e.pointerId); from = at(e);
  });
  el.addEventListener("pointermove", (e) => {
    if (!from) return;
    const s = rect(from, at(e));
    Object.assign(mark.style, { display: "block", left: s.x - left + "px", top: s.y - top + "px", width: s.w + "px", height: s.h + "px" });
  });
  el.addEventListener("pointerup", (e) => {
    if (!from) return;
    const s = rect(from, at(e)); from = null;
    if (s.w < 8 || s.h < 8) { mark.style.display = "none"; return; }   // 只是點一下：留著讓他重拉
    const kx = nw / r.width, ky = nh / r.height;
    textSelEnd();
    textRead([Math.round((s.x - r.left) * kx), Math.round((s.y - r.top) * ky),
      Math.max(4, Math.round(s.w * kx)), Math.max(4, Math.round(s.h * ky))]);
  });
  el.addEventListener("pointercancel", () => { from = null; mark.style.display = "none"; });
}
async function textRead(region) {
  const t = tbToast("讀取文字中…", { kind: "load", ttl: 0 });
  try {
    const out = await post("/api/video/text", { region });
    t.close();
    if (!out.text) { toast("這一塊沒有讀到文字", "warn"); return; }
    $("text-out").value = out.text;
    textDlg.open();
  } catch (err) {
    t.close();
    if (/ROUTE_NOT_FOUND/.test(String(err.code || err.message || err))) toast("背景服務還是舊版：從 Hub 重開 KVM Scope 後再試", "warn", 6000);
    else if (/OCR_NOT_INSTALLED/.test(String(err.message))) ocrOpen();
    else fail(err);
  }
}
for (const id of ["vid-text", "kvm-text"]) $(id).addEventListener("click", textSelStart);

/* 錄影：服務把擷取卡的畫面直接存檔，這一頁關掉也會繼續錄，所以狀態以服務為準。 */
var recOn = false, recNoted = "";
function recShow(r, state) {
  const was = recOn;
  recOn = !!(r && r.recording);
  for (const b of document.querySelectorAll("[data-rec]")) {
    b.classList.toggle("tb-hidden", !r || state === "closed");
    if (b.dataset.rec !== "toggle") continue;
    b.classList.toggle("tb-btn--danger", recOn);
    b.firstElementChild.className = "tb-dot" + (recOn ? " tb-dot--danger" : "");
    const s = recOn ? Math.floor(r.seconds) : 0;
    b.lastElementChild.textContent = recOn ? `停止 ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "錄影";
  }
  // 空間不夠、寫入失敗時服務會自己停，要講出來。
  if (was && !recOn && r && r.note && r.note !== "已停止" && r.note !== recNoted) { recNoted = r.note; toast(r.note, "warn", 8000); }
}
// 操作中不開資料夾：跳出視窗會把鍵盤搶走。
function recSaved(text) {
  toast(text, "", 6000);
  if (!kvmActive && !document.fullscreenElement) post("/api/video/record/folder", {}).catch(() => {});
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-rec]");
  if (!b) return;
  b.disabled = true;
  try {
    if (b.dataset.rec === "recent") {
      const out = await post("/api/video/record/recent", {});
      recSaved(`已把前 ${Math.round(out.seconds)} 秒存成 ${out.file}`);
    } else if (recOn) {
      const out = await post("/api/video/record/stop", {});
      recShow(out, "running");
      recSaved(`已存成 ${out.files.join("、")}`);
    } else {
      recNoted = "";
      recShow(await post("/api/video/record/start", {}), "running");
    }
  } catch (err) { fail(err); }
  b.disabled = false;
});

/* 聽 SUT 的聲音：由服務播放，不經過瀏覽器，所以在 Hub 裡也不需要麥克風權限。 */
var listenOn = false, listenAt = 0;
function listenShow(a, state) {
  const was = listenOn;
  listenOn = !!(a && a.listening);
  for (const b of document.querySelectorAll("[data-listen]")) {
    b.classList.toggle("tb-hidden", !a || state === "closed");
    b.setAttribute("aria-pressed", listenOn ? "true" : "false");
    b.firstElementChild.className = "tb-dot" + (listenOn ? (a.heard ? " tb-dot--ok" : " tb-dot--warn") : "");
    b.lastElementChild.textContent = listenOn ? "關閉聲音" : "聲音";
  }
  if (was && !listenOn && a && a.error) toast(a.error, "warn", 8000);
  if (listenOn && listenAt && !a.heard && Date.now() - listenAt > 8000) {
    toast("還沒有聽到聲音：SUT 的播放裝置要選 HDMI，並播放一段聲音試試", "", 8000);
    listenAt = 0;
  }
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-listen]");
  if (!b) return;
  b.disabled = true;
  try {
    const on = !listenOn;
    listenAt = on ? Date.now() : 0;
    listenShow(await post("/api/video/audio", { on }), "running");
  } catch (err) { fail(err); }
  b.disabled = false;
});

/* 全螢幕控制列：滑鼠停在最上緣一下才滑出，拖曳中不出現；離開控制列就收回。 */
var fsPeekTimer = null;
function fsPeek(on) {
  clearTimeout(fsPeekTimer); fsPeekTimer = null;
  $("fs-bar").classList.toggle("is-open", on);
}
$("vid-box").addEventListener("mousemove", (e) => {
  if (document.fullscreenElement !== $("vid-box")) return;
  const bar = $("fs-bar");
  if (bar.classList.contains("is-open")) {
    if (!bar.contains(e.target) && e.clientY > bar.getBoundingClientRect().bottom + 12) fsPeek(false);
  } else if (e.clientY <= 3 && !kvmButtons && !kvmDrag) {
    if (!fsPeekTimer) fsPeekTimer = setTimeout(() => fsPeek(true), 200);
  } else if (fsPeekTimer) { clearTimeout(fsPeekTimer); fsPeekTimer = null; }
});
document.addEventListener("fullscreenchange", () => {
  fsPeek(false); kvmShowKeys(kvmKeysWanted());
  kvmPanelHome();
});
kvmPanelHome();

function kvmPush(ev) {
  if (!kvmActive || kvmAway) return;
  const tail = kvmQueue[kvmQueue.length - 1];
  if (ev.t === "mm" && kvmQueue.length && tail.t === "mm") kvmQueue[kvmQueue.length - 1] = ev;
  else if (ev.t === "mr" && kvmQueue.length && tail.t === "mr") { tail.dx += ev.dx; tail.dy += ev.dy; }
  else kvmQueue.push(ev);
  kvmFlush();
}
async function kvmFlush() {
  if (kvmSending || !kvmQueue.length || !kvmActive) return;
  kvmSending = true;
  const batch = kvmQueue.splice(0, 200), rec = stutterRec, from = rec ? stutterNow() : 0;
  try {
    await post("/api/kvm/input", { events: batch });
    if (rec && rec === stutterRec && rec.posts.length < 20000) rec.posts.push([from, stutterNow() - from]);
  } catch (err) {
    kvmSending = false;
    const msg = err.message;
    if (/^HID_(DISCONNECTED|NO_RESPONSE|QUEUE_FULL)/.test(msg)) {
      // 模組暫時不在：不結束操作，kvmRefresh 每秒看它回來了沒
      kvmAway = true; kvmQueue = []; kvmHeld.clear(); kvmSynthMods.clear(); kvmButtons = 0;
      kvmRel.lost();
      kvmPressReset();
      kvmStopHb();
      kvmRefresh();
      return;
    }
    kvmErr = msg.startsWith("KVM_NOT_ACTIVE") ? "操作已在服務端結束（權限被收回、服務重開，或其他分頁結束了操作）。" : "操作已結束：" + msg;
    await kvmStop("error");
    kvmRefresh();
    return;
  }
  kvmSending = false;
  if (kvmQueue.length) kvmFlush();
}
function kvmReleaseAll() {
  if (!kvmActive) return;
  kvmPressReset();
  kvmHeld.clear(); kvmSynthMods.clear(); kvmButtons = 0;
  kvmStopHb();
  kvmRel.drop();
  kvmPush({ t: "ra" });
}
function kvmStartHb() {
  if (!kvmHbTimer) kvmHbTimer = setInterval(() => { if (kvmHeld.size || kvmButtons) kvmPush({ t: "hb" }); else kvmStopHb(); }, 1000);
}
function kvmStopHb() { if (kvmHbTimer) { clearInterval(kvmHbTimer); kvmHbTimer = null; } }

/* 鍵盤：操作中整頁攔截。e.code 是實體鍵位置；少數虛擬鍵盤不給 code 就從 e.key 推回。
 * 修飾鍵沒有自己的 keydown 時，依 ctrlKey/shiftKey/altKey/metaKey 補送，主鍵放開後一起放開。 */
var KVM_NAMED = new Set(["Enter", "Escape", "Tab", "Backspace", "Delete", "Insert", "Home", "End", "PageUp", "PageDown",
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "CapsLock", "PrintScreen", "ScrollLock", "Pause", "ContextMenu", "NumLock"]);
var KVM_MODS = [["ctrlKey", "ControlLeft", "ControlRight"], ["shiftKey", "ShiftLeft", "ShiftRight"],
  ["altKey", "AltLeft", "AltRight"], ["metaKey", "MetaLeft", "MetaRight"]];
function kvmCodeOf(e) {
  if (e.code && !KVM_SKIP_CODES.has(e.code)) return e.code;
  const k = e.key || "";
  if (/^[a-z]$/i.test(k)) return "Key" + k.toUpperCase();
  if (/^[0-9]$/.test(k)) return "Digit" + k;
  if (k === " ") return "Space";
  if (/^F([1-9]|1[0-2])$/.test(k) || KVM_NAMED.has(k)) return k;
  return "";
}
function kvmIsMod(code) { return /^(Control|Shift|Alt|Meta)(Left|Right)$/.test(code); }
/* 選單、對話框和這個頁面的輸入框（搜尋 log、Console）自己用鍵盤；點一下畫面就換回 SUT。 */
function kvmInUi(e) { return e.target && e.target.closest && e.target.closest(".tb-menu, dialog, textarea, select, input:not([type=checkbox]):not([type=radio])"); }
document.addEventListener("keydown", (e) => {
  if (!kvmGrab() || kvmInUi(e)) return;
  const code = kvmCodeOf(e);
  if (!code) return;
  e.preventDefault(); e.stopPropagation();
  if (e.repeat && kvmHeld.has(code)) return;
  if (!kvmIsMod(code)) {
    for (const [flag, left, right] of KVM_MODS) {
      if (e[flag] && !kvmHeld.has(left) && !kvmHeld.has(right)) { kvmHeld.add(left); kvmSynthMods.add(left); kvmPush({ t: "kd", code: left }); }
    }
  }
  kvmHeld.add(code);
  if ($("kvm-phys-repeat").checked && !kvmIsMod(code) && !KVM_NO_REPEAT.has(code)) { kvmTapped.add(code); kvmRepeatKey(code); }
  else kvmPush({ t: "kd", code });
  kvmStartHb();
}, true);
document.addEventListener("keyup", (e) => {
  if (!kvmGrab() || (kvmInUi(e) && !kvmHeld.has(kvmCodeOf(e)))) return;     // 按著時跳進輸入框，放開還是要送
  const code = kvmCodeOf(e);
  if (!code) return;
  e.preventDefault(); e.stopPropagation();
  kvmHeld.delete(code); kvmSynthMods.delete(code);
  if (kvmTapped.delete(code)) kvmRepeats.delete(code);      // 連按的鍵每一下都會自己放開
  else kvmPush({ t: "ku", code });
  if (!kvmIsMod(code)) { for (const m of kvmSynthMods) { kvmHeld.delete(m); kvmPush({ t: "ku", code: m }); } kvmSynthMods.clear(); }
}, true);

/* 滑鼠：扣掉 object-fit 黑邊後換算 0..4095（畫面可能是 <img> 或播放器的 <canvas>） */
function kvmPos(e, clamp) {
  const node = e.currentTarget;
  const r = node.getBoundingClientRect();
  const [nw0, nh0] = vidNaturalSize(node);
  const nw = nw0 || r.width, nh = nh0 || r.height;
  const scale = Math.min(r.width / nw, r.height / nh);
  const w = nw * scale, h = nh * scale;
  const left = r.left + (r.width - w) / 2, top = r.top + (r.height - h) / 2;
  const fx = (e.clientX - left) / w, fy = (e.clientY - top) / h;
  const in01 = (v) => Math.max(0, Math.min(1, v));
  if (clamp) return { x: in01(fx) * 4095, y: in01(fy) * 4095 };      // 黑邊當成影像邊緣
  if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return null;
  return { x: Math.round(fx * 4095), y: Math.round(fy * 4095) };
}
var kvmMoveRaf = 0, kvmMoveLast = null;
/* 相對滑鼠（BIOS Setup）：BIOS 只收相對位移，也不回報游標在哪，只能自己記帳。
 * 記帳會壞：滑鼠離開影像時的位移、BIOS 游標撞到邊、AI 動過游標，都會讓兩邊對不上。
 * 所以每次離開影像都重新對齊：先推到左上角（一定停在 0,0），等 BIOS 處理完，再移回離開的位置。
 * 在離開時做，下次進來就能直接跟著走；第一次進來或不知道游標在哪時，才在進入時對齊。
 * 等待不能省：BIOS 會把同一輪收到的位移相加才套用邊界，連著送會抵銷掉。
 * push({t:"mr"…}) 送位移；settled() 在送完且 BIOS 處理過後完成。座標都是影格像素。 */
function relPointer(push, settled) {
  let pos = null, target = null, size = "", scale = { x: 1, y: 1 }, run = 0, aligning = false, waiting = [];
  function send() {
    const dx = Math.trunc((target.x - pos.x) / scale.x), dy = Math.trunc((target.y - pos.y) / scale.y);
    if (!dx && !dy) return;
    pos = { x: pos.x + dx * scale.x, y: pos.y + dy * scale.y };      // 不足 1 單位的留在帳上
    push({ t: "mr", dx, dy });
  }
  async function align(w, h) {
    const mine = ++run;
    aligning = true;
    push({ t: "mr", dx: -Math.ceil(w / scale.x + 100), dy: -Math.ceil(h / scale.y + 100) });
    await settled();
    if (mine !== run) return;
    aligning = false;
    pos = { x: 0, y: 0 };
    send();
    for (const fn of waiting.splice(0)) fn();
  }
  return {
    move(p, w, h) {
      target = p;
      if (size !== w + "x" + h) { size = w + "x" + h; this.lost(); }
      if (aligning) return;
      if (pos) send(); else align(w, h);
    },
    /* 按鍵和滾輪：對齊中就等對齊完再送，不然會按在左上角。 */
    then(fn) { if (aligning) waiting.push(fn); else fn(); },
    /* 滑鼠離開影像：趁現在對齊，下次進來就不用等。對齊中就讓它做完。 */
    leave() { if (pos && !aligning) align(...size.split("x").map(Number)); },
    /* 放開所有按鍵：還在等的點擊不送了，游標的位置沒有變。 */
    drop() { waiting = []; },
    /* 不再知道游標在哪：下次移動時重新對齊。 */
    lost() { run++; aligning = false; pos = null; waiting = []; },
    setScale(x, y) { scale = { x, y }; this.lost(); },
    at(x, y) { this.lost(); pos = { x, y }; },
    /* 帳上的位置；對齊中或不知道時是 null。 */
    where() { return aligning || !pos ? null : { x: pos.x, y: pos.y }; },
    /* 從畫面看到游標其實在 (x, y)：改帳，並補上到目標的位移。 */
    fix(x, y) { if (aligning || !pos) return; pos = { x, y }; send(); },
  };
}
/* 看畫面校正 BIOS 滑鼠。SUT 忙的時候會漏收位移，它不會說，只有畫面看得出來。
 * 游標停下來後抓一張影格，找出游標實際在哪，和帳上差太多就改帳並補一段位移，不用繞左上角。
 * 游標的樣子從兩張影格學來；沒把握（找不到、有兩個像的、畫面還在變）就不動。
 * 影格是 { w, h, g }，g 是灰階；游標樣子是一串 [dx, dy, 灰階]，暗的和亮的各一組。 */
function ptrLearn(a, b, p, q) {
  if (a.w !== b.w || a.h !== b.h) return null;
  if (Math.abs(p.x - q.x) < 48 && Math.abs(p.y - q.y) < 48) return null;      // 太近，新舊游標會疊在一起
  const px = Math.round(p.x), py = Math.round(p.y), qx = Math.round(q.x), qy = Math.round(q.y), pts = [];
  const inside = (x, y) => x >= 0 && y >= 0 && x < a.w && y < a.h;
  for (let dy = -6; dy < 40; dy++) {
    const row = [];
    let first = -1, last = -1;
    for (let dx = -6; dx < 40; dx++) {
      if (!inside(px + dx, py + dy) || !inside(qx + dx, qy + dy)) continue;
      const i = (py + dy) * a.w + px + dx, j = (qy + dy) * a.w + qx + dx;
      if (Math.abs(b.g[j] - a.g[i]) >= 25) continue;
      // 前後兩個位置長得一樣，而且都和沒有游標時不同，才是游標
      if (Math.abs(b.g[j] - a.g[j]) > 40 && Math.abs(a.g[i] - b.g[i]) > 40) { if (first < 0) first = row.length; last = row.length; }
      row.push([dx, dy, (a.g[i] + b.g[j]) >> 1]);
    }
    if (first >= 0) pts.push(...row.slice(first, last + 1));      // 白底上的白色游標只看得到框，框裡面也算
  }
  if (pts.length < 30) return null;
  const split = () => {
    const vs = pts.map((t) => t[2]), lo = Math.min(...vs), hi = Math.max(...vs), mid = (lo + hi) / 2;
    const dark = pts.filter((t) => t[2] < mid), light = pts.filter((t) => t[2] >= mid);
    return hi - lo < 60 || dark.length < 8 || light.length < 8 ? null : { dark, light };
  };
  const tpl = split();
  if (tpl) return tpl;
  // 深色底上的黑框看不出來，只剩一種亮度：把緊貼著的一圈也算進去，才有輪廓可以比對
  const have = new Set(pts.map((t) => t[0] + "," + t[1]));
  for (const [x, y] of [...pts]) {
    for (const [dx, dy] of [[x - 1, y], [x + 1, y], [x, y - 1], [x, y + 1]]) {
      if (have.has(dx + "," + dy) || !inside(px + dx, py + dy) || !inside(qx + dx, qy + dy)) continue;
      const u = a.g[(py + dy) * a.w + px + dx], v = b.g[(qy + dy) * a.w + qx + dx];
      if (Math.abs(u - v) < 25) { have.add(dx + "," + dy); pts.push([dx, dy, (u + v) >> 1]); }
    }
  }
  return split();
}
/* 游標在影格的哪裡。clear＝只有一個地方像，才能拿來校正。 */
function ptrFind(f, tpl) {
  const all = [...tpl.dark, ...tpl.light], xs = all.map((t) => t[0]), ys = all.map((t) => t[1]);
  const x0 = -Math.min(...xs), x1 = f.w - Math.max(...xs), y0 = -Math.min(...ys), y1 = f.h - Math.max(...ys);
  const groups = [tpl.dark, tpl.light].map((g) => ({ at: g.map((t) => t[1] * f.w + t[0]), v: g.map((t) => t[2]), max: g.length * 30 }));
  const [A, B] = groups, hits = [];
  for (let y = Math.max(0, y0); y < Math.min(f.h, y1); y++) {
    for (let x = Math.max(0, x0); x < Math.min(f.w, x1); x++) {
      const o = y * f.w + x;
      let bad = false, score = 0;
      for (let k = 0; k < 4 && !bad; k++) bad = Math.abs(f.g[o + A.at[k]] - A.v[k]) > 75 || Math.abs(f.g[o + B.at[k]] - B.v[k]) > 75;
      for (const g of bad ? [] : groups) {
        let sum = 0;
        for (let k = 0; k < g.at.length && sum <= g.max; k++) sum += Math.abs(f.g[o + g.at[k]] - g.v[k]);
        if (sum > g.max) { bad = true; break; }
        score += sum / g.max;
      }
      if (!bad) hits.push({ x, y, score });
    }
  }
  if (!hits.length) return null;
  const best = hits.reduce((m, t) => (t.score < m.score ? t : m));
  return { x: best.x, y: best.y, clear: hits.every((t) => Math.abs(t.x - best.x) <= 4 && Math.abs(t.y - best.y) <= 4) };
}
var ptrTpl = null, ptrPrev = null, ptrTimer = 0, ptrRun = 0, ptrMiss = 0, ptrTries = 0, ptrFrom = null;
function ptrReset() { ptrTpl = ptrPrev = ptrFrom = null; ptrMiss = ptrTries = 0; ptrRun++; clearTimeout(ptrTimer); }
function ptrLater() { ptrRun++; clearTimeout(ptrTimer); ptrTimer = setTimeout(() => ptrCheck().catch(() => { /* 抓不到影格就下次再看 */ }), 400); }
async function ptrFrame() {
  const pic = await createImageBitmap(await kvmFrameBlob()), w = pic.width, h = pic.height;
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(pic, 0, 0); pic.close();
  const d = ctx.getImageData(0, 0, w, h).data, g = new Uint8Array(w * h);
  for (let i = 0, k = 0; i < g.length; i++, k += 4) g[i] = (d[k] * 77 + d[k + 1] * 150 + d[k + 2] * 29) >> 8;
  return { w, h, g };
}
async function ptrCheck() {
  const run = ptrRun, ready = () => run === ptrRun && kvmGrab() && kvmRelMode && !kvmButtons && !kvmAway && !document.hidden;
  if (!ready() || !vidLast || vidLast.state !== "running") return;
  await kvmQueueIdle();
  const at = kvmRel.where(), near = (a, b, d) => Math.abs(a.x - b.x) <= d && Math.abs(a.y - b.y) <= d;
  if (!ready() || !at) return;
  const f = await ptrFrame();
  if (!ready() || kvmRelFrameSize().join() !== [f.w, f.h].join()) return;
  if (!ptrTpl) {
    if (ptrPrev) ptrTpl = ptrLearn(ptrPrev.f, f, ptrPrev.at, at);
    ptrPrev = ptrTpl ? null : { f, at };
    return;
  }
  const hit = ptrFind(f, ptrTpl);
  if (!hit) {
    if (++ptrMiss >= 4) { ptrMiss = 0; ptrTpl = null; ptrPrev = { f, at }; }     // 換了畫面，游標可能長得不一樣：重新學
    return;
  }
  ptrMiss = 0;
  if (!hit.clear || near(hit, at, 6)) return;
  await kvmSleep(250);                        // 可能只是還沒收完：再看一次，停在同一個地方才算
  const again = ready() && ptrFind(await ptrFrame(), ptrTpl);
  if (!ready()) return;
  if (!again || !again.clear || !near(again, hit, 2)) { ptrLater(); return; }
  if (ptrTries >= 3 || (ptrFrom && near(ptrFrom, hit, 3))) { ptrReset(); kvmRel.lost(); return; }     // 補了也沒動：認錯了或 SUT 不收，下次移動重新對齊
  ptrTries++; ptrFrom = hit;
  kvmRel.fix(hit.x, hit.y);
}
var kvmRelMode = false, kvmAiMouse = 0;
var kvmRel = relPointer((ev) => { kvmPush(ev); ptrLater(); }, async () => { await kvmQueueIdle(); await kvmSleep(320); });
function kvmRelScaleLoad() {
  let v = null;
  ptrReset();
  try { v = JSON.parse(localStorage.getItem("kvm-rel-scale." + sutId)); } catch { /* 沒存過 */ }
  kvmRel.setScale((v && v.x) || 1, (v && v.y) || 1);
}
function kvmRelSet(on) {
  kvmRelMode = on;
  try { localStorage.setItem("kvm-rel-mode", on ? "1" : "0"); } catch { /* 無 localStorage 就用預設 */ }
  document.querySelectorAll("#kvm-mouse [data-rel]").forEach((b) => b.setAttribute("aria-pressed", (b.dataset.rel === "1") === on ? "true" : "false"));
  $("kvm-recenter").classList.toggle("tb-hidden", !on);
  kvmRel.lost();
}
try { kvmRelSet(localStorage.getItem("kvm-rel-mode") === "1"); } catch { kvmRelSet(false); }
/* 自動選滑鼠模式：讀一次畫面，確定是 BIOS Setup 或作業系統才切，認不出來就維持原樣。
 * 只在開始操作、滑鼠回到畫面、解析度改變時讀，不一直讀。 */
var kvmAuto = lsGet("kvm.mouseAuto") !== "0", kvmAutoAt = 0, kvmAutoBusy = false, kvmAutoSize = "";
function kvmAutoPick(r) {
  if (!r || !r.stable) return null;
  if ((r.kind === "bios" && r.confidence >= 0.5) || r.kind === "boot_menu") return true;
  return r.kind === "os" ? false : null;
}
function kvmAutoShow() {
  $("kvm-mouse-auto").setAttribute("aria-pressed", kvmAuto ? "true" : "false");
  $("kvm-mouse").classList.toggle("is-auto", kvmAuto);
}
async function kvmMouseAuto(tell) {
  if (!kvmGrab() || !kvmAuto || kvmAutoBusy || !vidLast || vidLast.state !== "running") return;
  kvmAutoBusy = true; kvmAutoAt = Date.now();
  try {
    const rel = kvmAutoPick(await post("/api/screen/read", { settle_ms: 200, timeout_ms: 2000 }));
    if (rel !== null && rel !== kvmRelMode && kvmAuto && kvmGrab() && !kvmButtons) kvmRelSet(rel);
    else if (rel === null && tell) toast("認不出是 BIOS 還是作業系統，先維持目前的滑鼠模式", "info", 4000);
  } catch (err) {
    if (tell) toast(/^OCR_NOT_INSTALLED/.test(err.message) ? "自動選滑鼠模式需要文字辨識：到 設定 › 模組狀態 安裝" : "現在讀不到畫面，先維持目前的滑鼠模式", "warn", 5000);
  } finally { kvmAutoBusy = false; }
}
$("kvm-mouse-auto").addEventListener("click", () => { kvmAuto = true; lsSet("kvm.mouseAuto", null); kvmAutoShow(); kvmMouseAuto(true); });
kvmAutoShow();
document.querySelectorAll("#kvm-mouse [data-rel]").forEach((b) => b.addEventListener("click", () => {
  kvmReleaseAll();
  kvmAuto = false; lsSet("kvm.mouseAuto", "0"); kvmAutoShow();        // 自己選了就不再自動切
  kvmRelSet(b.dataset.rel === "1");
}));
/* 對準游標：平常離開影像就會自動對齊，這裡再用畫面量出 BIOS 游標一單位走幾個像素
 * （不一定是 1:1），之後照這個比例換算。釘左上角 → 退讓 60 → 再移一大段，比對影格。 */
function kvmSleep(ms) { return new Promise((r) => setTimeout(r, ms)); }
function kvmQueueIdle() {
  return new Promise((r) => {
    (function chk() { if (!kvmQueue.length && !kvmSending) r(); else setTimeout(chk, 40); })();
  });
}
async function kvmFrameBlob() {
  const res = await fetch(`/api/video/frame?ts=${Date.now()}`, { headers: { "X-Toolbox-Request": "1" } });
  if (!res.ok) throw new Error("抓影格失敗 " + res.status);
  return await res.blob();
}
async function kvmCursorDiff(b1, b2) {
  const [i1, i2] = await Promise.all([createImageBitmap(b1), createImageBitmap(b2)]);
  const w = Math.min(i1.width, i2.width) >> 1, h = Math.min(i1.height, i2.height) >> 1;  // 半幅比對就夠
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  const g = c.getContext("2d", { willReadFrequently: true });
  g.drawImage(i1, 0, 0, w, h);
  const d1 = g.getImageData(0, 0, w, h).data;
  g.drawImage(i2, 0, 0, w, h);
  const d2 = g.getImageData(0, 0, w, h).data;
  let x1 = w, y1 = h, x2 = -1, y2 = -1;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      if (Math.abs(d1[i] - d2[i]) + Math.abs(d1[i + 1] - d2[i + 1]) + Math.abs(d1[i + 2] - d2[i + 2]) > 90) {
        if (x < x1) x1 = x; if (x > x2) x2 = x; if (y < y1) y1 = y; if (y > y2) y2 = y;
      }
    }
  }
  if (x2 < 0) return null;
  return { x1: x1 * 2, y1: y1 * 2, x2: (x2 + 1) * 2, y2: (y2 + 1) * 2 };  // 換回全解析度影格像素
}
$("kvm-recenter").addEventListener("click", async () => {
  if (!kvmActive) { toast("先按開始操作"); return; }
  const btn = $("kvm-recenter");
  if (btn.disabled) return;
  btn.disabled = true;
  kvmRel.lost();
  try {
    kvmPush({ t: "mr", dx: -4000, dy: -4000 });   // 釘到左上角外（比任何邊緣都遠）
    await kvmQueueIdle(); await kvmSleep(600);
    const f0 = await kvmFrameBlob();
    kvmPush({ t: "mr", dx: 60, dy: 60 });          // 退讓讓游標現身；分兩拍是必須的：相連 mr 會被佇列相加
    await kvmQueueIdle(); await kvmSleep(380);
    const f1 = await kvmFrameBlob(), a = await kvmCursorDiff(f0, f1);
    // 兩張都一樣＝沒看到游標；差太大一塊＝畫面自己在變。兩種都不知道游標在哪，不能當成對準。
    if (!a) toast("沒有對準：畫面上找不到游標。確認 SUT 在 BIOS Setup 且鍵鼠有連上，再按一次。", "warn", 6000);
    else if (a.x2 - a.x1 > 260 || a.y2 - a.y1 > 260) toast("沒有對準：畫面正在變動，等它停下來再按一次。", "warn", 6000);
    else {
      const [w, h] = kvmRelFrameSize(), dx = Math.round(w * 0.35), dy = Math.round(h * 0.35);
      kvmPush({ t: "mr", dx, dy });
      await kvmQueueIdle(); await kvmSleep(380);
      const b = await kvmCursorDiff(f1, await kvmFrameBlob());
      const k = b && relScale((b.x2 - a.x2) / dx, (b.y2 - a.y2) / dy);
      if (!k) toast("沒有對準：量不出游標走了多遠，等畫面停下來再按一次。", "warn", 6000);
      else {
        try { localStorage.setItem("kvm-rel-scale." + sutId, JSON.stringify(k)); } catch { /* 這次有效就好 */ }
        kvmRel.setScale(k.x, k.y);
        kvmRel.at((60 + dx) * k.x, (60 + dy) * k.y);
        toast(k.x === 1 && k.y === 1 ? "已對準" : `已對準：BIOS 游標一單位走 ${k.x}×${k.y} 像素，之後照這個比例移動`, "ok", 4000);
      }
    }
  } catch (err) {
    toast("對位失敗：" + err.message + "（影格裝置有開嗎？）");
  } finally {
    btn.disabled = false;
  }
});
/* 量到的比例：不合理就不用；差 2% 以內當成 1:1（量測本身就有這點誤差）。 */
function relScale(x, y) {
  if (!(x >= 0.25 && x <= 4 && y >= 0.25 && y <= 4)) return null;
  const tidy = (v) => (Math.abs(v - 1) <= 0.02 ? 1 : Math.round(v * 1000) / 1000);
  return { x: tidy(x), y: tidy(y) };
}
function kvmRelFrameSize() {
  const node = $("vid-canvas").classList.contains("tb-hidden") ? $("vid-img") : $("vid-canvas");
  const r = node.getBoundingClientRect();
  const [nw, nh] = vidNaturalSize(node);
  return [nw || r.width || 1920, nh || r.height || 1080];
}
function kvmRelMove(e) {
  const p = kvmPos(e, true), [w, h] = kvmRelFrameSize();
  ptrTries = 0; ptrFrom = null;
  kvmRel.move({ x: p.x * w / 4095, y: p.y * h / 4095 }, w, h);
}
/* 鍵盤回到 SUT：離開輸入框；在 Hub 裡是內嵌頁，焦點可能還在外層。 */
function kvmTakeFocus() {
  const a = document.activeElement;
  if (a && a !== document.body && a.blur) a.blur();
  window.focus();
}
function kvmMouseSend(ev) { if (ev.rel) kvmRel.then(() => kvmPush(ev)); else kvmPush(ev); }
for (const surface of [$("vid-img"), $("vid-canvas")]) {
  surface.addEventListener("mousemove", (e) => {
    if (!kvmGrab()) return;
    if (kvmRelMode) {
      kvmRelMove(e);
      return;
    }
    kvmMoveLast = kvmPos(e);
    if (!kvmMoveRaf) kvmMoveRaf = requestAnimationFrame(() => { kvmMoveRaf = 0; if (kvmMoveLast) kvmPush({ t: "mm", x: kvmMoveLast.x, y: kvmMoveLast.y }); });
  });
  surface.addEventListener("mousedown", (e) => {
    const d = curSut();
    if (!kvmActive && e.button === 0 && d && canOperate(d.effective_permission)) {     // 點畫面＝開始操作；這一下不送給 SUT
      e.preventDefault(); kvmTakeFocus(); kvmStart();
      return;
    }
    if (!kvmGrab()) return;
    e.preventDefault(); kvmTakeFocus();
    if (kvmRelMode) kvmRelMove(e);
    else {
      const p = kvmPos(e);
      if (p) kvmPush({ t: "mm", x: p.x, y: p.y });
    }
    kvmButtons |= 1 << e.button;
    kvmMouseSend({ t: "mb", b: e.button, down: true, rel: kvmRelMode });
    kvmStartHb();
  });
  surface.addEventListener("contextmenu", (e) => { if (kvmGrab()) e.preventDefault(); });
  surface.addEventListener("dragstart", (e) => { if (kvmGrab()) e.preventDefault(); });
  surface.addEventListener("wheel", (e) => {
    if (!kvmGrab()) return;
    e.preventDefault();
    const steps = Math.max(-10, Math.min(10, Math.round(-e.deltaY / 100) || (e.deltaY > 0 ? -1 : 1)));
    kvmMouseSend({ t: "wh", d: steps, rel: kvmRelMode });
  }, { passive: false });
  // 拖曳中離開不算：按著按鍵時不能把游標拉到左上角。
  surface.addEventListener("mouseenter", () => { if (Date.now() - kvmAutoAt > 5000) kvmMouseAuto(); });
  surface.addEventListener("mouseleave", () => { if (!kvmButtons) kvmRel.leave(); });
}
window.addEventListener("mouseup", (e) => {
  if (!kvmActive || !(kvmButtons & (1 << e.button))) return;
  kvmButtons &= ~(1 << e.button);
  kvmMouseSend({ t: "mb", b: e.button, down: false, rel: kvmRelMode });
  if (!kvmButtons && e.target !== $("vid-img") && e.target !== $("vid-canvas")) kvmRel.leave();
});
window.addEventListener("blur", () => kvmReleaseAll());
document.addEventListener("visibilitychange", () => { if (document.hidden) { kvmReleaseAll(); kvmRel.lost(); } });
window.addEventListener("pagehide", () => {
  if (!kvmActive) return;
  fetch("/api/kvm/stop", { method: "POST", keepalive: true,
    headers: { "X-Toolbox-Request": "1", "Content-Type": "application/json" },
    body: JSON.stringify({ reason: "page_closed" }) }).catch(() => {});
});
/* 全螢幕＋操作中：瀏覽器的鍵盤鎖定讓 Esc、Win 等也能送到 SUT（長按 Esc 離開）。
 * 瀏覽器只准最外層的頁面鎖定；在 Hub 裡是內嵌頁，要請 Hub 代為鎖定，它會回覆有沒有成功。 */
var kvmLockAsk = 0;
function kvmLockShow(ok) {
  clearTimeout(kvmLockAsk); kvmLockAsk = 0;
  if (!kvmGrab() || !document.fullscreenElement) return;
  kvmLocked = ok;
  if (ok) toast("Esc 和 Win 鍵會送到 SUT；長按 Esc 離開全螢幕", "info", 4000);
  else toast("這裡攔不到 Esc 和 Win 鍵：請用「按鍵」面板送，或直接用瀏覽器分頁打開 KVM Scope 再全螢幕", "warn", 6000);
}
function kvmLockKeyboard() {
  if (!kvmGrab() || kvmLocked || kvmLockAsk || !document.fullscreenElement) return;
  if (window.parent !== window) {
    window.parent.postMessage({ type: "toolbox:keyboard-lock", on: true }, "*");
    kvmLockAsk = setTimeout(() => kvmLockShow(false), 1500);        // 舊版 Hub 不會回
  } else if (navigator.keyboard && navigator.keyboard.lock) navigator.keyboard.lock().then(() => kvmLockShow(true), () => kvmLockShow(false));
  else kvmLockShow(false);
}
function kvmUnlockKeyboard() {
  clearTimeout(kvmLockAsk); kvmLockAsk = 0;
  if (window.parent !== window) window.parent.postMessage({ type: "toolbox:keyboard-lock", on: false }, "*");
  else if (kvmLocked && navigator.keyboard && navigator.keyboard.unlock) navigator.keyboard.unlock();
  kvmLocked = false;
}
window.addEventListener("message", (e) => {
  if (e.source === window.parent && kvmLockAsk && e.data && e.data.type === "toolbox:keyboard-locked") kvmLockShow(e.data.ok === true);
});
document.addEventListener("fullscreenchange", () => { if (document.fullscreenElement) kvmLockKeyboard(); else kvmUnlockKeyboard(); });

async function kvmRcptPoll() {
  try {
    const r = await get(`/api/kvm/receipts?after=${kvmRcptSeq}&limit=60`);
    if (r.last_seq < kvmRcptSeq) kvmRcptRows = [];
    kvmRcptSeq = r.last_seq;
    if (!r.receipts.length) return;
    kvmRcptRows = kvmRcptRows.concat(r.receipts).slice(-30);
    $("kvm-receipts").textContent = kvmRcptRows.map((x) => {
      const t = fmtLogTime(x.t);
      if (x.kind === "keyboard") {
        const parts = [...x.mods, ...x.keys];
        return `${t}  鍵盤  ${parts.length ? parts.join(" + ") : "（全部放開）"}    ${x.frame}`;
      }
      const b = ["", "左", "右", "左+右", "中", "左+中", "右+中", "三鍵"][x.buttons & 7] || "";
      const wh = x.wheel ? `  滾輪 ${x.wheel > 127 ? x.wheel - 256 : x.wheel}` : "";
      return `${t}  滑鼠  (${x.x}, ${x.y})${b ? "  按著" + b + "鍵" : ""}${wh}    ${x.frame}`;
    }).join("\n");
    const box = $("kvm-receipts");
    box.scrollTop = box.scrollHeight;
  } catch { /* 下次再試 */ }
}

/* =====================================================================
 * 紀錄 › UART log
 * ===================================================================== */
let histSid = null;
let histRange = false;
const histFeed = freshOnly(async (cursor) => {
  if (!histSid || histRange) return { lines: [], status: histRange ? "正在看搜尋結果附近" : "" };
  const res = await get(`/api/log/tail?session_id=${enc(histSid)}&max_bytes=32768` + (cursor == null ? "" : `&cursor=${cursor}`));
  $("log-count").textContent = `共 ${fmtBytes(res.total)}` + (res.gaps && res.gaps.length ? ` · 中斷 ${res.gaps.length} 段` : "");
  const s = sessionsCache.find((x) => x.session_id === histSid);
  return { lines: res.lines.map(fmtLine), cursor: res.cursor, status: s && s.state === "active" ? "收集中" : "已結束" };
});
const hist = tbLogView("#hist-log", {
  key: "ba.hist", interval: 1000, rules: LOG_RULES, autoStart: false, emptyText: "選一段收集紀錄。",
  fetch: histFeed.fetch,
});
let sessionsCache = [];
async function fillSessionSelect() {
  const sel = $("log-session");
  try { sessionsCache = await get("/api/sessions"); } catch { return; }
  const rows = sessionsCache.slice(0, 100);
  const cur = sel.value || histSid;
  if (!rows.length) {
    const o = el("option", "", "還沒有收集紀錄"); o.value = "";
    sel.replaceChildren(o);
    return;
  }
  sel.replaceChildren(...rows.map((r) => {
    const d = suts.find((x) => x.sut_id === r.sut_id);
    const o = el("option", "", `${sutName(d) || r.sut_id} · ${r.kind === "console" ? "Console" : "log"} · ${fmtStamp(Date.parse(r.created_utc))} 起${r.state === "active" ? "（收集中）" : ""}`);
    o.value = r.session_id;
    return o;
  }));
  const mine = rows.find((r) => r.sut_id === sutId && r.state === "active");
  sel.value = cur && rows.some((r) => r.session_id === cur) ? cur : (mine || rows[0]).session_id;
  if (sel.value !== histSid) histReset(sel.value);
}
function histReset(sid) {
  hist.stop(); histFeed.renew(); hist.clear();
  histSid = sid || null; histRange = false;
  $("log-live").classList.add("tb-hidden");
  $("log-banner").classList.add("tb-hidden");
  $("log-results").classList.add("tb-hidden");
  $("log-count").textContent = "";
  if (histSid && curPage === "records") hist.start();
}
$("log-session").addEventListener("change", () => histReset($("log-session").value));
$("log-live").addEventListener("click", () => histReset(histSid));

function showBanner(text) {
  $("log-banner-text").textContent = text;
  $("log-banner").classList.toggle("tb-hidden", !text);
}
$("log-search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pattern = $("log-pattern").value.trim();
  if (!histSid || !pattern) return;
  try {
    const res = await get(`/api/log/search?session_id=${enc(histSid)}&pattern=${enc(pattern)}&max_matches=100`);
    const box = $("log-results");
    box.classList.remove("tb-hidden");
    box.open = true;
    $("log-results-sum").textContent = `整份搜尋「${pattern}」：${res.match_count} 筆` + (res.has_more ? "（只列前 100 筆）" : "");
    $("log-results-list").replaceChildren(...res.matches.slice(0, 100).map((m) => {
      const item = el("div", "tb-list__item");
      const main = el("div", "tb-list__main");
      main.append(el("div", "tb-list__sub tb-mono", fmtLogTime(m.t_ms)), el("code", "", m.text.slice(0, 300)));
      item.append(main, btn("看附近", "tb-btn--sm", () => viewAround(m.goffset, pattern)));
      return item;
    }));
    if (!res.matches.length) $("log-results-list").replaceChildren(el("div", "ba-empty", "沒有找到。"));
  } catch (err) { fail(err); }
});
async function viewAround(goffset, pattern) {
  try {
    const start = Math.max(0, goffset - 4096);
    const res = await get(`/api/log/range?session_id=${enc(histSid)}&start=${start}&length=32768`);
    hist.stop(); histFeed.renew(); hist.clear();
    histRange = true;
    hist.append(res.lines.map(fmtLine));
    // 用 log 檢視器自己的搜尋把關鍵字標出來並跳過去
    const box = $("hist-log");
    const q = box.querySelector(".tb-logview__bar input");
    const re = box.querySelector("[data-k=re]");
    let ok = true;
    try { new RegExp(pattern); } catch { ok = false; }
    if (re) re.setAttribute("aria-pressed", ok ? "true" : "false");
    if (q) { q.value = pattern; q.dispatchEvent(new Event("input")); }
    showBanner(`正在看搜尋結果附近的 ${res.lines.length} 行，不會自動更新。`);
    $("log-live").classList.remove("tb-hidden");
  } catch (err) { fail(err); }
}
tbMenu("#log-export", [
  { label: "純文字（.txt）", icon: "file-text", fmt: "txt" },
  { label: "JSON（含時間與位置）", icon: "file-code", fmt: "json" },
], { onSelect: async (it) => {
  if (!histSid) return;
  try {
    const res = await post("/api/log/export", { session_id: histSid, fmt: it.fmt });
    const name = res.path.split(/[\\/]/).pop();
    tbAlert({ title: "已匯出", html: `<p class="tb-dialog__msg">存在：<code>${esc(res.path)}</code></p>`
      + `<p class="tb-dialog__msg"><a class="tb-btn tb-btn--primary" href="/api/exports/${enc(name)}" download>${TbIcons.svg("download")}下載</a></p>`
      + `<p class="tb-field__hint">sha256 ${esc(res.sha256.slice(0, 16))}…</p>` });
  } catch (err) { fail(err); }
} });
tbMenu("#log-more", [
  { label: "完整性檢查", icon: "circle-check", onClick: async () => {
    if (!histSid) return;
    try {
      const res = await get(`/api/log/verify?session_id=${enc(histSid)}`);
      if (res.ok) toast(`完整性檢查通過（${res.chunks_checked} 段）`, "ok");
      else tbAlert({ title: "完整性檢查發現問題", message: `${res.problems.length} 筆：${JSON.stringify(res.problems.slice(0, 3))}` });
    } catch (err) { fail(err); }
  } },
  { label: "複製紀錄代號", icon: "copy", onClick: () => { if (histSid && navigator.clipboard) navigator.clipboard.writeText(histSid).then(() => toast("已複製", "ok", 1500)); } },
], { align: "end" });

/* ---------- 紀錄 › AI 活動 ---------- */
let actCursor = 0;
let actEvents = [];
const actChips = tbChips("#act-chips", { mode: "multi" });
$("act-chips").addEventListener("click", () => setTimeout(renderActivity, 0));
function fillActivitySutSelect() {
  const sel = $("act-sut");
  if (document.activeElement === sel) return;
  const current = sel.value || sutId || "mcp";
  const opts = [...suts.map((d) => { const o = el("option", "", sutName(d)); o.value = d.sut_id; return o; })];
  const m = el("option", "", "AI（不分 SUT）"); m.value = "mcp"; opts.push(m);
  sel.replaceChildren(...opts);
  sel.value = opts.some((o) => o.value === current) ? current : opts[0].value;
}
async function refreshActivity(reset) {
  const sut = $("act-sut").value;
  if (!sut) return;
  if (reset) { actCursor = 0; actEvents = []; }
  try {
    const res = await get(`/api/events?sut_id=${enc(sut)}&after_index=${actCursor}&limit=200`);
    if (res.events.length || reset) {
      actEvents = actEvents.concat(res.events.map((e) => ({ ...e, sut_id: sut }))).slice(-1000);
      actCursor = res.next_index !== undefined ? res.next_index : actCursor + res.events.length;
      renderActivity();
    }
  } catch { /* ignore transient */ }
}
function renderActivity() {
  const want = actChips.values();
  const rows = actEvents.filter((e) => !want.length || want.includes(eventCategory(e.type))).slice().reverse().slice(0, 300);
  renderTimeline($("act-list"), rows, want.length ? "沒有符合篩選的活動。" : "還沒有活動。");
}
$("act-sut").addEventListener("change", () => refreshActivity(true));

function recordsEnter() {
  fillSessionSelect().then(() => { if (histSid && !histRange) { hist.stop(); histFeed.renew(); hist.start(); } });
  fillActivitySutSelect();
  if (recTabs && recTabs.current() === "rec-ai") refreshActivity(true);
  if (recTabs && recTabs.current() === "rec-case") casesEnter();
}

/* ---------- 測試案例：存下來的畫面、正確答案、重跑評分 ---------- */
const CASE_ASK = { option: "某個選項", focus: "目前反白的選項", page: "只看頁面名稱" };
const CASE_FOCUS = { na: "不適用（用滑鼠操作的畫面）", yes: "有反白", no: "沒有反白" };
const CASE_REASON = { not_setup: "不是 BIOS Setup", boot_menu: "是開機選單", stalled: "畫面停住，是舊畫面", unstable: "畫面正在切換",
                      hidden: "被遮住或被切掉", missing_group: "看不到群組標題", ambiguous: "分不出是哪一個", other: "其他" };
const CASE_GOT = { ...CASE_REASON, unsure: "信心太低", no_page: "找不到頁面名稱", page_changed: "幾張畫面不是同一頁",
                   no_focus: "找不到反白", not_found: "找不到這個選項", ambiguous: "有好幾個同名的選項", doubt: "捲動前後對不起來",
                   extra: "畫面上沒有這一項", timeout: "模型判讀逾時", truncated: "模型回覆被截斷", bad_output: "模型回傳格式不符", too_large: "圖片超過單次上限" };
const CASE_FIELD = { page: "頁面", group: "群組", label: "選項", value: "目前值", focus: "焦點", reason: "拒答原因" };
const CASE_MODE = { ocr: "重新辨識", rules: "只跑規則", saved: "存檔當時", model: "本機模型", hybrid: "OCR＋模型" };
const CASE_SPLIT = { "": "未分組", dev: "開發", val: "驗證", blind: "盲測封存" };
const CASE_OUTCOME = { right: "正確", wrong: "答錯", refused: "讀得出卻沒答", overclaimed: "應拒答卻作答", extra: "多讀（畫面沒有）" };
let caseId = null, caseNow = null, caseFrame = 1, caseEdit = null, runPick = { old: null, new: null };
const caseErr = (err) => fail(/^ROUTE_NOT_FOUND/.test(err.message) ? new Error("服務還是舊版，重新啟動 KVM Scope 後才能用測試案例。") : new Error(err.message.replace(/^[A-Z_]+: /, "")));

function caseTarget(a) {          // 一題或一個回答的文字
  const name = [a.group, a.label].filter(Boolean).join(" > ");
  return a.ask === "page" ? "頁面名稱" : a.ask === "focus" ? "反白的選項" : name;
}
function caseSays(a) {
  if (a.decision === "abstain") return `無法確認（${CASE_GOT[a.reason] || a.reason}）`;
  const out = [a.page && `頁 ${a.page}`, [a.group, a.label].filter(Boolean).join(" > ")];
  if (a.label) out.push(`值 ${a.value || "（沒有）"}`);
  if (a.focus === "yes" || a.focus === "no") out.push(CASE_FOCUS[a.focus]);
  return out.filter(Boolean).join(" · ");
}
function caseAutoText(last) {       // 上一次建地圖存了多少
  if (!last) return "";
  if (last.running) return `正在存，已存 ${last.saved} 頁`;
  return "上次建地圖：" + [`存了 ${last.saved} 頁`, last.same ? `${last.same} 頁和確認過的一樣，沒有重存` : "",
    last.not_saved ? `${last.not_saved} 頁沒存成（${last.error}），地圖不受影響` : ""].filter(Boolean).join("，");
}
function caseModelFill(m) {
  if (!m) return;
  $("cm-url").value = m.base_url || "http://127.0.0.1:8080/v1";
  $("cm-model").value = m.model || "";
  $("cm-effort").value = m.reasoning_effort === undefined ? "off" : m.reasoning_effort;
  $("cm-timeout").value = m.timeout_sec || 20;
}
function caseModelBody() {
  return { base_url: $("cm-url").value.trim(), model: $("cm-model").value.trim(),
           reasoning_effort: $("cm-effort").value, timeout_sec: Number($("cm-timeout").value) || 20 };
}
async function casesEnter() {
  try {
    const r = await get("/api/cases");
    $("case-folder").textContent = r.folder;
    if (r.model && document.activeElement && !$("case-model-bar").contains(document.activeElement)) caseModelFill(r.model);
    $("case-count").textContent = r.cases.length ? `${r.cases.length} 個案例，${r.cases.reduce((n, c) => n + (c.answers || 0), 0)} 題`
      + (r.cases.some((c) => c.pending) ? `，另有 ${r.cases.reduce((n, c) => n + (c.pending || 0), 0)} 題待確認（不計分）` : "") : "";
    $("case-auto").checked = !!(r.auto && r.auto.on);
    $("case-auto-last").textContent = caseAutoText(r.auto && r.auto.last);
    if (!r.cases.some((c) => c.id === caseId)) caseId = (r.cases.find((c) => !c.damaged) || {}).id || null;
    $("case-list").replaceChildren(...r.cases.map((c) => {
      const b = el("button", "tb-list__item ba-case" + (c.id === caseId ? " is-active" : ""));
      b.type = "button";
      const main = el("span", "ba-case__main");
      main.append(el("b", "", c.name), el("span", "tb-small tb-muted", c.damaged || `${fmtStamp(c.created_utc_ms)} · ${c.frames} 張畫面` + (c.split ? ` · ${CASE_SPLIT[c.split] || c.split}` : "")));
      b.append(main, c.damaged ? badge("讀不出來", "danger") : c.split === "blind" ? badge("盲測封存", "warn")
        : c.pending ? badge(`${c.pending} 題待確認`, "warn")
        : c.answers ? badge(`${c.answers} 題`, "ok") : c.error ? badge("建地圖時停下", "danger") : badge("還沒標", "warn"));
      if (!c.damaged) b.addEventListener("click", () => { caseId = c.id; caseFrame = 1; caseEdit = null; casesEnter(); });
      return b;
    }));
    if (!r.cases.length) $("case-list").append(el("p", "tb-muted tb-small", "還沒有案例。到 工作台 › 畫面解析 按「存成測試案例」。"));
    if (caseEdit === null || !caseNow || caseNow.id !== caseId) await caseShow();
    caseWatch();
    if (!$("run-pane").hidden) await runsShow();
  } catch (err) { caseErr(err); }
}
async function caseShow() {
  const box = $("case-one");
  if (!caseId) { caseNow = null; box.replaceChildren(el("p", "tb-muted tb-small", "選一個案例來標正確答案。")); return; }
  const id = caseId;
  const c = await get(`/api/cases/${id}`);
  if (id !== caseId) return;
  caseNow = c;
  caseDraw();
}
function caseDraw() {
  const c = caseNow, box = $("case-one"), f = c.frames[caseFrame - 1];
  const headRow = el("div", "tb-row");
  const splitSel = el("select", "tb-select ba-w-auto");
  splitSel.setAttribute("aria-label", "案例分組");
  for (const [v, t] of Object.entries(CASE_SPLIT)) { const o = el("option", "", t); o.value = v; splitSel.append(o); }
  splitSel.value = c.split || "";
  splitSel.addEventListener("change", async () => {
    const val = splitSel.value;
    try { caseNow = await post(`/api/cases/${c.id}/update`, { split: val, revision: c.revision }); caseDraw(); casesEnter(); }
    catch (err) { splitSel.value = c.split || ""; caseErr(err); }
  });
  headRow.append(el("b", "", c.name), el("span", "tb-spacer"), splitSel,
    btn("改名", "tb-btn--sm", async () => {
      const name = await tbPrompt({ title: "案例名稱", label: "名稱", value: c.name });
      if (name) { try { await post(`/api/cases/${c.id}/update`, { name, revision: c.revision }); casesEnter(); caseShow(); } catch (err) { caseErr(err); } }
    }, "pencil"),
    btn("刪除", "tb-btn--sm", async () => {
      if (!await tbConfirm({ title: "刪除這個案例？", message: `「${c.name}」的 ${c.frames.length} 張畫面和 ${c.answers.length} 題答案會從這台電腦刪除，無法復原。`, danger: true, accept: "刪除" })) return;
      try { await post(`/api/cases/${c.id}/delete`); caseId = null; caseEdit = null; casesEnter(); } catch (err) { caseErr(err); }
    }, "trash-2"));
  const state = el("div", "tb-small tb-muted", [`影格 ${f.seq}`, `擷取於 ${fmtStamp(f.captured_utc_ms)}`, `讀取時是 ${f.frame_age_ms} ms 前的畫面`,
    f.stalled ? "畫面停住" : f.stable ? "已穩定" : "還在變", `版本 ${f.tool_version}`].join(" · "));
  const pick = el("div", "tb-row");
  if (c.frames.length > 1) c.frames.forEach((_f, k) => {
    const b = btn(`第 ${k + 1} 張`, "tb-btn--sm" + (k + 1 === caseFrame ? " tb-btn--primary" : ""), () => { caseFrame = k + 1; caseKeep(); caseDraw(); });
    pick.append(b);
  });
  const img = el("img", "ba-case__img");
  img.alt = `${c.name} 第 ${caseFrame} 張畫面`;
  const src = `/api/cases/${c.id}/frame/${caseFrame}`;
  img.src = src; img.title = "點一下用原始大小打開";
  img.addEventListener("click", () => window.open(src, "_blank", "noopener"));
  img.addEventListener("error", () => { if (img.isConnected) img.replaceWith(el("p", "tb-small", "這張畫面讀不出來，或和存檔時不同，不會拿來評分。")); });
  const list = el("div", "tb-list"), pending = c.answers.filter((a) => a.pending).length;
  const confirmed = (a) => { const x = { ...a }; delete x.pending; return x; };
  c.answers.forEach((a, k) => {
    const item = el("div", "tb-list__item ba-case" + (a.pending ? " is-pending" : "")), main = el("span", "ba-case__main");
    main.append(el("b", "", `問：${caseTarget(a)}`), el("span", "tb-small", `答：${caseSays(a)}`));
    if (a.note) main.append(el("span", "tb-small tb-muted", a.note));
    if (a.pending) item.append(main, btn("正確", "tb-btn--sm tb-btn--primary", () => caseSave(c.answers.map((x, i) => (i === k ? confirmed(x) : x))), "check"));
    else item.append(main);
    item.append(btn("修改", "tb-btn--sm", () => { caseEdit = { ...a }; caseDraw(); }),
      btn("刪除", "tb-btn--sm", () => caseSave(c.answers.filter((_a, i) => i !== k))));
    list.append(item);
  });
  const left = el("div", "ba-case__pic tb-stack"), right = el("div", "tb-stack"), body = el("div", "ba-case__body");
  left.append(...(c.frames.length > 1 ? [pick] : []), img);
  const auto = c.auto, about = el("div", "tb-stack");
  if (auto && auto.error) about.append(el("div", "tb-callout tb-callout--warn", `建地圖時停在這裡：${auto.error.message}`));
  if (pending) {
    const row = el("div", "tb-row");
    row.append(btn("這一頁全部正確", "tb-btn--sm", () => caseSave(c.answers.map(confirmed)), "list-checks"));
    about.append(el("div", "tb-small", `${pending} 題是 KVM Scope 自己讀的，還沒確認，不計分。請逐題對照圖片：對的按「正確」，錯的按「修改」。確認完若畫面上沒有漏掉的選項，可以勾選下方「整頁已補齊」。`), row);
  }
  const notAsked = auto ? auto.not_asked ?? auto.left_out : 0;       // left_out: cases up to 0.8.1
  if (notAsked) about.append(el("div", "tb-small tb-muted", `另外有 ${notAsked} 個選項讀到了，但沒有做成題目（同名分不清楚，或這頁沒接完整），需要的話自己加。`));
  const wholeWrap = el("label", "tb-switch"), wholeChk = el("input");
  wholeChk.type = "checkbox"; wholeChk.checked = !!c.whole_page; wholeChk.disabled = pending > 0;
  wholeChk.title = pending ? "還有待確認的題目，請先確認完並補上漏讀的選項" : "勾選後，重跑評分會把畫面多讀出來的選項也算錯";
  wholeChk.addEventListener("change", async () => {
    const on = wholeChk.checked;
    try { caseNow = await post(`/api/cases/${c.id}/update`, { whole_page: on, revision: c.revision }); caseDraw(); casesEnter(); }
    catch (err) { wholeChk.checked = !on; caseErr(err); }
  });
  wholeWrap.append(wholeChk, "這頁所有選項都已列入（漏讀的已補上；多讀會扣分）");
  about.append(wholeWrap);
  right.append(el("h3", "ba-case__h", c.answers.length ? `正確答案（${c.answers.length} 題）` : "正確答案"), ...(about.children.length ? [about] : []), list,
    ...(caseEdit ? [caseForm(f)] : [(() => { const r = el("div", "tb-row"); r.append(btn("加一題", "tb-btn--sm tb-btn--primary", () => {
      const s = c.frames[caseFrame - 1].screen;
      caseEdit = { ask: "option", decision: s.kind === "bios" && !f.stalled && f.stable ? "read" : "abstain", page: s.page || "",
                   focus: s.pointer ? "na" : "no", reason: f.stalled ? "stalled" : !f.stable ? "unstable" : s.kind === "boot_menu" ? "boot_menu" : s.kind !== "bios" ? "not_setup" : "hidden" };
      if (s.kind !== "bios") caseEdit.ask = "page";
      caseDraw();
    }, "plus")); return r; })()]));
  body.append(left, right);
  box.replaceChildren(headRow, state, body);
  renderIcons(box);
}
function caseKeep() {             // 換張數或換題型時，留住已經打的字
  if (!caseEdit) return;
  for (const n of $("case-one").querySelectorAll("[data-field]")) caseEdit[n.dataset.field] = n.value;
}
function caseForm(frame) {
  const a = caseEdit, form = el("form", "ba-case__form"), read = a.decision === "read";
  const field = (label, name, hint, options) => {
    const wrap = el("label", "tb-field"), n = el(options ? "select" : "input", options ? "tb-select" : "tb-input");
    n.dataset.field = name;
    if (options) for (const [v, t] of Object.entries(options)) { const o = el("option", "", t); o.value = v; n.append(o); }
    else { n.maxLength = 200; n.autocomplete = "off"; }
    n.value = a[name] === undefined || a[name] === null ? (options ? Object.keys(options)[0] : "") : a[name];
    if (name === "ask" || name === "decision") n.addEventListener("change", () => { caseKeep(); caseDraw(); });
    wrap.append(el("span", "tb-field__label", label), n);
    if (hint) wrap.append(el("span", "tb-field__hint", hint));
    form.append(wrap);
  };
  field("問什麼", "ask", "", CASE_ASK);
  field("看圖片能不能確認", "decision", "", { read: "看得出來", abstain: "應回報無法確認" });
  if (read) field("頁面", "page", a.ask === "page" ? "" : "留空就不比對");
  if (a.ask === "option" || (read && a.ask === "focus")) {
    field("群組", "group", "選項上方的標題；沒有就留空");
    field("選項", "label");
  }
  if (read && a.ask !== "page") {
    field("目前值", "value", "沒有顯示值就留空");
    if (a.ask === "option") field("焦點", "focus", caseNow.frames.length > 1 ? "看最後一張畫面" : "", CASE_FOCUS);
  }
  if (!read) field("原因", "reason", "", CASE_REASON);
  field("備註", "note", "不參與評分");
  const s = frame.screen;
  if (a.ask !== "page" && (s.options || []).length) {
    const wrap = el("label", "tb-field ba-case__wide"), n = el("select", "tb-select");
    n.append(el("option", "", "選一個讀到的選項…"));
    let group = "";
    s.options.forEach((o, k) => {
      if (o.kind === "section") { group = o.label; return; }
      const x = el("option", "", `${group ? group + " > " : ""}${o.label}：${o.value == null ? "—" : o.value}`);
      x.value = String(k); x.dataset.group = group; n.append(x);
    });
    n.addEventListener("change", () => {
      const o = s.options[Number(n.value)];
      caseKeep();
      Object.assign(caseEdit, { group: n.selectedOptions[0].dataset.group, label: o.label, value: o.value || "", focus: s.pointer ? "na" : o.focused ? "yes" : "no" });
      caseDraw();
    });
    wrap.append(el("span", "tb-field__label", "從讀到的結果帶入"), n,
      el("span", "tb-field__hint", "這是 KVM Scope 自己讀的，可能有錯。請對照圖片改成正確的再存。"));
    form.append(wrap);
  }
  const foot = el("div", "tb-row ba-case__wide"), ok = btn("存這一題", "tb-btn--sm tb-btn--primary");
  ok.type = "submit";
  foot.append(ok, btn("取消", "tb-btn--sm", () => { caseEdit = null; caseDraw(); }));
  form.append(foot);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    caseKeep();
    delete caseEdit.pending;                       // 改過就是確認過
    const all = caseNow.answers.slice(), k = all.findIndex((x) => x.id === caseEdit.id);
    if (caseEdit.id && k >= 0) all[k] = caseEdit; else all.push(caseEdit);
    caseSave(all);
  });
  return form;
}
async function caseSave(answers) {
  try {
    caseNow = await post(`/api/cases/${caseNow.id}/update`, { answers, revision: caseNow.revision });
    caseEdit = null;
    caseDraw();
    casesEnter();
  } catch (err) { caseErr(err); }
}

/* 評分結果 */
const caseShare = (n) => (n.questions === undefined ? `${n.ok}/${n.total}` : n.questions ? `${n.ok}/${n.questions}（${Math.round(100 * n.ok / n.questions)}%）` : "—");
async function runsShow() {
  const runs = await get("/api/cases/runs");
  if (!runs.some((r) => r.id === runPick.new)) runPick.new = runs[0] ? runs[0].id : null;
  if (!runs.some((r) => r.id === runPick.old)) runPick.old = runs[1] ? runs[1].id : null;
  $("run-list").replaceChildren(...runs.map((r) => {
    const tr = el("tr"), s = r.summary;
    for (const side of ["old", "new"]) {
      const td = el("td"), n = el("input");
      n.type = "radio"; n.name = "run-" + side; n.checked = runPick[side] === r.id;
      n.setAttribute("aria-label", side === "old" ? "當成舊的結果" : "當成新的結果");
      n.addEventListener("change", () => { runPick[side] = r.id; runDiff().catch(caseErr); });
      td.append(n); tr.append(td);
    }
    tr.append(el("td", "", fmtStamp(r.created_utc_ms)), el("td", "", CASE_MODE[r.reader.mode] || r.reader.name), el("td", "tb-mono", r.reader.version || ""),
      el("td", "", caseShare(s)), el("td", "", caseShare(s.single)), el("td", "", caseShare(s.scrolled)),
      el("td", "", `${s.readable.refused}/${s.readable.total}`), el("td", "", `${s.unreadable.overclaimed}/${s.unreadable.total}`));
    const td = el("td");
    td.append(btn("", "tb-btn--sm tb-btn--icon", async () => {
      if (!await tbConfirm({ title: "刪除這次評分結果？", message: "案例和正確答案不會刪除。", danger: true, accept: "刪除" })) return;
      try { await post(`/api/cases/runs/${r.id}/delete`); await runsShow(); } catch (err) { caseErr(err); }
    }, "trash-2"));
    td.firstChild.setAttribute("aria-label", "刪除這次評分結果");
    tr.append(td);
    return tr;
  }));
  if (!runs.length) { const td = el("td", "tb-muted", "還沒有評分結果。標好答案後按「重跑評分」。"); td.colSpan = 11; const tr = el("tr"); tr.append(td); $("run-list").append(tr); }
  renderIcons($("run-list"));
  await runDiff();
}
function runLines(title, items, kind) {
  if (!items.length) return [];
  const card = el("div", "tb-card tb-stack"), list = el("div", "tb-list");
  const top = el("div", "tb-row");
  top.append(el("b", "", title), badge(String(items.length), kind));
  for (const r of items) {
    const item = el("div", "tb-list__item ba-case"), main = el("span", "ba-case__main");
    main.append(el("b", "", `${r.name}：${caseTarget(r.right)}`), el("span", "tb-small", `正確答案：${caseSays(r.right)}`));
    if (r.old) main.append(el("span", "tb-small", `舊：${caseSays(r.old)}`));
    main.append(el("span", "tb-small", `${r.old ? "新" : "讀到"}：${caseSays(r.new || r.got)}`));
    if ((r.wrong || []).length) main.append(el("span", "tb-small", `錯在：${r.wrong.map((f) => CASE_FIELD[f]).join("、")}`));
    item.append(main, badge(CASE_OUTCOME[r.outcome], r.outcome === "right" ? "ok" : r.outcome === "refused" ? "warn" : "danger"),
      btn("看案例", "tb-btn--sm", () => { caseId = r.case_id; caseFrame = 1; caseEdit = null; caseView("cases"); }));
    list.append(item);
  }
  card.append(top, list);
  return [card];
}
async function runDiff() {
  const box = $("run-diff");
  if (!runPick.new) { box.replaceChildren(); return; }
  const now = await get(`/api/cases/runs/${runPick.new}`), s = now.summary, out = [];
  if (runPick.old && runPick.old !== runPick.new) {
    const d = await get(`/api/cases/compare?old=${runPick.old}&new=${runPick.new}`), skip = d.skipped.edited + d.skipped.only_old + d.skipped.only_new;
    const verdict = d.worse.length ? `有 ${d.worse.length} 題退步` : d.same_questions ? "沒有退步" : "沒有可以比的題目";
    const card = el("div", "tb-callout" + (d.worse.length ? " tb-callout--warn" : ""));
    card.append(icon(d.worse.length ? "triangle-alert" : "info"), el("div", "", `和舊的結果比：${verdict}，${d.better.length} 題變好。兩次都有的 ${d.same_questions} 題，答對 ${d.old_ok} → ${d.new_ok}。`
      + (d.old_extra || d.new_extra ? `多讀 ${d.old_extra || 0} → ${d.new_extra || 0}。` : "")
      + (skip ? `另外 ${skip} 題沒有比（答案改過，或只有一次有）。` : "")));
    out.push(card, ...runLines("退步：原本對，現在錯", d.worse, "danger"), ...runLines("變好：原本錯，現在對", d.better, "ok"));
  }
  const f = Object.entries(s.fields).filter(([, n]) => n).map(([k, n]) => `${CASE_FIELD[k]} ${n}`);
  out.push(el("div", "tb-small", [`這次 ${s.questions} 題，來自 ${s.screens} 個案例`, f.length ? `錯在：${f.join("、")}` : "",
    s.missed || s.extra ? `漏讀 ${s.missed || 0} · 多讀 ${s.extra || 0}` : "",
    s.blind_skipped ? `已跳過 ${s.blind_skipped} 個盲測封存案例` : "",
    s.hybrid ? `模型呼叫 ${s.hybrid.model_calls} 次 · 救回 ${s.hybrid.helped} 題 · 改錯 ${s.hybrid.hurt} 題` : "",
    s.near ? `${s.near} 題有小錯字但算對` : "",
    s.ms != null ? `每個案例耗時 P50 ${s.ms} ms` + (s.p95_ms != null ? ` / P95 ${s.p95_ms} ms` : "") : ""].filter(Boolean).join(" · ")));
  if (now.errors.length) out.push(el("div", "tb-callout tb-callout--warn", `${now.errors.length} 個案例讀不出來，沒有評分：${now.errors.map((x) => x.name).join("、")}`));
  out.push(...runLines("這次答錯的題目", now.results.filter((r) => !r.ok), "warn"));
  box.replaceChildren(...out);
  renderIcons(box);
}
function caseView(view) {
  for (const b of $("case-view").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.view === view ? "true" : "false");
  $("case-pane").hidden = view !== "cases";
  $("run-pane").hidden = view !== "runs";
  casesEnter();
}
for (const b of $("case-view").querySelectorAll("button")) b.addEventListener("click", () => caseView(b.dataset.view));

$("case-model-btn").addEventListener("click", () => {
  const bar = $("case-model-bar"), open = bar.classList.toggle("tb-hidden") === false;
  $("case-model-btn").setAttribute("aria-expanded", open ? "true" : "false");
});
$("cm-save").addEventListener("click", async () => {
  $("cm-status").textContent = "儲存中…";
  try {
    caseModelFill(await post("/api/cases/model", caseModelBody()));
    $("cm-status").textContent = "已儲存";
  } catch (err) { $("cm-status").textContent = err.message.replace(/^[A-Z_]+: /, ""); }
});
$("cm-test").addEventListener("click", async () => {
  $("cm-status").textContent = "連線測試中…";
  try {
    const res = await post("/api/cases/model/test", caseModelBody());
    $("cm-status").textContent = `連線成功（模型：${res.selected}）`;
  } catch (err) { $("cm-status").textContent = err.message.replace(/^[A-Z_]+: /, ""); }
});

$("case-auto").addEventListener("change", async () => {
  const on = $("case-auto").checked;
  try {
    await post("/api/cases/auto", { on });
    toast(on ? "打開了。畫面可能含機器序號和公司內容，只會存在這台電腦。" : "關掉了，已存的案例不會刪除。", "ok");
  } catch (err) { $("case-auto").checked = !on; caseErr(err); }
});

let caseTask = null, caseTimer = null;
async function caseWatch() {      // 重新整理頁面後，也接得回正在跑的評分
  clearTimeout(caseTimer);
  let p = null;
  try { p = await get("/api/cases/replay"); } catch { /* 服務重開中，下一輪再看 */ }
  if (p && p.task_id) caseTask = p.task_id;
  const busy = !!(p || caseTask);
  $("case-run").disabled = busy;
  $("case-cancel").classList.toggle("tb-hidden", !busy);
  $("case-progress").textContent = p ? `重跑中 ${p.done}/${p.total}` : "";
  if (p) { caseTimer = setTimeout(caseWatch, 500); return; }
  if (!caseTask) return;
  const id = caseTask;
  caseTask = null;
  $("case-run").disabled = false;
  $("case-cancel").classList.add("tb-hidden");
  try {
    const t = await get(`/api/tasks/${id}`);
    if (t.state === "running") { caseTask = id; caseTimer = setTimeout(caseWatch, 500); return; }
    if (t.state === "error") fail(new Error(t.error.message));
    else if (t.state === "done") { runPick = { old: runPick.new, new: t.result.id }; toast(`評分完成：${t.result.summary.ok}/${t.result.summary.questions} 題正確`, "ok"); caseView("runs"); }
  } catch (err) { caseErr(err); }
}
$("case-run").addEventListener("click", async () => {
  $("case-run").disabled = true;
  try {
    if (!runPick.new) { const runs = await get("/api/cases/runs"); runPick.new = runs[0] ? runs[0].id : null; }
    const split = $("case-split-run").value;
    caseTask = (await post("/api/cases/replay", { mode: $("case-mode").value, ...(split ? { split } : {}) })).task_id;
    caseWatch();
  } catch (err) { $("case-run").disabled = false; caseErr(/^OCR_NOT_INSTALLED/.test(err.message) ? new Error("還沒安裝文字辨識（OCR），可以先選「只重跑規則」。") : err); }
});
$("case-cancel").addEventListener("click", () => { if (caseTask) post(`/api/tasks/${caseTask}/cancel`).catch(caseErr); });

/* =====================================================================
 * 記憶
 * ===================================================================== */
let memProjects = [];
let memSearched = false;
async function memRefresh(first) {
  await memLoadProjects();
  try {
    const st = await get("/api/memory/status");
    const c = st.counts || {};
    $("mem-status").textContent = st.available
      ? `觀察 ${c.observations} · 做法 ${c.procedures} · 除錯筆記 ${c.debug_notes} · 裝置 ${c.devices}` + (st.fts5 ? "" : " · 全文索引不可用（關鍵字搜尋照常）")
      : `記憶資料庫不能用：${st.reason}`;
  } catch (err) { $("mem-status").textContent = err.message; }
  const box = $("mem-sessions");
  try {
    const res = await get("/api/memory/session");
    const tasks = res.tasks || [];
    if (!tasks.length) box.replaceChildren(el("div", "ba-empty", "目前沒有進行中的任務。AI 記錄任務進度後會顯示在這裡。"));
    else box.replaceChildren(...tasks.map((t) => {
      const card = el("div", "tb-card");
      const head = el("div", "tb-row");
      head.append(el("strong", "", t.goal || "（沒寫目標）"), el("span", "tb-spacer"));
      if (t.stale) { const b = badge("可能過時", "warn"); b.title = "最後一次存檔之後還有超過 10 分鐘的新事件"; head.append(b); }
      head.append(badge(t.status === "active" ? "進行中" : t.status, t.status === "active" ? "ok" : ""));
      const s = t.state || {};
      const kv = el("dl", "tb-kv ba-mt-s");
      const add = (k, v) => { if (v) kv.append(el("dt", "", k), el("dd", "", v)); };
      add("SUT", sutName(suts.find((d) => d.sut_id === t.sut_id)) || t.sut_id);
      add("已完成", s.progress && s.progress.length ? s.progress.map(String).join("；") : "");
      add("下一步", s.next && s.next.length ? s.next.map(String).join("；") : "");
      add("最後驗證", t.last_verified || "");
      add("更新", fmtStamp(t.updated_utc_ms));
      card.append(head, kv);
      return card;
    }));
  } catch (err) { box.replaceChildren(el("div", "ba-empty", err.message)); }
  if (first && !memSearched) { memSearched = true; memSearch(); }
}
async function memSearch() {
  const q = $("mem-query").value.trim();
  const box = $("mem-results");
  try {
    const res = await get(`/api/memory/search?query=${enc(q)}&verified_only=${$("mem-all").checked ? 0 : 1}&limit=30`);
    $("mem-count").textContent = `${res.browse ? "最近" : "找到"} ${res.count} 筆`;
    if (!res.count) {
      box.replaceChildren(el("div", "ba-empty", res.browse
        ? ($("mem-all").checked ? "這個專案還沒有記憶。" : "這個專案沒有「已驗證」的記憶，打開「含未驗證」可以看全部。")
        : "沒有符合的記憶。"));
      return;
    }
    box.replaceChildren(...res.hits.map((h) => {
      const item = el("div", "tb-list__item");
      item.append(icon("lightbulb"));
      const main = el("div", "tb-list__main");
      main.append(el("div", "tb-list__title", h.preview || h.id), el("div", "tb-list__sub", `${h.kind} · ${fmtStamp(h.updated_utc_ms)}`));
      item.append(main);
      if (h.imported_from) item.append(badge("匯入的", "warn"));
      item.append(badge(h.verified === "verified" ? "已驗證" : h.verified === "candidate" ? "待驗證" : h.verified, h.verified === "verified" ? "ok" : ""));
      return item;
    }));
    renderIcons(box);
  } catch (err) { box.replaceChildren(el("div", "ba-empty", err.message)); }
}
$("mem-search-form").addEventListener("submit", (e) => { e.preventDefault(); memSearch(); });
$("mem-all").addEventListener("change", memSearch);

async function memLoadProjects() {
  const note = $("mem-project-note");
  try {
    const res = await get("/api/memory/projects");
    memProjects = res.projects || [];
    const sel = $("mem-project");
    sel.replaceChildren(...memProjects.map((p) => {
      const o = el("option", "", `${p.name}（${p.memory_count} 筆）`);
      o.value = p.id; if (p.is_current) o.selected = true;
      return o;
    }));
    const cur = memProjects.find((p) => p.is_current);
    note.textContent = cur ? [(cur.platforms || []).length ? `涵蓋平台：${cur.platforms.join("、")}` : "", cur.note || ""].filter(Boolean).join(" · ") : "";
  } catch (err) { note.textContent = err.message; }
}
$("mem-project").addEventListener("change", async () => {
  const id = $("mem-project").value;
  const p = memProjects.find((x) => x.id === id);
  const ok = await tbConfirm({ title: "切換專案？", message: `之後 AI 搜尋和寫入的記憶都會在「${p ? p.name : id}」。`, accept: "切換" });
  if (!ok) { const cur = memProjects.find((x) => x.is_current); if (cur) $("mem-project").value = cur.id; return; }
  try { await post("/api/memory/projects/use", { project_id: id }); toast("已切換專案", "ok"); memSearched = false; await memRefresh(true); } catch (err) { fail(err); }
});

let projMode = "create";
const projDlg = tbDialog("#dlg-project", { onAccept: () => { saveProject(); return false; } });
function openProject(mode) {
  projMode = mode;
  const cur = memProjects.find((p) => p.id === $("mem-project").value) || {};
  $("proj-dlg-title").textContent = mode === "create" ? "新增專案" : "修改專案";
  $("proj-id").value = mode === "create" ? "" : cur.id || "";
  $("proj-id").readOnly = mode !== "create";
  $("proj-name").value = mode === "create" ? "" : cur.name || "";
  $("proj-plat").value = mode === "create" ? "" : (cur.platforms || []).join(", ");
  $("proj-err").hidden = true;
  projDlg.open();
}
async function saveProject() {
  const id = $("proj-id").value.trim();
  const name = $("proj-name").value.trim() || id;
  const platforms = $("proj-plat").value.split(",").map((s) => s.trim()).filter(Boolean);
  const err = $("proj-err");
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id)) { err.textContent = "代號只能用英數字與 - _，1–64 字。"; err.hidden = false; return; }
  try {
    if (projMode === "create") await post("/api/memory/projects", { project_id: id, name, platforms });
    else await post("/api/memory/projects/update", { project_id: id, name, platforms });
    projDlg.close("ok");
    await memLoadProjects();
    toast(projMode === "create" ? `已建立「${name}」；在上方選它就會切換過去` : "已更新專案", "ok");
  } catch (e) { err.textContent = e.message; err.hidden = false; }
}
tbMenu("#mem-more", [
  { label: "新增專案", icon: "plus", onClick: () => openProject("create") },
  { label: "修改名稱與平台", icon: "pencil", onClick: () => openProject("update") },
  "-",
  { label: "匯出記憶封包（.bamem.zip）", icon: "download", onClick: () => {
    const a = document.createElement("a");
    a.href = `/api/memory/export?project_id=${enc($("mem-project").value || "")}`;
    a.download = ""; a.click();
  } },
  { label: "匯入記憶封包…", icon: "upload", onClick: () => $("mem-import-file").click() },
], { align: "end" });

function fileToBase64(file) {
  return file.arrayBuffer().then((buf) => {
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  });
}
$("mem-import-file").addEventListener("change", async () => {
  const file = $("mem-import-file").files[0];
  if (!file) return;
  $("mem-import-file").value = "";
  try {
    const package_base64 = await fileToBase64(file);
    const target = $("mem-project").value || undefined;
    const pv = await post("/api/memory/import", { package_base64, dry_run: true, target_project: target });
    const ins = Object.entries(pv.inserted || {}).map(([k, v]) => `${k} ${v}`).join("、") || "無";
    const conflicts = (pv.kept_both || 0) + (pv.skipped_conflict || 0);
    const ok = await tbConfirm({ title: "匯入記憶？", accept: "匯入",
      html: `<dl class="tb-kv"><dt>來源</dt><dd>${esc(pv.source_project)} → ${esc(pv.target_project)}</dd>`
        + `<dt>會新增</dt><dd>${esc(ins)}</dd><dt>內容相同</dt><dd>${pv.skipped_same} 筆（跳過）</dd>`
        + `<dt>衝突</dt><dd>${conflicts} 筆（兩邊都留，不覆蓋這台的）</dd></dl>` });
    if (!ok) { toast("已取消匯入（只預覽，沒有寫入）"); return; }
    const r = await post("/api/memory/import", { package_base64, target_project: target });
    const total = Object.values(r.inserted || {}).reduce((a, b) => a + b, 0);
    tbAlert({ title: "匯入完成", message: `新增 ${total} 筆、相同跳過 ${r.skipped_same} 筆、衝突並存 ${r.kept_both} 筆、證據檔 ${r.evidence_files} 個。匯入的記憶第一次重用前，AI 仍要先核對現況。` });
    await memRefresh(false);
  } catch (err) { fail(err); }
});

/* =====================================================================
 * 設定
 * ===================================================================== */
let sutSig = "";
function settingsEnter() {
  renderSutTable(true);
  refreshPorts();
  vidLoadDevices().then(() => vidLoadFormats(false));
  kvmRefresh();
  refreshDiag();
  // 重新整理後會直接還原上次的子頁，不會經過點選。
  const now = document.querySelector('#settings-nav [aria-current="page"]');
  if (now) settingsPanelLoad(now.dataset.panel || now.getAttribute("href").slice(1));
}
function settingsPanelLoad(id) {
  if (id === "set-sut") awakeRefresh();
  if (id === "set-hid") refreshHid();
  if (id === "set-modules") { ocrRefresh(); drvRefresh(); }
}
function renderSutTable(force) {
  const sig = JSON.stringify(suts.map((d) => [d.sut_id, d.name, d.topology, d.effective_permission, portLabel(d.ports.log), portLabel(d.ports.console), d.ports.log && d.ports.log.present, (d.sessions || []).filter((s) => s.state === "active").map((s) => s.kind)]));
  const tbody = $("sut-rows");
  if (!force && (sig === sutSig || tbody.contains(document.activeElement))) return;
  sutSig = sig;
  if (!suts.length) {
    const td = el("td", "ba-empty", "還沒有 SUT。按「新增 SUT」，選它接的序列埠。"); td.colSpan = 6;
    const tr = el("tr"); tr.append(td); tbody.replaceChildren(tr);
    return;
  }
  tbody.replaceChildren(...suts.map((d) => {
    const tr = el("tr");
    const name = el("td", "ba-sut-name");
    name.append(el("b", "", sutName(d)));
    if (d.name && d.name !== d.sut_id) name.append(el("small", "tb-mono", d.sut_id));
    const ports = el("td", "ba-port");
    const baud = d.ports.log && d.ports.log.serial ? ` · ${d.ports.log.serial.baudrate}` : "";
    if (d.topology === "kvm_only") {
      // No wire to show; the KVM page carries the live HID state.
      ports.textContent = "無需序列埠（畫面＋CH9329 鍵鼠）";
    } else {
      ports.textContent = portLabel(d.ports.log) + baud + (d.ports.console ? ` ／ Console ${portLabel(d.ports.console)}` : "");
      if (d.ports.log && d.ports.log.configured_key) ports.title = d.ports.log.configured_key;
    }
    const st = el("td");
    const act = activeSession(d);
    st.append(d.topology === "kvm_only" ? badge("不用收集")
      : act ? badge("收集中", "ok") : d.ports.log && d.ports.log.present === false ? badge("找不到序列埠", "danger") : badge("未收集"));
    const perm = el("td");
    const sel = el("select", "tb-select ba-w-auto");
    sel.setAttribute("aria-label", `${sutName(d)} 的 AI 權限`);
    for (const lv of ["readonly", "console_hid", "power", "flash"]) {
      const o = el("option", "", PERM_LABEL[lv]); o.value = lv;
      if (lv === d.effective_permission) o.selected = true;
      sel.append(o);
    }
    sel.addEventListener("change", async () => {
      try { await post("/api/permission", { sut_id: d.sut_id, level: sel.value }); toast(`${sutName(d)} 改成「${PERM_LABEL[sel.value]}」`, "ok"); await pollState(); renderSutTable(true); }
      catch (err) { fail(err); renderSutTable(true); }
    });
    perm.append(sel);
    const acts = el("td");
    const wrap = el("div", "ba-row-actions");
    const logSess = activeSession(d, "log");
    wrap.append(logSess
      ? btn("停止收集", "tb-btn--sm", () => stopCapture(logSess.session_id, sutName(d)))
      : btn("開始收集", "tb-btn--sm tb-btn--primary", () => startCapture(d.sut_id, "log")));
    const more = btn("", "tb-btn--sm tb-btn--ghost tb-btn--icon", null, "ellipsis");
    more.title = "更多"; more.setAttribute("aria-label", "更多");
    const items = [{ label: "編輯", icon: "pencil", onClick: () => openSut(d) }];
    if (d.topology === "separate_uart") {
      const cs = activeSession(d, "console");
      items.push(cs ? { label: "停止收 Console", icon: "square", onClick: () => stopCapture(cs.session_id, sutName(d) + " Console") }
                    : { label: "開始收 Console", icon: "play", onClick: () => startCapture(d.sut_id, "console") });
    }
    if (d.mac) items.push({ label: "網路喚醒", icon: "power", onClick: () => wakeSut(d) });
    items.push({ label: "打開工作台", icon: "monitor", onClick: () => go("bench", { sut: d.sut_id }) }, "-",
      { label: "移除", icon: "x", danger: true, onClick: () => removeSut(d) });
    tbMenu(more, items, { align: "end" });
    wrap.append(more);
    acts.append(wrap);
    tr.append(name, el("td", "", TOPO_LABEL[d.topology] || d.topology), ports, st, perm, acts);
    return tr;
  }));
  renderIcons(tbody);
}
async function wakeSut(d) {
  try { await post(`/api/suts/${enc(d.sut_id)}/wake`, {}); toast(`喚醒封包已送給 ${sutName(d)}，有沒有醒來請看畫面`, "", 6000); }
  catch (err) { fail(err); }
}

/* 滑鼠防休眠：服務自己計時，關掉這一頁也會繼續，所以狀態以服務為準。 */
var awakeOn = false;
async function awakeRefresh() {
  const sel = $("awake-sut"), keep = sel.value || sutId;
  if (document.activeElement !== sel) {
    sel.replaceChildren(...suts.map((d) => { const o = el("option", "", sutName(d)); o.value = d.sut_id; return o; }));
    if (suts.some((d) => d.sut_id === keep)) sel.value = keep;
  }
  let a;
  try { a = (await get("/api/kvm/status")).awake; } catch { return; }
  awakeOn = !!a;
  const min = a ? Math.ceil(a.left_sec / 60) : 0;
  $("awake-state").textContent = a ? `進行中，還有 ${min >= 60 ? `${Math.floor(min / 60)} 小時 ` : ""}${min % 60} 分` : "關閉";
  $("awake-state").className = "tb-badge" + (a ? " tb-badge--ok" : "");
  $("awake-go").textContent = a ? "停止" : "開始";
  for (const id of ["awake-sut", "awake-every", "awake-hours"]) $(id).disabled = awakeOn;
  if (a) { sel.value = a.sut_id; $("awake-every").value = String(a.every_sec); }
}
$("awake-go").addEventListener("click", async () => {
  try {
    await post("/api/kvm/awake", awakeOn ? { on: false } : { on: true, sut_id: $("awake-sut").value,
      every_sec: Number($("awake-every").value), hours: Number($("awake-hours").value) });
  } catch (err) { fail(err); }
  awakeRefresh();
});

async function removeSut(d) {
  const ok = await tbConfirm({ title: `移除 ${sutName(d)}？`, message: "收集過的 log 和事件紀錄會保留，之後用同一個代號新增會接回來。", accept: "移除", danger: true });
  if (!ok) return;
  try { await post(`/api/suts/${enc(d.sut_id)}/remove`, {}); toast("已移除", "ok"); await pollState(); renderSutTable(true); } catch (err) { fail(err); }
}

// 新增／編輯 SUT
let sutMode = "create";
const sutDlg = tbDialog("#dlg-sut", { onAccept: () => { saveSut(); return false; } });
$("sut-topology").addEventListener("change", () => {
  const topo = $("sut-topology").value;
  // kvm_only has no wire at all: hide the serial fields and drop `required`,
  // otherwise the browser blocks submitting a SUT that legitimately has none.
  const noUart = topo === "kvm_only";
  $("sut-console-field").classList.toggle("tb-hidden", topo !== "separate_uart");
  $("sut-log-field").classList.toggle("tb-hidden", noUart);
  $("sut-baud-field").classList.toggle("tb-hidden", noUart);
  $("sut-log").required = !noUart;
});
$("sut-form").addEventListener("submit", (e) => { e.preventDefault(); saveSut(); });
async function fillPortList() {
  try {
    const ports = await get("/api/ports");
    $("port-dl").replaceChildren(...ports.flatMap((p) => {
      const a = el("option"); a.value = p.device; a.label = p.description || "";
      const out = [a];
      if (p.key) { const b = el("option"); b.value = p.key; b.label = `${p.device} ${p.description || ""}`; out.push(b); }
      return out;
    }));
    return ports;
  } catch { return []; }
}
/* AI 連續操作畫面都沒變時，服務會擋下它；這裡告訴操作者，並讓他放行。 */
function guardNote() {
  const d = curSut();
  const stopped = !!(d && d.guard && d.guard.stopped);
  $("guard-note").classList.toggle("tb-hidden", !stopped);
  if (stopped) $("guard-note-text").textContent =
    `AI 連續 ${d.guard.stuck_after} 次操作後畫面都沒變，已停下 ${sutName(d)} 的鍵鼠操作。看過畫面後再讓它繼續。`;
}
$("guard-go").addEventListener("click", async () => {
  const d = curSut();
  if (!d) return;
  try { await post(`/api/suts/${enc(d.sut_id)}/guard`, {}); toast("AI 可以繼續操作", "ok"); await pollState(); } catch (e) { fail(e); }
});
/* AI 正在連按開機熱鍵：操作者看得到，也能馬上停。 */
function bootKeyNote() {
  const d = suts.find((x) => x.boot_key);
  $("boot-key-note").classList.toggle("tb-hidden", !d);
  if (!d) return;
  const b = d.boot_key;
  $("boot-key-stop").dataset.task = b.task_id;
  $("boot-key-text").textContent = b.restart_seen
    ? `AI 正在對 ${sutName(d)} 連按 ${b.key}（已按 ${b.presses} 次），看到 BIOS Setup 或開機選單就會停，最多再 ${b.left_sec} 秒。`
    : `AI 準備對 ${sutName(d)} 連按 ${b.key}，等它重新開機才會開始按，最多再等 ${b.left_sec} 秒。`;
}
$("boot-key-stop").addEventListener("click", async () => {
  try { await post(`/api/tasks/${enc($("boot-key-stop").dataset.task)}/cancel`, {}); toast("已停止連按", "ok"); await pollState(); } catch (e) { fail(e); }
});
async function openSut(d, presetPort) {
  sutMode = d ? "update" : "create";
  $("sut-dlg-title").textContent = d ? `編輯 ${sutName(d)}` : "新增 SUT";
  $("sut-form").reset();
  $("sut-id").value = d ? d.sut_id : "";
  $("sut-id").readOnly = !!d;
  $("sut-name").value = d ? d.name || "" : "";
  $("sut-topology").value = d ? d.topology : "shared_uart";
  const log = d && d.ports ? d.ports.log : null;   // a kvm_only SUT has no binding
  $("sut-log").value = log ? log.configured_key || log.current_device || log.device_hint || "" : presetPort || "";
  $("sut-console").value = d && d.ports.console ? d.ports.console.configured_key || d.ports.console.current_device || "" : "";
  $("sut-baud").value = log && log.serial ? log.serial.baudrate : 115200;
  $("sut-note").value = d ? d.note || "" : "";
  $("sut-mac").value = d ? d.mac || "" : "";
  const g = (d && d.guard) || { enabled: true, block_keys: ["Esc", "F10", "Ctrl+Alt+Delete"], stuck_after: 5 };
  $("sut-guard-on").checked = g.enabled;
  $("sut-guard-keys").value = g.block_keys.join(", ");
  $("sut-guard-stuck").value = String(g.stuck_after);
  if (!$("sut-guard-stuck").value) $("sut-guard-stuck").value = "5";
  $("sut-err").hidden = true;
  $("sut-topology").dispatchEvent(new Event("change"));
  fillPortList();
  sutDlg.open();
}
$("sut-add").addEventListener("click", () => openSut(null));
function bindingFrom(value, baud) {
  const v = value.trim();
  if (!v) throw new Error("序列埠不能空白");
  const serial = { baudrate: Number(baud) || 115200 };
  if (/^COM\d+$/i.test(v)) return { device_hint: v.toUpperCase(), serial };
  return { key: v, serial };
}
async function saveSut() {
  const err = $("sut-err");
  try {
    const id = $("sut-id").value.trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(id)) throw new Error("代號只能用英數字與 . _ -，最多 64 字。");
    const topology = $("sut-topology").value;
    // kvm_only sends no bindings; the server normalizes the topology to none.
    const ports = topology === "kvm_only" ? {}
      : { log: bindingFrom($("sut-log").value, $("sut-baud").value) };
    if (topology === "separate_uart") ports.console = bindingFrom($("sut-console").value, $("sut-baud").value);
    const payload = { name: $("sut-name").value.trim() || id, topology, ports, note: $("sut-note").value };
    const guard = { enabled: $("sut-guard-on").checked, stuck_after: Number($("sut-guard-stuck").value),
                    block_keys: $("sut-guard-keys").value.split(/[,，]/).map((k) => k.trim()).filter(Boolean) };
    const mac = $("sut-mac").value.trim();
    if (mac && !/^([0-9a-f]{2}[:.\-\s]?){5}[0-9a-f]{2}$/i.test(mac)) throw new Error("網卡 MAC 要 12 個十六進位數字，例如 00:11:22:33:44:55。");
    if (sutMode === "create") await post("/api/suts", { sut_id: id, ...payload });
    await post(`/api/suts/${enc(id)}/update`, { ...payload, mac, bios_guard: guard });
    sutDlg.close("ok");
    toast(sutMode === "create" ? `已新增 ${payload.name}` : "已儲存", "ok");
    if (sutMode === "create" && !sutId) setSut(id);
    await pollState();
    renderSutTable(true);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
}

async function refreshPorts() {
  const ports = await fillPortList();
  const box = $("port-list");
  if (!ports.length) { box.replaceChildren(el("div", "ba-empty", "找不到序列埠。接上 USB 轉序列線後按重新整理。")); return; }
  box.replaceChildren(...ports.map((p) => {
    const user = suts.find((d) => [d.ports.log, d.ports.console].some((x) => x && (x.configured_key === p.key || x.current_device === p.device)));
    const item = el("div", "tb-list__item");
    item.append(icon("cable"));
    const main = el("div", "tb-list__main");
    main.append(el("div", "tb-list__title", p.device), el("div", "tb-list__sub", [p.description, p.key].filter(Boolean).join(" · ")));
    item.append(main);
    if (user) item.append(badge(`${sutName(user)}${p.open_by_us ? " 使用中" : ""}`, p.open_by_us ? "ok" : ""));
    else item.append(btn("用這個埠新增", "tb-btn--sm", () => openSut(null, p.key || p.device)));
    return item;
  }));
  renderIcons(box);
}
$("port-refresh").addEventListener("click", refreshPorts);

/* =====================================================================
 * HID 後端設定（K2）：fake／CH9329、USB-TTL 埠與晶片鮑率。
 * 儲存立即生效：服務會結束進行中的操作、關舊埠、開新後端。
 * ===================================================================== */
const HID_LABEL = { fake: "模擬裝置", ch9329: "CH9329" };
async function refreshHid() {
  fillPortList();
  try { hidRender(await get("/api/hid/config")); }
  catch (e) { $("hid-err").textContent = e.message; $("hid-err").hidden = false; }
  try { hidRecoverRender((await get("/api/kvm/status")).hid); } catch { /* 下次再試 */ }
}
const HID_RECOVER = { reopen: "重開序列埠", reset: "重設晶片", give_up: "自動恢復失敗", ok: "恢復正常" };
function hidRecoverRender(info) {
  const real = info && info.backend === "ch9329";
  $("hid-recover").classList.toggle("tb-hidden", !real);
  if (!real) return;
  const rows = (info.recovery || []).slice().reverse()
    .map((r) => `${fmtLogTime(r.t)}  ${HID_RECOVER[r.action] || r.action}：${r.why}`);
  $("hid-recover-log").textContent = rows.length ? rows.join("\n") : "還沒有自動恢復過。";
}
for (const [id, action] of [["hid-reset", "reset"], ["hid-reopen", "reopen"]]) {
  $(id).addEventListener("click", async () => {
    try { await post("/api/hid/recover", { action }); toast(`已${HID_RECOVER[action]}，幾秒後再看狀態`, "ok"); setTimeout(refreshHid, 2500); }
    catch (e) { fail(e); }
  });
}
function hidDesc(cfg) {
  return [HID_LABEL[cfg.backend] || cfg.backend, cfg.port, cfg.baud ? `${cfg.baud} baud` : ""]
    .filter(Boolean).join(" · ");
}
function hidRender(cfg) {
  $("hid-err").hidden = true;
  const want = cfg.requested || {};
  $("hid-backend").value = want.backend || "fake";
  $("hid-port").value = want.port || "";
  $("hid-baud").value = String(want.baud || 9600);
  hidToggleFields();
  const rows = [["使用中", hidDesc(cfg.effective || {})]];
  if (cfg.effective && cfg.effective.reason) rows.push(["狀態", cfg.effective.reason]);
  if (cfg.restart_required) rows.push(["設定檔", hidDesc(want)]);
  $("hid-kv").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
  $("hid-restart").classList.toggle("tb-hidden", !cfg.restart_required);
  const note = cfg.error || cfg.note || "";
  $("hid-note-callout").classList.toggle("tb-hidden", !note);
  $("hid-note-text").textContent = note;
}
function hidToggleFields() {
  const real = $("hid-backend").value === "ch9329";
  $("hid-port-field").classList.toggle("tb-hidden", !real);
  $("hid-baud-field").classList.toggle("tb-hidden", !real);
}
$("hid-backend").addEventListener("change", hidToggleFields);
$("hid-refresh").addEventListener("click", refreshHid);
$("hid-save").addEventListener("click", async () => {
  const err = $("hid-err");
  const body = { backend: $("hid-backend").value };
  if (body.backend === "ch9329") {
    const port = $("hid-port").value.trim();
    if (!port) { err.textContent = "使用 CH9329 必須填序列埠（COM 名稱或識別碼）。"; err.hidden = false; return; }
    body.port = port;
    body.baud = Number($("hid-baud").value) || 9600;
  }
  try {
    const r = await post("/api/hid/config", body);
    await refreshHid();
    kvmRefresh();
    toast(r.restart_required ? "已儲存，但環境變數指定了別的設定" : "已儲存並套用", "ok", 5000);
  } catch (e) { err.textContent = e.message; err.hidden = false; }
});

/* 畫面卡頓診斷：服務記每張影格何時到、何時送出；這一頁記何時收到、何時畫出來。
   用影格序號對起來，就知道停頓是從哪一段開始的。 */
let stutterRec = null;
const stutterNow = () => Math.round(performance.now() - stutterRec.t0);
async function stutterStart() {
  const seconds = Number($("stutter-sec").value);
  try { await post("/api/diag/stutter/start", { seconds }); } catch (e) { fail(e); return; }
  const rec = { t0: performance.now(), received: [], drawn: [], longtasks: [], hidden: [], posts: [], obs: null };
  stutterRec = rec;
  try {
    rec.obs = new PerformanceObserver((list) => {
      for (const e of list.getEntries()) if (rec.longtasks.length < 5000) rec.longtasks.push([Math.round(e.startTime - rec.t0), Math.round(e.duration)]);
    });
    rec.obs.observe({ type: "longtask", buffered: false });
  } catch { rec.obs = null; }
  rec.onVis = () => { if (document.hidden) rec.hidden.push([stutterNow(), 1]); };
  document.addEventListener("visibilitychange", rec.onVis);
  $("stutter-start").disabled = true;
  $("stutter-result").classList.add("tb-hidden");
  go("bench");
  const end = Date.now() + seconds * 1000;
  const badge = $("stutter-badge");
  badge.classList.remove("tb-hidden");
  const tick = setInterval(() => { badge.textContent = `卡頓診斷記錄中 ${Math.max(0, Math.round((end - Date.now()) / 1000))} 秒`; }, 500);
  setTimeout(async () => {
    clearInterval(tick);
    badge.classList.add("tb-hidden");
    if (rec.obs) rec.obs.disconnect();
    document.removeEventListener("visibilitychange", rec.onVis);
    stutterRec = null;
    const path = vidPlayer ? "canvas" : vidImgStream ? "img" : "none";
    try {
      const st = await post("/api/diag/stutter/page", { received: rec.received, drawn: rec.drawn, longtasks: rec.longtasks,
                                                          hidden: rec.hidden, posts: rec.posts, path, agent: navigator.userAgent });
      stutterShow(st);
      toast("卡頓診斷完成，結果在 設定 › 診斷", "ok");
    } catch (e) { fail(e); }
    $("stutter-start").disabled = false;
  }, seconds * 1000);
}
function stutterShow(st) {
  if (!st || st.state !== "done") return;
  const s = st.summary || {};
  $("stutter-result").classList.remove("tb-hidden");
  $("stutter-verdict").textContent = s.verdict || "";
  const by = s.page_gaps_by_cause || {};
  $("stutter-nums").textContent = [
    `擷取 ${s.capture_fps ?? "—"} fps，最長間隔 ${s.capture_max_ms ?? "—"} ms`,
    s.drawn != null ? `畫出 ${s.drawn} 張，停頓 ${s.page_gaps}（擷取卡 ${by.capture || 0}／服務 ${by.service || 0}／傳送 ${by.network || 0}／網頁 ${by.page || 0}）` : "網頁沒有送回資料",
    `服務停住 ${s.service_pauses} 次（最長 ${s.service_pause_max_ms} ms），慢的 GC ${s.slow_gc} 次，CPU 最高 ${s.cpu_max_pct ?? "—"}%`,
    s.frozen != null ? `動滑鼠時 SUT 畫面沒變 ${s.frozen} 次（最長 ${s.frozen_max_ms} ms），鍵鼠模組沒回應 ${s.hid_missed} 次，送出鍵鼠太慢 ${s.slow_posts} 次，串流重接 ${s.stream_restarts} 次` : "",
    s.longtasks != null ? `瀏覽器長任務 ${s.longtasks} 次${s.tab_hidden ? "，記錄中分頁曾被切走" : ""}` : "",
  ].filter(Boolean).join("\n");
  $("stutter-save").disabled = !st.file;
}
$("stutter-start").addEventListener("click", stutterStart);
$("stutter-save").addEventListener("click", async () => {
  try {
    const data = await get("/api/diag/stutter/report");
    const a = el("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" }));
    a.download = `kvm-scope-stutter-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "")}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } catch (e) { fail(e); }
});

async function refreshDiag() {
  try { stutterShow(await get("/api/diag/stutter")); } catch { /* 沒有也沒關係 */ }
  try {
    const m = await get("/api/diag/memory");
    const l = m.latest || {};
    $("d-mem").querySelector(".tb-metric__value").textContent = l.commit ? fmtBytes(l.commit) : "—";
    $("d-mem").querySelector(".tb-metric__sub").textContent = m.alert ? `警告：${m.alert.reason || m.alert.kind || "記憶體異常"}` : (l.ws ? `工作集 ${fmtBytes(l.ws)}` : "這台電腦量不到");
    $("d-mem").className = "tb-metric" + (m.alert ? " tb-metric--warn" : "");
  } catch { /* 舊版服務沒有這個 API */ }
  if (lastState) {
    $("d-up").querySelector(".tb-metric__value").textContent = fmtUptime(lastState.service.uptime_sec);
    $("d-up").querySelector(".tb-metric__sub").textContent = `pid ${lastState.service.pid}`;
  }
  $("d-port").querySelector(".tb-metric__value").textContent = location.host;
  kvmRcptPoll();
}

/* =====================================================================
 * 啟動
 * ===================================================================== */
recTabs = tbTabs("#rec-tabs", { key: "ba.rec", onChange: (id) => {
  if (id === "rec-ai") refreshActivity(true);
  else if (id === "rec-case") casesEnter();
  else if (histSid && !histRange) { hist.stop(); histFeed.renew(); hist.start(); }
} });
setNav = tbSubnav("#settings-nav", { key: "ba.set", onChange: (id) => {
  if (id === "set-serial") refreshPorts();
  if (id === "set-video") vidLoadDevices().then(() => vidLoadFormats(false));
  if (id === "set-modules") kvmRefresh();
  if (id === "set-diag") refreshDiag();
  settingsPanelLoad(id);
} });
tbSplit("#bench-split", { key: "ba.bench", min: 300 });
$("guide-hide").addEventListener("click", () => { lsSet("ba.guideHidden", "1"); $("guide").hidden = true; toast("已隱藏「開始使用」"); });

fetch("/api/health", { headers: { "X-Toolbox-Request": "1" } })
  .then((r) => r.json())
  .then((p) => { health = p || {}; if (p && p.version) $("app-ver").textContent = p.version; })
  .catch(() => {});
syncThemeIcon();
pollState().then(route);
setInterval(pollState, 2000);
setInterval(() => {
  if (curPage === "records" && recTabs.current() === "rec-ai" && $("act-auto").checked) refreshActivity(false);
}, 1500);
setInterval(() => { if (curPage === "settings") { refreshDiag(); awakeRefresh(); } }, 5000);
