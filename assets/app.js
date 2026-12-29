// Core of the dashboard: routing, data loading, formatting, charts and tables. Tabs live in assets/tabs/.
// Text from token names, contract names and APIs is untrusted: every string reaches the page through
// textContent (see h()), never through innerHTML.

export const EXPLORER = 'https://snowscan.xyz';
const TABS = ['overview', 'live', 'trades', 'pools', 'liquidity', 'traders', 'method'];
const TITLES = { overview: 'Overview', live: 'Live', trades: 'Trades', pools: 'Pools', liquidity: 'Liquidity and LPs', traders: 'Traders', method: 'Methodology' };
const $ = (s, r = document) => r.querySelector(s);
const cache = new Map();
let version = '';
let current = null;       // { tab, mod }
const cleanups = [];

// ---------------------------------------------------------------- DOM
export function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') Object.assign(e.style, v);
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) e.append(k.nodeType ? k : document.createTextNode(String(k)));
  return e;
}
export const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
export const COLORS = ['--s1', '--s2', '--s3', '--s4', '--s5', '--s6', '--s7', '--s8'];
export const VER_COLOR = { 2: '--s3', 3: '--s2', 4: '--s4' };

// ---------------------------------------------------------------- formatting
const NA = 'n/a';
function compact(a) {
  if (a >= 1e9) return [a / 1e9, 'B'];
  if (a >= 1e6) return [a / 1e6, 'M'];
  if (a >= 1e3) return [a / 1e3, 'K'];
  return [a, ''];
}
export const fmt = {
  usd(v) {
    if (v == null || !isFinite(v)) return NA;
    const a = Math.abs(v), [x, s] = compact(a);
    const d = s ? (x >= 100 ? 1 : 2) : (a >= 100 ? 0 : a >= 1 ? 2 : a === 0 ? 0 : 4);
    return (v < 0 ? '-$' : '$') + x.toFixed(d) + s;
  },
  usdFull: v => v == null ? NA : (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 2 }),
  num(v) {
    if (v == null || !isFinite(v)) return NA;
    const a = Math.abs(v), [x, s] = compact(a);
    return (v < 0 ? '-' : '') + (s ? x.toFixed(x >= 100 ? 1 : 2) + s : (Number.isInteger(a) ? a.toLocaleString('en-US') : a.toFixed(2)));
  },
  int: v => v == null ? NA : Math.round(v).toLocaleString('en-US'),
  pct: (v, d = 2) => v == null || !isFinite(v) ? NA : v.toFixed(d) + '%',
  chg: (v, d = 1) => v == null || !isFinite(v) ? NA : (v > 0 ? '+' : '') + v.toFixed(d) + '%',
  x: v => v == null ? NA : v.toFixed(v >= 10 ? 1 : 2) + 'x',
  tok(v) {
    if (v == null || !isFinite(v)) return NA;
    const a = Math.abs(v);
    if (a >= 1e6) { const [x, s] = compact(a); return (v < 0 ? '-' : '') + x.toFixed(2) + s; }
    return (v < 0 ? '-' : '') + (a >= 1000 ? a.toLocaleString('en-US', { maximumFractionDigits: 1 }) : a >= 1 ? a.toFixed(3) : a === 0 ? '0' : a.toPrecision(4));
  },
  price: v => v == null || !isFinite(v) ? NA : (v >= 1000 ? v.toLocaleString('en-US', { maximumFractionDigits: 2 }) : v >= 1 ? v.toFixed(4) : v.toPrecision(4)),
  addr: a => !a ? NA : a.slice(0, 6) + '\u2026' + a.slice(-4),
  time(ts) { const d = new Date(ts * 1000).toISOString(); return d.slice(5, 10) + ' ' + d.slice(11, 19); },
  clock(ts) { return new Date(ts * 1000).toISOString().slice(11, 19); },
  dt(iso) { return iso ? iso.slice(0, 10) + ' ' + iso.slice(11, 16) + ' UTC' : NA; },
  ago(ts) {
    const s = Math.max(0, Date.now() / 1000 - ts);
    return s < 90 ? Math.round(s) + 's ago' : s < 5400 ? Math.round(s / 60) + 'm ago' : s < 129600 ? Math.round(s / 3600) + 'h ago' : Math.round(s / 86400) + 'd ago';
  },
  fee: (fee, dyn) => dyn ? 'dynamic' : (fee / 10000) + '%',
};
export const unitFmt = { usd: fmt.usd, count: fmt.num, pct: v => fmt.pct(v, 2), x: fmt.x, price: fmt.price };
export const link = {
  tx: (hash, text) => h('a', { href: `${EXPLORER}/tx/${hash}`, target: '_blank', rel: 'noopener', title: hash }, text || fmt.addr(hash)),
  addr: (a, text) => a ? h('a', { href: `${EXPLORER}/address/${a}`, target: '_blank', rel: 'noopener', title: a, class: 'mono' }, text || fmt.addr(a)) : NA,
  block: n => h('a', { href: `${EXPLORER}/block/${n}`, target: '_blank', rel: 'noopener' }, Number(n).toLocaleString('en-US')),
  pool: (id, name) => h('a', { href: '#pools?pool=' + id, title: id }, name || fmt.addr(id)),
};
export const verTag = v => h('span', { class: 'tag v' + v }, 'v' + v);
const tsOf = d => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / 1000;

// ---------------------------------------------------------------- data
export async function load(name) {
  if (!cache.has(name)) {
    cache.set(name, fetch(`data/${name}?v=${encodeURIComponent(version)}`).then(r => {
      if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
      return r.json();
    }).catch(e => { cache.delete(name); throw e; }));
  }
  return cache.get(name);
}

// ---------------------------------------------------------------- URL state: #tab?key=value
export function route() {
  const raw = location.hash.replace(/^#\/?/, '');
  const i = raw.indexOf('?');
  const tab = (i < 0 ? raw : raw.slice(0, i)) || 'overview';
  return { tab: TABS.includes(tab) ? tab : 'overview', q: new URLSearchParams(i < 0 ? '' : raw.slice(i + 1)) };
}
export function setQ(changes, { push = false } = {}) {
  const r = route();
  for (const [k, v] of Object.entries(changes)) { if (v == null || v === '') r.q.delete(k); else r.q.set(k, v); }
  const s = r.q.toString(), url = '#' + r.tab + (s ? '?' + s : '');
  if (push) location.hash = url; else history.replaceState(null, '', url);
}

// ---------------------------------------------------------------- controls
export function seg(options, value, onChange, label) {
  const el = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': label });
  const set = v => { for (const b of el.children) b.setAttribute('aria-checked', String(b.dataset.v === String(v))); };
  for (const [v, text] of options) {
    el.append(h('button', { type: 'button', role: 'radio', 'data-v': v, onclick: () => { set(v); onChange(v); } }, text));
  }
  set(value);
  el.set = set;
  return el;
}
export function downloadCsv(name, cols, rows) {
  // text that a spreadsheet would read as a formula (token names are untrusted) gets a leading apostrophe
  const safe = v => typeof v === 'string' && /^[=+\-@\t\r]/.test(v) ? "'" + v : String(v);
  const esc = v => v == null ? '' : /[",\n]/.test(safe(v)) ? '"' + safe(v).replace(/"/g, '""') + '"' : safe(v);
  const text = [cols.join(','), ...rows.map(r => r.map(esc).join(','))].join('\n');
  const a = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/csv' })), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
export const tile = (label, value, sub, title) => h('div', { class: 'kpi', title }, h('h3', null, label), h('div', { class: 'v' }, value), sub ? h('div', { class: 'sub' }, sub) : null);
export const section = (title, lede, ...kids) => h('section', { class: 'sec' }, h('h2', null, title), lede ? h('p', { class: 'lede' }, lede) : null, kids);
export const methodNote = text => h('details', { class: 'method' }, h('summary', null, 'Method'), h('p', null, text));

export function hbars(items, f = fmt.usd, color = '--s2') {
  const max = Math.max(1e-12, ...items.map(i => Math.abs(i.v || 0)));
  const el = h('div', { class: 'hbar' });
  for (const it of items) {
    el.append(h('div', null, it.label), h('div', { class: 't' }, h('i', { style: { width: (Math.abs(it.v || 0) / max * 100).toFixed(2) + '%', background: `var(${it.color || color})` } })),
      h('div', { class: 'val' }, it.text || f(it.v)));
  }
  return el;
}

export function table(cols, rows, opts = {}) {
  const t = h('table', { class: 'tbl' });
  t.append(h('thead', null, h('tr', null, cols.map(c => h('th', { class: c.n ? 'n' : null, scope: 'col', title: c.title }, c.label)))));
  const body = h('tbody');
  for (const r of rows) body.append(h('tr', null, cols.map(c => h('td', { class: c.n ? 'n' : null }, c.f(r)))));
  if (!rows.length) body.append(h('tr', null, h('td', { colspan: cols.length, class: 'note' }, opts.empty || 'No rows.')));
  t.append(body);
  return h('div', { class: 'scroll', style: opts.height ? { maxHeight: opts.height + 'px' } : null }, t);
}

// Virtualised, sortable table. cols: [{ label, w, n, f(row), s(row) }]
export function vtable(cols, rows, opts = {}) {
  const rowH = opts.rowH || 28, height = opts.height || 520;
  const tpl = cols.map(c => c.w || 'minmax(90px,1fr)').join(' ');
  const head = h('div', { class: 'vt-head', role: 'row', style: { gridTemplateColumns: tpl } });
  const body = h('div', { class: 'vt-body', role: 'rowgroup' });
  const root = h('div', { class: 'vt', role: 'table', tabindex: '0', 'aria-label': opts.label, 'aria-rowcount': rows.length, style: { maxHeight: height + 'px' } }, head, body);
  let data = rows, sort = opts.sort ? { ...opts.sort } : null;
  const apply = () => {
    if (sort && cols[sort.i] && cols[sort.i].s) {
      const s = cols[sort.i].s, d = sort.dir;
      data = [...data].sort((a, b) => { const x = s(a), y = s(b); return (x == null) - (y == null) || (x < y ? -d : x > y ? d : 0); });
    }
    head.querySelectorAll('button').forEach((b, i) => b.setAttribute('aria-sort', sort && sort.i === i ? (sort.dir > 0 ? 'ascending' : 'descending') : 'none'));
    body.style.height = Math.max(rowH, data.length * rowH) + 'px';
    root.setAttribute('aria-rowcount', data.length);
    last = [-1, -1];
    draw();
  };
  cols.forEach((c, i) => head.append(h('button', {
    type: 'button', class: c.n ? 'n' : null, role: 'columnheader', title: c.title || (c.s ? 'Sort by ' + c.label : null),
    onclick: c.s ? () => { sort = { i, dir: sort && sort.i === i ? -sort.dir : (c.n ? -1 : 1) }; apply(); if (opts.onSort) opts.onSort(sort); } : null,
  }, c.label)));
  let last = [-1, -1];
  function draw() {
    const top = root.scrollTop, a = Math.max(0, Math.floor(top / rowH) - 6), b = Math.min(data.length, Math.ceil((top + height) / rowH) + 6);
    if (a === last[0] && b === last[1]) return;
    last = [a, b];
    const frag = document.createDocumentFragment();
    for (let i = a; i < b; i++) {
      const r = data[i];
      const row = h('div', { class: 'vt-row' + (opts.onRow ? ' click' : '') + (opts.rowClass ? ' ' + (opts.rowClass(r) || '') : ''), role: 'row', tabindex: opts.onRow ? '0' : null,
        style: { top: i * rowH + 'px', height: rowH + 'px', gridTemplateColumns: tpl } },
        cols.map(c => h('div', { class: c.n ? 'n' : null, role: 'cell' }, c.f(r))));
      if (opts.onRow) {
        row.addEventListener('click', e => { if (!e.target.closest('a')) opts.onRow(r); });
        row.addEventListener('keydown', e => { if (e.key === 'Enter') opts.onRow(r); });
      }
      frag.append(row);
    }
    body.replaceChildren(frag);
    if (!data.length) body.append(h('p', { class: 'note', style: { padding: '8px' } }, opts.empty || 'No rows match.'));
  }
  root.addEventListener('scroll', () => requestAnimationFrame(draw), { passive: true });
  root.setRows = (r, keepScroll) => { data = r; apply(); if (!keepScroll) root.scrollTop = 0; };
  root.rows = () => data;
  apply();
  return root;
}

// ---------------------------------------------------------------- charts (uPlot)
const CHECK = new URLSearchParams(location.search).has('check');   // test mode, used by scripts/check_render.py
const chartLog = { drawn: 0, failed: [] };
const charts = new Set();
const io = 'IntersectionObserver' in window ? new IntersectionObserver(es => {
  for (const e of es) if (e.isIntersecting) { io.unobserve(e.target); e.target.__draw && e.target.__draw(); }
}, { rootMargin: '300px' }) : null;
const fade = c => c.startsWith('#') && c.length === 7 ? c + '22' : c;
const RANGES = [[7, '7D'], [30, '30D'], [90, '90D'], [365, '1Y'], [0, 'All']];

// spec: { title, unit, x: [dates], series: [{ label, data, color }], kind: 'line'|'bar'|'area', stacked, total: { label, data },
//         ranges: [7,30,...], range, note, sub, height, csv, signed }
export function chartCard(spec) {
  const state = { range: spec.range == null ? 0 : spec.range, split: !!spec.split };
  const plot = h('div', { class: 'plot' + (spec.height && spec.height < 220 ? ' short' : ''), role: 'img' });
  const latest = h('div', { class: 'latest' });
  const unit = h('div', { class: 'unit' }, spec.sub || '');
  const tools = h('div', { class: 'tools' });
  const n = spec.x.length;
  const avail = (spec.ranges || [7, 30, 90, 365, 0]).filter(r => r === 0 || r < n || r === 7);
  if (avail.length > 1) tools.append(seg(RANGES.filter(([v]) => avail.includes(v)), state.range, v => { state.range = +v; draw(); }, 'Time range'));
  if (spec.total) tools.append(seg([['0', 'Total'], ['1', spec.splitLabel || 'By version']], state.split ? '1' : '0', v => { state.split = v === '1'; draw(); }, 'Total or breakdown'));
  if (spec.csv !== false) tools.append(h('button', { class: 'btn', type: 'button', onclick: () => {
    const all = spec.total ? [...spec.series, spec.total] : spec.series;
    downloadCsv((spec.file || spec.title.toLowerCase().replace(/[^a-z0-9]+/g, '-')) + '.csv', ['date_utc', ...all.map(s => s.label)], spec.x.map((d, i) => [d, ...all.map(s => s.data[i])]));
  } }, 'CSV'));
  const card = h('div', { class: 'card' + (spec.wide ? ' wide' : '') },
    h('div', { class: 'card-h' }, h('div', null, h('h3', null, spec.title), unit), tools), latest, spec.flag ? h('p', { class: 'flag' }, spec.flag) : null, plot, spec.note ? methodNote(spec.note) : null);
  let u = null;
  function draw() {
    if (!window.uPlot || !plot.isConnected) return;
    if (u) { u.destroy(); u = null; }
    plot.replaceChildren();
    const f = unitFmt[spec.unit] || fmt.num;
    let i0 = 0;
    if (state.range) i0 = Math.max(0, n - state.range);
    let ser = spec.total && !state.split ? [{ ...spec.total, color: spec.total.color || '--s1' }] : spec.series.map(s => ({ ...s }));
    const overlay = spec.total && state.split ? { ...spec.total, overlay: true } : null;
    let x = spec.x.slice(i0), ys = ser.map(s => s.data.slice(i0));
    let first = 0;
    while (first < x.length - 1 && ys.every(y => y[first] == null)) first++;
    x = x.slice(first); ys = ys.map(y => y.slice(first));
    const oy = overlay ? overlay.data.slice(i0).slice(first) : null;
    if (!x.length || ys.every(y => y.every(v => v == null))) { plot.append(h('p', { class: 'note' }, 'No data in this range.')); latest.replaceChildren(); return; }
    const xs = x.map(tsOf);
    const stacked = spec.stacked && ser.length > 1;
    let drawn = ys;
    if (stacked) { const acc = new Array(xs.length).fill(0); drawn = ys.map(y => y.map((v, i) => (acc[i] += (v || 0)))); }
    const muted = css('--muted'), grid = css('--grid');
    const bars = spec.kind === 'bar' && uPlot.paths && uPlot.paths.bars ? uPlot.paths.bars({ size: [0.8, 28], gap: 1 }) : null;
    const mk = (s, i, raw) => {
      const color = css(s.color || COLORS[i % COLORS.length]);
      return { label: s.label, stroke: s.overlay ? css('--text') : color, width: bars && !s.overlay ? 0 : (s.overlay ? 1.25 : 1.75), dash: s.overlay ? [4, 3] : undefined,
        fill: s.overlay ? undefined : bars ? color : (stacked || spec.kind === 'area' ? color + (stacked ? '66' : '22') : (ser.length === 1 ? fade(color) : undefined)),
        paths: bars && !s.overlay ? bars : undefined, points: { show: false }, value: (uu, v, si, di) => di == null ? '' : f(raw[di]) };
    };
    let series = ser.map((s, i) => mk(s, i, ys[i])), data = drawn;
    if (stacked) { series = series.slice().reverse(); data = drawn.slice().reverse(); }  // top layer first so lower layers stay visible
    if (overlay) { series.push(mk(overlay, 0, oy)); data = [...data, oy]; }
    const lo = spec.signed ? undefined : 0;
    const opts = {
      width: plot.clientWidth || 600, height: spec.height || (window.innerWidth < 560 ? 200 : 236),
      tzDate: ts => uPlot.tzDate(new Date(ts * 1000), 'Etc/UTC'),
      scales: { x: { time: true }, y: { range: (uu, mn, mx) => [lo === 0 ? Math.min(0, mn) : mn * 1.05, (mx > 0 ? mx * 1.06 : 1)] } },
      axes: [{ stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { stroke: grid }, size: 30, font: '11px system-ui' },
        { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, size: 58, font: '11px system-ui', values: (uu, vals) => vals.map(v => v == null ? '' : f(v)) }],
      series: [{ label: 'Date (UTC)', value: (uu, v) => v == null ? '' : new Date(v * 1000).toISOString().slice(0, 10) }, ...series],
      cursor: { drag: { x: false, y: false }, points: { size: 5 } }, legend: { live: true },
    };
    u = new uPlot(opts, [xs, ...data], plot);
    const li = x.length - 1;
    const head = spec.total ? spec.total : (ser.length === 1 ? ser[0] : null);
    const hv = spec.total ? spec.total.data.slice(i0).slice(first)[li] : (ser.length === 1 ? ys[0][li] : ys.reduce((a, y) => a + (y[li] || 0), 0));
    const hl = head ? head.label : (spec.stacked ? 'Total' : null);
    latest.replaceChildren(...(hl && hv != null ? [h('b', null, f(hv)), h('span', null, `${hl}, ${x[li]}`)] : []));
    plot.setAttribute('aria-label', `${spec.title}. ${x[0]} to ${x[li]}. Latest: ` + ser.map((s, i) => `${s.label} ${f(ys[i][li])}`).join(', '));
  }
  const safe = () => {
    try { draw(); chartLog.drawn++; } catch (e) {
      console.error('chart failed:', spec.title, e);
      chartLog.failed.push(spec.title + ': ' + e.message);
      plot.replaceChildren(h('p', { class: 'note' }, 'This chart could not be drawn.'));
    }
  };
  plot.__draw = safe;
  card.__redraw = () => { if (u || plot.childElementCount) safe(); };
  charts.add(card);
  if (io && !CHECK) io.observe(plot); else requestAnimationFrame(safe);
  return card;
}
let rz;
window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(redrawCharts, 150); });
function redrawCharts() { for (const c of charts) { if (!c.isConnected) charts.delete(c); else c.__redraw(); } }

// ---------------------------------------------------------------- shell
function setStatus(meta, health) {
  $('#st-updated').textContent = fmt.dt(meta.generated_at);
  const b = $('#st-block');
  b.textContent = Number(meta.last_block).toLocaleString('en-US');
  b.href = `${EXPLORER}/block/${meta.last_block}`;
  $('#st-start').textContent = meta.trade_data_start;
  const age = (Date.now() - Date.parse(meta.generated_at)) / 36e5;
  const pill = $('#st-health'), banner = $('#stale');
  let cls = 'ok', text = 'Checks passed';
  if (health.status !== 'ok') { cls = 'bad'; text = 'Stale data'; } else if (age > 9) { cls = 'warn'; text = 'Stale data'; } else if ((health.warnings || []).length) { text = `Passed, ${health.warnings.length} notes`; }
  pill.className = 'pill ' + cls;
  pill.textContent = text;
  pill.title = `${health.summary ? health.summary.passed + ' of ' + health.summary.checks + ' checks passed' : ''}. Open Methodology for the list.`;
  if (cls !== 'ok') {
    banner.hidden = false;
    banner.className = 'banner' + (cls === 'bad' ? ' bad' : '');
    banner.textContent = health.status !== 'ok'
      ? `The last refresh did not pass its checks, so this page still shows the data of ${fmt.dt(meta.generated_at)}.`
      : `This data is ${Math.round(age)} hours old. The refresh runs about every 6 hours; the latest run is late or failed.`;
  }
}

async function show() {
  const r = route();
  document.querySelectorAll('#nav a').forEach(a => { if (a.dataset.tab === r.tab) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  document.title = `${TITLES[r.tab]} | Uniswap on Avalanche`;
  if (current && current.tab === r.tab && current.mod.update) { current.mod.update(r); return; }
  while (cleanups.length) { try { cleanups.pop()(); } catch (e) { console.warn(e); } }
  for (const c of charts) charts.delete(c);
  const root = $('#tab');
  root.replaceChildren(h('p', { class: 'note' }, 'Loading ' + TITLES[r.tab] + '.'));
  try {
    const mod = await import(`./tabs/${r.tab}.js?v=${encodeURIComponent(version)}`);
    if (route().tab !== r.tab) return;
    const box = h('div');
    await mod.mount(box, api, r);
    if (route().tab !== r.tab) return;
    root.replaceChildren(box);
    current = { tab: r.tab, mod };
    if (mod.update) mod.update(route());
  } catch (e) {
    console.error(e);
    root.replaceChildren(h('div', { class: 'banner bad' }, 'This section could not be loaded: ' + e.message));
    current = null;
  }
}

export const api = { h, fmt, link, load, route, setQ, seg, tile, section, table, vtable, chartCard, hbars, methodNote, downloadCsv, verTag, css, COLORS, VER_COLOR, EXPLORER,
  onCleanup: f => cleanups.push(f), meta: null, health: null };

async function boot() {
  $('#theme').addEventListener('click', () => {
    const dark = (document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme:light)').matches ? 'light' : 'dark')) === 'dark';
    document.documentElement.dataset.theme = dark ? 'light' : 'dark';
    try { localStorage.setItem('theme', dark ? 'light' : 'dark'); } catch (e) { /* private mode */ }
    redrawCharts();
    window.dispatchEvent(new Event('themechange'));
  });
  try {
    const health = await fetch('data/health.json', { cache: 'no-store' }).then(r => r.json());
    version = health.generated_at || String(Date.now());
    const meta = await load('meta.json');
    api.meta = meta; api.health = health;
    setStatus(meta, health);
  } catch (e) {
    console.error(e);
    $('#tab').replaceChildren(h('div', { class: 'banner bad' }, 'Data files could not be loaded. Try again in a minute.'));
    return;
  }
  if (CHECK) return runCheck();
  window.addEventListener('hashchange', show);
  show();
}

// Test mode (?check): mount every tab and one pool page, draw every chart at once and leave a JSON report in
// the page. scripts/check_render.py loads this in a headless browser and fails on any error.
async function runCheck() {
  const report = { tabs: {}, charts: chartLog, rows: {} };
  const root = $('#tab');
  const wait = ms => new Promise(r => setTimeout(r, ms));
  for (const tab of TABS) {
    const box = h('div', { 'data-check': tab });
    root.append(box);
    try {
      const mod = await import(`./tabs/${tab}.js?v=${encodeURIComponent(version)}`);
      const r = { tab, q: new URLSearchParams() };
      await mod.mount(box, api, r);
      if (mod.update) {
        mod.update(r);
        if (tab === 'pools') {
          const pools = await load('pools.json');
          history.replaceState(null, '', '#pools?pool=' + pools.pages[0]);
          mod.update(route());
          await wait(1500);
          report.rows.pool_page = box.querySelectorAll('.card').length;
          history.replaceState(null, '', location.pathname + location.search);
        }
      }
      await wait(300);
      report.tabs[tab] = 'ok';
      report.rows[tab] = box.querySelectorAll('.vt-row, .tbl tbody tr, .kpi').length;
    } catch (e) {
      console.error(e);
      report.tabs[tab] = 'error: ' + e.message;
    }
    while (cleanups.length) { try { cleanups.pop()(); } catch (e) { /* ignore */ } }
  }
  await wait(800);
  report.status = Object.values(report.tabs).every(v => v === 'ok') && !chartLog.failed.length && chartLog.drawn > 0 ? 'ok' : 'failed';
  document.body.append(h('pre', { id: 'check-result' }, JSON.stringify(report)));
}
boot();
