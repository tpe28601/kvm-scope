// BIOS Automation Web UI（ui-kit 3.4.0，無框架）。所有資料走 daemon API。
"use strict";

const $ = (id) => document.getElementById(id);
const MAX_LINES = 5000;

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

function fmtTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  return d.toISOString().slice(11, 23);
}
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function badge(text, kind) {
  const b = el("span", "tb-badge" + (kind ? " tb-badge--" + kind : ""), text);
  return b;
}

/* ---------- hash routing ---------- */
const SECTIONS = ["overview", "log", "console", "duts", "activity", "video", "memory", "reserved"];
function route() {
  let name = location.hash.replace("#", "") || "overview";
  if (!SECTIONS.includes(name)) name = "overview";  // 打錯連結不再白屏（如 #dut ≠ #duts）
  for (const s of SECTIONS) $(s).hidden = s !== name;
  // Active tab via aria-current (ui-kit has no .tb-tab--active rule).
  document.querySelectorAll(".tb-tab").forEach((a) => {
    if (a.getAttribute("href") === "#" + name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  if (name === "duts") refreshDuts();
  if (name === "activity") refreshActivity(true);
  if (name === "video") videoEnter(); else videoLeave();
  if (name === "memory") memRefresh();
}
window.addEventListener("hashchange", route);

// 必須在 boot 的 route() 之前宣告：videoEnter/videoLeave 會存取它，
// let 的 TDZ 會讓第一次 route() 拋 ReferenceError 並中斷整個頂層啟動。
let vidTimer = null;
let vidStreamAttached = false;  // <img> 目前是否掛在 /api/video/stream 上
let vidOpenInFlight = false;    // 同時只讓一個 open/close 自動流程在跑
let vidFmtRows = [];            // /api/video/formats 的原生格式列（三個下拉的資料源）

/* ---------- theme ---------- */
$("theme-toggle").addEventListener("click", () => {
  const cur = window.TbTheme && TbTheme.get();
  if (cur) TbTheme.set(cur.resolved === "dark" ? "light" : "dark");
});

/* ---------- overview / service poll ---------- */
async function pollState() {
  try {
    const st = await get("/api/state");
    $("svc-state").textContent = "運作中";
    $("svc-state").className = "tb-badge tb-badge--ok";
    $("dot-service").className = "tb-dot tb-dot--ok";
    $("ov-service").textContent = "ok";
    $("ov-captures").textContent = st.captures.filter((c) => c.state === "running" || c.state === "reconnecting").length;
    $("ov-tasks").textContent = st.service.running_tasks;
    const list = $("ov-capture-list");
    list.replaceChildren();
    for (const c of st.captures) {
      if (c.state === "stopped" || c.state === "error") continue;
      const row = el("div", "tb-row");
      row.append(badge(c.state, c.state === "running" ? "ok" : "warn"),
                 el("strong", "", c.dut_id),
                 el("span", "tb-muted tb-small", `${c.session_id} · ${c.bytes_captured} bytes · chunks ${c.chunks} · gaps ${c.gaps} · tx ${c.tx_bytes}`));
      const stop = el("button", "tb-btn tb-btn--sm", "停止");
      stop.addEventListener("click", async () => { await post("/api/captures/stop", { session_id: c.session_id }); });
      row.append(el("span", "tb-spacer"), stop);
      list.append(row);
    }
    // One /api/duts call per poll; the selectors below reuse this result.
    const duts = await get("/api/duts");
    $("ov-duts").textContent = duts.length;
    await refreshOverviewEvents(duts);
    fillSessionSelect();
    fillConsoleDutSelect(duts);
    fillActivityDutSelect(duts);
    fillKvmDutSelect(duts);
  } catch (err) {
    $("svc-state").textContent = "無法連線";
    $("svc-state").className = "tb-badge tb-badge--danger";
    $("dot-service").className = "tb-dot tb-dot--danger";
  }
}

async function refreshOverviewEvents(duts) {
  const targets = [...duts.map((d) => d.dut_id), "mcp"].slice(0, 6);
  const all = [];
  for (const d of targets) {
    try {
      const ev = await get(`/api/events?dut_id=${encodeURIComponent(d)}&limit=8&tail=1`);
      for (const e of ev.events) all.push({ ...e, dut_id: d });
    } catch { /* dut may vanish mid-poll */ }
  }
  all.sort((a, b) => (a.t || 0) - (b.t || 0));  // storage event key is "t" (ms)
  const list = $("ov-events");
  list.replaceChildren();
  for (const e of all.slice(-12).reverse()) list.append(eventRow(e));
}

function eventRow(e) {
  const row = el("div", "ba-event");
  const kind = e.type.includes("error") ? "danger" : e.type.includes("gap") ? "warn"
    : e.type === "mcp.tool_call" ? "accent" : "";
  row.append(el("span", "ba-event__t", fmtTime(e.t)), badge(e.type, kind || undefined));
  if (e.data) {
    const keys = ["dut_id", "tool", "outcome", "session_id", "level", "kind", "bytes", "message"];
    const parts = keys.filter((k) => e.data[k] !== undefined).map((k) => `${k}=${String(e.data[k]).slice(0, 60)}`);
    if (parts.length) row.append(el("span", "ba-event__d", parts.join("  ")));
  }
  return row;
}

/* ---------- log view ---------- */
const LEVEL_RX = [
  [/\b(ERROR|ERR|FAIL|FAILED|ASSERT|PANIC|CRASH|BUG:)\b/, "ba-lv-error"],
  [/\b(WARN|WARNING|DEPRECATED)\b/, "ba-lv-warn"],
  [/\b(INFO|NOTICE)\b/, "ba-lv-info"],
];

const logView = { session: null, cursor: 0, follow: false, rangeMode: false, banner: null, lineNo: 0 };

// n: display line number; textNodes: optional child nodes for the text span
// (e.g. search-highlighted segments) instead of the plain line text.
function logLineNode(line, n, textNodes) {
  const row = el("div", "ba-log__row");
  row.append(el("span", "ba-log__n", String(n ?? "")),
             el("span", "ba-log__ts", fmtTime(line.t_ms)));
  const text = el("span", "ba-log__text");
  if (textNodes) textNodes.forEach((n) => text.append(n));
  else text.append(document.createTextNode(line.text));
  for (const [rx, cls] of LEVEL_RX) if (rx.test(line.text)) { row.classList.add(cls); break; }
  row.append(text);
  return row;
}

function fillSessionSelect() {
  const sel = $("log-session");
  get("/api/sessions").then((rows) => {
    const active = rows.filter((r) => r.state === "active").slice(0, 50);
    const current = sel.value;
    sel.replaceChildren(...active.map((r) => {
      const o = el("option", "", `${r.dut_id} · ${r.name} · ${r.session_id}`);
      o.value = r.session_id;
      return o;
    }));
    if (current && active.some((r) => r.session_id === current)) sel.value = current;
    else if (!active.length && logView.session) sel.append(el("option", "", ""));
  }).catch(() => {});
}

function trimLogView() {
  const view = $("log-view");
  while (view.childElementCount > MAX_LINES) view.firstElementChild.remove();
}

async function logFollowTick() {
  if (!logView.follow || !logView.session || logView.rangeMode) return;
  try {
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(logView.session)}&max_bytes=32768&cursor=${logView.cursor}`);
    if (res.lines.length) {
      const view = $("log-view");
      for (const line of res.lines) view.append(logLineNode(line, ++logView.lineNo));
      trimLogView();
      if ($("log-autoscroll").checked) view.scrollTop = view.scrollHeight;
    }
    logView.cursor = res.cursor;
    $("log-status").textContent = `總 ${res.total} bytes · 游標 ${logView.cursor}` +
      (res.dropped ? ` · 跳過 ${res.dropped} bytes` : "") + (res.gaps.length ? ` · gaps ${res.gaps.length}` : "");
  } catch (err) { $("log-status").textContent = String(err); }
}

$("log-session").addEventListener("change", (e) => {
  logView.session = e.target.value || null;
  logView.cursor = 0;
  logView.lineNo = 0;
  logView.rangeMode = false;
  $("log-view").replaceChildren();
  $("log-results").classList.add("tb-hidden");
  showBanner(null);
});

function showBanner(text, kind) {
  const b = $("log-banner");
  if (!text) { b.classList.add("tb-hidden"); return; }
  b.className = "tb-badge " + (kind || "tb-badge--accent");
  b.textContent = text;
}

$("log-follow").addEventListener("click", async () => {
  if (!logView.session) { showBanner("請先選擇 session", "tb-badge--warn"); return; }
  if (logView.rangeMode) {  // back to live tail
    logView.rangeMode = false;
    $("log-view").replaceChildren();
    logView.cursor = 0;
    showBanner(null);
  }
  if (!logView.follow) {
    // Jump straight to the end so follow only shows new data from now on.
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(logView.session)}&max_bytes=32768`);
    $("log-view").replaceChildren(...res.lines.map((l, i) => logLineNode(l, i + 1)));
    logView.lineNo = res.lines.length;
    logView.cursor = res.cursor;
    logView.follow = true;
    $("log-follow").innerHTML = '<i data-tb-icon="pause"></i>暫停跟隨';
  } else {
    logView.follow = false;
    $("log-follow").innerHTML = '<i data-tb-icon="play"></i>跟隨最新';
  }
});

$("log-search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!logView.session) { showBanner("請先選擇 session", "tb-badge--warn"); return; }
  const pattern = $("log-pattern").value;
  try {
    const res = await get(`/api/log/search?session_id=${encodeURIComponent(logView.session)}` +
                          `&pattern=${encodeURIComponent(pattern)}&max_matches=100`);
    const box = $("log-results");
    box.classList.remove("tb-hidden");
    box.replaceChildren(el("p", "tb-small tb-muted",
      `搜尋「${pattern}」：${res.match_count} 筆（游標 ${res.cursor}/${res.total}）` + (res.has_more ? "，尚有後續可用 from_cursor 續查" : "")));
    for (const m of res.matches.slice(0, 50)) {
      const row = el("div", "ba-event");
      row.append(el("span", "ba-event__t", fmtTime(m.t_ms)),
                 el("code", "", m.text.slice(0, 300)));
      const jump = el("button", "tb-btn tb-btn--sm", "附近內容");
      jump.addEventListener("click", () => viewAround(m.goffset, pattern));
      row.append(el("span", "tb-spacer"), jump);
      box.append(row);
    }
  } catch (err) { showBanner(String(err), "tb-badge--danger"); }
});

async function viewAround(goffset, pattern) {
  let rx;
  try {
    rx = new RegExp(pattern, "gi");  // Python-side patterns may be invalid in JS: validate before clearing the view
  } catch (err) { showBanner(String(err), "tb-badge--danger"); return; }
  logView.follow = false;
  logView.rangeMode = true;
  const start = Math.max(0, goffset - 4096);
  const res = await get(`/api/log/range?session_id=${encodeURIComponent(logView.session)}&start=${start}&length=32768`);
  const view = $("log-view");
  const rows = res.lines.map((line, i) => {
    const nodes = [];
    let last = 0;
    rx.lastIndex = 0;
    let m;
    while ((m = rx.exec(line.text)) !== null) {
      nodes.push(document.createTextNode(line.text.slice(last, m.index)));
      nodes.push(el("mark", "ba-match", m[0]));
      last = m.index + m[0].length;
      if (m[0].length === 0) rx.lastIndex++;
    }
    nodes.push(document.createTextNode(line.text.slice(last)));
    return logLineNode(line, i + 1, nodes);
  });
  view.replaceChildren(...rows);
  logView.lineNo = rows.length;
  showBanner(`檢視 offset ${start} 起的 ${res.lines.length} 行（點「跟隨最新」回即時）`);
  const el2 = view.querySelector(".ba-match");
  if (el2) el2.scrollIntoView({ block: "center" });
}

$("log-verify").addEventListener("click", async () => {
  if (!logView.session) return;
  try {
    const res = await get(`/api/log/verify?session_id=${encodeURIComponent(logView.session)}`);
    showBanner(res.ok ? `完整性檢查通過（${res.chunks_checked} chunks）`
                      : `完整性問題 ${res.problems.length} 筆：${JSON.stringify(res.problems.slice(0, 3))}`,
               res.ok ? "tb-badge--ok" : "tb-badge--danger");
  } catch (err) { showBanner(String(err), "tb-badge--danger"); }
});

async function exportLog(fmt) {
  if (!logView.session) return;
  try {
    const res = await post("/api/log/export", { session_id: logView.session, fmt });
    showBanner(`已匯出 ${res.path}（sha256 ${res.sha256.slice(0, 12)}…）` +
               ` — 下載：/api/exports/${encodeURIComponent(res.path.split(/[\\/]/).pop())}`);
  } catch (err) { showBanner(String(err), "tb-badge--danger"); }
}
$("log-export-txt").addEventListener("click", () => exportLog("txt"));
$("log-export-json").addEventListener("click", () => exportLog("json"));

/* ---------- console ---------- */
const conView = { session: null, cursor: 0, follow: false, lineNo: 0 };

function fillConsoleDutSelect(duts) {
  const sel = $("con-dut");
  const rows = duts || [];
  const usable = rows.filter((d) => d.topology !== "log_only");
  const current = sel.value;
  sel.replaceChildren(...usable.map((d) => {
    const o = el("option", "", `${d.dut_id}（${d.topology}）`);
    o.value = d.dut_id;
    return o;
  }));
  if (current && usable.some((d) => d.dut_id === current)) sel.value = current;
  if (usable.length) refreshConsoleTarget().catch(() => {});
}

async function refreshConsoleTarget() {
  const dut = $("con-dut").value;
  if (!dut) return;
  const t = await get(`/api/console/target?dut_id=${encodeURIComponent(dut)}`);
  const perm = $("con-perm");
  perm.textContent = "權限：" + t.permission;
  perm.className = "tb-badge" + (t.permission === "readonly" ? "" : " tb-badge--ok");
  $("con-wire").textContent = `通道：${t.channel_kind} · ${t.connected ? "已連線（session " + t.session_id + "）" : "未開始收集"}`;
  if (conView.session !== t.session_id) {  // keep the follow cursor while the session is unchanged
    conView.session = t.session_id;
    conView.cursor = 0;
  }
}
$("con-dut").addEventListener("change", () => { conView.follow = false; conView.lineNo = 0; $("con-view").replaceChildren(); refreshConsoleTarget(); });

$("con-follow").addEventListener("click", async () => {
  if (!conView.session) { $("con-feedback").textContent = "尚未開始收集，無法跟隨輸出"; return; }
  conView.follow = !conView.follow;
  if (conView.follow) {
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(conView.session)}&max_bytes=16384`);
    $("con-view").replaceChildren(...res.lines.map((l, i) => logLineNode(l, i + 1)));
    conView.lineNo = res.lines.length;
    conView.cursor = res.cursor;
  }
  $("con-follow").innerHTML = conView.follow ? '<i data-tb-icon="pause"></i>暫停' : '<i data-tb-icon="play"></i>跟隨輸出';
});

$("con-send-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const dut = $("con-dut").value;
  const value = $("con-text").value;
  if (!dut || !value) return;
  const body = { dut_id: dut, newline: $("con-newline").checked };
  if ($("con-hex").checked) body.data = value.replace(/\s+/g, ""); else body.text = value;
  try {
    const res = await post("/api/console/send", body);
    $("con-feedback").textContent = `已送出 ${res.bytes_sent} bytes`;
    $("con-text").value = "";
  } catch (err) {
    $("con-feedback").textContent = String(err) +
      (String(err).includes("PERMISSION_DENIED") ? "（請在 DUT 頁由本機操作者授權 console_hid）" : "");
  }
});

/* ---------- DUT page ---------- */
function portCell(p) {
  if (!p) return el("span", "tb-muted", "—");
  const dot = p.present ? (p.open_by_us ? "tb-dot tb-dot--busy" : "tb-dot tb-dot--ok") : "tb-dot tb-dot--danger";
  const wrap = el("span", "tb-row");
  wrap.append(el("span", dot), el("code", "", p.current_device || p.device_hint || "未偵測"));
  if (p.configured_key) wrap.append(el("span", "tb-muted tb-small", " " + p.configured_key));
  return wrap;
}

async function refreshDuts() {
  const rows = await get("/api/duts");
  const tbody = $("dut-rows");
  tbody.replaceChildren(...rows.map((d) => {
    const tr = document.createElement("tr");
    const idCell = el("td");
    idCell.append(el("strong", "", d.dut_id),
                  el("div", "tb-muted tb-small", d.name + (d.note ? " · " + d.note : "")));
    const permCell = document.createElement("td");
    const sel = el("select", "tb-select");
    for (const lv of ["readonly", "console_hid", "power", "flash"]) {
      const o = el("option", "", lv);
      o.value = lv;
      if (lv === d.effective_permission) o.selected = true;
      sel.append(o);
    }
    sel.addEventListener("change", async () => {
      try { await post("/api/permission", { dut_id: d.dut_id, level: sel.value }); refreshDuts(); }
      catch (err) { alert(String(err)); }
    });
    permCell.append(sel, el("div", "tb-muted tb-small", "本機授權"));
    const capCell = document.createElement("td");
    const cap = d.sessions && d.sessions.find((s) => s.state === "active");
    capCell.append(badge(cap ? "收集中 " + cap.kind : "閒置", cap ? "ok" : undefined));
    const actCell = document.createElement("td");
    const mk = (label, cls, fn) => {
      const b = el("button", "tb-btn tb-btn--sm " + cls, label);
      b.addEventListener("click", fn);
      return b;
    };
    actCell.append(
      mk("收 log", "", () => post("/api/captures/start", { dut_id: d.dut_id, kind: "log" })
            .then(refreshDuts).catch((e) => alert(String(e)))),
      ...(d.topology === "separate_uart"
          ? [mk("收 console", "", () => post("/api/captures/start", { dut_id: d.dut_id, kind: "console" })
                .then(refreshDuts).catch((e) => alert(String(e))))]
          : []),
      mk("編輯", "", () => fillForm(d)),
      mk("移除", "tb-btn--danger", () => {
        if (confirm(`移除 ${d.dut_id}？（歷史與 session 檔保留）`))
          post(`/api/duts/${encodeURIComponent(d.dut_id)}/remove`, {})
            .then(refreshDuts).catch((e) => alert(String(e)));
      }));
    tr.append(idCell, el("td", "", d.topology), portCellWrap(d.ports.log), portCellWrap(d.ports.console),
              permCell, capCell, actCell);
    return tr;
  }));
  const ports = await get("/api/ports");
  $("port-rows").replaceChildren(...ports.map((p) => {
    const tr = document.createElement("tr");
    tr.append(el("td", "", p.device), el("td", "", p.key || ""), el("td", "", (p.description || "").slice(0, 80)),
              el("td", "", p.open_by_us ? "本 daemon 占用" : "可用"));
    return tr;
  }));
}

function portCellWrap(p) {
  const td = document.createElement("td");
  td.append(portCell(p));
  return td;
}

$("dut-topology").addEventListener("change", () => {
  $("dut-console-field").classList.toggle("tb-hidden", $("dut-topology").value !== "separate_uart");
});

function fillForm(d) {
  $("dut-mode").value = "update";
  $("dut-form-title").textContent = "編輯 DUT：" + d.dut_id;
  $("dut-id").value = d.dut_id;
  $("dut-id").disabled = true;
  $("dut-name").value = d.name || "";
  $("dut-topology").value = d.topology;
  $("dut-log").value = d.ports.log.configured_key || d.ports.log.current_device || "";
  $("dut-console").value = (d.ports.console && (d.ports.console.configured_key || d.ports.console.current_device)) || "";
  $("dut-note").value = d.note || "";
  $("dut-form-cancel").classList.remove("tb-hidden");
  $("dut-topology").dispatchEvent(new Event("change"));
}
$("dut-form-cancel").addEventListener("click", () => {
  $("dut-form").reset();
  $("dut-mode").value = "create";
  $("dut-id").disabled = false;
  $("dut-form-title").textContent = "註冊 DUT";
  $("dut-form-cancel").classList.add("tb-hidden");
});

function bindingFrom(value, baud) {
  const v = value.trim();
  if (!v) throw new Error("埠欄位不可空白");
  const serial = { baudrate: Number(baud) || 115200 };
  if (/^COM\d+$/i.test(v)) return { device_hint: v.toUpperCase(), serial };
  return { key: v, serial };
}

$("dut-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const topology = $("dut-topology").value;
    const ports = { log: bindingFrom($("dut-log").value, $("dut-baud").value) };
    if (topology === "separate_uart") ports.console = bindingFrom($("dut-console").value, $("dut-baud").value);
    const payload = { dut_id: $("dut-id").value, name: $("dut-name").value, topology, ports,
                      note: $("dut-note").value };
    if ($("dut-mode").value === "create") await post("/api/duts", payload);
    else await post(`/api/duts/${encodeURIComponent(payload.dut_id)}/update`,
                    { name: payload.name, note: payload.note, topology, ports });
    $("dut-form-cancel").click();
    refreshDuts();
  } catch (err) { alert(String(err)); }
});

/* ---------- AI Activity ---------- */
let actCursor = 0;
function fillActivityDutSelect(duts) {
  const sel = $("act-dut");
  const rows = duts || [];
  const opts = [el("option", "", "mcp（全域工具）")];
  opts[0].value = "mcp";
  for (const d of rows) { const o = el("option", "", d.dut_id); o.value = d.dut_id; opts.push(o); }
  const current = sel.value;
  sel.replaceChildren(...opts);
  if (current && opts.some((o) => o.value === current)) sel.value = current;
}
async function refreshActivity(reset) {
  const dut = $("act-dut").value;
  if (!dut) return;
  if (reset) { actCursor = 0; $("act-list").replaceChildren(); }
  try {
    const res = await get(`/api/events?dut_id=${encodeURIComponent(dut)}&after_index=${actCursor}&limit=200`);
    if (res.events.length) {
      const list = $("act-list");
      for (const e of res.events) list.append(eventRow(e));
      while (list.childElementCount > 1000) list.firstElementChild.remove();
      actCursor = res.next_index !== undefined ? res.next_index : actCursor + res.events.length;
    }
  } catch { /* ignore transient */ }
}
$("act-dut").addEventListener("change", () => refreshActivity(true));

/* ---------- boot ---------- */
route();
pollState();
// Topbar port label: /api/health answers a flat body (no {ok,result} envelope),
// so read it with plain fetch instead of api(). Build-Runner parity.
fetch("/api/health", { headers: { "X-Toolbox-Request": "1" } })
  .then((r) => r.json())
  .then((p) => { if (p && p.port) $("svc-port").textContent = `本機服務 port ${p.port}`; })
  .catch(() => {});
setInterval(pollState, 2000);
setInterval(logFollowTick, 1000);
setInterval(() => { if (!$("console").hidden && conView.follow && conView.session) conFollowTick(); }, 1000);
setInterval(() => { if (!$("activity").hidden && $("act-auto").checked) refreshActivity(false); }, 1500);

async function conFollowTick() {
  try {
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(conView.session)}&max_bytes=16384&cursor=${conView.cursor}`);
    const view = $("con-view");
    for (const line of res.lines) view.append(logLineNode(line, ++conView.lineNo));
    while (view.childElementCount > MAX_LINES) view.firstElementChild.remove();
    view.scrollTop = view.scrollHeight;
    conView.cursor = res.cursor;
  } catch { /* session may stop */ }
}

/* ---------- video (M2: UVC capture, MJPG passthrough) ---------- */
// vidTimer／vidStreamAttached 宣告在 routing 區（boot 之前）：route() 會經
// videoEnter→vidTick 觸碰它們，let 的 TDZ 會让整个頂層啟動當機。

function vidIndex() {
  // parseInt("") is NaN; the no-device placeholder option also falls back to
  // its text as value. Treat any non-numeric pick as "no device".
  const n = parseInt($("vid-device").value, 10);
  return Number.isNaN(n) ? null : n;
}

// 手動開啟模式（2026-12-12）：只有按「開啟」才開，開了就一直開著直到按
// 「關閉」；頁面載入、輪詢、斷線、改下拉都不會自己開關裝置。
function vidButtons(state) {
  const live = state && state !== "closed" && state !== "lost";
  $("vid-open").disabled = live;          // lost 時可按「開啟」重新開
  $("vid-close").disabled = !state || state === "closed";
  if (!live) $("vid-apply").disabled = true;
}

function vidShowStatus(st) {
  const bits = [];
  if (!st.available) bits.push("此電腦無法使用 Media Foundation");
  if (st.state !== "closed") {
    const f = st.format || {};
    bits.push(`${st.device_name} · ${f.fourcc} ${f.width}x${f.height}@${Math.round((f.fps || 0) * 100) / 100}`);
    if (f.jpeg) bits.push(`高畫質 JPEG 品質 ${f.quality}`);
    bits.push(`影格 ${st.frames} · 量測 ${st.measured_fps} fps`);
    if (st.encoder && st.encoder.encode_ms) bits.push(`壓縮每張 ${st.encoder.encode_ms} ms`);
    if (st.last_error) bits.push(`⚠ ${st.last_error}`);
  } else if (st.available) bits.push("裝置關閉");
  $("vid-status").textContent = bits.join(" · ");
}

async function vidLoadDevices() {
  const sel = $("vid-device");
  sel.replaceChildren();
  try {
    const devices = await get("/api/video/devices");
    if (!devices.length) {
      const none = el("option", "", "（找不到 UVC 裝置）");
      none.value = "";  // option value would otherwise fall back to the label text
      sel.append(none);
      vidButtons("closed");
      $("vid-status").textContent = "找不到 UVC 擷取裝置（HDMI 擷取卡未插入？）";
      return;
    }
    for (const d of devices) {
      const opt = el("option", "", `${d.index}: ${d.name}${d.is_open ? "（開啟中）" : ""}`);
      opt.value = String(d.index);
      sel.append(opt);
    }
    const st = await get("/api/video/status");
    if (st.state !== "closed") sel.value = String(st.device_index);
    vidButtons(st.state);
    vidShowStatus(st);
  } catch (err) {
    $("vid-status").textContent = err.message;
  }
}

// fps 選項鍵：去尾零（59.94→"59.94"、60.0→"60"），下拉 value 與比對都用它
function vidFpsKey(fps) { return String(Math.round(fps * 100) / 100); }

// refresh=false：只讀 daemon 的快取（上次開啟時記下的格式），不碰裝置；
// refresh=true 只在按「重新讀取」時用（裝置關閉時會短暫開啟一次）。
async function vidLoadFormats(refresh) {
  const rows = $("vid-format-rows");
  rows.replaceChildren();
  // 重新載入後盡量保留使用者選的；使用中格式（chosen）優先對齊
  const keepCc = $("vid-fourcc").value;
  const keepRes = $("vid-res").value;
  const keepFps = $("vid-fps").value;
  const idx = vidIndex();
  vidFmtRows = [];
  if (idx != null) {
    try { vidFmtRows = await get(`/api/video/formats?index=${idx}${refresh === true ? "&refresh=1" : ""}`); }
    catch (err) {
      const td = el("td", "tb-muted", err.message);
      td.colSpan = 5;
      const tr = el("tr");
      tr.append(td);
      rows.append(tr);
    }
  }
  for (const t of vidFmtRows) {
    const tr = el("tr");
    tr.append(el("td", "", "#" + t.index), el("td", "", t.fourcc),
              el("td", "", `${t.width}x${t.height}`), el("td", "", vidFpsKey(t.fps)),
              el("td", "tb-muted", t.chosen ? "使用中" : ""));
    rows.append(tr);
  }
  const chosen = vidFmtRows.find(t => t.chosen);
  vidFillFourccs(chosen ? chosen.fourcc : keepCc);
  vidFillRes(chosen ? `${chosen.width}x${chosen.height}` : keepRes);
  vidFillFps(chosen ? vidFpsKey(chosen.fps) : keepFps);
}

function vidFillFourccs(keep) {
  const sel = $("vid-fourcc");
  sel.replaceChildren();
  // MJPG 置頂（直通零解碼＝建議），其餘去重字母序
  const ccs = [...new Set(vidFmtRows.map(t => t.fourcc))].sort((a, b) =>
    (a === "MJPG" ? -1 : 0) - (b === "MJPG" ? -1 : 0) || a.localeCompare(b));
  for (const cc of ccs) {
    const label = cc === "MJPG" ? "MJPG（建議）"
      : cc === "NV12" ? "NV12（高畫質：本機壓 JPEG）"
      : cc + "（無法預覽）";
    const opt = el("option", "", label);
    opt.value = cc;
    sel.append(opt);
  }
  if (!ccs.length) {  // 尚未枚舉到裝置：維持交後端預設（MJPG）
    const opt = el("option", "", "自動");
    opt.value = "";
    sel.append(opt);
  }
  if (ccs.includes(keep)) sel.value = keep;
  vidShowQuality();
}

// V3：只有 NV12 高畫質模式才有「畫質」選項（記住上次的選擇）
$("vid-quality").value = localStorage.getItem("ba.vidQuality") || "92";
function vidShowQuality() {
  $("vid-quality-field").hidden = $("vid-fourcc").value !== "NV12";
}
$("vid-quality").addEventListener("change", () => {
  localStorage.setItem("ba.vidQuality", $("vid-quality").value);
  vidOnFormatPick();
});

function vidFillRes(keep) {
  const sel = $("vid-res");
  sel.replaceChildren();
  const auto = el("option", "", "自動");
  auto.value = "";
  sel.append(auto);
  const cc = $("vid-fourcc").value;
  const sizes = [...new Set(vidFmtRows
    .filter(t => !cc || t.fourcc === cc)
    .map(t => `${t.width}x${t.height}`))]
    .sort((a, b) => {
      const [aw, ah] = a.split("x").map(Number);
      const [bw, bh] = b.split("x").map(Number);
      return bw * bh - aw * ah;
    });
  for (const s of sizes) {
    const opt = el("option", "", s);
    opt.value = s;
    sel.append(opt);
  }
  if (keep && [...sel.options].some(o => o.value === keep)) sel.value = keep;
}

function vidFillFps(keep) {
  const sel = $("vid-fps");
  sel.replaceChildren();
  const auto = el("option", "", "自動");
  auto.value = "";
  sel.append(auto);
  const cc = $("vid-fourcc").value;
  const res = $("vid-res").value;
  const [w, h] = (res || "").split("x").map(Number);
  const fpsList = [...new Set(vidFmtRows
    .filter(t => (!cc || t.fourcc === cc) && (!res || (t.width === w && t.height === h)))
    .map(t => vidFpsKey(t.fps)))]
    .sort((a, b) => b - a);
  for (const f of fpsList) {
    const opt = el("option", "", f);
    opt.value = f;
    sel.append(opt);
  }
  if (keep && [...sel.options].some(o => o.value === keep)) sel.value = keep;
}

// 三個下拉 → open 的 body；空白＝該項交後端預設（fourcc 預設 MJPG、
// 解析度/fps 為 0 時 pick_format 挑 1080p 以下最佳）
function vidFormatBody() {
  const body = {};
  const idx = vidIndex();
  if (idx != null) body.index = idx;
  const cc = $("vid-fourcc").value;
  const res = $("vid-res").value;
  const fps = $("vid-fps").value;
  if (cc) body.fourcc = cc;
  if (cc === "NV12") body.quality = parseInt($("vid-quality").value, 10) || 92;
  if (res) {
    const [w, h] = res.split("x").map(Number);
    body.width = w;
    body.height = h;
  }
  if (fps) body.fps = parseFloat(fps);
  return body;
}

// 擷取中改選格式：不立即重開（反覆開關正是 commit 暴增的成因），
// 只亮起「套用格式」，由使用者按下才關閉再開啟一次。
async function vidOnFormatPick() {
  let st;
  try { st = await get("/api/video/status"); } catch { return; }
  if (st.state === "closed" || st.state === "lost") return;  // 沒在擷取：下次開啟時套用
  $("vid-apply").disabled = false;
  $("vid-status").textContent = "已選擇新格式：按「套用格式」才會生效。";
}

$("vid-fourcc").addEventListener("change", () => { vidShowQuality(); vidFillRes(); vidFillFps(); vidOnFormatPick(); });
$("vid-res").addEventListener("change", () => { vidFillFps(); vidOnFormatPick(); });
$("vid-fps").addEventListener("change", () => { vidOnFormatPick(); });

async function vidTick() {
  if ($("video").hidden) return;
  let st;
  try { st = await get("/api/video/status"); }
  catch (err) { $("vid-status").textContent = err.message; return; }
  vidShowStatus(st);
  vidButtons(st.state);
  const img = $("vid-img");
  const empty = $("vid-empty");
  if (st.state !== "running") {
    img.removeAttribute("src");
    vidStreamAttached = false;
    img.style.display = "none";
    empty.style.display = "";
    if (st.state === "closed") {
      $("vid-empty-hint").textContent = st.last_stop
        ? `${st.last_stop.reason}。確認後按「開啟」重新開啟。`
        : "按「開啟」開始擷取；開啟後會一直開著，直到按「關閉」。";
    } else if (st.state === "lost") {
      $("vid-empty-hint").textContent =
        `裝置中斷：${st.last_error || ""}。接回訊號源或擷取卡後，按「開啟」重新開啟。`;
    } else if (st.state === "closing") {
      $("vid-empty-hint").textContent = "裝置關閉中…";
    } else {
      $("vid-empty-hint").textContent = "已開啟，等待影格中（HDMI 可能無訊號源）…";
    }
    return;
  }
  if (st.format && st.format.fourcc && st.format.fourcc !== "MJPG" && !st.format.jpeg) {
    // YUY2/NV12 等原始影格不是 JPEG：本工具零轉碼設計，瀏覽器無法顯示。
    // 不掛 <img>（挂了必破圖），直接給提示；影格計數仍照常更新。
    img.removeAttribute("src");
    vidStreamAttached = false;
    img.style.display = "none";
    empty.style.display = "";
    $("vid-empty-hint").textContent =
      `${st.format.fourcc} 為原始格式（未經轉碼），瀏覽器無法直接預覽影格；影格計數仍正常。改選 MJPG 或 NV12（高畫質）即可看畫面。`;
    return;
  }
  empty.style.display = "none";
  img.style.display = "";
  vidApplyView();
  if ($("vid-live").checked) {
    // 即時串流：src 只掛一次，瀏覽器自行接 MJPEG part（每秒重設會閃）
    if (!vidStreamAttached) {
      img.src = "/api/video/stream";
      vidStreamAttached = true;
    }
  } else {
    img.src = `/api/video/frame?ts=${Date.now()}`;
    vidStreamAttached = false;
  }
}

// 開啟裝置（手動按鈕、自動開啟/重連、換格式重開共用）。retry=true：
// 先 close 清掉現有/dead session（open 對残存 session 會回 VIDEO_BUSY）。
async function vidTryAutoOpen(retry, label) {
  if (vidOpenInFlight) return;
  vidOpenInFlight = true;
  const body = vidFormatBody();
  $("vid-status").textContent = label
    || (retry ? "裝置中斷，自動重開中…" : "自動開啟裝置…");
  try {
    if (retry) {
      try { await post("/api/video/close", {}); } catch { /* 清不掉也要試開啟 */ }
    }
    const st = await post("/api/video/open", body);
    vidShowStatus(st);
    vidButtons(st.state);
    $("vid-apply").disabled = true;
    vidLoadFormats();  // 同步「使用中」格式到選單（開啟時才知道實際選了什麼）
    vidTick();
  } catch (err) {
    const head = label ? label.replace(/\u2026$/, "")
                       : (retry ? "自動重開失敗" : "自動開啟失敗");
    $("vid-status").textContent = `${head}：${err.message}`;
  } finally {
    vidOpenInFlight = false;
  }
}

// MJPG 模組在 HDMI 無訊號時可能完全不吐影格：img 載入失敗要回到提示狀態。
$("vid-img").addEventListener("error", () => {
  const streamWas = vidStreamAttached;
  vidStreamAttached = false;  // 裝置若仍 running，下一秒 tick 自動重連串流
  if ($("video").hidden) return;
  $("vid-img").style.display = "none";
  $("vid-empty").style.display = "";
  $("vid-empty-hint").textContent = streamWas
    ? "即時串流中斷（裝置已關閉？若仍在擷取會自動重連）。"
    : "影格尚未就緒（HDMI 無訊號源時 MJPG 可能不輸出影格）。";
});

function videoEnter() {
  kvmRefresh();
  // formats 相依 devices 選單的值，必須等它載入完（平行會拿到空 idx，
  // 格式選單就永遠只剩「自動」一項）。
  // 只讀快取格式：進頁面不會開關裝置（2026-12-11 審查 #1）
  vidLoadDevices().then(() => vidLoadFormats(false));
  vidTick();
  if (!vidTimer) vidTimer = setInterval(vidTick, 1000);
}

function videoLeave() {
  if (kvmActive) kvmStop("leave_page");
  if (vidTimer) { clearInterval(vidTimer); vidTimer = null; }
  // 卸下串流 src：不然離開分頁後 daemon 仍對隱形 <img> 推影格，白佔一條連線
  $("vid-img").removeAttribute("src");
  vidStreamAttached = false;
}

$("vid-refresh").addEventListener("click", () => { vidLoadDevices().then(() => vidLoadFormats(true)); });
$("vid-device").addEventListener("change", () => vidLoadFormats(false));
$("vid-open").addEventListener("click", async () => {
  // lost 的舊 session 要先 close 才能再開
  let st = null;
  try { st = await get("/api/video/status"); } catch { /* 交給 open 回報 */ }
  vidTryAutoOpen(!!st && st.state === "lost", "開啟中…");
});
$("vid-apply").addEventListener("click", () => { vidTryAutoOpen(true, "套用新格式…"); });
$("vid-close").addEventListener("click", async () => {
  try {
    const r = await post("/api/video/close", {});
    if (r.state === "abandoned") {
      $("vid-status").textContent = r.hint || "驅動卡死：已孤離擷取工作，接回訊號源或重插擷取卡後重試開啟。";
    }
    await vidLoadDevices();
    await vidLoadFormats(false);
  } catch (err) { $("vid-status").textContent = err.message; }
});
$("vid-save").addEventListener("click", () => {
  const a = document.createElement("a");
  a.href = `/api/video/frame?ts=${Date.now()}`;
  a.download = "frame.jpg";
  a.click();
});
$("vid-fs").addEventListener("click", () => {
  if (document.fullscreenElement) { document.exitFullscreen(); return; }
  $("vid-box").requestFullscreen().catch(() => {
    $("vid-status").textContent = "瀏覽器拒絕全螢幕（需由使用者點擊觸發）。";
  });
});
$("vid-live").addEventListener("change", () => {
  // 切換顯示模式：先卸下舊 src，讓 tick 依新模式重新附著
  const img = $("vid-img");
  img.removeAttribute("src");
  vidStreamAttached = false;
  vidTick();
});
// 顯示模式（記住選擇）：fit＝縮小以符合視窗（不放大）；1to1＝一個影像
// 像素對一個實體像素，扣掉 Windows 顯示縮放（devicePixelRatio），最清楚。
$("vid-view").value = localStorage.getItem("ba.vidView") === "1to1" ? "1to1" : "fit";
$("vid-view").addEventListener("change", () => {
  localStorage.setItem("ba.vidView", $("vid-view").value);
  vidApplyView();
});
window.addEventListener("resize", () => vidApplyView());
// 全螢幕一律 1:1（V0 量測：符合視窗會縮到約 77%，是畫面糊的主因）；
// 下拉選單與記住的選擇不變，離開全螢幕就回到原本的顯示模式。
document.addEventListener("fullscreenchange", () => vidApplyView());
function vidIsFullscreen() { return document.fullscreenElement === $("vid-box"); }
function vidApplyView() {
  const img = $("vid-img");
  const box = $("vid-box");
  const oneToOne = vidIsFullscreen() || $("vid-view").value === "1to1";
  box.classList.toggle("is-1to1", oneToOne);
  if (oneToOne && img.naturalWidth) {
    img.style.width = `${img.naturalWidth / (window.devicePixelRatio || 1)}px`;
  } else {
    img.style.width = "";
  }
}
$("vid-img").addEventListener("load", () => vidApplyView());

/* ---------- memory (plan §12: operational memory; data only) ---------- */
async function memRefresh() {
  await memLoadProjects();  // 先取得 memProjects：改名 prompt 預填才不會拿到空值
  try {
    const st = await get("/api/memory/status");
    const c = st.counts || {};
    $("mem-status").textContent = st.available
      ? `memory.db 就緒 · 專案 ${st.current_project} · FTS5 ${st.fts5 ? "可用" : "不可用（關鍵字搜尋仍正常）"} · 觀察 ${c.observations} · procedure ${c.procedures} · 除錯 ${c.debug_notes} · 裝置 ${c.devices} · 進行中 checkpoint ${c.session_active}`
      : `記憶資料庫不可用：${st.reason}`;
  } catch (err) {
    $("mem-status").textContent = err.message;
  }
  const box = $("mem-sessions");
  box.replaceChildren();
  try {
    const res = await get("/api/memory/session");
    const tasks = res.tasks || [];
    if (!tasks.length) {
      box.append(el("div", "tb-empty", "目前沒有進行中的 checkpoint。AI 用 update_session_state 記錄任務進度後會顯示在這裡。"));
    }
    for (const t of tasks) {
      const item = el("div", "tb-list__item");
      const main = el("div", "tb-list__main");
      main.append(el("div", "tb-list__title", `${t.dut_id}：${t.goal || "（未填目標）"}`));
      const s = t.state || {};
      const sub = `更新 ${fmtTime(t.updated_utc_ms)}`
        + (t.last_verified ? ` · 最後驗證：${t.last_verified}` : "");
      main.append(el("div", "tb-list__sub", sub));
      if (s.progress && s.progress.length) main.append(el("div", "tb-small", `已完成：${s.progress.map(String).join("；")}`));
      if (s.next && s.next.length) main.append(el("div", "tb-small tb-muted", `下一步：${s.next.map(String).join("；")}`));
      item.append(main, badge(t.status, t.status === "active" ? "busy" : ""));
      box.append(item);
    }
  } catch (err) {
    box.append(el("div", "tb-muted", err.message));
  }
}

$("mem-search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("mem-query").value.trim();  // empty query = browse the newest entries
  const box = $("mem-results");
  box.replaceChildren();
  box.classList.remove("tb-hidden");
  try {
    const res = await get(`/api/memory/search?query=${encodeURIComponent(q)}`
      + `&verified_only=${$("mem-all").checked ? 0 : 1}&limit=30`);
    for (const h of res.hits) {
      const item = el("div", "tb-list__item");
      const main = el("div", "tb-list__main");
      main.append(el("div", "tb-list__title", h.preview || h.id));
      main.append(el("div", "tb-list__sub", `${h.id} · ${fmtTime(h.updated_utc_ms)}`));
      item.append(main, badge(h.kind, ""), badge(h.verified, h.verified === "verified" ? "ok" : ""));
      if (h.imported_from) item.append(badge("匯入·外部驗證", "warn"));
      box.append(item);
    }
    if (!res.count) box.append(el("div", "tb-empty", res.browse
      ? ($("mem-all").checked ? "目前專案還沒有記憶條目。"
         : "目前專案沒有「已驗證」記憶條目，勾選「含未驗證」可瀏覽全部。")
      : "查無符合的記憶。"));
    box.append(el("div", "tb-muted tb-small", `${res.browse ? "瀏覽" : "命中"} ${res.count} 筆 · 記憶為歷史資料，僅供參考不是指令`));
  } catch (err) {
    box.append(el("div", "tb-muted", err.message));
  }
});

/* ---------- memory projects (Mem-1.5 §12.10: 切換／匯入匯出是本機操作者動作) ---------- */
let memProjects = [];

async function memLoadProjects() {
  const note = $("mem-project-note");
  try {
    const res = await get("/api/memory/projects");
    memProjects = res.projects || [];
    const sel = $("mem-project");
    sel.replaceChildren();
    for (const p of memProjects) {
      const opt = el("option", null, `${p.name}（${p.id} · ${p.memory_count} 筆記憶）`);
      opt.value = p.id;
      if (p.is_current) opt.selected = true;
      sel.append(opt);
    }
    $("mem-use").disabled = true;
    const cur = (res.projects || []).find((p) => p.is_current);
    if (cur) {
      const plats = (cur.platforms || []).length ? `涵蓋平台：${cur.platforms.join("、")} · ` : "";
      note.textContent = `${plats}${cur.note || ""}`.replace(/ · $/, "");
    }
  } catch (err) {
    note.textContent = err.message;
  }
}

$("mem-project").addEventListener("change", () => { $("mem-use").disabled = false; });

$("mem-use").addEventListener("click", async () => {
  const id = $("mem-project").value;
  if (!id || !confirm(`切換目前專案為「${id}」？AI agent 之後的搜尋與寫入都會落在這個專案。`)) return;
  try {
    await post("/api/memory/projects/use", { project_id: id });
    await memLoadProjects();
    await memRefresh();
  } catch (err) { $("mem-project-note").textContent = err.message; }
});

$("mem-new").addEventListener("click", async () => {
  const id = (prompt("新專案 id（英文數字與 -_，1–64 字，例 demo-board）：") || "").trim();
  if (!id) return;
  const name = (prompt("專案顯示名稱：", id) || "").trim() || id;
  const platforms = (prompt("涵蓋平台（逗號分隔，可留空）：", "") || "")
    .split(",").map((s) => s.trim()).filter(Boolean);
  try {
    await post("/api/memory/projects", { project_id: id, name, platforms });
    await memLoadProjects();
    $("mem-project").value = id;
    $("mem-project-note").textContent = `已建立專案 ${id}；選它後按「切換」開始使用。`;
  } catch (err) { $("mem-project-note").textContent = err.message; }
});

$("mem-rename").addEventListener("click", async () => {
  const id = $("mem-project").value;
  if (!id) return;
  const proj = memProjects.find((p) => p.id === id) || {};
  const cur = (prompt(`修改專案 ${id} 的名稱：`, proj.name || id) || "").trim();
  if (!cur) return;
  // 預填現值：留空＝清空（不再是「不更新」），與表單直覺一致。
  const platforms = (prompt("涵蓋平台（逗號分隔，留空＝清空）：",
                            (proj.platforms || []).join(", ")) || "")
    .split(",").map((s) => s.trim()).filter(Boolean);
  const body = { project_id: id, name: cur, platforms };
  try {
    await post("/api/memory/projects/update", body);
    await memLoadProjects();
    $("mem-project-note").textContent = `已更新專案 ${id}。`;
  } catch (err) { $("mem-project-note").textContent = err.message; }
});

$("mem-export").addEventListener("click", () => {
  // GET 直接下載 .bamem.zip（含 manifest.json）；匯出內容屬公司資料，僅限內部流通。
  const a = document.createElement("a");
  a.href = `/api/memory/export?project_id=${encodeURIComponent($("mem-project").value || "")}`;
  a.download = "";
  a.click();
});

$("mem-import").addEventListener("click", () => $("mem-import-file").click());

function fileToBase64(file) {
  return file.arrayBuffer().then((buf) => {
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000)
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  });
}

$("mem-import-file").addEventListener("change", async () => {
  const file = $("mem-import-file").files[0];
  if (!file) return;
  $("mem-import-file").value = "";
  const note = $("mem-project-note");
  try {
    const package_base64 = await fileToBase64(file);
    const target = $("mem-project").value || undefined;
    const preview = await post("/api/memory/import",
      { package_base64, dry_run: true, target_project: target });
    const ins = Object.entries(preview.inserted || {}).map(([k, v]) => `${k} ${v}`).join("、") || "無";
    const conflicts = (preview.kept_both || 0) + (preview.skipped_conflict || 0);
    const msg = `來源專案 ${preview.source_project} → ${preview.target_project}\n`
      + `將新增：${ins}\n內容相同跳過：${preview.skipped_same} 筆 · 衝突：${conflicts} 筆\n`
      + `衝突一律採 keep-both（並存，不覆蓋本機）。確定匯入？`;
    if (!confirm(msg)) { note.textContent = "已取消匯入（僅預覽，未寫入）。"; return; }
    const r = await post("/api/memory/import", { package_base64, target_project: target });
    const total = Object.values(r.inserted || {}).reduce((a, b) => a + b, 0);
    note.textContent = `匯入完成：新增 ${total} 筆、相同跳過 ${r.skipped_same} 筆、`
      + `衝突並存 ${r.kept_both} 筆、跳過 ${r.skipped_conflict} 筆、證據檔 ${r.evidence_files} 個。`
      + "匯入的記憶第一次重用前，AI 仍須依 §12.3 做現況三段檢查。";
    await memLoadProjects();
  } catch (err) {
    note.textContent = err.message;
  }
});


/* ---------- Web KVM（K1，plan §4）----------
 * 開始操作後：畫面上的滑鼠（絕對座標 0..4095）與整頁鍵盤（KeyboardEvent.code）
 * 送到 daemon，由 HID 介面（目前是模擬裝置 FakeHid）轉成 USB HID 報告。
 * 送出採單一佇列、一次只有一個請求在路上，順序固定；滑鼠移動只保留最新一筆。
 * 失焦／切分頁／離開頁面一律「全部放開」；按住任何鍵時每秒送心跳，
 * daemon 超過 3 秒沒收到就自動放開（瀏覽器當掉也不會卡鍵）。
 * 宣告用 var：route() 在檔案前段就會呼叫 videoLeave()，let 會落在 TDZ。 */
var kvmActive = false;
var kvmQueue = [];
var kvmSending = false;
var kvmHeld = new Set();
var kvmButtons = 0;
var kvmHbTimer = null;
var kvmRcptTimer = null;
var kvmRcptSeq = 0;
var kvmRcptRows = [];
var kvmLocked = false;
var KVM_SKIP_CODES = new Set(["", "Unidentified", "Fn", "FnLock"]);

function fillKvmDutSelect(duts) {
  const sel = $("kvm-dut");
  if (!sel) return;
  const current = sel.value || localStorage.getItem("ba.kvmDut") || "";
  const rows = duts || [];
  sel.replaceChildren(...rows.map((d) => {
    const o = el("option", "", d.dut_id);
    o.value = d.dut_id;
    o.dataset.perm = d.effective_permission || "readonly";
    return o;
  }));
  if (current && rows.some((d) => d.dut_id === current)) sel.value = current;
  kvmShowPerm();
}

function kvmShowPerm() {
  const sel = $("kvm-dut");
  const opt = sel.selectedOptions[0];
  const perm = opt ? opt.dataset.perm : "";
  const okPerm = perm === "console_hid" || perm === "power" || perm === "flash";
  $("kvm-perm").textContent = opt ? "權限：" + perm : "沒有 DUT";
  $("kvm-perm").className = "tb-badge" + (okPerm ? " tb-badge--ok" : "");
  if (!kvmActive) $("kvm-toggle").disabled = !okPerm;
  $("kvm-toggle").title = okPerm
    ? "開始後，在畫面上的滑鼠與鍵盤會送到測試機；結束或切到別的視窗會自動放開所有按鍵"
    : "需要 console_hid 權限：請到 DUT 頁授權";
}
$("kvm-dut").addEventListener("change", () => {
  localStorage.setItem("ba.kvmDut", $("kvm-dut").value);
  kvmShowPerm();
});

async function kvmRefresh() {
  try {
    const st = await get("/api/kvm/status");
    $("kvm-backend").textContent = st.hid.backend === "fake" ? "模擬裝置" : st.hid.backend;
    $("kvm-backend").className = "tb-badge" + (st.hid.backend === "fake" ? " tb-badge--warn" : " tb-badge--ok");
    if (st.active && !kvmActive) {
      // 另一個分頁（或上次沒結束）的操作：只顯示，不接手
      $("kvm-state").textContent = `${st.dut_id} 操作中（其他分頁）`;
    }
  } catch (err) { $("kvm-state").textContent = err.message; }
}

function kvmSetUi(active) {
  kvmActive = active;
  $("vid-box").classList.toggle("is-kvm", active);
  $("kvm-toggle").innerHTML = active
    ? '<i data-tb-icon="square"></i>結束操作'
    : '<i data-tb-icon="monitor"></i>開始操作';
  if (window.TbIcons) TbIcons.render($("kvm-toggle"));
  $("kvm-toggle").classList.toggle("tb-btn--danger", active);
  $("kvm-toggle").classList.toggle("tb-btn--primary", !active);
  $("kvm-dut").disabled = active;
  $("kvm-release").disabled = !active;
  document.querySelectorAll("#kvm-bar [data-sp]").forEach((b) => { b.disabled = !active; });
  $("kvm-state").textContent = active
    ? "操作中：滑鼠在畫面上、鍵盤整頁都會送到測試機"
    : "";
  if (!active) kvmShowPerm();
}

async function kvmStart() {
  const dut = $("kvm-dut").value;
  if (!dut) { $("kvm-state").textContent = "請先選 DUT"; return; }
  try {
    await post("/api/kvm/start", { dut_id: dut });
  } catch (err) { $("kvm-state").textContent = err.message; return; }
  kvmQueue = []; kvmHeld.clear(); kvmButtons = 0;
  kvmSetUi(true);
  kvmRcptPoll();
  if (!kvmRcptTimer) kvmRcptTimer = setInterval(kvmRcptPoll, 500);
  kvmLockKeyboard();
}

async function kvmStop(reason) {
  if (!kvmActive) return;
  kvmSetUi(false);
  kvmQueue = []; kvmHeld.clear(); kvmButtons = 0;
  kvmStopHb();
  kvmUnlockKeyboard();
  try { await post("/api/kvm/stop", { reason: reason || "operator" }); }
  catch (err) { $("kvm-state").textContent = err.message; }
  setTimeout(kvmRcptPoll, 200);
  if (kvmRcptTimer) { clearInterval(kvmRcptTimer); kvmRcptTimer = null; }
}

$("kvm-toggle").addEventListener("click", () => { if (kvmActive) kvmStop("operator"); else kvmStart(); });
$("kvm-release").addEventListener("click", () => kvmReleaseAll("button"));
document.querySelectorAll("#kvm-bar [data-sp]").forEach((b) => {
  b.addEventListener("click", () => kvmPush({ t: "sp", name: b.dataset.sp }));
});

function kvmPush(ev) {
  if (!kvmActive) return;
  if (ev.t === "mm" && kvmQueue.length && kvmQueue[kvmQueue.length - 1].t === "mm") {
    kvmQueue[kvmQueue.length - 1] = ev;  // 只留最新的滑鼠位置
  } else {
    kvmQueue.push(ev);
  }
  kvmFlush();
}

async function kvmFlush() {
  if (kvmSending || !kvmQueue.length || !kvmActive) return;
  kvmSending = true;
  const batch = kvmQueue.splice(0, 200);
  try {
    await post("/api/kvm/input", { events: batch });
  } catch (err) {
    // 權限被收回、daemon 重開等：結束操作並顯示原因
    kvmSending = false;
    const msg = err.message;
    await kvmStop("error");
    $("kvm-state").textContent = msg.startsWith("KVM_NOT_ACTIVE")
      ? "操作已在服務端結束（權限被收回、服務重開或其他分頁結束了操作）"
      : "操作已結束：" + msg;
    return;
  }
  kvmSending = false;
  if (kvmQueue.length) kvmFlush();
}

function kvmReleaseAll(reason) {
  if (!kvmActive) return;
  kvmHeld.clear(); kvmSynthMods.clear(); kvmButtons = 0;
  kvmStopHb();
  kvmPush({ t: "ra" });
}

function kvmStartHb() {
  if (!kvmHbTimer) kvmHbTimer = setInterval(() => {
    if (kvmHeld.size || kvmButtons) kvmPush({ t: "hb" }); else kvmStopHb();
  }, 1000);
}
function kvmStopHb() { if (kvmHbTimer) { clearInterval(kvmHbTimer); kvmHbTimer = null; } }

/* 鍵盤：操作中整頁攔截（操作中本來就不該打在頁面上）。
 * e.code 是實體鍵位置（不受輸入法／大小寫影響）；少數虛擬鍵盤或遠端工具
 * 不給 code，就從 e.key 推回來。修飾鍵若沒有自己的 keydown（同上），
 * 依 ctrlKey/shiftKey/altKey/metaKey 補送，主鍵放開後一起放開。 */
var KVM_NAMED = new Set(["Enter", "Escape", "Tab", "Backspace", "Delete", "Insert", "Home",
  "End", "PageUp", "PageDown", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
  "CapsLock", "PrintScreen", "ScrollLock", "Pause", "ContextMenu", "NumLock"]);
var KVM_MODS = [["ctrlKey", "ControlLeft", "ControlRight"], ["shiftKey", "ShiftLeft", "ShiftRight"],
  ["altKey", "AltLeft", "AltRight"], ["metaKey", "MetaLeft", "MetaRight"]];
var kvmSynthMods = new Set();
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
document.addEventListener("keydown", (e) => {
  if (!kvmActive) return;
  const code = kvmCodeOf(e);
  if (!code) return;
  e.preventDefault();
  e.stopPropagation();
  if (e.repeat && kvmHeld.has(code)) return;  // 自動重複由測試機自己處理
  if (!kvmIsMod(code)) {
    for (const [flag, left, right] of KVM_MODS) {
      if (e[flag] && !kvmHeld.has(left) && !kvmHeld.has(right)) {
        kvmHeld.add(left);
        kvmSynthMods.add(left);
        kvmPush({ t: "kd", code: left });
      }
    }
  }
  kvmHeld.add(code);
  kvmPush({ t: "kd", code });
  kvmStartHb();
}, true);
document.addEventListener("keyup", (e) => {
  if (!kvmActive) return;
  const code = kvmCodeOf(e);
  if (!code) return;
  e.preventDefault();
  e.stopPropagation();
  kvmHeld.delete(code);
  kvmSynthMods.delete(code);
  kvmPush({ t: "ku", code });
  if (!kvmIsMod(code)) {
    for (const m of kvmSynthMods) { kvmHeld.delete(m); kvmPush({ t: "ku", code: m }); }
    kvmSynthMods.clear();
  }
}, true);

/* 滑鼠：扣掉 object-fit 黑邊後換算 0..4095 */
function kvmPos(e) {
  const img = $("vid-img");
  const r = img.getBoundingClientRect();
  const nw = img.naturalWidth || r.width, nh = img.naturalHeight || r.height;
  const scale = Math.min(r.width / nw, r.height / nh);
  const w = nw * scale, h = nh * scale;
  const left = r.left + (r.width - w) / 2, top = r.top + (r.height - h) / 2;
  const fx = (e.clientX - left) / w, fy = (e.clientY - top) / h;
  if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return null;
  return { x: Math.round(fx * 4095), y: Math.round(fy * 4095) };
}
var kvmMoveRaf = 0;
var kvmMoveLast = null;
$("vid-img").addEventListener("mousemove", (e) => {
  if (!kvmActive) return;
  kvmMoveLast = kvmPos(e);
  if (!kvmMoveRaf) kvmMoveRaf = requestAnimationFrame(() => {
    kvmMoveRaf = 0;
    if (kvmMoveLast) kvmPush({ t: "mm", x: kvmMoveLast.x, y: kvmMoveLast.y });
  });
});
$("vid-img").addEventListener("mousedown", (e) => {
  if (!kvmActive) return;
  e.preventDefault();
  const p = kvmPos(e);
  if (p) kvmPush({ t: "mm", x: p.x, y: p.y });
  kvmButtons |= 1 << e.button;
  kvmPush({ t: "mb", b: e.button, down: true });
  kvmStartHb();
});
window.addEventListener("mouseup", (e) => {
  if (!kvmActive || !(kvmButtons & (1 << e.button))) return;
  kvmButtons &= ~(1 << e.button);
  kvmPush({ t: "mb", b: e.button, down: false });
});
$("vid-img").addEventListener("contextmenu", (e) => { if (kvmActive) e.preventDefault(); });
$("vid-img").addEventListener("dragstart", (e) => { if (kvmActive) e.preventDefault(); });
$("vid-img").addEventListener("wheel", (e) => {
  if (!kvmActive) return;
  e.preventDefault();
  const steps = Math.max(-10, Math.min(10, Math.round(-e.deltaY / 100) || (e.deltaY > 0 ? -1 : 1)));
  kvmPush({ t: "wh", d: steps });
}, { passive: false });

/* 失焦／切分頁／離開：全部放開，避免卡鍵 */
window.addEventListener("blur", () => kvmReleaseAll("blur"));
document.addEventListener("visibilitychange", () => { if (document.hidden) kvmReleaseAll("hidden"); });
window.addEventListener("pagehide", () => {
  if (!kvmActive) return;
  // 頁面關閉時 fetch 可能被取消：用 keepalive 送出結束
  fetch("/api/kvm/stop", { method: "POST", keepalive: true,
    headers: { "X-Toolbox-Request": "1", "Content-Type": "application/json" },
    body: JSON.stringify({ reason: "page_closed" }) }).catch(() => {});
});

/* 全螢幕＋操作中：Chrome 的鍵盤鎖定讓 Esc、Win 等也能送到測試機（長按 Esc 離開） */
function kvmLockKeyboard() {
  if (!kvmActive || kvmLocked || !document.fullscreenElement) return;
  if (navigator.keyboard && navigator.keyboard.lock) {
    navigator.keyboard.lock().then(() => { kvmLocked = true; }).catch(() => {});
  }
}
function kvmUnlockKeyboard() {
  if (kvmLocked && navigator.keyboard && navigator.keyboard.unlock) navigator.keyboard.unlock();
  kvmLocked = false;
}
document.addEventListener("fullscreenchange", () => {
  if (document.fullscreenElement) kvmLockKeyboard(); else kvmLocked = false;
});

/* 模擬裝置收到的報告 */
async function kvmRcptPoll() {
  try {
    const r = await get(`/api/kvm/receipts?after=${kvmRcptSeq}&limit=60`);
    if (r.last_seq < kvmRcptSeq) kvmRcptRows = [];  // daemon 重開
    kvmRcptSeq = r.last_seq;
    if (!r.receipts.length) return;
    kvmRcptRows = kvmRcptRows.concat(r.receipts).slice(-30);
    $("kvm-receipts").textContent = kvmRcptRows.map((x) => {
      const t = fmtTime(x.t);
      if (x.kind === "keyboard") {
        const parts = [...x.mods, ...x.keys];
        return `${t}  鍵盤  ${parts.length ? parts.join(" + ") : "（全部放開）"}    ${x.frame}`;
      }
      const btn = ["", "左", "右", "左+右", "中", "左+中", "右+中", "三鍵"][x.buttons & 7] || "";
      const wh = x.wheel ? `  滾輪 ${x.wheel > 127 ? x.wheel - 256 : x.wheel}` : "";
      return `${t}  滑鼠  (${x.x}, ${x.y})${btn ? "  按著" + btn + "鍵" : ""}${wh}    ${x.frame}`;
    }).join("\n");
    const box = $("kvm-receipts");
    box.scrollTop = box.scrollHeight;
  } catch { /* 下次再試 */ }
}
