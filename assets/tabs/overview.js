// Overview: findings, KPI tiles, history by version, market share, pair categories.
export async function mount(root, app, r) {
  const { h, fmt, seg, tile, section, chartCard } = app;
  const [k, ov] = await Promise.all([app.load('kpis.json'), app.load('overview.json')]);
  const { own, llama, market } = ov;

  root.append(h('ul', { class: 'findings', 'aria-label': 'What the data shows' }, k.findings.slice(0, 6).map(f => h('li', null, f.text))));

  // ---- KPI tiles
  let period = ['24H', '7D', '30D'].includes(r.q.get('p')) ? r.q.get('p') : '24H';
  const tiles = h('div', { class: 'kpis' });
  const range = h('span', { class: 'note' });
  const chgEl = (c, word) => c == null ? h('span', null, 'no earlier period') :
    h('span', { class: 'chg ' + (c > 0.05 ? 'up' : c < -0.05 ? 'down' : '') }, `${c > 0.05 ? '\u25B2' : c < -0.05 ? '\u25BC' : '='} ${fmt.chg(c)} ${word}`);
  function drawTiles() {
    const p = k.kpis[period], word = 'vs prev ' + period.toLowerCase();
    range.textContent = (p.window[0] === p.window[1] ? p.window[0] : `${p.window[0]} to ${p.window[1]}`) + ' (UTC, complete days)';
    tiles.replaceChildren(
      tile('Volume', fmt.usd(p.volume.v), chgEl(p.volume.chg, word), fmt.usdFull(p.volume.v)),
      tile('TVL', fmt.usd(p.tvl.v), chgEl(p.tvl.chg, `in ${period.toLowerCase()}`), 'v3 pool balances plus v4 position principal at the end of ' + k.as_of),
      tile('LP fees', fmt.usd(p.lp_fees.v), chgEl(p.lp_fees.chg, word), 'Swap fees that went to liquidity providers'),
      tile('Swaps', fmt.num(p.swaps.v), chgEl(p.swaps.chg, word), fmt.int(p.swaps.v) + ' swap events'),
      tile('Traders', fmt.num(p.traders.v), chgEl(p.traders.chg, word), 'Distinct transaction senders. An address is not a person.'),
      tile('Active pools', fmt.int(p.active_pools.v), chgEl(p.active_pools.chg, word), 'Pools with at least one swap'),
      tile('Volume / TVL', p.vol_tvl.v == null ? 'n/a' : fmt.x(p.vol_tvl.v), p.fee_apr.v == null ? null : h('span', null, `fee APR ${fmt.pct(p.fee_apr.v)}`),
        'Average daily volume divided by average TVL. Fee APR is LP fees per day times 365 over average TVL, fees only.'),
    );
  }
  drawTiles();
  root.append(h('section', { class: 'sec', style: { marginTop: '0' } },
    h('div', { class: 'sec-h' }, h('h2', null, 'Key figures'),
      h('div', { class: 'tools' }, range, seg([['24H', '24H'], ['7D', '7D'], ['30D', '30D']], period, v => { period = v; app.setQ({ p: v === '24H' ? null : v }); drawTiles(); }, 'Period'))),
    tiles,
    h('p', { class: 'note', style: { marginTop: '6px' } }, `Own index of on-chain events through ${k.as_of}. 24H means the last complete UTC day. v2 holds ${fmt.usd(k.tvl_v2)} and is shown on the Pools tab.`)));

  // ---- history by version (DefiLlama, full length)
  const V = [['v2', 'v2', '--s3'], ['v3', 'v3', '--s2'], ['v4', 'v4', '--s4']];
  const byVer = name => V.map(([key, label, color]) => ({ label, color, data: llama[`${name}_${key}`] }));
  const src = 'Source: DefiLlama daily series for Uniswap v2, v3 and v4 on Avalanche. The Methodology tab shows how closely this dashboard\'s own index matches it over the last 30 days.';
  const rc = k.v4_tvl_reconcile, top = rc && rc.top && rc.top[0];
  // the long series are DefiLlama's; where its latest value is far from this dashboard's own figure, say so on the card
  const lastOf = (xs, ds, d) => { const i = ds.indexOf(d); return i < 0 ? null : xs[i]; };
  const D = k.as_of, ownVol = lastOf(own.vol, own.dates, D), llVol = lastOf(llama.vol, llama.dates, D);
  const volFlag = ownVol && llVol && Math.abs(ownVol / llVol - 1) > 0.05
    ? `DefiLlama has ${fmt.usd(llVol)} for ${D}. This dashboard's own index has ${fmt.usd(ownVol)} for that day; the Methodology tab lists the days where the two differ and how each was settled.` : null;
  const ownFees = lastOf(own.fees, own.dates, D), llFees = lastOf(llama.fees, llama.dates, D);
  const feeFlag = ownFees && llFees && Math.abs(ownFees / llFees - 1) > 0.05
    ? `DefiLlama has ${fmt.usd(llFees)} for ${D}. This dashboard's own index has ${fmt.usd(ownFees)} for that day; see the Methodology tab.` : null;
  const big = top && !top.trusted && rc.pm_at_llama && top.llama_usd / rc.pm_at_llama >= 0.5;
  const tvlFlag = big ? `DefiLlama's v4 figure includes ${fmt.usd(top.llama_usd)} of one token (${top.sym}) that this dashboard does not count. Own TVL for all versions: ${fmt.usd(k.kpis['24H'].tvl.v)}. Details on the Liquidity tab.` : null;
  const tvlNote = top && !top.trusted && rc.pm_at_llama && top.llama_usd / rc.pm_at_llama >= 0.5
    ? ` The v4 line follows DefiLlama, which counts every token the PoolManager holds at DefiLlama's price: ${fmt.usd(top.llama_usd)} of it is one token (${top.sym}). This dashboard's own v4 figure, from position principal at prices taken from trusted pools, is ${fmt.usd(rc.principal)}. The Liquidity tab shows the comparison.`
    : '';
  root.append(section('History by version', `Daily history since each version launched on Avalanche (v3 ${llama.starts.vol_v3 || 'n/a'}, v2 ${llama.starts.vol_v2 || 'n/a'}, v4 ${llama.starts.vol_v4 || 'n/a'}).`,
    h('div', { class: 'grid' },
      chartCard({ title: 'Volume', sub: 'USD per day, DefiLlama series', flag: volFlag, unit: 'usd', kind: 'bar', stacked: true, x: llama.dates, series: byVer('vol'), total: { label: 'All versions', data: llama.vol }, range: 90,
        ranges: [30, 90, 365, 0], note: 'Swap volume per UTC day, each swap counted once in the pool where it happened. On some days DefiLlama\'s figure is lower than this dashboard\'s own index; the Methodology tab lists those days and how they were settled. ' + src }),
      chartCard({ title: 'TVL', sub: 'USD, end of day, DefiLlama series', flag: tvlFlag, unit: 'usd', kind: 'area', stacked: true, x: llama.dates, series: byVer('tvl'), total: { label: 'All versions', data: llama.tvl }, range: 365,
        ranges: [30, 90, 365, 0], note: 'Value of tokens held by the pools at the end of each UTC day, including fees not yet collected. ' + src + tvlNote }),
      chartCard({ title: 'Swap fees', sub: 'USD per day, DefiLlama series', flag: feeFlag, unit: 'usd', kind: 'bar', stacked: true, x: llama.dates, series: byVer('fees'), total: { label: 'All versions', data: llama.fees }, range: 90,
        ranges: [30, 90, 365, 0], note: 'Fees paid by traders. On Avalanche the protocol-fee switches are read on chain every run; the Methodology tab shows their state. ' + src }),
      chartCard({ title: 'Swaps and traders', sub: 'count per day, own index', unit: 'count', kind: 'line', x: own.dates,
        series: [{ label: 'Swaps', data: own.swaps, color: '--s2' }, { label: 'Traders', data: own.traders, color: '--s3' }], range: 0, ranges: [7, 30, 90, 0],
        note: 'Swap events and distinct transaction senders per UTC day in this dashboard\'s own index, which starts on ' + own.dates[0] + '. One transaction can hold several swaps, and one person can use many addresses.' }),
    )));

  // ---- market share
  const G = [['uniswap', 'Uniswap', '--s1'], ['pharaoh', 'Pharaoh', '--s2'], ['blackhole', 'Blackhole', '--s4'], ['lfj', 'LFJ', '--s3'], ['other', 'Others', '--s9']];
  root.append(section('Share of Avalanche DEX volume', 'Uniswap (all versions) against the other venues DefiLlama tracks on Avalanche.',
    h('div', { class: 'grid' },
      chartCard({ title: 'Share of DEX volume', sub: 'percent, trailing 7 days', unit: 'pct', kind: 'line', x: market.dates,
        series: G.map(([key, label, color]) => ({ label, color, data: market['share7_' + key] })), range: 90, ranges: [30, 90, 365, 0],
        note: 'Each venue\'s volume over the last 7 days divided by all Avalanche DEX volume in those 7 days. Venue groups: Pharaoh, Blackhole and LFJ include all of their pool types. Source: DefiLlama DEX overview for Avalanche.' }),
      chartCard({ title: 'DEX volume by venue', sub: 'USD per day', unit: 'usd', kind: 'bar', stacked: true, x: market.dates,
        series: G.map(([key, label, color]) => ({ label, color, data: market['vol_' + key] })), total: { label: 'All Avalanche DEXs', data: market.vol_total }, splitLabel: 'By venue', split: true,
        range: 90, ranges: [30, 90, 365, 0], note: 'Daily DEX volume on Avalanche as reported by DefiLlama, grouped by venue.' }),
    )));

  // ---- categories (own index)
  const CATS = [['stable', 'Stablecoin pairs', '--s5'], ['avax', 'AVAX pairs', '--s1'], ['btceth', 'BTC and ETH pairs', '--s3'], ['longtail', 'Long tail', '--s9']];
  root.append(section('Volume by pair type', 'Own index. A pair is long tail when either token is outside the trusted list on the Methodology tab.',
    h('div', { class: 'grid' },
      chartCard({ title: 'Volume by pair type', sub: 'USD per day, own index', unit: 'usd', kind: 'bar', stacked: true, wide: true, x: own.dates,
        series: CATS.map(([key, label, color]) => ({ label, color, data: own['cat_' + key] })), total: { label: 'All pairs', data: own.vol }, splitLabel: 'By pair type', split: true, range: 0,
        ranges: [7, 30, 90, 0], note: 'Pools are grouped by token address, never by symbol. Stablecoin pairs: both tokens are trusted stablecoins (USD stablecoins and EURC). BTC and ETH pairs: one side is BTC.b, WBTC.e or WETH.e. AVAX pairs: one side is AVAX, WAVAX or a staked AVAX token and the other a trusted token. Swaps in pools with no trusted token have no USD value and are left out.' }),
    )));
}
