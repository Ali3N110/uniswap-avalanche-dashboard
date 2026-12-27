// Trades: recent and largest trades, size distribution, hourly heatmap, tokens, price impact, routing.
const PRIO = { stable: 0, avax: 1, btc: 2, eth: 3, lst: 4, fx: 5 };

// Which token of a pool is the quote (the more trusted side). The other one is the base: a "buy" buys the base.
export function quoteSide(t0, t1, trusted) {
  const k0 = trusted[t0] && (trusted[t0].kind || trusted[t0]), k1 = trusted[t1] && (trusted[t1].kind || trusted[t1]);
  if (!k0 && !k1) return 1;
  if (!k1) return 0;
  if (!k0) return 1;
  return PRIO[k0] <= PRIO[k1] ? 0 : 1;
}

export async function mount(root, app, r) {
  const { h, fmt, link, seg, tile, section, table, vtable, hbars, verTag, methodNote } = app;
  const T = await app.load('trades.json');
  const trusted = app.meta.pricing.trusted;
  const P = T.pools.map(p => ({ id: p[0], ver: p[1], name: p[2], s0: p[3], s1: p[4], q: quoteSide(p[5], p[6], trusted) }));
  const row = t => {
    const p = P[t[1]], a0 = t[2], a1 = t[3];
    const base = p.q === 0 ? a1 : a0;                 // pool's change in the base token
    const side = base == null ? '' : base < 0 ? 'buy' : 'sell';
    const sold = a0 > 0 ? [a0, p.s0] : [a1, p.s1], bought = a0 > 0 ? [a1, p.s1] : [a0, p.s0];
    return { ts: t[0], p, side, sold, bought, usd: t[4], trader: t[5], tx: t[6], li: t[7], baseSym: p.q === 0 ? p.s1 : p.s0 };
  };
  const amt = ([v, s]) => v == null ? 'n/a' : `${fmt.tok(Math.abs(v))} ${s}`;
  const cols = [
    { label: 'Time (UTC)', w: '112px', f: t => fmt.time(t.ts), s: t => t.ts },
    { label: 'Ver', w: '44px', f: t => verTag(t.p.ver), s: t => t.p.ver },
    { label: 'Pool', w: 'minmax(150px,1.3fr)', f: t => link.pool(t.p.id, t.p.name), s: t => t.p.name },
    { label: 'Side', w: '92px', f: t => t.side ? h('span', { class: 'side ' + t.side }, (t.side === 'buy' ? 'Buy ' : 'Sell ') + t.baseSym) : '', s: t => t.side },
    { label: 'Sold', w: 'minmax(120px,1fr)', n: true, f: t => amt(t.sold) },
    { label: 'Bought', w: 'minmax(120px,1fr)', n: true, f: t => amt(t.bought) },
    { label: 'USD', w: '96px', n: true, f: t => fmt.usd(t.usd), s: t => t.usd },
    { label: 'Trader', w: '112px', f: t => link.addr(t.trader), s: t => t.trader },
    { label: 'Tx', w: '104px', f: t => link.tx(t.tx) },
  ];

  // ---- recent trades
  const all = T.recent.map(row);
  const q = { text: r.q.get('q') || '', ver: r.q.get('ver') || '', min: +r.q.get('min') || 0 };
  const vt = vtable(cols, all, { height: 460, label: 'Recent trades', rowClass: t => t.usd >= 50000 ? 'whale' : '' });
  const count = h('span', { class: 'note' });
  function apply() {
    const s = q.text.trim().toLowerCase();
    const rows = all.filter(t => (!q.ver || String(t.p.ver) === q.ver) && (!q.min || (t.usd || 0) >= q.min) &&
      (!s || t.p.name.toLowerCase().includes(s) || t.p.id.includes(s) || t.trader.includes(s) || t.tx.includes(s)));
    vt.setRows(rows);
    count.textContent = `${fmt.int(rows.length)} of ${fmt.int(all.length)} most recent swaps`;
    app.setQ({ q: q.text || null, ver: q.ver || null, min: q.min || null });
  }
  const search = h('input', { type: 'search', placeholder: 'Pool, token, address or tx hash', value: q.text, 'aria-label': 'Search trades', oninput: e => { q.text = e.target.value; apply(); } });
  const min = h('input', { type: 'number', min: '0', step: '100', value: q.min || '', placeholder: '0', 'aria-label': 'Minimum trade size in USD', oninput: e => { q.min = +e.target.value || 0; apply(); } });
  root.append(h('section', { class: 'sec', style: { marginTop: '0' } },
    h('div', { class: 'sec-h' }, h('h2', null, 'Recent trades'), count),
    h('div', { class: 'filters' }, search,
      seg([['', 'All'], ['2', 'v2'], ['3', 'v3'], ['4', 'v4']], q.ver, v => { q.ver = v; apply(); }, 'Version'),
      h('label', null, 'Min USD', min),
      h('button', { class: 'btn', type: 'button', onclick: () => app.downloadCsv('uniswap-avalanche-recent-trades.csv',
        ['time_utc', 'version', 'pool', 'pool_name', 'side', 'sold', 'sold_token', 'bought', 'bought_token', 'usd', 'trader', 'tx', 'log_index'],
        vt.rows().map(t => [new Date(t.ts * 1000).toISOString(), t.p.ver, t.p.id, t.p.name, t.side, Math.abs(t.sold[0]), t.sold[1], Math.abs(t.bought[0]), t.bought[1], t.usd, t.trader, t.tx, t.li])) }, 'CSV of this view')),
    vt,
    h('p', { class: 'note', style: { marginTop: '6px' } }, `Snapshot of the last update (block ${fmt.int(app.meta.last_block)}). The Live tab streams new trades; every trade since ${app.meta.trade_data_start} is in the monthly files listed under Methodology. Rows marked on the left are $50K or more.`)));
  apply();

  // ---- largest trades
  const bigBox = h('div');
  const drawBig = p => bigBox.replaceChildren(table(cols.map(c => ({ label: c.label, n: c.n, f: c.f })), T.largest[p].map(row), { height: 420, empty: 'No priced trades in this period.' }));
  drawBig('24H');
  root.append(h('section', { class: 'sec' }, h('div', { class: 'sec-h' }, h('h2', null, 'Largest trades'), seg([['24H', '24H'], ['7D', '7D'], ['30D', '30D']], '24H', drawBig, 'Period')), bigBox,
    methodNote('The 30 largest swaps by USD value in complete UTC days. USD is the amount of the pool\'s quote token times that token\'s hourly price. A trade routed through several pools appears once per pool.')));

  // ---- size distribution and heatmap
  const sizeBox = h('div');
  const drawSize = p => {
    const s = T.size[p], tot = s.buckets.reduce((a, b) => a + b.usd, 0) || 1;
    sizeBox.replaceChildren(
      h('div', { class: 'tiles' }, tile('Average trade', fmt.usd(s.avg)), tile('Median trade', fmt.usd(s.median)), tile('Priced swaps', fmt.num(s.swaps), s.unpriced ? `${fmt.int(s.unpriced)} unpriced` : null)),
      h('h4', { class: 'note', style: { margin: '4px 0' } }, 'Number of swaps by size'), hbars(s.buckets.map(b => ({ label: b.bucket, v: b.swaps })), fmt.int, '--s2'),
      h('h4', { class: 'note', style: { margin: '10px 0 4px' } }, 'Share of volume by size'), hbars(s.buckets.map(b => ({ label: b.bucket, v: b.usd, text: `${fmt.usd(b.usd)} (${fmt.pct(b.usd / tot * 100, 1)})` })), fmt.usd, '--s3'));
  };
  drawSize('30D');
  const hm = T.heatmap, heat = h('div');
  const drawHeat = key => {
    const m = hm[key], max = Math.max(1, ...m.flat()), f = key === 'usd' ? fmt.usd : fmt.int;
    const g = h('div', { class: 'heat', role: 'table', 'aria-label': 'Trading activity by weekday and hour, UTC' });
    g.append(h('div'));
    for (let i = 0; i < 24; i++) g.append(h('div', { class: 'hd' }, i % 3 === 0 ? String(i).padStart(2, '0') : ''));
    const order = [1, 2, 3, 4, 5, 6, 0];
    for (const d of order) {
      g.append(h('div', null, hm.weekdays[d]));
      for (let i = 0; i < 24; i++) {
        const v = m[d][i];
        g.append(h('div', { class: 'c', title: `${hm.weekdays[d]} ${String(i).padStart(2, '0')}:00 UTC: ${f(v)}`, style: { background: `color-mix(in srgb, var(--s2) ${Math.round(8 + 92 * Math.sqrt(v / max))}%, var(--panel2))` } }));
      }
    }
    heat.replaceChildren(g, h('p', { class: 'note', style: { marginTop: '6px' } }, `Darker means more ${key === 'usd' ? 'volume' : 'swaps'}. Sum over ${hm.window[0]} to ${hm.window[1]}; hover a cell for its value. Busiest cell: ${f(max)}.`));
  };
  drawHeat('usd');
  root.append(h('section', { class: 'sec' }, h('h2', null, 'Trade size and timing'), h('div', { class: 'grid' },
    h('div', { class: 'card' }, h('div', { class: 'card-h' }, h('h3', null, 'Trade size'), seg([['24H', '24H'], ['7D', '7D'], ['30D', '30D']], '30D', drawSize, 'Period')), sizeBox),
    h('div', { class: 'card' }, h('div', { class: 'card-h' }, h('h3', null, 'When trading happens (UTC)'), seg([['usd', 'Volume'], ['swaps', 'Swaps']], 'usd', drawHeat, 'Measure')), heat))));

  // ---- tokens
  const tk = T.tokens;
  root.append(section('Tokens', `Trading by token over ${tk.window[0]} to ${tk.window[1]}. Every swap counts for both of its tokens, so the column does not add up to total volume.`,
    table([
      { label: 'Token', f: t => h('span', null, link.addr(t.token, t.sym), t.trusted ? '' : h('span', { class: 'note' }, ' unlisted')) },
      { label: 'Volume', n: true, f: t => fmt.usd(t.usd) },
      { label: 'Net bought', n: true, title: 'USD bought by traders minus USD sold. Positive: traders took the token out of the pools.', f: t => h('span', { class: t.net_usd > 0 ? 'buy' : t.net_usd < 0 ? 'sell' : '' }, (t.net_usd > 0 ? '+' : '') + fmt.usd(t.net_usd)) },
      { label: 'Swaps', n: true, f: t => fmt.int(t.swaps) },
      { label: 'Traders', n: true, f: t => fmt.int(t.traders) },
      { label: 'Pools', n: true, f: t => fmt.int(t.pools) },
      { label: 'Price', n: true, f: t => t.px == null ? 'n/a' : '$' + fmt.price(t.px) },
      { label: 'Main pools', f: t => h('span', null, t.main_pools.map((p, i) => [i ? ', ' : '', link.pool(p[0], p[1])])) },
    ], tk.rows, { height: 420 }),
    methodNote('Tokens are identified by contract address; the name shown is the symbol the contract reports, cut to 16 printable characters, and can be misleading for unlisted tokens. A token outside the trusted list gets a price only from its deepest pool against a trusted token, and only when that pool holds at least $10,000 of the trusted token.')));

  // ---- price impact
  const im = T.impact, heads = im.pools.length ? im.pools[0].buckets.map(b => b.bucket) : [];
  root.append(section('Price impact by trade size', `Median move of the pool price caused by one swap, in basis points (1 bp = 0.01%), ${im.window[0]} to ${im.window[1]}.`,
    table([{ label: 'Pool', f: p => h('span', null, verTag(p.ver), ' ', link.pool(p.pool, p.name)) },
      ...heads.map((b, i) => ({ label: b, n: true, title: 'Median, with the number of swaps in brackets', f: p => p.buckets[i].median_bps == null ? h('span', { class: 'note' }, p.buckets[i].swaps ? `(${p.buckets[i].swaps})` : '') : `${p.buckets[i].median_bps.toFixed(2)} (${fmt.num(p.buckets[i].swaps)})` }))], im.pools),
    methodNote(`For each swap: the pool price after it divided by the price left by the previous swap in the same pool, minus one. The figure is shown only where a size bucket has at least ${im.min_sample} swaps; the count is in brackets. It is the pool's own price change, before any arbitrage brings it back.`)));

  // ---- routing
  const ro = T.routing, rd = T.routed, G = ro.groups;
  const gl = { uniswap: 'Uniswap routers', verified: 'Other verified contracts', unverified: 'Unverified contracts' };
  root.append(section('Who sends the trades', `The contract each swap transaction was sent to, ${ro.window[0]} to ${ro.window[1]}. ${fmt.int(ro.contracts)} different contracts were used.`,
    h('div', { class: 'tiles' }, Object.keys(gl).map(g => tile(gl[g], fmt.pct(G[g].share, 1), `${fmt.usd(G[g].usd)}, ${fmt.num(G[g].swaps)} swaps`))),
    table([
      { label: 'Called contract', f: x => link.addr(x.to) },
      { label: 'Label', f: x => x.group === 'uniswap' ? x.label : x.label ? h('span', null, x.label, h('span', { class: 'note' }, ' (verified source name)')) : h('span', { class: 'note' }, 'unverified contract') },
      { label: 'Volume', n: true, f: x => fmt.usd(x.usd) }, { label: 'Share', n: true, f: x => fmt.pct(x.share, 2) },
      { label: 'Swaps', n: true, f: x => fmt.int(x.swaps) }, { label: 'Transactions', n: true, f: x => fmt.int(x.txs) }, { label: 'Senders', n: true, f: x => fmt.int(x.traders) },
    ], ro.rows, { height: 380 }),
    methodNote('Uniswap routers are labelled from the official Uniswap deployment list. For any other contract the label is the name its deployer published with the verified source on Routescan; it is shown as is and is not a judgement about who operates it. Unverified contracts get no label.'),
    h('h3', { style: { fontSize: '13.5px', margin: '14px 0 6px' } }, 'Per-pool volume and routed volume'),
    h('div', { class: 'tiles' },
      tile('Per-pool volume', fmt.usd(rd.per_pool_usd), `${fmt.num(rd.swaps)} swaps`, 'Every swap counted in the pool where it happened. This is the volume used everywhere else on this page.'),
      tile('Routed volume', fmt.usd(rd.routed_usd), `${fmt.num(rd.txs)} transactions`, 'Each transaction counted once: token amounts are netted across all Uniswap swaps in the transaction and the net input is valued.'),
      tile('Difference', fmt.pct((1 - rd.routed_usd / rd.per_pool_usd) * 100, 1), 'multi-hop and round trips')),
    table([{ label: 'Uniswap swaps in the transaction', f: x => x.hops }, { label: 'Transactions', n: true, f: x => fmt.int(x.txs) }, { label: 'Routed volume', n: true, f: x => fmt.usd(x.routed_usd) }], rd.hops),
    methodNote(`Volume on this page is per pool: a trade that goes through two pools adds its size twice. Routed volume nets the token flows of all Uniswap swaps inside one transaction and values the net input in trusted tokens, so a multi-hop trade counts once and a round trip counts close to zero. Hops through other DEXs in the same transaction are not seen. ${fmt.int(rd.unpriced_txs)} transactions had no trusted token in their net flow and are left out of routed volume.`)));
}
