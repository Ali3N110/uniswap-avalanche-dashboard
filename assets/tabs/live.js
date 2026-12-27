// Live: swaps, adds and removals of v2, v3 and v4 as they land on chain, read by the browser itself.
import { createFeed } from '../live-core.js';

const MAX_ROWS = 3000;

export async function mount(root, app, r) {
  const { h, fmt, link, seg, tile, vtable, verTag, methodNote } = app;
  const reg = await app.load('live.json');
  const whale = reg.whale_usd;
  const events = [];                       // newest first
  const f = { text: r.q.get('q') || '', ver: r.q.get('ver') || '', type: r.q.get('type') || '', min: +r.q.get('min') || 0 };
  let userPaused = false, state = 'starting', info = {}, since = Date.now();

  const dot = h('span', { class: 'dot' }), statusText = h('span', { role: 'status', 'aria-live': 'polite' });
  const pauseBtn = h('button', { class: 'btn', type: 'button', 'aria-pressed': 'false', onclick: () => { userPaused = !userPaused; userPaused ? feed.stop() : feed.start(); drawStatus(); } }, 'Pause');
  const retryBtn = h('button', { class: 'btn', type: 'button', hidden: true, onclick: () => feed.retryNow() }, 'Retry now');
  const banner = h('div', { class: 'banner', hidden: true });
  const summary = h('div', { class: 'tiles' });
  const count = h('span', { class: 'note' });

  const amounts = e => {
    const t = (v, s) => v == null ? `n/a ${s}` : `${fmt.tok(Math.abs(v))} ${s}`;
    if (e.gap) return '';
    if (e.kind === 'swap') {
      const sold = e.a0 > 0 ? [e.a0, e.sym0] : [e.a1, e.sym1], got = e.a0 > 0 ? [e.a1, e.sym1] : [e.a0, e.sym0];
      return `${t(...sold)} \u2192 ${t(...got)}`;
    }
    return `${t(e.a0, e.sym0)} + ${t(e.a1, e.sym1)}`;
  };
  const label = e => e.gap ? h('span', { class: 'note' }, `${fmt.int(e.blocks)} blocks not shown (tab was hidden or the feed was paused)`)
    : e.kind === 'swap' ? h('span', { class: 'side ' + e.side }, e.side ? (e.side === 'buy' ? 'Buy ' : 'Sell ') + e.base : 'Swap')
      : h('span', null, e.kind === 'add' ? '+ Add liquidity' : '\u2212 Remove liquidity');
  const cols = [
    { label: 'Time (UTC)', w: '84px', f: e => e.gap ? '' : fmt.clock(e.ts) },
    { label: 'Ver', w: '44px', f: e => e.gap ? '' : verTag(e.ver) },
    { label: 'Event', w: 'minmax(150px,1fr)', f: label },
    { label: 'Pool', w: 'minmax(150px,1.2fr)', f: e => e.gap ? '' : link.pool(e.pool, e.name) },
    { label: 'Amounts', w: 'minmax(250px,2fr)', f: amounts },
    { label: 'USD', w: '96px', n: true, f: e => e.gap ? '' : fmt.usd(e.usd) },
    { label: 'Trader', w: '112px', f: e => e.gap ? '' : link.addr(e.trader) },
    { label: 'Tx', w: '104px', f: e => e.gap ? '' : link.tx(e.tx) },
  ];
  const vt = vtable(cols, [], { height: 560, label: 'Live events', rowClass: e => !e.gap && e.usd >= whale ? 'whale' : '', empty: 'Waiting for the first events.' });

  const match = e => e.gap || ((!f.ver || String(e.ver) === f.ver) && (!f.type || e.kind === f.type) && (!f.min || (e.usd || 0) >= f.min) && (!f.text || text(e).includes(f.text.trim().toLowerCase())));
  const text = e => e._t || (e._t = `${e.name} ${e.pool} ${e.sym0} ${e.sym1} ${e.trader} ${e.tx}`.toLowerCase());
  function draw() {
    const rows = events.filter(match);
    vt.setRows(rows, true);
    const shown = rows.filter(e => !e.gap).length, all = events.filter(e => !e.gap).length;
    count.textContent = `${fmt.int(shown)} of ${fmt.int(all)} events in this session`;
    app.setQ({ q: f.text || null, ver: f.ver || null, type: f.type || null, min: f.min || null });
    drawSummary();
  }
  function drawSummary() {
    const cut = Date.now() / 1000 - 3600, win = events.filter(e => !e.gap && e.ts >= cut);
    const sw = win.filter(e => e.kind === 'swap'), sum = a => a.reduce((x, e) => x + (e.usd || 0), 0);
    const big = sw.reduce((m, e) => (e.usd || 0) > (m ? m.usd : 0) ? e : m, null);
    const adds = win.filter(e => e.kind === 'add'), rem = win.filter(e => e.kind === 'remove');
    const mins = Math.min(60, Math.max(1, Math.round((Date.now() - since) / 60000)));
    summary.replaceChildren(
      tile('Swaps', fmt.int(sw.length), `last ${mins} min seen here`), tile('Swap volume', fmt.usd(sum(sw)), `${fmt.int(sw.filter(e => e.usd == null).length)} unpriced`),
      tile('Traders', fmt.int(new Set(sw.map(e => e.trader)).size), 'transaction senders'), tile('Largest swap', big ? fmt.usd(big.usd) : 'n/a', big ? big.name : null),
      tile('Liquidity added', fmt.usd(sum(adds)), `${fmt.int(adds.length)} events`), tile('Liquidity removed', fmt.usd(sum(rem)), `${fmt.int(rem.length)} events`));
  }
  function drawStatus() {
    pauseBtn.textContent = userPaused ? 'Resume' : 'Pause';
    pauseBtn.setAttribute('aria-pressed', String(userPaused));
    retryBtn.hidden = true; banner.hidden = true;
    if (userPaused) { dot.className = 'dot off'; statusText.textContent = 'Paused by you. Resume to catch up from where it stopped.'; return; }
    if (document.hidden) { dot.className = 'dot off'; statusText.textContent = 'Stopped while this tab is hidden.'; return; }
    if (state === 'paused') {
      dot.className = 'dot off'; statusText.textContent = 'Live feed paused';
      banner.hidden = false; retryBtn.hidden = false;
      banner.textContent = `Live feed paused: ${info.error || 'the RPC did not answer'}. Trying again every ${Math.round((info.wait || 0) / 1000)} seconds. Events already shown stay; nothing is skipped when it resumes.`;
      return;
    }
    dot.className = 'dot' + (state === 'live' ? ' on' : '');
    const s = feed.stats;
    statusText.textContent = state === 'live' ? `Live. Read through block ${fmt.int((s.next || 1) - 1)}, checked ${s.lastOk ? fmt.ago(s.lastOk / 1000) : 'just now'}.`
      : state === 'retry' ? 'Reconnecting.' : 'Connecting to the C-Chain RPC.';
  }

  const feed = createFeed(reg, {
    onEvents(batch) {
      if (!batch.length) return;
      for (const e of batch) events.unshift(e);
      if (events.length > MAX_ROWS) events.length = MAX_ROWS;
      draw();
    },
    onGap(g) { events.unshift({ gap: true, blocks: g.to - g.from + 1, key: 'gap' + g.from }); draw(); },
    onState(s, i) { state = s; info = i; drawStatus(); },
  });

  const onVis = () => { if (document.hidden) feed.stop(); else if (!userPaused) feed.start(); drawStatus(); };
  document.addEventListener('visibilitychange', onVis);
  const tick = setInterval(() => { drawStatus(); drawSummary(); }, 5000);
  app.onCleanup(() => { feed.stop(); document.removeEventListener('visibilitychange', onVis); clearInterval(tick); });

  root.append(
    h('div', { class: 'live-bar' }, dot, statusText, pauseBtn, retryBtn,
      h('span', { class: 'tag', title: 'Read straight from a public RPC by your browser, without the checks of the pipeline. The other tabs are the record.' }, 'provisional')),
    banner, summary,
    h('div', { class: 'filters' },
      h('input', { type: 'search', placeholder: 'Pool, token or address', value: f.text, 'aria-label': 'Filter by pool, token or address', oninput: e => { f.text = e.target.value; draw(); } }),
      seg([['', 'All'], ['2', 'v2'], ['3', 'v3'], ['4', 'v4']], f.ver, v => { f.ver = v; draw(); }, 'Version'),
      seg([['', 'All events'], ['swap', 'Swaps'], ['add', 'Adds'], ['remove', 'Removals']], f.type, v => { f.type = v; draw(); }, 'Event type'),
      h('label', null, 'Min USD', h('input', { type: 'number', min: '0', step: '100', value: f.min || '', placeholder: '0', oninput: e => { f.min = +e.target.value || 0; draw(); } })),
      count),
    vt,
    h('p', { class: 'note', style: { marginTop: '6px' } }, `Rows marked on the left are ${fmt.usd(whale)} or more. Newest first. The feed keeps the last ${fmt.int(MAX_ROWS)} events of this session.`),
    methodNote(`Your browser asks the public Avalanche C-Chain RPC for new logs about every 12 seconds, a few blocks behind the tip, and keeps only logs emitted by Uniswap contracts: pools created by the Uniswap v3 factory, pairs of the Uniswap v2 factory and the v4 PoolManager. The pool list comes from the last pipeline run (block ${fmt.int(reg.as_of_block)}) and grows when a new pool is created while you watch. Each poll continues from the last block read, so a slow answer delays events but does not drop them, and every event is shown once. Polling stops while the tab is hidden; after a long break the feed jumps to the tip and says how many blocks it left out. Trader is the address that sent the transaction, which can be a bot, a relayer or a smart account. USD uses the prices of the last pipeline run, moved by live swaps in stablecoin pools; v4 liquidity amounts are computed from the liquidity change and the pool price. Treat every number here as provisional.`));
  drawStatus(); draw();
  if (!document.hidden) feed.start();
}
