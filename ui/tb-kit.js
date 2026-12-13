/* tb-kit 4.0.0 — Dev-Toolbox 共用互動元件。正本在 Dev-Toolbox/ui-kit，請勿直接修改工具內的複本。
 * 需要 ui-kit.css 4.0 以上；圖示用 tb-icons.js（沒有載入時改用文字）。示範頁：ui-kit/demo/demo.html
 *
 * 對話框 tbDialog(el, opt).open() → Promise<returnValue>
 *        tbConfirm({ title, message, accept, cancel, danger }) → Promise<boolean>
 *        tbAlert({ title, message, accept }) → Promise<void>
 *        tbPrompt({ title, message, label, value, placeholder, readOnly, accept, validate }) → Promise<string|null>
 * 通知   tbToast(msg, { kind, ttl, action: { label, onClick }, closable }) → { update(msg, opt), close() }
 * 分頁   tbTabs(el, { key, hash, onChange }) → { select(id), current() }
 * log    tbLogView(el, { fetch, interval, maxLines, rules, lineNumbers, key, downloadUrl, emptyText }) → { append, clear, start, stop, setError }
 * 工作   tbJob(host, { id, title, state, progress, step, startedAt, onCancel, log }) → { el, update(patch), remove() }
 *        tbJob.remember(key, id) / tbJob.recall(key) / tbJob.forget(key)
 * 情境   tbContext(select, { key, onChange })
 * 選單   tbMenu(trigger, items, { onSelect, align }) → { open, close, setItems }
 * 分隔線 tbResize(handle, { target, axis, min, max, key, reverse })
 * 拖放   tbDrop(el, { accept, multiple, max, page, onFiles, isBusy }) → { setBusy(b), setProgress(p|null), setError(msg) }
 * 排序   tbSortable(list, { group, onChange, acceptExternal, onExternalDrop })
 * 標籤   tbChips(el, { mode: 'multi'|'single'|'static', onChange, onRemove }) → { values(), set(values) }
 * 分割   tbSplit(el, { key, toggle, collapsed })
 * 子選單 tbSubnav(el, { hash, key, onChange }) → { select(id) }（設定頁 tb-settings 也用它）
 * 複製   任何 [data-tb-copy] 按鈕：複製屬性值，或 data-tb-copy-target 指向的元素文字
 */
(function () {
  'use strict';

  /* ---------- 小工具 ---------- */
  function ic(name, size) {
    return window.TbIcons ? window.TbIcons.svg(name, { size: size || 16 }) : '';
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function save(k, v) { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) { /* 無痕模式 */ } }
  function h(html) { var t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; }
  function $(el) { return typeof el === 'string' ? document.querySelector(el) : el; }
  function asOpt(o, key) { return typeof o === 'string' ? (function () { var r = {}; r[key] = o; return r; })() : (o || {}); }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function fmtDur(ms) {
    var s = Math.max(0, Math.round(ms / 1000)), m = Math.floor(s / 60), hh = Math.floor(m / 60);
    if (hh) return hh + ' 小時 ' + (m % 60) + ' 分';
    if (m) return m + ' 分 ' + (s % 60) + ' 秒';
    return s + ' 秒';
  }
  var uid = 0;
  function nextId(p) { uid += 1; return (p || 'tb') + '-' + uid; }

  /* =====================================================================
   * 對話框
   * ===================================================================== */
  function tbDialog(el, opt) {
    el = $(el); opt = opt || {};
    if (el._tbDialog) { Object.assign(el._tbDialog.opt, opt); return el._tbDialog; }
    var o = Object.assign({ closeOnEsc: true, closeOnBackdrop: true, beforeClose: null }, opt);
    var opener = null, resolver = null;

    function tryClose(value, reason) {
      if (o.beforeClose && o.beforeClose(reason, value) === false) return false;
      el.close(value == null ? '' : String(value));
      return true;
    }
    el.addEventListener('cancel', function (e) {
      e.preventDefault();
      if (o.closeOnEsc) tryClose('cancel', 'esc');
    });
    /* 點遮罩：點在 dialog 本身但在外框之外 */
    el.addEventListener('mousedown', function (e) { el._tbDownOnBackdrop = e.target === el && outside(e); });
    el.addEventListener('click', function (e) {
      if (e.target === el && el._tbDownOnBackdrop && outside(e)) { if (o.closeOnBackdrop) tryClose('cancel', 'backdrop'); return; }
      var b = e.target.closest('[data-tb-close], [data-tb-accept]');
      if (!b || !el.contains(b)) return;
      if (b.hasAttribute('data-tb-accept')) {
        if (o.onAccept && o.onAccept(b.value || 'ok') === false) return;
        tryClose(b.value || 'ok', 'accept');
      } else tryClose(b.value || 'cancel', b.classList.contains('tb-dialog__close') ? 'x' : 'button');
    });
    function outside(e) {
      var r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    }
    el.addEventListener('close', function () {
      var v = el.returnValue;
      if (opener && opener.isConnected && typeof opener.focus === 'function') opener.focus();
      opener = null;
      if (resolver) { var r = resolver; resolver = null; r(v); }
    });
    if (!el.querySelector('.tb-dialog__close') && el.querySelector('.tb-dialog__head') && o.closeButton !== false) {
      el.querySelector('.tb-dialog__head').insertAdjacentHTML('beforeend', '<button type="button" class="tb-dialog__close" data-tb-close aria-label="關閉">' + (ic('x') || '✕') + '</button>');
    }
    var api = {
      el: el, opt: o,
      open: function () {
        opener = document.activeElement;
        if (!el.open) el.showModal();
        var f = el.querySelector('[autofocus]') || el.querySelector('.tb-dialog__content :is(input, select, textarea)');
        if (f) f.focus();
        return new Promise(function (res) { resolver = res; });
      },
      close: function (v) { if (el.open) el.close(v == null ? '' : String(v)); },
      isOpen: function () { return el.open; }
    };
    el._tbDialog = api;
    return api;
  }

  function quick(o, kind) {
    var size = o.size || 'sm';
    var el = h('<dialog class="tb-dialog tb-dialog--' + size + (o.danger ? ' tb-dialog--danger' : '') + '">' +
      '<header class="tb-dialog__head"><h2 class="tb-dialog__title">' + esc(o.title || (kind === 'prompt' ? '請輸入' : kind === 'alert' ? '提示' : '確認')) + '</h2></header>' +
      '<div class="tb-dialog__content"></div><footer class="tb-dialog__foot"></footer></dialog>');
    var body = el.querySelector('.tb-dialog__content'), foot = el.querySelector('.tb-dialog__foot');
    if (o.message) body.insertAdjacentHTML('beforeend', '<p class="tb-dialog__msg">' + esc(o.message) + '</p>');
    if (o.html) body.insertAdjacentHTML('beforeend', o.html);
    if (kind !== 'alert') foot.insertAdjacentHTML('beforeend', '<button type="button" class="tb-btn" data-tb-close>' + esc(o.cancel || '取消') + '</button>');
    foot.insertAdjacentHTML('beforeend', '<button type="button" class="tb-btn ' + (o.danger ? 'tb-btn--danger' : 'tb-btn--primary') + '" data-tb-accept value="ok">' +
      esc(o.accept || (kind === 'alert' ? '知道了' : '確定')) + '</button>');
    document.body.appendChild(el);
    return el;
  }

  function tbConfirm(o) {
    o = asOpt(o, 'message');
    var el = quick(o, 'confirm');
    var d = tbDialog(el, { closeOnBackdrop: o.closeOnBackdrop !== false });
    var p = d.open();
    (o.danger ? el.querySelector('.tb-dialog__foot [data-tb-close]') : el.querySelector('[data-tb-accept]')).focus();
    return p.then(function (v) { el.remove(); return v === 'ok'; });
  }
  function tbAlert(o) {
    o = asOpt(o, 'message');
    var el = quick(o, 'alert');
    var d = tbDialog(el, {});
    var p = d.open();
    el.querySelector('[data-tb-accept]').focus();
    return p.then(function () { el.remove(); });
  }
  function tbPrompt(o) {
    o = asOpt(o, 'message');
    var fid = nextId('tbp');
    o.html = '<div class="tb-field"><label class="tb-field__label" for="' + fid + '">' + esc(o.label || '') + '</label>' +
      '<div class="tb-input-row"><input id="' + fid + '" class="tb-input' + (o.mono ? ' tb-input--mono' : '') + '" autocomplete="off" spellcheck="false"' +
      (o.readOnly ? ' readonly' : '') + ' placeholder="' + esc(o.placeholder || '') + '">' +
      (o.readOnly ? '<button type="button" class="tb-btn" data-tb-copy-target="#' + fid + '">' + ic('copy') + '複製</button>' : '') +
      '</div><div class="tb-field__error" hidden></div></div>';
    if (o.readOnly && !o.accept) o.accept = '關閉';
    var el = quick(o, o.readOnly ? 'alert' : 'prompt');
    var input = el.querySelector('input'), err = el.querySelector('.tb-field__error');
    input.value = o.value == null ? '' : o.value;
    function check() {
      var msg = o.validate ? o.validate(input.value) : '';
      err.textContent = msg || ''; err.hidden = !msg; input.classList.toggle('is-invalid', !!msg);
      return !msg;
    }
    var d = tbDialog(el, { onAccept: function () { return o.readOnly || check(); } });
    input.addEventListener('input', function () { if (!err.hidden) check(); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); el.querySelector('[data-tb-accept]').click(); }
    });
    var p = d.open();
    input.focus(); input.select();
    return p.then(function (v) { var val = input.value; el.remove(); return o.readOnly ? null : (v === 'ok' ? val : null); });
  }

  /* =====================================================================
   * 提示通知
   * ===================================================================== */
  var TOAST_TTL = { ok: 3000, info: 3500, warn: 5000, danger: 6000, load: 0 };
  var TOAST_ICON = { ok: 'circle-check', info: 'info', warn: 'triangle-alert', danger: 'circle-x', load: 'loader' };
  var toastArea = null;
  function area() {
    if (toastArea && toastArea.isConnected) return toastArea;
    toastArea = h('<div class="tb-toast-area" role="status" aria-live="polite"></div>');
    document.body.appendChild(toastArea);
    return toastArea;
  }
  function tbToast(msg, o) {
    o = o || {};
    var a = area();
    while (a.children.length >= 4) a.firstElementChild.remove();
    var el = h('<div class="tb-toast"></div>');
    var timer = null, left = 0, started = 0, kind;
    function render(m, opt) {
      kind = opt.kind || kind || 'info';
      el.className = 'tb-toast tb-toast--' + kind;
      el.setAttribute('role', kind === 'danger' ? 'alert' : 'status');
      el.innerHTML = (ic(TOAST_ICON[kind]) || '') + '<span class="tb-toast__msg">' + esc(m) + '</span>' +
        (opt.action ? '<button type="button" class="tb-toast__act">' + esc(opt.action.label) + '</button>' : '') +
        (opt.closable !== false ? '<button type="button" class="tb-toast__x" aria-label="關閉">' + (ic('x', 14) || '✕') + '</button>' : '');
      if (opt.action) el.querySelector('.tb-toast__act').onclick = function () { opt.action.onClick && opt.action.onClick(); close(); };
      var x = el.querySelector('.tb-toast__x'); if (x) x.onclick = close;
      arm(opt.ttl != null ? opt.ttl : TOAST_TTL[kind]);
    }
    function arm(ttl) {
      clearTimeout(timer); left = ttl || 0;
      if (left > 0) { started = Date.now(); timer = setTimeout(close, left); }
    }
    function close() {
      clearTimeout(timer);
      if (!el.isConnected) return;
      el.classList.add('is-leaving');
      setTimeout(function () { el.remove(); }, 170);
    }
    el.addEventListener('mouseenter', function () { if (timer && left > 0) { clearTimeout(timer); left -= Date.now() - started; } });
    el.addEventListener('mouseleave', function () { if (left > 0) { started = Date.now(); timer = setTimeout(close, Math.max(800, left)); } });
    render(msg, o);
    a.appendChild(el);
    return { el: el, close: close, update: function (m, opt) { render(m, Object.assign({}, o, opt || {})); } };
  }

  /* =====================================================================
   * 分頁
   * ===================================================================== */
  function tbTabs(el, o) {
    el = $(el); o = o || {};
    var tabs = Array.prototype.slice.call(el.querySelectorAll('.tb-tab'));
    el.setAttribute('role', 'tablist');
    function panelOf(t) {
      var id = t.getAttribute('aria-controls') || t.dataset.tab;
      return id ? document.getElementById(id) : null;
    }
    function idOf(t) { return t.dataset.tab || t.getAttribute('aria-controls') || t.id; }
    tabs.forEach(function (t) {
      if (!t.id) t.id = nextId('tab');
      t.setAttribute('role', 'tab');
      var p = panelOf(t);
      if (p) { t.setAttribute('aria-controls', p.id); p.setAttribute('role', 'tabpanel'); p.setAttribute('aria-labelledby', t.id); }
      t.addEventListener('click', function () { select(idOf(t), true); });
    });
    el.addEventListener('keydown', function (e) {
      var i = tabs.indexOf(document.activeElement); if (i < 0) return;
      var n = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (n == null) return;
      e.preventDefault();
      var t = tabs[(n + tabs.length) % tabs.length];
      t.focus(); select(idOf(t), true);
    });
    var cur = null;
    function select(id, user) {
      var hit = tabs.filter(function (t) { return idOf(t) === id; })[0];
      if (!hit) return;
      cur = id;
      tabs.forEach(function (t) {
        var on = t === hit;
        t.setAttribute('aria-selected', on ? 'true' : 'false');
        t.classList.toggle('is-active', on);
        t.tabIndex = on ? 0 : -1;
        var p = panelOf(t); if (p) p.hidden = !on;
      });
      if (o.key) save('tb.tabs.' + o.key, id);
      if (o.hash && user) history.replaceState(null, '', '#' + id);
      if (user && o.onChange) o.onChange(id);
      el.dispatchEvent(new CustomEvent('tb-tab-change', { detail: { id: id } }));
    }
    var start = (o.hash && location.hash.slice(1)) || (o.key && load('tb.tabs.' + o.key)) ||
      (tabs.filter(function (t) { return t.getAttribute('aria-selected') === 'true' || t.classList.contains('is-active'); })[0] || tabs[0] || {}).dataset;
    if (start && typeof start === 'object') start = start.tab;
    if (!tabs.some(function (t) { return idOf(t) === start; })) start = tabs[0] && idOf(tabs[0]);
    if (start) select(start, false);
    if (o.hash) window.addEventListener('hashchange', function () { var id = location.hash.slice(1); if (id && id !== cur) select(id, true); });
    return { select: function (id) { select(id, true); }, current: function () { return cur; } };
  }

  /* =====================================================================
   * log 檢視器
   * ===================================================================== */
  var LOG_RULES = [
    { re: /\b(ERROR|ERR|FATAL|FAIL(?:ED|URE)?|EXCEPTION)\b/i, cls: 'err' },
    { re: /\bWARN(?:ING)?\b/i, cls: 'warn' },
    { re: /\bINFO\b/, cls: 'info' }
  ];
  function tbLogView(el, o) {
    el = $(el);
    o = Object.assign({ interval: 1000, maxLines: 5000, rules: LOG_RULES, lineNumbers: true, emptyText: '還沒有輸出', key: '' }, o || {});
    el.classList.add('tb-logview');
    el.innerHTML =
      '<div class="tb-logview__bar">' +
      '<input class="tb-input" type="search" placeholder="搜尋 log" aria-label="搜尋 log">' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost" data-k="re" aria-pressed="false" title="使用正規表示式">.*</button>' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost" data-k="only" aria-pressed="false" title="只顯示符合的行">' + (ic('filter', 14) || '篩') + '</button>' +
      '<span class="tb-logview__count"></span>' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost tb-btn--icon" data-k="prev" title="上一個">' + (ic('chevron-up', 14) || '↑') + '</button>' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost tb-btn--icon" data-k="next" title="下一個">' + (ic('chevron-down', 14) || '↓') + '</button>' +
      '<span class="tb-spacer"></span>' +
      '<button type="button" class="tb-btn tb-btn--sm" data-k="follow" aria-pressed="true" title="跟隨最新">' + (ic('arrow-down', 14)) + '<span>跟隨</span></button>' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost tb-btn--icon" data-k="copy" title="複製（有選取時只複製選取的部分）">' + (ic('copy', 14) || '複') + '</button>' +
      (o.downloadUrl ? '<a class="tb-btn tb-btn--sm tb-btn--ghost tb-btn--icon" data-k="dl" title="下載整份" href="' + esc(o.downloadUrl) + '" download>' + (ic('download', 14) || '下') + '</a>' : '') +
      '</div>' +
      '<div class="tb-logview__body" tabindex="0" role="log" aria-live="off"><div class="tb-logview__state">' + esc(o.emptyText) + '</div>' +
      '<button type="button" class="tb-btn tb-btn--sm tb-btn--primary tb-logview__jump">' + ic('arrow-down', 14) + '回到最新</button></div>' +
      '<div class="tb-logview__foot"><span data-k="lines">0 行</span><span class="tb-spacer"></span><span data-k="status"></span></div>';
    var body = el.querySelector('.tb-logview__body'), state = body.querySelector('.tb-logview__state'),
      jump = body.querySelector('.tb-logview__jump'), q = el.querySelector('input'),
      bRe = el.querySelector('[data-k=re]'), bOnly = el.querySelector('[data-k=only]'), bFollow = el.querySelector('[data-k=follow]'),
      count = el.querySelector('.tb-logview__count'), nLines = el.querySelector('[data-k=lines]'), status = el.querySelector('[data-k=status]');
    var total = 0, cursor = null, timer = null, running = false, done = false;
    var followPref = o.key ? load('tb.log.follow.' + o.key) !== '0' : true;
    var following = followPref, marks = [], markIdx = -1, matcher = null;

    function classify(t) {
      for (var i = 0; i < o.rules.length; i++) if (o.rules[i].re.test(t)) return o.rules[i].cls;
      return '';
    }
    function paint(line) {
      var t = line._t, span = line.lastChild;
      if (!matcher) { span.textContent = t; line.classList.remove('is-hidden'); return false; }
      matcher.lastIndex = 0;
      var out = '', last = 0, m, hit = false;
      while ((m = matcher.exec(t))) {
        if (!m[0]) { matcher.lastIndex += 1; continue; }
        hit = true; out += esc(t.slice(last, m.index)) + '<mark>' + esc(m[0]) + '</mark>'; last = m.index + m[0].length;
      }
      span.innerHTML = hit ? out + esc(t.slice(last)) : esc(t);
      line.classList.toggle('is-hidden', bOnly.getAttribute('aria-pressed') === 'true' && !hit);
      return hit;
    }
    function append(lines) {
      if (!lines || !lines.length) return;
      if (state.isConnected) state.remove();
      var frag = document.createDocumentFragment();
      lines.forEach(function (t) {
        t = String(t);
        total += 1;
        var cls = classify(t);
        var line = document.createElement('div');
        line.className = 'tb-logline' + (cls ? ' tb-logline--' + cls : '');
        line._t = t;
        line.innerHTML = (o.lineNumbers ? '<span class="tb-logline__no">' + total + '</span>' : '') + '<span class="tb-logline__text"></span>';
        paint(line);
        frag.appendChild(line);
      });
      body.insertBefore(frag, jump);
      var extra = body.querySelectorAll('.tb-logline').length - o.maxLines;
      for (var i = 0; i < extra; i++) body.querySelector('.tb-logline').remove();
      nLines.textContent = total.toLocaleString() + ' 行' + (total > o.maxLines ? '（畫面保留最後 ' + o.maxLines.toLocaleString() + ' 行）' : '');
      if (matcher) collect(false);
      if (following) body.scrollTop = body.scrollHeight;
    }
    function collect(move) {
      marks = Array.prototype.slice.call(body.querySelectorAll('mark'));
      count.textContent = matcher ? (marks.length ? (Math.max(markIdx, 0) + 1) + '／' + marks.length : '沒有符合') : '';
      if (move && marks.length) go(0);
    }
    function go(i) {
      if (!marks.length) return;
      if (marks[markIdx]) marks[markIdx].classList.remove('is-current');
      markIdx = (i + marks.length) % marks.length;
      var m = marks[markIdx]; m.classList.add('is-current');
      setFollow(false, true);
      m.scrollIntoView({ block: 'center' });
      count.textContent = (markIdx + 1) + '／' + marks.length;
    }
    function search() {
      var v = q.value;
      matcher = null; markIdx = -1;
      q.classList.remove('is-invalid');
      if (v) {
        try { matcher = bRe.getAttribute('aria-pressed') === 'true' ? new RegExp(v, 'gi') : new RegExp(v.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'); }
        catch (e) { q.classList.add('is-invalid'); count.textContent = '格式錯誤'; return; }
      }
      body.querySelectorAll('.tb-logline').forEach(paint);
      collect(true);
    }
    function setFollow(on, byScroll) {
      following = on;
      bFollow.setAttribute('aria-pressed', on ? 'true' : 'false');
      el.classList.toggle('is-paused', !on);
      if (!byScroll && o.key) save('tb.log.follow.' + o.key, on ? '1' : '0');
      if (!byScroll) followPref = on;
      if (on) body.scrollTop = body.scrollHeight;
    }
    var st = null;
    q.addEventListener('input', function () { clearTimeout(st); st = setTimeout(search, 150); });
    q.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); go(markIdx + (e.shiftKey ? -1 : 1)); } });
    [bRe, bOnly].forEach(function (b) { b.addEventListener('click', function () { b.setAttribute('aria-pressed', b.getAttribute('aria-pressed') === 'true' ? 'false' : 'true'); search(); }); });
    el.querySelector('[data-k=prev]').onclick = function () { go(markIdx - 1); };
    el.querySelector('[data-k=next]').onclick = function () { go(markIdx + 1); };
    bFollow.onclick = function () { setFollow(!following); };
    jump.onclick = function () { setFollow(true, !followPref ? false : true); setFollow(true); };
    el.querySelector('[data-k=copy]').onclick = function () {
      var sel = String(window.getSelection ? window.getSelection() : '');
      var text = sel && body.contains(window.getSelection().anchorNode) ? sel :
        Array.prototype.map.call(body.querySelectorAll('.tb-logline:not(.is-hidden)'), function (l) { return l._t; }).join('\n');
      copyText(text, sel ? '已複製選取的內容' : '已複製全部 log');
    };
    /* 往上捲就暫停跟隨，捲回底部再恢復 */
    var lastTop = 0;
    body.addEventListener('scroll', function () {
      var atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 24;
      if (body.scrollTop < lastTop && !atBottom && following) setFollow(false, true);
      else if (atBottom && !following && followPref) setFollow(true, true);
      lastTop = body.scrollTop;
    });
    setFollow(following, true);

    function tick() {
      if (!running || !o.fetch) return;
      Promise.resolve(o.fetch(cursor)).then(function (r) {
        r = r || {};
        append(r.lines || []);
        if (r.cursor !== undefined) cursor = r.cursor;
        status.textContent = r.status || '';
        if (r.done) { done = true; running = false; status.textContent = r.status || '已結束'; return; }
        if (running) timer = setTimeout(tick, o.interval);
      }, function (err) {
        status.textContent = '讀取失敗，' + Math.round(o.interval * 3 / 1000) + ' 秒後重試';
        status.style.color = 'var(--tb-danger)';
        if (running) timer = setTimeout(function () { status.style.color = ''; tick(); }, o.interval * 3);
        if (!total) setError((err && err.message) || String(err));
      });
    }
    function setError(msg) {
      if (state.isConnected) state.remove();
      state = h('<div class="tb-logview__state tb-logview__state--err"></div>');
      state.textContent = msg;
      body.insertBefore(state, jump);
    }
    var api = {
      el: el, append: append,
      clear: function () {
        body.querySelectorAll('.tb-logline').forEach(function (l) { l.remove(); });
        total = 0; cursor = null; marks = []; nLines.textContent = '0 行'; count.textContent = '';
        if (!state.isConnected) { state = h('<div class="tb-logview__state"></div>'); state.textContent = o.emptyText; body.insertBefore(state, jump); }
      },
      start: function () { if (!running) { running = true; done = false; tick(); } },
      stop: function () { running = false; clearTimeout(timer); },
      setError: setError,
      isDone: function () { return done; }
    };
    if (o.fetch && o.autoStart !== false) api.start();
    return api;
  }

  /* =====================================================================
   * 背景工作
   * ===================================================================== */
  var JOB_LABEL = { queued: '排隊中', running: '執行中', success: '成功', failed: '失敗', stopped: '已停止', unknown: '未判定' };
  function tbJob(host, o) {
    host = $(host); o = Object.assign({ state: 'queued' }, o || {});
    var el = h('<div class="tb-job">' +
      '<span class="tb-badge"></span><div class="tb-job__title"></div>' +
      '<div class="tb-job__actions"></div><div class="tb-job__meta"><span data-k="step"></span><span data-k="time"></span></div>' +
      '<div class="tb-job__progress"><div class="tb-progress"><div class="tb-progress__bar"></div></div></div></div>');
    if (o.id) el.dataset.jobId = o.id;
    var badge = el.querySelector('.tb-badge'), title = el.querySelector('.tb-job__title'), acts = el.querySelector('.tb-job__actions'),
      step = el.querySelector('[data-k=step]'), time = el.querySelector('[data-k=time]'),
      prog = el.querySelector('.tb-progress'), bar = el.querySelector('.tb-progress__bar');
    var s = {}, tickT = null, logApi = null, logBox = null;
    function render() {
      var active = s.state === 'queued' || s.state === 'running';
      badge.className = 'tb-badge tb-badge--' + s.state + (s.state === 'running' ? ' is-live' : '');
      badge.textContent = JOB_LABEL[s.state] || s.state;
      title.textContent = s.title || '';
      step.textContent = s.step || '';
      el.classList.toggle('is-done', !active);
      var indet = s.progress == null || s.state === 'queued';
      prog.classList.toggle('tb-progress--indeterminate', indet && s.state === 'running');
      bar.style.width = indet ? (s.state === 'running' ? '' : '0%') : clamp(s.progress, 0, 100) + '%';
      acts.innerHTML = '';
      if (active && s.onCancel) {
        var b = h('<button type="button" class="tb-btn tb-btn--sm tb-btn--danger">' + (s.state === 'queued' ? '取消排隊' : '停止') + '</button>');
        b.onclick = function () { b.classList.add('is-busy'); Promise.resolve(s.onCancel(s)).finally(function () { b.classList.remove('is-busy'); }); };
        acts.appendChild(b);
      }
      if (s.log) {
        var lb = h('<button type="button" class="tb-btn tb-btn--sm tb-btn--ghost">' + ic('terminal', 14) + (logBox ? '收起 log' : '看 log') + '</button>');
        lb.onclick = toggleLog; acts.appendChild(lb);
      }
      timeText();
      clearInterval(tickT);
      if (s.state === 'running' && s.startedAt) tickT = setInterval(timeText, 1000);
    }
    function timeText() {
      if (!s.startedAt) { time.textContent = ''; return; }
      var end = s.endedAt || Date.now(), used = end - new Date(s.startedAt).getTime();
      var t = '已用 ' + fmtDur(used);
      if (s.state === 'running' && s.progress > 2 && s.progress < 100) t += '，約剩 ' + fmtDur(used * (100 - s.progress) / s.progress);
      time.textContent = t;
    }
    function toggleLog() {
      if (logBox) { if (logApi) logApi.stop(); logBox.remove(); logBox = null; logApi = null; render(); return; }
      logBox = h('<div class="tb-job__log"></div>');
      el.appendChild(logBox);
      logApi = tbLogView(logBox, typeof s.log === 'function' ? { fetch: s.log, key: 'job' } : s.log);
      render();
    }
    var api = {
      el: el,
      update: function (patch) {
        var was = s.state; Object.assign(s, patch || {});
        if (was && was !== s.state && (s.state === 'success' || s.state === 'failed' || s.state === 'stopped') && !s.endedAt) s.endedAt = Date.now();
        render();
      },
      remove: function () { clearInterval(tickT); if (logApi) logApi.stop(); el.remove(); },
      get: function () { return Object.assign({}, s); }
    };
    api.update(o);
    if (host) host.appendChild(el);
    return api;
  }
  tbJob.labels = JOB_LABEL;
  tbJob.remember = function (key, id) { save('tb.job.' + key, id); };
  tbJob.recall = function (key) { return load('tb.job.' + key); };
  tbJob.forget = function (key) { save('tb.job.' + key, null); };

  /* =====================================================================
   * 情境選單（例：目前 SUT）
   * ===================================================================== */
  function tbContext(sel, o) {
    sel = $(sel); o = o || {};
    var wrap = sel.closest('.tb-context');
    var dot = wrap && wrap.querySelector('.tb-dot');
    var k = o.key ? 'tb.ctx.' + o.key : null;
    var saved = k && load(k);
    if (saved && Array.prototype.some.call(sel.options, function (op) { return op.value === saved; })) sel.value = saved;
    function sync(fire) {
      var op = sel.options[sel.selectedIndex];
      if (dot) dot.className = 'tb-dot' + (op && op.dataset.status ? ' tb-dot--' + op.dataset.status : '');
      if (k) save(k, sel.value);
      if (fire) {
        if (o.onChange) o.onChange(sel.value, op);
        document.dispatchEvent(new CustomEvent('tb-context-change', { detail: { key: o.key, value: sel.value } }));
      }
    }
    sel.addEventListener('change', function () { sync(true); });
    sync(false);
    return { value: function () { return sel.value; }, refresh: function () { sync(false); } };
  }

  /* =====================================================================
   * 彈出選單
   * ===================================================================== */
  var openMenu = null;
  function tbMenu(trigger, items, o) {
    trigger = $(trigger); o = o || {};
    var menu = h('<div class="tb-menu" role="menu" hidden></div>');
    menu.id = nextId('menu');
    document.body.appendChild(menu);
    trigger.setAttribute('aria-haspopup', 'menu');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-controls', menu.id);
    var list = items || [];
    function build() {
      menu.innerHTML = '';
      list.forEach(function (it) {
        if (it === '-' || it.sep) { menu.appendChild(h('<div class="tb-menu__sep" role="separator"></div>')); return; }
        if (it.group) { var g = h('<div class="tb-menu__label"></div>'); g.textContent = it.group; menu.appendChild(g); return; }
        var checkable = it.checked != null;
        var b = h('<button type="button" class="tb-menu__item' + (it.danger ? ' tb-menu__item--danger' : '') + '" role="' + (checkable ? 'menuitemcheckbox' : 'menuitem') + '" tabindex="-1"></button>');
        if (checkable) b.setAttribute('aria-checked', it.checked ? 'true' : 'false');
        b.innerHTML = (checkable ? '<span class="tb-menu__check">' + (it.checked ? (ic('check', 14) || '✓') : '') + '</span>' : (it.icon ? ic(it.icon, 15) : '')) +
          '<span>' + esc(it.label) + '</span>' + (it.kbd ? '<span class="tb-menu__kbd">' + esc(it.kbd) + '</span>' : '');
        b.disabled = !!it.disabled;
        b.onclick = function () { close(true); if (it.onClick) it.onClick(it); if (o.onSelect) o.onSelect(it); };
        menu.appendChild(b);
      });
    }
    function itemsEls() { return Array.prototype.slice.call(menu.querySelectorAll('.tb-menu__item:not(:disabled)')); }
    function place() {
      var r = trigger.getBoundingClientRect();
      menu.style.left = '0px'; menu.style.top = '0px';
      var mw = menu.offsetWidth, mh = menu.offsetHeight, vw = window.innerWidth, vh = window.innerHeight;
      var left = o.align === 'end' ? r.right - mw : r.left;
      if (left + mw > vw - 8) left = r.right - mw;
      left = clamp(left, 8, Math.max(8, vw - mw - 8));
      var top = r.bottom + 4;
      if (top + mh > vh - 8 && r.top - mh - 4 > 8) top = r.top - mh - 4;
      menu.style.left = left + 'px'; menu.style.top = top + 'px';
    }
    function open() {
      if (openMenu && openMenu !== api) openMenu.close();
      build(); menu.hidden = false; place();
      trigger.setAttribute('aria-expanded', 'true');
      openMenu = api;
      var f = itemsEls()[0]; if (f) f.focus();
      setTimeout(function () { document.addEventListener('pointerdown', outside, true); }, 0);
      window.addEventListener('resize', closeNoFocus); window.addEventListener('scroll', closeNoFocus, true);
    }
    function close(refocus) {
      if (menu.hidden) return;
      menu.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
      document.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('resize', closeNoFocus); window.removeEventListener('scroll', closeNoFocus, true);
      if (openMenu === api) openMenu = null;
      if (refocus) trigger.focus();
    }
    function closeNoFocus(e) { if (e && e.type === 'scroll' && menu.contains(e.target)) return; close(false); }
    function outside(e) { if (!menu.contains(e.target) && !trigger.contains(e.target)) close(false); }
    trigger.addEventListener('click', function () { if (menu.hidden) open(); else close(true); });
    trigger.addEventListener('keydown', function (e) { if (e.key === 'ArrowDown' && menu.hidden) { e.preventDefault(); open(); } });
    menu.addEventListener('keydown', function (e) {
      var els = itemsEls(), i = els.indexOf(document.activeElement);
      var n = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: els.length - 1 }[e.key];
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); return; }
      if (e.key === 'Tab') { close(false); return; }
      if (n == null || !els.length) return;
      e.preventDefault(); els[(n + els.length) % els.length].focus();
    });
    var api = { open: open, close: function () { close(false); }, setItems: function (x) { list = x || []; if (!menu.hidden) { build(); place(); } }, el: menu };
    return api;
  }

  /* =====================================================================
   * 可拖曳分隔線
   * ===================================================================== */
  function tbResize(handle, o) {
    handle = $(handle); o = o || {};
    var target = $(o.target), axis = o.axis === 'y' ? 'y' : 'x', prop = axis === 'x' ? 'width' : 'height';
    var min = o.min || 120, maxOpt = o.max || 0.8, k = o.key ? 'tb.size.' + o.key : null;
    handle.classList.add('tb-resizer', 'tb-resizer--' + axis);
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', axis === 'x' ? 'vertical' : 'horizontal');
    handle.tabIndex = 0;
    if (!handle.title) handle.title = '拖曳調整大小，雙擊還原';
    var def = null;
    function max() {
      var parent = target.parentElement, total = parent ? (axis === 'x' ? parent.clientWidth : parent.clientHeight) : 0;
      if (!total) return Infinity;   /* 還藏著（例如在沒顯示的分頁裡）：量不到寬度，先不夾上限 */
      return maxOpt <= 1 ? Math.max(min, total * maxOpt) : maxOpt;
    }
    function cur() { return axis === 'x' ? target.getBoundingClientRect().width : target.getBoundingClientRect().height; }
    function set(v, store) {
      v = Math.round(clamp(v, min, max()));
      target.style[prop] = v + 'px';
      if (axis === 'x') target.style.flexBasis = v + 'px';
      handle.setAttribute('aria-valuenow', v); handle.setAttribute('aria-valuemin', min); handle.setAttribute('aria-valuemax', Math.round(max()));
      if (store && k) save(k, String(v));
      if (o.onChange) o.onChange(v);
    }
    var sx = 0, sv = 0;
    handle.addEventListener('pointerdown', function (e) {
      if (e.button !== 0) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      sx = axis === 'x' ? e.clientX : e.clientY; sv = cur();
      handle.classList.add('is-dragging'); document.body.classList.add('tb-is-resizing');
    });
    handle.addEventListener('pointermove', function (e) {
      if (!handle.classList.contains('is-dragging')) return;
      var d = (axis === 'x' ? e.clientX : e.clientY) - sx;
      set(sv + (o.reverse ? -d : d), false);
    });
    function end(e) {
      if (!handle.classList.contains('is-dragging')) return;
      handle.classList.remove('is-dragging'); document.body.classList.remove('tb-is-resizing');
      try { handle.releasePointerCapture(e.pointerId); } catch (x) { /* 已放開 */ }
      set(cur(), true);
    }
    handle.addEventListener('pointerup', end); handle.addEventListener('pointercancel', end);
    handle.addEventListener('keydown', function (e) {
      var step = e.shiftKey ? 64 : 16, back = axis === 'x' ? 'ArrowLeft' : 'ArrowUp', fwd = axis === 'x' ? 'ArrowRight' : 'ArrowDown';
      if (e.key !== back && e.key !== fwd) return;
      e.preventDefault();
      var d = e.key === fwd ? step : -step;
      set(cur() + (o.reverse ? -d : d), true);
    });
    handle.addEventListener('dblclick', function () { if (k) save(k, null); target.style[prop] = ''; target.style.flexBasis = ''; def = cur(); set(def, false); });
    window.addEventListener('resize', function () { var c = cur(); if (c > max()) set(max(), false); });
    var savedV = k && +load(k);
    /* 沒存過寬度就保留 CSS 預設，不寫死 inline 寬度：在隱藏分頁裡初始化時 cur() 是 0，會被夾成 min */
    requestAnimationFrame(function () { def = cur(); if (savedV) set(savedV, false); else if (def) handle.setAttribute('aria-valuenow', Math.round(def)); });
    return { set: function (v) { set(v, true); }, reset: function () { handle.dispatchEvent(new MouseEvent('dblclick')); } };
  }

  /* =====================================================================
   * 拖放檔案區
   * ===================================================================== */
  function tbDrop(el, o) {
    el = $(el); o = Object.assign({ accept: [], multiple: false, max: 0 }, o || {});
    var exts = o.accept.map(function (x) { return String(x).toLowerCase(); });
    var busy = false, depth = 0, mask = null;
    var input = h('<input type="file" hidden>');
    if (o.multiple || o.max > 1) input.multiple = true;
    if (exts.length) input.accept = exts.join(',');
    el.appendChild(input);
    if (!el.hasAttribute('tabindex')) el.tabIndex = 0;
    el.setAttribute('role', 'button');
    var err = el.querySelector('.tb-drop__err') || el.appendChild(h('<div class="tb-drop__err" hidden></div>'));
    function setError(msg) { err.textContent = msg || ''; err.hidden = !msg; }
    function isBusy() { return busy || (o.isBusy && o.isBusy()); }
    function take(list) {
      var files = Array.prototype.slice.call(list || []);
      if (!files.length) return;
      if (isBusy()) { setError('目前正在處理，請稍後再放'); return; }
      var lim = o.max || (o.multiple ? 0 : 1);
      if (lim && files.length > lim) { setError('最多 ' + lim + ' 個檔案，這次放了 ' + files.length + ' 個'); return; }
      if (exts.length) {
        var bad = files.filter(function (f) { return !exts.some(function (x) { return f.name.toLowerCase().endsWith(x); }); });
        if (bad.length) { setError('不支援的檔案：' + bad.map(function (f) { return f.name; }).join('、') + '（只收 ' + exts.join('、') + '）'); return; }
      }
      setError('');
      if (o.onFiles) o.onFiles(files);
    }
    el.addEventListener('click', function (e) { if (e.target === input || isBusy()) return; input.click(); });
    el.addEventListener('keydown', function (e) { if ((e.key === 'Enter' || e.key === ' ') && !isBusy()) { e.preventDefault(); input.click(); } });
    input.addEventListener('change', function () { take(input.files); input.value = ''; });
    function hasFiles(e) { return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') >= 0; }
    var zone = o.page ? document : el;
    if (o.page) {
      mask = h('<div class="tb-dropmask"><div class="tb-dropmask__box"></div></div>');
      mask.firstChild.textContent = o.pageText || '放開以加入檔案';
      document.body.appendChild(mask);
    }
    zone.addEventListener('dragenter', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault(); depth += 1;
      (mask || el).classList.add('is-over');
    });
    zone.addEventListener('dragover', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault(); e.dataTransfer.dropEffect = isBusy() ? 'none' : 'copy';
    });
    zone.addEventListener('dragleave', function (e) {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) (mask || el).classList.remove('is-over');
    });
    zone.addEventListener('drop', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault(); depth = 0;
      (mask || el).classList.remove('is-over');
      take(e.dataTransfer.files);
    });
    var prog = null;
    return {
      setBusy: function (b) { busy = !!b; el.classList.toggle('is-busy', busy); el.setAttribute('aria-busy', busy ? 'true' : 'false'); },
      setProgress: function (p) {
        if (p == null) { if (prog) prog.remove(); prog = null; return; }
        if (!prog) { prog = h('<div class="tb-progress tb-drop__progress"><div class="tb-progress__bar"></div></div>'); el.appendChild(prog); }
        prog.firstChild.style.width = clamp(p, 0, 100) + '%';
      },
      setError: setError
    };
  }

  /* =====================================================================
   * 可排序清單
   * ===================================================================== */
  var dragItem = null, dragFrom = null;
  function tbSortable(list, o) {
    list = $(list); o = o || {};
    list.classList.add('tb-sortable');
    list._tbSort = o;
    if (o.group) list.dataset.sortGroup = o.group;
    function items(l) { return Array.prototype.slice.call((l || list).querySelectorAll(':scope > .tb-sort-item')); }
    function order(l) { return items(l).map(function (x) { return x.dataset.id; }); }
    function changed(info) {
      if (o.onChange) o.onChange(order(), info || {});
      list.dispatchEvent(new CustomEvent('tb-sort-change', { detail: { order: order(), info: info || {} } }));
    }
    function prep(it) {
      if (it._tbPrep) return; it._tbPrep = true;
      var hd = it.querySelector('.tb-sort-item__handle');
      if (hd) {
        hd.setAttribute('aria-label', hd.getAttribute('aria-label') || '拖曳排序（Alt＋上下鍵也可以移動）');
        if (!hd.hasAttribute('tabindex')) hd.tabIndex = 0;
        hd.addEventListener('pointerdown', function () { it.draggable = true; });
      } else it.draggable = true;
    }
    items().forEach(prep);
    new MutationObserver(function () { items().forEach(prep); }).observe(list, { childList: true });

    list.addEventListener('dragstart', function (e) {
      var it = e.target.closest && e.target.closest('.tb-sort-item');
      if (!it || it.parentElement !== list) return;
      dragItem = it; dragFrom = list;
      it.classList.add('is-dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('application/x-tb-sort', it.dataset.id || '');
    });
    list.addEventListener('dragend', function () {
      if (dragItem) { dragItem.classList.remove('is-dragging'); if (dragItem.querySelector('.tb-sort-item__handle')) dragItem.draggable = false; }
      clearMarks(); dragItem = null; dragFrom = null;
    });
    function clearMarks() {
      document.querySelectorAll('.is-drop-before, .is-drop-after').forEach(function (x) { x.classList.remove('is-drop-before', 'is-drop-after'); });
      document.querySelectorAll('.tb-sortable.is-target').forEach(function (x) { x.classList.remove('is-target'); });
    }
    function canAccept(e) {
      if (dragItem) return dragFrom === list || (o.group && dragFrom && dragFrom.dataset.sortGroup === o.group);
      return !!(o.acceptExternal && o.acceptExternal(e.dataTransfer));
    }
    function spot(e) {
      var its = items().filter(function (x) { return x !== dragItem; });
      for (var i = 0; i < its.length; i++) {
        var r = its[i].getBoundingClientRect();
        if (e.clientY < r.top + r.height / 2) return { before: its[i], index: i };
      }
      return { before: null, index: its.length };
    }
    list.addEventListener('dragover', function (e) {
      if (!canAccept(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = dragItem ? 'move' : 'copy';
      clearMarks(); list.classList.add('is-target');
      var sp = spot(e), its = items().filter(function (x) { return x !== dragItem; });
      if (sp.before) sp.before.classList.add('is-drop-before'); else if (its.length) its[its.length - 1].classList.add('is-drop-after');
    });
    list.addEventListener('dragleave', function (e) { if (!list.contains(e.relatedTarget)) clearMarks(); });
    list.addEventListener('drop', function (e) {
      if (!canAccept(e)) return;
      e.preventDefault();
      var sp = spot(e); clearMarks();
      if (dragItem) {
        var from = dragFrom;
        list.insertBefore(dragItem, sp.before);
        changed({ id: dragItem.dataset.id, from: from === list ? 'self' : 'other' });
        if (from !== list && from._tbSort && from._tbSort.onChange) from._tbSort.onChange(order(from), { id: dragItem.dataset.id, removed: true });
      } else if (o.onExternalDrop) o.onExternalDrop(e.dataTransfer, sp.index);
    });
    function move(it, dir) {
      var sib = dir < 0 ? it.previousElementSibling : it.nextElementSibling;
      while (sib && !sib.classList.contains('tb-sort-item')) sib = dir < 0 ? sib.previousElementSibling : sib.nextElementSibling;
      if (!sib) return;
      list.insertBefore(it, dir < 0 ? sib : sib.nextElementSibling);
      changed({ id: it.dataset.id, keyboard: true });
    }
    list.addEventListener('keydown', function (e) {
      if (!e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
      var it = e.target.closest('.tb-sort-item'); if (!it || it.parentElement !== list) return;
      e.preventDefault(); move(it, e.key === 'ArrowUp' ? -1 : 1); e.target.focus();
    });
    list.addEventListener('click', function (e) {
      var b = e.target.closest('[data-tb-move], [data-tb-remove]'); if (!b) return;
      var it = b.closest('.tb-sort-item'); if (!it || it.parentElement !== list) return;
      if (b.hasAttribute('data-tb-remove')) {
        if (o.beforeRemove && o.beforeRemove(it) === false) return;
        it.remove(); changed({ id: it.dataset.id, removed: true });
      } else move(it, b.getAttribute('data-tb-move') === 'up' ? -1 : 1);
    });
    return { order: function () { return order(); } };
  }

  /* =====================================================================
   * 篩選標籤
   * ===================================================================== */
  function tbChips(el, o) {
    el = $(el); o = Object.assign({ mode: 'multi' }, o || {});
    el.classList.add('tb-chips');
    if (o.mode === 'static') { el.classList.add('tb-chips--static'); el.setAttribute('role', 'list'); }
    else el.setAttribute('role', o.mode === 'single' ? 'radiogroup' : 'group');
    function chips() { return Array.prototype.slice.call(el.querySelectorAll('.tb-chip')); }
    function sync() {
      chips().forEach(function (c) {
        if (o.mode === 'static') { c.setAttribute('role', 'listitem'); return; }
        if (o.mode === 'single') { c.setAttribute('role', 'radio'); c.setAttribute('aria-checked', c.getAttribute('aria-pressed') === 'true' ? 'true' : 'false'); }
        else if (!c.hasAttribute('aria-pressed')) c.setAttribute('aria-pressed', 'false');
      });
    }
    function values() {
      return chips().filter(function (c) { return c.getAttribute('aria-pressed') === 'true' && c.dataset.value !== '*'; }).map(function (c) { return c.dataset.value; });
    }
    function set(vals) {
      vals = vals || [];
      var all = el.querySelector('.tb-chip[data-value="*"]');
      chips().forEach(function (c) { c.setAttribute('aria-pressed', vals.indexOf(c.dataset.value) >= 0 ? 'true' : 'false'); });
      if (all) all.setAttribute('aria-pressed', vals.length ? 'false' : 'true');
      sync();
    }
    el.addEventListener('click', function (e) {
      var x = e.target.closest('.tb-chip__x');
      var c = e.target.closest('.tb-chip'); if (!c || !el.contains(c)) return;
      if (x) { e.stopPropagation(); c.remove(); if (o.onRemove) o.onRemove(c.dataset.value); if (o.onChange) o.onChange(values()); return; }
      if (o.mode === 'static') return;
      var v = c.dataset.value, on = c.getAttribute('aria-pressed') === 'true';
      if (o.mode === 'single') set([v]);
      else if (v === '*') set([]);
      else {
        c.setAttribute('aria-pressed', on ? 'false' : 'true');
        var all = el.querySelector('.tb-chip[data-value="*"]');
        if (all) all.setAttribute('aria-pressed', values().length ? 'false' : 'true');
      }
      if (o.onChange) o.onChange(values());
    });
    el.addEventListener('keydown', function (e) {
      if (o.mode !== 'single' || (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft')) return;
      var cs = chips(), i = cs.indexOf(document.activeElement); if (i < 0) return;
      e.preventDefault(); var n = cs[(i + (e.key === 'ArrowRight' ? 1 : -1) + cs.length) % cs.length]; n.focus(); n.click();
    });
    sync();
    return { values: values, set: set };
  }

  /* =====================================================================
   * 左右分割
   * ===================================================================== */
  function tbSplit(el, o) {
    el = $(el); o = o || {};
    var k = o.key ? 'tb.split.' + o.key : null;
    var aside = el.querySelector(':scope > .tb-split__aside'), handle = el.querySelector(':scope > .tb-resizer');
    var toggles = o.toggle ? [].concat(o.toggle).map($) : Array.prototype.slice.call(document.querySelectorAll('[data-tb-split-toggle="' + (el.id || '') + '"]'));
    function set(collapsed, store) {
      el.classList.toggle('is-collapsed', collapsed);
      toggles.forEach(function (t) { t.setAttribute('aria-expanded', collapsed ? 'false' : 'true'); if (aside && aside.id) t.setAttribute('aria-controls', aside.id); });
      if (store && k) save(k, collapsed ? '1' : '0');
      if (o.onChange) o.onChange(collapsed);
    }
    toggles.forEach(function (t) { t.addEventListener('click', function () { set(!el.classList.contains('is-collapsed'), true); }); });
    if (handle && aside) tbResize(handle, { target: aside, axis: 'x', reverse: true, min: o.min || 240, max: o.max || 0.7, key: o.key ? 'split.' + o.key : null });
    var saved = k && load(k);
    set(saved != null ? saved === '1' : !!o.collapsed, false);
    return { collapse: function (c) { set(c, true); }, isCollapsed: function () { return el.classList.contains('is-collapsed'); } };
  }

  /* =====================================================================
   * 子選單（設定頁左側選單）
   * ===================================================================== */
  function tbSubnav(el, o) {
    el = $(el); o = o || {};
    var nav = el.matches('.tb-subnav, .tb-settings__nav') ? el : el.querySelector('.tb-subnav, .tb-settings__nav');
    var links = Array.prototype.slice.call(nav.querySelectorAll('.tb-subnav__item'));
    function idOf(a) { return a.dataset.panel || (a.getAttribute('href') || '').replace(/^#/, ''); }
    function select(id, user) {
      var hit = links.filter(function (a) { return idOf(a) === id; })[0]; if (!hit) return;
      links.forEach(function (a) {
        var on = a === hit, p = document.getElementById(idOf(a));
        if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
        if (p) p.hidden = !on;
      });
      if (o.key) save('tb.subnav.' + o.key, id);
      if (user && o.hash) history.replaceState(null, '', '#' + id);
      if (user && o.onChange) o.onChange(id);
    }
    links.forEach(function (a) { a.addEventListener('click', function (e) { e.preventDefault(); select(idOf(a), true); }); });
    var start = (o.hash && location.hash.slice(1)) || (o.key && load('tb.subnav.' + o.key)) || (links[0] && idOf(links[0]));
    if (!links.some(function (a) { return idOf(a) === start; })) start = links[0] && idOf(links[0]);
    if (start) select(start, false);
    return { select: function (id) { select(id, true); } };
  }

  /* =====================================================================
   * 複製
   * ===================================================================== */
  function copyText(text, msg) {
    function ok() { tbToast(msg || '已複製', { kind: 'ok', ttl: 1800 }); }
    if (navigator.clipboard && window.isSecureContext !== false) {
      return navigator.clipboard.writeText(text).then(ok, fallback);
    }
    return Promise.resolve(fallback());
    function fallback() {
      var ta = document.createElement('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); ok(); } catch (e) { tbToast('無法複製，請手動選取', { kind: 'warn' }); }
      ta.remove();
    }
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-tb-copy], [data-tb-copy-target]');
    if (!b) return;
    var t = b.getAttribute('data-tb-copy');
    if (!t) { var src = document.querySelector(b.getAttribute('data-tb-copy-target')); t = src ? (src.value != null && src.tagName !== 'DIV' ? src.value : src.textContent) : ''; }
    copyText(t);
  });

  var api = {
    version: '4.0.0', dialog: tbDialog, confirm: tbConfirm, alert: tbAlert, prompt: tbPrompt, toast: tbToast,
    tabs: tbTabs, logView: tbLogView, job: tbJob, context: tbContext, menu: tbMenu, resize: tbResize, drop: tbDrop,
    sortable: tbSortable, chips: tbChips, split: tbSplit, subnav: tbSubnav, copy: copyText
  };
  window.TbKit = api;
  window.tbDialog = tbDialog; window.tbConfirm = tbConfirm; window.tbAlert = tbAlert; window.tbPrompt = tbPrompt;
  window.tbToast = tbToast; window.tbTabs = tbTabs; window.tbLogView = tbLogView; window.tbJob = tbJob;
  window.tbContext = tbContext; window.tbMenu = tbMenu; window.tbResize = tbResize; window.tbDrop = tbDrop;
  window.tbSortable = tbSortable; window.tbChips = tbChips; window.tbSplit = tbSplit; window.tbSubnav = tbSubnav;
})();
