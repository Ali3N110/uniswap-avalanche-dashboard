// Liquidity and LPs: flows, open positions, concentration, fee APR, LP versus holding, just-in-time liquidity.
export async function mount(root, app) {
  const { h, fmt, link, tile, section, table, chartCard, hbars, verTag, methodNote } = app;
  const [L, P, K] = await Promise.all([app.load('liquidity.json'), app.load('pools.json'), app.load('kpis.json')]);
  const d = L.daily, st = L.state, n = d.dates.length;
  const sum = (a, k) => a.slice(-k).reduce((x, y) => x + (y || 0), 0);
  const neg = a => a.map(v => v == null ? null : -v);
  const net30 = sum(d.net, 30);

  root.append(h('div', { class: 'kpis', style: { gridTemplateColumns: 'repeat(auto-fit,minmax(170px,1fr))' } },
    tile('Open positions', fmt.int(st.open_positions.v3 + st.open_positions.v4), `v3 ${fmt.int(st.open_positions.v3)}, v4 ${fmt.int(st.open_positions.v4)}`, 'Positions holding liquidity at the last update, read from the chain'),
    tile('LP addresses', fmt.int(st.lps_with_open.v3 + st.lps_with_open.v4), `v3 ${fmt.int(st.lps_with_open.v3)}, v4 ${fmt.int(st.lps_with_open.v4)}`, 'Addresses that own at least one open position. The same address in v3 and v4 counts in both.'),
    tile('Liquidity in range', fmt.pct(st.in_range.pct_in, 1), `${fmt.usd(st.in_range.usd_in)} of ${fmt.usd(st.in_range.usd_in + st.in_range.usd_out)}`, 'Share of position value whose range contains the current pool price. Only in-range liquidity earns fees.'),
    tile('Net liquidity flow, 30d', (net30 > 0 ? '+' : '') + fmt.usd(net30), `added ${fmt.usd(sum(d.add, 30))}, removed ${fmt.usd(sum(d.remove, 30))}`, 'Value added minus value removed, each at the price of its own moment'),
    tile('Liquidity events, 30d', fmt.int(sum(d.events_v3, 30) + sum(d.events_v4, 30) + sum(d.events_v2, 30)), 'adds and removals')));

  // ---- flows
  root.append(section('Liquidity added and removed', 'USD value at the time of each event. Removals are drawn below zero.',
    h('div', { class: 'grid' },
      chartCard({ title: 'Added and removed', sub: 'USD per day', unit: 'usd', kind: 'bar', signed: true, x: d.dates,
        series: [{ label: 'Added', data: d.add, color: '--s5' }, { label: 'Removed', data: neg(d.remove), color: '--s7' }], ranges: [7, 30, 90, 0], range: 0,
        note: 'v3: tokens entering positions (Mint) and principal leaving them (Burn). v4: amounts computed from each liquidity change, the position range and the pool price at that log. A pool with one trusted token counts that side only; pools without a trusted token are left out.' }),
      chartCard({ title: 'Net flow', sub: 'USD per day, added minus removed', unit: 'usd', kind: 'bar', signed: true, x: d.dates, series: [{ label: 'Net flow', data: d.net, color: '--s2' }], ranges: [7, 30, 90, 0], range: 0,
        note: 'Positive: more value was added than removed that day. Many LPs move a position by removing and adding again, which shows up as large adds and removals with a small net.' }),
      chartCard({ title: 'Net flow by version', sub: 'USD per day', unit: 'usd', kind: 'line', signed: true, x: d.dates,
        series: [3, 4, 2].map(v => ({ label: 'v' + v, color: app.VER_COLOR[v], data: d['add_v' + v].map((x, i) => x - d['remove_v' + v][i]) })), ranges: [7, 30, 90, 0], range: 0 }),
      chartCard({ title: 'LP addresses per day', sub: 'addresses that added or removed liquidity', unit: 'count', kind: 'bar', stacked: true, x: d.dates,
        series: [{ label: 'Returning', data: d.lps_returning, color: '--s2' }, { label: 'New', data: d.lps_new, color: '--s3' }], total: { label: 'Active LPs', data: d.lps_active }, splitLabel: 'New and returning', split: true,
        ranges: [7, 30, 90, 0], range: 0, note: 'New: the address has no earlier liquidity event in this dataset. The v3 and v2 data start on ' + app.meta.trade_data_start + ', so LPs who were active before that date look new in the first weeks. For NFT positions the address is the NFT holder, not the position manager contract.' }))));

  root.append(section('Where liquidity moved', `${L.window[0]} to ${L.window[1]}.`, h('div', { class: 'grid' },
    h('div', { class: 'card' }, h('h3', null, 'By pool'), table([
      { label: 'Pool', f: x => h('span', null, verTag(x.ver), ' ', link.pool(x.pool, x.name)) }, { label: 'Added', n: true, f: x => fmt.usd(x.add) }, { label: 'Removed', n: true, f: x => fmt.usd(x.remove) },
      { label: 'Net', n: true, f: x => h('span', { class: x.net > 0 ? 'buy' : x.net < 0 ? 'sell' : '' }, (x.net > 0 ? '+' : '') + fmt.usd(x.net)) }, { label: 'Events', n: true, f: x => fmt.int(x.events) }], L.by_pool, { height: 340 })),
    h('div', { class: 'card' }, h('h3', null, 'By asset'), table([
      { label: 'Token', f: x => link.addr(x.token, x.sym) }, { label: 'Added', n: true, f: x => fmt.usd(x.add) }, { label: 'Removed', n: true, f: x => fmt.usd(x.remove) },
      { label: 'Net', n: true, f: x => h('span', { class: x.net > 0 ? 'buy' : x.net < 0 ? 'sell' : '' }, (x.net > 0 ? '+' : '') + fmt.usd(x.net)) }], L.by_token, { height: 340 }),
      h('p', { class: 'note', style: { marginTop: '6px' } }, 'Trusted tokens only. Native AVAX and WAVAX are one line.')),
    h('div', { class: 'card wide' }, h('h3', null, 'Largest adds and removals'), table([
      { label: 'Time (UTC)', f: x => fmt.time(x.ts) }, { label: 'Pool', f: x => h('span', null, verTag(x.ver), ' ', link.pool(x.pool, x.name)) }, { label: 'Event', f: x => x.kind === 'add' ? 'Add' : 'Remove' },
      { label: 'USD', n: true, f: x => fmt.usd(x.usd) }, { label: 'LP', f: x => link.addr(x.lp) }, { label: 'Tx', f: x => link.tx(x.tx) }], L.largest, { height: 340 })))));

  // ---- positions now
  const tot = st.range_width.reduce((x, b) => x + b.usd, 0) || 1;
  root.append(section('Open positions now', 'Read from the chain at the last update: v3 position NFTs, v3 positions held directly by contracts, and v4 positions.', h('div', { class: 'grid' },
    h('div', { class: 'card' }, h('h3', null, 'In range and out of range'),
      hbars([{ label: 'In range', v: st.in_range.usd_in, color: '--s5', text: `${fmt.usd(st.in_range.usd_in)}, ${fmt.int(st.in_range.positions_in)} positions` },
        { label: 'Out of range', v: st.in_range.usd_out, color: '--s9', text: `${fmt.usd(st.in_range.usd_out)}, ${fmt.int(st.in_range.positions_out)} positions` }]),
      methodNote('A position is in range when the current pool tick is inside its range. Value is the principal at the current price in priced tokens; fees earned but not collected are not included.')),
    h('div', { class: 'card' }, h('h3', null, 'Range width'),
      hbars(st.range_width.map(b => ({ label: b.bucket, v: b.usd, text: `${fmt.usd(b.usd)} (${fmt.pct(b.usd / tot * 100, 1)}), ${fmt.int(b.positions)} pos.` })), fmt.usd, '--s4'),
      methodNote('Width is the upper price of the range divided by the lower price, minus one. Full range means the position spans every usable tick.')))));

  root.append(section('LP concentration in the main pools', 'Share of each pool\'s position value held by its largest LP addresses.',
    table([
      { label: 'Pool', f: c => h('span', null, verTag(c.ver), ' ', link.pool(c.pool, c.name)) }, { label: 'Position value', n: true, f: c => fmt.usd(c.position_usd) },
      { label: 'LPs', n: true, f: c => fmt.int(c.lps) }, { label: 'Top 1', n: true, f: c => fmt.pct(c.top1, 1) }, { label: 'Top 5', n: true, f: c => fmt.pct(c.top5, 1) }, { label: 'Top 10', n: true, f: c => fmt.pct(c.top10, 1) },
      { label: 'In range', n: true, f: c => fmt.pct(c.in_range_pct, 1) },
      { label: 'Coverage', n: true, title: 'In-range liquidity of the known positions divided by the pool\'s own liquidity() reading. 100% means no position is missing.', f: c => c.coverage_pct == null ? 'n/a' : fmt.pct(c.coverage_pct, 1) },
      { label: 'Largest LPs', f: c => h('span', null, c.top.slice(0, 3).map((t, i) => [i ? ', ' : '', link.addr(t.lp), ` ${fmt.pct(t.share, 0)}`, t.label ? h('span', { class: 'note' }, ` (${t.label})`) : '']) ) },
    ], st.concentration, { height: 460 }),
    methodNote('An LP address can be a wallet, a vault or a manager contract that holds liquidity for many people, so high concentration does not mean one person. A name in brackets is the contract name its deployer verified on Routescan, shown only when that proof exists. Coverage tells how complete the position list is for that pool.')));

  // ---- fee APR
  const C = Object.fromEntries(P.table.cols.map((k, i) => [k, i]));
  const top = P.table.rows.filter(r => r[C.ver] !== 2 && (r[C.tvl] || 0) >= 10000).sort((a, b) => b[C.tvl] - a[C.tvl]).slice(0, 20);
  const apr = v => v == null ? 'n/a' : fmt.pct(v, v >= 100 ? 0 : 2);
  root.append(section('Are LPs earning enough? Fee APR', 'Fees only, for the 20 largest pools by TVL. The next section compares fees with what price moves cost.',
    table([
      { label: 'Pool', f: r => h('span', null, verTag(r[C.ver]), ' ', link.pool(r[C.id], r[C.name])) }, { label: 'TVL', n: true, f: r => fmt.usd(r[C.tvl]) },
      { label: 'LP fees 30d', n: true, f: r => fmt.usd(r[C.lp_fees_30d]) }, { label: 'APR 24h', n: true, f: r => apr(r[C.apr_24h]) }, { label: 'APR 7d', n: true, f: r => apr(r[C.apr_7d]) },
      { label: 'APR 30d', n: true, f: r => apr(r[C.apr_30d]) }, { label: 'Vol/TVL 7d', n: true, f: r => r[C.vol_tvl_7d] == null ? 'n/a' : fmt.x(r[C.vol_tvl_7d]) }], top, { height: 420 }),
    methodNote('Fee APR = LP fees of the period, per day, times 365, divided by the pool\'s average TVL in that period. It is an average over all liquidity in the pool: a narrow in-range position earns more than this, an out-of-range one earns nothing. It ignores price moves and is a past rate, not a promise.')));

  // ---- LP vs hold, lifetimes
  const lv = L.lp_vs_hold, lt = L.lifetimes;
  const pc = v => v == null ? 'n/a' : (v > 0 ? '+' : '') + fmt.pct(v, 2);
  root.append(section('LP result against holding', 'Closed positions only, so every number is final.', h('div', { class: 'grid' },
    h('div', { class: 'card' }, h('h3', null, 'Closed v3 positions against holding the same tokens'),
      lv.sample ? [h('div', { class: 'tiles', style: { marginTop: '8px' } },
        tile('Positions in the sample', fmt.int(lv.sample), `${fmt.usd(lv.deposit_usd)} deposited`),
        tile('Fees earned', pc(lv.fees_pct), 'of deposits'), tile('Price effect', pc(lv.price_effect_pct), 'vs holding', 'Value of the principal taken out minus the value of the deposited tokens at the close. Negative is the cost of providing liquidity while the price moved.'),
        tile('Net against holding', pc(lv.net_pct), `median ${pc(lv.median_net_pct)}`), tile('Beat holding', fmt.pct(lv.share_beating_hold, 1), `median life ${lv.median_days} days`)),
      table([{ label: 'Pool', f: x => link.pool(x.pool, x.name) }, { label: 'Positions', n: true, f: x => fmt.int(x.positions) }, { label: 'Deposited', n: true, f: x => fmt.usd(x.deposit) },
        { label: 'Fees', n: true, f: x => pc(x.fees_pct) }, { label: 'Price effect', n: true, f: x => pc(x.price_effect_pct) }, { label: 'Net vs hold', n: true, f: x => pc(x.net_pct) }], lv.pools, { height: 300 })]
        : h('p', { class: 'note' }, 'No closed position qualifies yet.'),
      methodNote(`Sample: v3 NFT positions opened and fully closed inside the data window, in pools where both tokens are trusted, with all tokens collected. Deposit: tokens added, valued when added. Hold: the same tokens valued at the close. Fees: collected minus principal removed. Left out: ${fmt.int(lv.skipped.not_trusted_pair)} positions in pools with an unlisted token, ${fmt.int(lv.skipped.uncollected)} not fully collected, ${fmt.int(lv.skipped.no_price)} without a price. Open positions are not in the sample, so this is not the result of all LPs.`)),
    h('div', { class: 'card' }, h('h3', null, 'How long positions stay open'),
      h('div', { class: 'latest' }, h('b', null, lt.median_hours == null ? 'n/a' : lt.median_hours >= 48 ? (lt.median_hours / 24).toFixed(1) + ' days' : lt.median_hours.toFixed(1) + ' hours'), h('span', null, `median life of ${fmt.int(lt.closed_positions)} closed positions`)),
      hbars(lt.buckets.map(b => ({ label: b.bucket, v: b.positions })), fmt.int, '--s6'),
      methodNote('Positions that were opened and fully closed inside the data. Life runs from the first add to the removal that took liquidity to zero. Positions still open are not counted, which pulls the median down.')))));

  // ---- JIT
  const j = L.jit;
  root.append(section('Just-in-time liquidity', `Liquidity added and removed by the same position inside one block, around a swap. ${j.window[0]} to ${j.window[1]}.`,
    h('div', { class: 'tiles' }, tile('Events', fmt.int(j.events)), tile('Swap volume served', fmt.usd(j.swap_usd), j.share_of_volume == null ? null : `${fmt.pct(j.share_of_volume, 3)} of v3 and v4 volume`), tile('LP addresses', fmt.int(j.lps))),
    j.examples.length ? table([{ label: 'Pool', f: x => link.pool(x.pool, x.name) }, { label: 'Swap volume between add and remove', n: true, f: x => fmt.usd(x.swap_usd) }, { label: 'Tx of the add', f: x => link.tx(x.tx) }], j.examples, { height: 260 }) : null,
    methodNote('Counted when an add and a removal of the same owner, range and position sit in one block and at least one swap of that pool lies between them in log order. This describes a pattern in the events; it does not say why it was done.')));

  // ---- v4 TVL: what the PoolManager holds, valued two ways
  const rc = K.v4_tvl_reconcile;
  if (rc && rc.top && rc.top.length) {
    const px = v => v == null ? 'none' : fmt.price(v);
    root.append(section('v4 TVL, two readings', `What the v4 PoolManager held at block ${fmt.int(rc.block)}, valued at DefiLlama prices and at the prices this dashboard uses.`,
      h('div', { class: 'tiles' },
        tile('DefiLlama v4 TVL', fmt.usd(rc.llama_tvl), rc.llama_day, 'DefiLlama\'s latest value for Uniswap v4 on Avalanche'),
        tile('PoolManager at DefiLlama prices', fmt.usd(rc.pm_at_llama), `${fmt.int(rc.tokens_priced_by_llama)} of ${fmt.int(rc.tokens_held)} tokens priced`, 'Balance of every v4 currency times DefiLlama\'s price for it'),
        tile('Position principal, own prices', fmt.usd(rc.principal), 'this dashboard\'s v4 TVL', 'Tokens inside open v4 positions, valued with prices from trusted pools'),
        tile('PoolManager at own prices', fmt.usd(rc.pm_at_own), 'principal plus fees not collected', 'The same balances at the prices this dashboard uses')),
      h('div', { class: 'card', style: { marginTop: '10px' } }, h('h3', null, 'Largest PoolManager balances'), table([
        { label: 'Token', f: x => link.addr(x.token, x.sym) },
        { label: 'Balance', n: true, f: x => fmt.num(x.amount) },
        { label: 'DefiLlama price', n: true, f: x => px(x.llama_px) },
        { label: 'Value at DefiLlama price', n: true, f: x => fmt.usd(x.llama_usd) },
        { label: 'Price in its deepest Uniswap pool', n: true, f: x => x.trusted ? px(x.own_px) : (x.own_px == null ? 'no trusted pool' : px(x.own_px)) },
        { label: 'Counted here', n: true, f: x => fmt.usd(x.own_usd) }], rc.top, { height: 360 }),
        methodNote('DefiLlama multiplies every token balance by its own price for that token. This dashboard values a token outside the trusted list only through a Uniswap pool that holds at least $10,000 of a trusted token, and in full only when that pool price and an outside price agree within 5%. A token that fails this test counts at most for the trusted value that stands against it, so a large balance of a token that hardly trades adds little here. Neither figure says what the tokens could be sold for.'))));
  }
}
