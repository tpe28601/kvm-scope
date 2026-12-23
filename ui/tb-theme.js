/* tb-theme 4.0.0 — 深淺色、強調色、風格（data-style）與 Hub 嵌入風格。正本在 Dev-Toolbox/ui-kit。
 * 優先順序：網址參數 > localStorage > 預設（跟隨系統、藍色）。
 * 請在 <head> 內、CSS 之後同步載入，避免先閃一下錯的顏色。
 * 嵌入時：Hub 以 postMessage({ type: 'tb-theme', mode, accent, bg, style }) 即時同步。
 * 4.0.0：風格軸 data-style。獨立開啟預設 lite（液態玻璃・輕量）；嵌入時預設 classic，
 *        等 Hub 用網址參數 style= 或 postMessage 傳 style 才換，舊版 Hub（只傳 bg）照舊用 tool-theme.css。
 *        嵌入時 Hub 的舊配色（bg → data-hub-bg）只在 classic 下套用。
 * API：TbTheme.set('light'|'dark'|'system')、TbTheme.setAccent('blue'|'green'|'violet'|'orange'|'rose')
 *      TbTheme.setStyle('lite'|'liquid'|'flat'|'pro'|'soft'|'aurora'|'brutal'|'term'|'paper'|'neon'|'tonal'|'classic')
 *      TbTheme.get() → { mode, resolved, accent, style }；變更時 document 會發出 'tb-theme-change' 事件。
 */
(function () {
  'use strict';
  var MODES = ['light', 'dark', 'system'];
  var ACCENTS = ['blue', 'green', 'violet', 'orange', 'rose'];
  var LOOKS = ['lite', 'liquid', 'flat', 'pro', 'soft', 'aurora', 'brutal', 'term', 'paper', 'neon', 'tonal', 'classic'];
  var STYLES = ['plain', 'graphite', 'warm', 'nord', 'contrast', 'black', 'liquid', 'glass', 'frost', 'metal', 'pearl',
    'glow', 'grid', 'dots', 'dusk', 'forest', 'mono', 'cyber'];
  var root = document.documentElement;
  var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  var params = new URLSearchParams(location.search);
  var toolPage = document.currentScript?.hasAttribute('data-tb-tool');
  var embedRequested = params.get('embedded') === '1';
  var embedded = embedRequested && window.parent !== window;
  var useQuery = !embedRequested || embedded;
  var hubOrigin = embedded && params.get('hubOrigin');
  var hubStylesheet = /^http:\/\/(127\.0\.0\.1|localhost):[0-9]{1,5}$/.test(hubOrigin || '');
  if (!hubStylesheet) hubOrigin = null;
  function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function save(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* 無痕或被擋：只影響記憶 */ } }

  var state = {
    mode: (useQuery && pick(params.get('theme'), MODES)) || pick(load('tb.theme'), MODES) || 'system',
    accent: (useQuery && pick(params.get('accent'), ACCENTS)) || pick(load('tb.accent'), ACCENTS) || 'blue',
    bg: embedded && pick(params.get('bg'), STYLES),
    style: (useQuery && pick(params.get('style'), LOOKS)) || (embedded ? 'classic' : (pick(load('tb.style'), LOOKS) || 'lite'))
  };
  if (embedded) root.dataset.embedded = '1';

  function pick(v, list) { return list.indexOf(v) >= 0 ? v : null; }
  function resolved() { return state.mode === 'system' ? (mq && mq.matches ? 'dark' : 'light') : state.mode; }
  function apply() {
    root.dataset.theme = resolved();
    root.dataset.themeMode = state.mode;
    root.dataset.style = state.style;
    /* 3.x 的石墨配色只在 classic 外觀下套用 */
    if (!embedded && toolPage) { if (state.style === 'classic') root.dataset.hubBg = 'graphite'; else delete root.dataset.hubBg; }
    /* 嵌入：Hub 的舊配色（bg）只在經典外觀下套；4.0 風格自己就有完整樣式 */
    if (embedded) {
      if (state.style === 'classic' && state.bg && state.bg !== 'plain') root.dataset.hubBg = hubStylesheet ? state.bg : 'graphite';
      else delete root.dataset.hubBg;
    }
    if (state.accent === 'blue') delete root.dataset.accent; else root.dataset.accent = state.accent;
    if (state.style === 'liquid') liquidFilter();
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = resolved() === 'dark' ? '#0a0e19' : '#f3f5f9';
    document.dispatchEvent(new CustomEvent('tb-theme-change', { detail: api.get() }));
  }
  /* 液態玻璃完整版的折射：一個 SVG 位移濾鏡給 backdrop-filter: url(#tb-liquid) 用（Chromium；其他瀏覽器只模糊）。
     第一次用到 liquid 才加進頁面，加好後設 data-tb-lq-svg，CSS 才會引用它。 */
  function liquidFilter() {
    if (document.getElementById('tb-liquid')) { root.setAttribute('data-tb-lq-svg', ''); return; }
    if (!document.body) { document.addEventListener('DOMContentLoaded', liquidFilter, { once: true }); return; }
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('width', '0');
    svg.setAttribute('height', '0');
    svg.style.position = 'absolute';
    svg.innerHTML = '<filter id="tb-liquid" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">'
      + '<feTurbulence type="fractalNoise" baseFrequency="0.006 0.009" numOctaves="2" seed="11" result="noise"/>'
      + '<feGaussianBlur in="noise" stdDeviation="3" result="soft"/>'
      + '<feDisplacementMap in="SourceGraphic" in2="soft" scale="26" xChannelSelector="R" yChannelSelector="G"/></filter>';
    document.body.appendChild(svg);
    root.setAttribute('data-tb-lq-svg', '');
  }
  if (mq && mq.addEventListener) mq.addEventListener('change', function () { if (state.mode === 'system') apply(); });

  var api = {
    modes: MODES, accents: ACCENTS, styles: LOOKS,
    get: function () { return { mode: state.mode, resolved: resolved(), accent: state.accent, style: state.style }; },
    set: function (m) { if (!embedded && pick(m, MODES)) { state.mode = m; save('tb.theme', m); apply(); } },
    setAccent: function (a) { if (!embedded && pick(a, ACCENTS)) { state.accent = a; save('tb.accent', a); apply(); } },
    setStyle: function (st) { if (!embedded && pick(st, LOOKS)) { state.style = st; save('tb.style', st); apply(); } },
    /* 把目前主題接到 iframe 網址上，避免首次繪製閃色 */
    query: function () { return 'theme=' + state.mode + '&accent=' + state.accent + '&style=' + state.style; }
  };
  window.TbTheme = api;
  if (hubStylesheet) {
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('blocking', 'render');
    link.href = hubOrigin + '/tool-theme.css';
    link.addEventListener('error', function () { hubStylesheet = false; apply(); });
    document.head.appendChild(link);
  }
  /* Hub 切換主題時用 postMessage 通知嵌入的工具，不必重新載入 iframe（不寫入工具自己的 localStorage） */
  window.addEventListener('message', function (e) {
    if (!embedded || e.source !== window.parent || (hubOrigin && e.origin !== hubOrigin)) return;
    var d = e.data;
    if (!d || d.type !== 'tb-theme') return;
    if (pick(d.mode, MODES)) state.mode = d.mode;
    if (pick(d.accent, ACCENTS)) state.accent = d.accent;
    if (pick(d.bg, STYLES)) state.bg = d.bg;
    if (pick(d.style, LOOKS)) state.style = d.style;
    apply();
  });

  /* 嵌在 Hub 裡時按 Ctrl+K 請 Hub 開指令面板。工具自己處理掉的（preventDefault 或 stopPropagation）不送 */
  if (embedded) window.addEventListener('keydown', function (e) {
    if (e.defaultPrevented || e.repeat || !(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || String(e.key).toLowerCase() !== 'k') return;
    e.preventDefault();
    window.parent.postMessage({ type: 'toolbox:palette' }, hubOrigin || '*');
  });
  apply();
})();
