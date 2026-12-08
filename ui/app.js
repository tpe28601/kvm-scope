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
const SECTIONS = ["overview", "log", "console", "duts", "activity", "reserved"];
function route() {
  const name = location.hash.replace("#", "") || "overview";
  for (const s of SECTIONS) $(s).hidden = s !== name;
  document.querySelectorAll(".tb-tab").forEach((a) =>
    a.classList.toggle("tb-tab--active", a.getAttribute("href") === "#" + name));
  if (name === "duts") refreshDuts();
  if (name === "activity") refreshActivity(true);
}
window.addEventListener("hashchange", route);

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
    // The page itself is served by the daemon, so location.port is its port.
    $("svc-detail").textContent = `pid ${st.service.pid} · port ${location.port} · 上線 ${Math.round(st.service.uptime_sec)}s`;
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

const logView = { session: null, cursor: 0, follow: false, rangeMode: false, banner: null };

function logLineNode(line) {
  const row = el("div", "");
  row.append(el("span", "ba-log__ts", fmtTime(line.t_ms)));
  const text = el("span", "ba-log__text", line.text);
  for (const [rx, cls] of LEVEL_RX) if (rx.test(line.text)) { row.className = cls; break; }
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
      for (const line of res.lines) view.append(logLineNode(line));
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
    $("log-view").replaceChildren(...res.lines.map(logLineNode));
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
  logView.follow = false;
  logView.rangeMode = true;
  const start = Math.max(0, goffset - 4096);
  const res = await get(`/api/log/range?session_id=${encodeURIComponent(logView.session)}&start=${start}&length=32768`);
  const view = $("log-view");
  view.replaceChildren();
  const rx = new RegExp(pattern, "gi");
  for (const line of res.lines) {
    const row = el("div", "");
    row.append(el("span", "ba-log__ts", fmtTime(line.t_ms)));
    const text = el("span", "ba-log__text");
    let last = 0;
    rx.lastIndex = 0;
    let m;
    while ((m = rx.exec(line.text)) !== null) {
      text.append(document.createTextNode(line.text.slice(last, m.index)));
      text.append(el("mark", "ba-match", m[0]));
      last = m.index + m[0].length;
      if (m[0].length === 0) rx.lastIndex++;
    }
    text.append(document.createTextNode(line.text.slice(last)));
    for (const [lrx, cls] of LEVEL_RX) if (lrx.test(line.text)) { row.className = cls; break; }
    row.append(text);
    view.append(row);
  }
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
const conView = { session: null, cursor: 0, follow: false };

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
$("con-dut").addEventListener("change", () => { conView.follow = false; $("con-view").replaceChildren(); refreshConsoleTarget(); });

$("con-follow").addEventListener("click", async () => {
  if (!conView.session) { $("con-feedback").textContent = "尚未開始收集，無法跟隨輸出"; return; }
  conView.follow = !conView.follow;
  if (conView.follow) {
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(conView.session)}&max_bytes=16384`);
    $("con-view").replaceChildren(...res.lines.map(logLineNode));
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
setInterval(pollState, 2000);
setInterval(logFollowTick, 1000);
setInterval(() => { if (!$("console").hidden && conView.follow && conView.session) conFollowTick(); }, 1000);
setInterval(() => { if (!$("activity").hidden && $("act-auto").checked) refreshActivity(false); }, 1500);

async function conFollowTick() {
  try {
    const res = await get(`/api/log/tail?session_id=${encodeURIComponent(conView.session)}&max_bytes=16384&cursor=${conView.cursor}`);
    const view = $("con-view");
    for (const line of res.lines) view.append(logLineNode(line));
    while (view.childElementCount > MAX_LINES) view.firstElementChild.remove();
    view.scrollTop = view.scrollHeight;
    conView.cursor = res.cursor;
  } catch { /* session may stop */ }
}
