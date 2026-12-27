// Pools: the full table, one page per main pool, fee tiers, new pools, v4 hooks, v2.
import { quoteSide } from './trades.js';

let app, D, listEl, pageEl, C, vt, state;
const CAT = { stable: 'Stablecoin pair', avax: 'AVAX pair', btceth: 'BTC or ETH pair', longtail: 'Long tail' };

export async function mount(root, a, r) {
  app = a;
  const { h } = app;
  D = await app.load('pools.json');
  C = Object.fromEntries(D.table.cols.map((n, i) => [n, i]));
  listEl = h('div');
  pageEl = h('div', { hidden: true });
  root.append(listEl, pageEl);
  state = { text: r.q.get('q') || '', ver: r.q.get('ver') || '', cat: r.q.get('cat') || '', min: +r.q.get('min') || 0 };
  buildList();
}

export function update(r) {
  const id = r.q.get('pool');
  listEl.hidden = !!id;
  pageEl.hidden = !id;
  if (id) showPool(id.toLowerCase()); else pageEl.replaceChildren();
  if (!id && vt) vt.dispatchEvent(new Event('scroll'));
}

function buildList() {
  const { h, fmt, link, seg, tile, section, table, vtable, verTag, methodNote, chartCard } = app;
  const rows = D.table.rows, pages = new Set(D.pages);
  const g = (r, k) => r[C[k]];
  const apr = v => v == null ? 'n/a' : fmt.pct(v, v >= 100 ? 0 : 2);
  const cols = [
    { label: 'Pool', w: 'minmax(170px,1.6fr)', f: r => h('span', null, link.pool(g(r, 'id'), g(r, 'name')), g(r, 'hooks') ? h('span', { class: 'tag', title: 'This v4 pool uses a hook contract: ' + g(r, 'hooks') }, 'hook') : ''), s: r => g(r, 'name') },
    { label: 'Ver', w: '44px', f: r => verTag(g(r, 'ver')), s: r => g(r, 'ver') },
    { label: 'TVL', w: '92px', n: true, f: r => h('span', { title: g(r, 'tvl_partial') ? 'Only the trusted token is counted; the other token has no reliable price.' : null }, fmt.usd(g(r, 'tvl')) + (g(r, 'tvl_partial') ? '*' : '')), s: r => g(r, 'tvl') },
    { label: 'Vol 24h', w: '92px', n: true, f: r => fmt.usd(g(r, 'vol_24h')), s: r => g(r, 'vol_24h') },
    { label: 'Vol 7d', w: '92px', n: true, f: r => fmt.usd(g(r, 'vol_7d')), s: r => g(r, 'vol_7d') },
    { label: 'Vol 30d', w: '92px', n: true, f: r => fmt.usd(g(r, 'vol_30d')), s: r => g(r, 'vol_30d') },
    { label: 'LP fees 30d', w: '96px', n: true, f: r => fmt.usd(g(r, 'lp_fees_30d')), s: r => g(r, 'lp_fees_30d') },
    { label: 'Vol/TVL 7d', w: '88px', n: true, title: 'Average daily volume over 7 days divided by average TVL', f: r => g(r, 'vol_tvl_7d') == null ? 'n/a' : fmt.x(g(r, 'vol_tvl_7d')), s: r => g(r, 'vol_tvl_7d') },
    { label: 'Fee APR 7d', w: '88px', n: true, title: 'LP fees per day times 365 over average TVL. Fees only, not a return.', f: r => apr(g(r, 'apr_7d')), s: r => g(r, 'apr_7d') },
    { label: 'Fee APR 30d', w: '92px', n: true, title: 'LP fees per day times 365 over average TVL. Fees only, not a return.', f: r => apr(g(r, 'apr_30d')), s: r => g(r, 'apr_30d') },
    { label: 'Swaps 30d', w: '84px', n: true, f: r => fmt.int(g(r, 'swaps_30d')), s: r => g(r, 'swaps_30d') },
    { label: 'Traders 30d', w: '90px', n: true, f: r => fmt.int(g(r, 'traders_30d')), s: r => g(r, 'traders_30d') },
    { label: 'LPs', w: '60px', n: true, title: 'Addresses holding an open position now', f: r => g(r, 'lps_open') == null ? '' : fmt.int(g(r, 'lps_open')), s: r => g(r, 'lps_open') },
    { label: 'Created', w: '92px', f: r => g(r, 'created') || '', s: r => g(r, 'created') },
  ];
  vt = vtable(cols, rows, { height: 560, label: 'All pools', sort: { i: 5, dir: -1 }, onRow: r => { app.setQ({ pool: g(r, 'id') }, { push: true }); } });
  const count = h('span', { class: 'note' });
  const apply = () => {
    const s = state.text.trim().toLowerCase();
    const out = rows.filter(r => (!state.ver || String(g(r, 'ver')) === state.ver) && (!state.cat || g(r, 'cat') === state.cat) && (!state.min || (g(r, 'tvl') || 0) >= state.min) &&
      (!s || g(r, 'name').toLowerCase().includes(s) || g(r, 'id').includes(s) || g(r, 't0').includes(s) || g(r, 't1').includes(s)));
    vt.setRows(out);
    count.textContent = `${fmt.int(out.length)} of ${fmt.int(rows.length)} pools`;
    if (!app.route().q.get('pool')) app.setQ({ q: state.text || null, ver: state.ver || null, cat: state.cat || null, min: state.min || null });
  };
  const sel = h('select', { 'aria-label': 'Pair type', onchange: e => { state.cat = e.target.value; apply(); } },
    h('option', { value: '' }, 'All pair types'), Object.entries(CAT).map(([k, v]) => h('option', { value: k, selected: state.cat === k }, v)));
  listEl.append(h('section', { class: 'sec', style: { marginTop: '0' } },
    h('div', { class: 'sec-h' }, h('h2', null, 'All pools'), count),
    h('div', { class: 'filters' },
      h('input', { type: 'search', placeholder: 'Pool name, pool or token address', value: state.text, 'aria-label': 'Search pools', oninput: e => { state.text = e.target.value; apply(); } }),
      seg([['', 'All'], ['2', 'v2'], ['3', 'v3'], ['4', 'v4']], state.ver, v => { state.ver = v; apply(); }, 'Version'), sel,
      h('label', null, 'Min TVL', h('input', { type: 'number', min: '0', step: '1000', value: state.min || '', placeholder: '0', oninput: e => { state.min = +e.target.value || 0; apply(); } })),
      h('button', { class: 'btn', type: 'button', onclick: () => app.downloadCsv('uniswap-avalanche-pools.csv', D.table.cols, vt.rows()) }, 'CSV of this view')),
    vt,
    h('p', { class: 'note', style: { marginTop: '6px' } }, `Pools with TVL, with a swap in the last 30 days, or created in the last 30 days, as of ${D.table.as_of}. Click a row for the pool page (${pages.size} most active pools have one). Sort with the column headers. * TVL counts one token only.`)));
  apply();

  // fee tiers
  listEl.append(section('Fee tiers side by side', 'Pools that trade the same two tokens at different fees, v3 and v4 together, last 30 days. Native AVAX and WAVAX count as one token.',
    table([
      { label: 'Pair', f: x => x.first ? x.pair : '' },
      { label: 'Pool', f: x => h('span', null, app.verTag(x.ver), ' ', app.link.pool(x.id, fmt.fee(x.fee, x.dynamic_fee))) },
      { label: 'Volume 30d', n: true, f: x => fmt.usd(x.vol_30d) }, { label: 'Share of pair', n: true, f: x => fmt.pct(x.share, 1) },
      { label: 'TVL', n: true, f: x => fmt.usd(x.tvl) }, { label: 'LP fees 30d', n: true, f: x => fmt.usd(x.lp_fees_30d) },
      { label: 'Fee APR 30d', n: true, f: x => apr(x.apr_30d) }, { label: 'Swaps 30d', n: true, f: x => fmt.int(x.swaps_30d) },
    ], D.fee_tiers.flatMap(t => t.pools.map((p, i) => ({ ...p, pair: t.pair, first: i === 0 }))), { height: 460, empty: 'No pair trades in more than one fee tier.' }),
    methodNote('Fee APR is the LP fees of the period, per day, times 365, divided by the average TVL of the period. It leaves out price moves and the effect of range positions, so it is not what an LP earned.')));

  // new pools
  const np = D.new_pools, sv = np.survival;
  listEl.append(section('New pools', 'Pools created per day, from factory and PoolManager events.',
    h('div', { class: 'tiles' },
      tile('Alive after 7 days', sv.d7.pct == null ? 'n/a' : fmt.pct(sv.d7.pct, 1), `${fmt.int(sv.d7.alive)} of ${fmt.int(sv.d7.created)} pools`, `v3 and v4 pools created ${sv.d7.cohort[0]} to ${sv.d7.cohort[1]}`),
      tile('Alive after 30 days', sv.d30.pct == null ? 'n/a' : fmt.pct(sv.d30.pct, 1), `${fmt.int(sv.d30.alive)} of ${fmt.int(sv.d30.created)} pools`, `v3 and v4 pools created ${sv.d30.cohort[0]} to ${sv.d30.cohort[1]}`),
      tile('Pools created, all time', fmt.int(np.total.reduce((x, y) => x + y, 0)), `v3 ${fmt.int(np.v3.reduce((x, y) => x + y, 0))}, v4 ${fmt.int(np.v4.reduce((x, y) => x + y, 0))}, v2 ${fmt.int(np.v2.reduce((x, y) => x + y, 0))}`)),
    h('div', { class: 'grid' }, chartCard({ title: 'Pools created per day', sub: 'count', unit: 'count', kind: 'bar', stacked: true, wide: true, x: np.dates,
      series: [{ label: 'v2', color: '--s3', data: np.v2 }, { label: 'v3', color: '--s2', data: np.v3 }, { label: 'v4', color: '--s4', data: np.v4 }], total: { label: 'All versions', data: np.total }, range: 90,
      ranges: [30, 90, 365, 0], note: 'A pool is alive N days after creation when it holds at least $1,000 at the end of that day and had at least one swap in the 7 days before it. Survival covers v3 and v4 pools created inside the trade-data window, because it needs daily TVL and swaps.' }))));

  // hooks
  const hk = D.hooks;
  listEl.append(section('v4 hooks', `A v4 pool can attach a hook contract that runs code around swaps and liquidity changes. ${hk.window[0]} to ${hk.window[1]}.`,
    h('div', { class: 'tiles' },
      tile('v4 pools', fmt.int(hk.pools), `${fmt.int(hk.pools_with_hooks)} with a hook`), tile('Hook contracts in use', fmt.int(hk.distinct_hooks)),
      tile('Dynamic-fee pools', fmt.int(hk.dynamic_fee_pools), null, 'The fee of each swap is set by the hook; this dashboard reads it from every Swap event.'),
      tile('Volume through hook pools', hk.hook_share == null ? 'n/a' : fmt.pct(hk.hook_share, 1), `${fmt.usd(hk.hook_vol_30d)} of ${fmt.usd(hk.v4_vol_30d)}`)),
    table([{ label: 'Hook contract', f: x => app.link.addr(x.hook) }, { label: 'Pools', n: true, f: x => fmt.int(x.pools) }, { label: 'Dynamic fee', n: true, f: x => fmt.int(x.dynamic_fee_pools) },
      { label: 'Volume 30d', n: true, f: x => fmt.usd(x.vol_30d) }, { label: 'Swaps 30d', n: true, f: x => fmt.int(x.swaps_30d) }, { label: 'TVL', n: true, f: x => fmt.usd(x.tvl) }], hk.hooks, { height: 320, empty: 'No v4 pool uses a hook.' }),
    methodNote('Hooks can change swap amounts and hold funds of their own. Volume here is what the PoolManager Swap events report. v4 pool TVL is the principal of open positions; funds a hook keeps outside positions are not in it.')));

  // v2
  const v2 = D.v2;
  listEl.append(section('Uniswap v2', 'v2 is small on Avalanche, so it gets one compact view.',
    h('div', { class: 'tiles' },
      tile('Pairs created', fmt.int(v2.pairs_created), `${fmt.int(v2.pairs_with_reserves)} hold reserves`), tile('TVL', fmt.usd(v2.tvl_both_sides_priced), 'both tokens priced'),
      tile('Volume 30d', fmt.usd(v2.vol_30d), `${fmt.int(v2.swaps_30d)} swaps`), tile('Protocol fee', v2.protocol_fee_on ? 'on' : 'off', 'feeTo read on chain')),
    table([{ label: 'Pair', f: x => app.link.addr(x.id, x.name) }, { label: 'TVL', n: true, f: x => fmt.usd(x.tvl) + (x.partial ? '*' : '') }, { label: 'Volume 30d', n: true, f: x => fmt.usd(x.vol_30d) }, { label: 'Swaps 30d', n: true, f: x => fmt.int(x.swaps_30d) }],
      v2.rows, { height: 300 }),
    methodNote('Most v2 pairs hold tokens with no reliable price. The TVL tile counts only pairs where both tokens are priced; rows marked * count one side. Fee on every v2 swap is 0.30%.')));
}

async function showPool(id) {
  const { h, fmt, link, tile, table, chartCard, verTag, methodNote } = app;
  const back = h('p', { class: 'crumbs' }, h('a', { href: '#pools' }, 'Pools'), ' / ', id);
  if (!D.pages.includes(id)) {
    const r = D.table.rows.find(x => x[C.id] === id);
    pageEl.replaceChildren(back, h('div', { class: 'banner' }, r ? `${r[C.name]} (v${r[C.ver]}) has no detail page yet. Detail pages are built for the ${D.pages.length} most active pools. TVL ${fmt.usd(r[C.tvl])}, 30-day volume ${fmt.usd(r[C.vol_30d])}.` : 'This pool is not in the current data.'),
      h('p', null, link.addr(id, 'Open the pool on the explorer')));
    return;
  }
  pageEl.replaceChildren(back, h('p', { class: 'note' }, 'Loading pool.'));
  let p;
  try { p = await app.load(`pools/${id}.json`); } catch (e) { pageEl.replaceChildren(back, h('div', { class: 'banner bad' }, 'Pool data could not be loaded.')); return; }
  if (app.route().q.get('pool') !== id) return;
  const q = quoteSide(p.t0, p.t1, app.meta.pricing.trusted);
  const base = q === 0 ? p.sym1 : p.sym0, quote = q === 0 ? p.sym0 : p.sym1;
  const px = v => v == null ? null : (q === 0 ? (v ? 1 / v : null) : v);
  const d = p.daily, n = d.dates.length, last = (a, k) => a.slice(-k).reduce((x, y) => x + (y || 0), 0);
  const side = t => { const b = q === 0 ? t[2] : t[1]; return b == null ? '' : b < 0 ? 'buy' : 'sell'; };
  const amt = (v, s) => v == null ? 'n/a' : `${fmt.tok(Math.abs(v))} ${s}`;
  const els = [back,
    h('div', { class: 'ph' }, h('h2', null, p.name), verTag(p.ver), h('span', { class: 'note' }, `fee ${fmt.fee(p.fee, p.dynamic_fee)}`), p.hooks ? h('span', { class: 'note' }, 'hook ', link.addr(p.hooks)) : null,
      p.created ? h('span', { class: 'note' }, 'created ' + p.created) : null, p.ver === 4 ? h('span', { class: 'note mono', title: id }, 'id ' + fmt.addr(id)) : link.addr(id)),
    h('div', { class: 'kpis' },
      tile('TVL', fmt.usd(p.tvl)), tile('Volume 24h', fmt.usd(d.vol[n - 1])), tile('Volume 7d', fmt.usd(last(d.vol, 7))), tile('Volume 30d', fmt.usd(last(d.vol, 30))),
      tile('LP fees 30d', fmt.usd(last(d.lp_fees, 30)), p.lp_share < 1 ? `LPs keep ${fmt.pct(p.lp_share * 100, 1)} of fees` : 'no protocol fee'),
      tile('Swaps 30d', fmt.int(last(d.swaps, 30))), tile('Open positions', fmt.int(p.positions.open), `${fmt.int(p.positions.lps)} LP addresses`)),
    h('div', { class: 'grid', style: { marginTop: '12px' } },
      chartCard({ title: `Price of ${base}`, sub: `${quote} per ${base}, end of day`, unit: 'price', kind: 'line', x: d.dates, series: [{ label: `${quote} per ${base}`, data: d.price.map(px), color: '--s1' }], ranges: [7, 30, 90, 0], range: 0,
        note: 'Pool price after the last swap of each UTC day. Days without a swap keep the previous price.' }),
      chartCard({ title: 'Volume', sub: 'USD per day', unit: 'usd', kind: 'bar', x: d.dates, series: [{ label: 'Volume', data: d.vol, color: '--s2' }], ranges: [7, 30, 90, 0], range: 0 }),
      chartCard({ title: 'TVL', sub: 'USD, end of day', unit: 'usd', kind: 'line', x: d.dates, series: [{ label: 'TVL', data: d.tvl, color: '--s4' }], ranges: [7, 30, 90, 0], range: 0,
        note: p.ver === 3 ? 'Token balances of the pool contract at the end of each UTC day, rebuilt from the balance read on chain at the last update and every token movement since. Includes fees not yet collected.'
          : 'Principal of open positions at the pool price at the end of each UTC day. Fees not yet collected are not included.' }),
      chartCard({ title: 'LP fees', sub: 'USD per day', unit: 'usd', kind: 'bar', x: d.dates, series: [{ label: 'LP fees', data: d.lp_fees, color: '--s3' }], ranges: [7, 30, 90, 0], range: 0,
        note: 'Swap fees that go to liquidity providers: volume times the fee of each swap, less any protocol fee read on chain.' }))];
  if (p.liquidity && p.liquidity.bins.length) els.push(liquidityCard(p, q, base, quote));
  els.push(h('div', { class: 'grid', style: { marginTop: '12px' } },
    h('div', { class: 'card' }, h('h3', null, 'Recent trades'), table([
      { label: 'Time (UTC)', f: t => fmt.time(t[0]) }, { label: 'Side', f: t => h('span', { class: 'side ' + side(t) }, ({ buy: 'Buy', sell: 'Sell' })[side(t)] || 'n/a') },
      { label: p.sym0, n: true, f: t => fmt.tok(t[1] == null ? null : Math.abs(t[1])) }, { label: p.sym1, n: true, f: t => fmt.tok(t[2] == null ? null : Math.abs(t[2])) },
      { label: 'USD', n: true, f: t => fmt.usd(t[3]) }, { label: 'Trader', f: t => link.addr(t[4]) }, { label: 'Tx', f: t => link.tx(t[5]) }], p.trades, { height: 360 })),
    h('div', { class: 'card' }, h('h3', null, 'Recent liquidity events'), table([
      { label: 'Time (UTC)', f: t => fmt.time(t[0]) }, { label: 'Event', f: t => ({ add: 'Add', remove: 'Remove', collect: 'Collect' })[t[1]] },
      { label: p.sym0, n: true, f: t => amt(t[2], '') }, { label: p.sym1, n: true, f: t => amt(t[3], '') }, { label: 'USD', n: true, f: t => fmt.usd(t[4]) },
      { label: 'LP', f: t => link.addr(t[5]) }, { label: 'Tx', f: t => link.tx(t[6]) }], p.lp_events, { height: 360, empty: 'No liquidity events in the data window.' }),
      methodNote(p.ver === 3 ? 'Add and Remove are the tokens that entered or left positions. Collect is the payout to the LP: removed principal plus earned fees. LP is the position owner: for an NFT position, the holder of the NFT at that moment.'
        : 'v4 events carry only the liquidity change, so token amounts are computed from it, the position range and the pool price at that exact log. Fee payouts are not visible in v4 events.'))));
  pageEl.replaceChildren(...els);
  window.scrollTo({ top: 0 });
}

function liquidityCard(p, q, base, quote) {
  const { h, fmt, methodNote } = app;
  const L = p.liquidity, bins = L.bins;
  const cur = bins.findIndex(b => b[0] <= L.current_tick && L.current_tick < b[1]);
  // keep the 60 ranges on each side of the current price
  const a = Math.max(0, (cur < 0 ? 0 : cur) - 60), z = Math.min(bins.length, (cur < 0 ? 0 : cur) + 61);
  let view = bins.slice(a, z).map((b, i) => ({ lo: b[2], hi: b[3], usd: b[4], cur: i + a === cur }));
  if (q === 0) view = view.map(b => ({ ...b, lo: 1 / b.hi, hi: 1 / b.lo })).reverse();
  const max = Math.max(...view.map(b => b.usd), 1e-9);
  const bars = h('div', { style: { display: 'flex', alignItems: 'flex-end', gap: '1px', height: '170px', borderBottom: '1px solid var(--line)', overflow: 'hidden' }, role: 'img',
    'aria-label': `Liquidity by price range, ${view.length} ranges around the current price ${fmt.price(q === 0 ? 1 / L.current_price : L.current_price)} ${quote} per ${base}` });
  for (const b of view) {
    bars.append(h('div', { title: `${fmt.price(b.lo)} to ${fmt.price(b.hi)} ${quote} per ${base}: ${fmt.usd(b.usd)}${b.cur ? ' (current price is here)' : ''}`,
      style: { flex: '1 1 0', minWidth: '0', height: Math.max(1, b.usd / max * 100) + '%', background: b.cur ? 'var(--s1)' : 'var(--s2)', opacity: b.cur ? 1 : .75, borderRadius: '2px 2px 0 0' } }));
  }
  const total = view.reduce((x, b) => x + b.usd, 0);
  return h('div', { class: 'card', style: { marginTop: '12px' } },
    h('div', { class: 'card-h' }, h('div', null, h('h3', null, 'Liquidity by price range'), h('div', { class: 'unit' }, `USD in each range between two initialised ticks, ${quote} per ${base}`))),
    h('div', { class: 'latest' }, h('b', null, fmt.price(q === 0 ? 1 / L.current_price : L.current_price)), h('span', null, `current price, ${quote} per ${base}`)),
    bars,
    h('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px', color: 'var(--muted)', marginTop: '4px' }, class: 'mono' }, h('span', null, fmt.price(view[0].lo)), h('span', null, fmt.price(view[view.length - 1].hi))),
    h('div', { class: 'legend' }, h('span', null, h('i', { style: { background: 'var(--s1)' } }), 'range that holds the current price'), h('span', null, h('i', { style: { background: 'var(--s2)' } }), `other ranges (${fmt.usd(total)} shown in ${view.length} ranges)`)),
    methodNote(`Each bar is one stretch between two initialised ticks; its height is the USD value of the tokens sitting there now. Bars are in price order but not to scale in width. Source: ${L.source}. Hover a bar for its price range.`));
}
