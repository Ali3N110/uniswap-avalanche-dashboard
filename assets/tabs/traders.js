// Traders: daily activity, weekly cohorts, top traders, concentration, automated activity.
export async function mount(root, app) {
  const { h, fmt, link, tile, section, table, chartCard, methodNote } = app;
  const T = await app.load('traders.json');
  const c = T.concentration, a = T.automated, n = T.dates.length;
  const avg = (arr, k) => arr.slice(-k).reduce((x, y) => x + y, 0) / Math.min(k, arr.length);

  root.append(h('div', { class: 'kpis', style: { gridTemplateColumns: 'repeat(auto-fit,minmax(170px,1fr))' } },
    tile('Traders, 30 days', fmt.int(c.traders), `${c.window[0]} to ${c.window[1]}`, 'Distinct addresses that sent a transaction with a Uniswap swap'),
    tile('Daily traders, 7d average', fmt.int(avg(T.active, 7)), `last day ${fmt.int(T.active[n - 1])}`),
    tile('Top 1 share of volume', fmt.pct(c.top1, 1), 'one address'), tile('Top 10 share', fmt.pct(c.top10, 1), '10 addresses'), tile('Top 100 share', fmt.pct(c.top100, 1), '100 addresses'),
    tile('Likely automated', fmt.pct(a.share_of_volume, 1), `of volume, ${fmt.int(a.addresses)} addresses`, 'Addresses that match at least one of the published rules below')));

  root.append(section('Daily traders', 'A trader is the address that sent the transaction. One person can use many addresses, and one address can be a bot, a relayer or a smart account acting for many people.',
    h('div', { class: 'grid' },
      chartCard({ title: 'Active traders', sub: 'addresses per day', unit: 'count', kind: 'bar', stacked: true, wide: true, x: T.dates,
        series: [{ label: 'Returning', data: T.returning, color: '--s2' }, { label: 'New', data: T.new, color: '--s3' }], total: { label: 'Active traders', data: T.active }, splitLabel: 'New and returning', split: true,
        ranges: [7, 30, 90, 0], range: 0, note: 'New: the first swap of the address in this dataset happened that day. ' + T.cohort_note }))));

  // cohorts
  const maxW = Math.max(0, ...T.cohorts.map(x => x.retention.length));
  const cell = v => h('td', { title: v == null ? '' : fmt.pct(v, 1), style: v == null ? null : { background: `color-mix(in srgb, var(--s2) ${Math.round(Math.min(100, v * 2.2))}%, var(--panel2))` } }, v == null ? '' : v.toFixed(v >= 10 ? 0 : 1));
  const tb = h('table', { class: 'tbl cohort' },
    h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'First week'), h('th', { scope: 'col', class: 'n' }, 'New traders'), Array.from({ length: maxW }, (_, i) => h('th', { scope: 'col', style: { textAlign: 'center' } }, 'W+' + (i + 1))))),
    h('tbody', null, T.cohorts.map(x => h('tr', null, h('td', { style: { textAlign: 'left' } }, x.week), h('td', { class: 'n', style: { textAlign: 'right' } }, fmt.int(x.size)),
      Array.from({ length: maxW }, (_, i) => cell(x.retention[i]))))));
  root.append(section('Weekly cohorts', 'Of the addresses that first traded in a week, the percent that traded again in each later week.',
    h('div', { class: 'card' }, h('div', { class: 'scroll' }, tb),
      methodNote('Weeks run Monday to Sunday, UTC, and only complete weeks are shown. W+1 is the week after the first one. ' + T.cohort_note))));

  // top traders
  const ruleTag = r => h('span', { class: 'tag', title: (a.rules.find(x => x.id === r) || {}).text }, r);
  root.append(section('Top traders by volume', `${c.window[0]} to ${c.window[1]}. Total priced volume ${fmt.usd(c.usd)}.`,
    table([
      { label: '#', n: true, f: x => x.i }, { label: 'Address', f: x => link.addr(x.trader) }, { label: 'Volume', n: true, f: x => fmt.usd(x.usd) }, { label: 'Share', n: true, f: x => fmt.pct(x.share, 2) },
      { label: 'Swaps', n: true, f: x => fmt.int(x.swaps) }, { label: 'Transactions', n: true, f: x => fmt.int(x.txs) }, { label: 'Pools', n: true, f: x => fmt.int(x.pools) }, { label: 'Active days', n: true, f: x => fmt.int(x.days) },
      { label: 'Rules matched', f: x => x.rules.length ? h('span', null, x.rules.map(r => [ruleTag(r), ' '])) : '' },
    ], T.top.map((x, i) => ({ ...x, i: i + 1 })), { height: 520 }),
    methodNote('Volume is per pool, so an address that routes one trade through two pools is credited twice. High volume is not profit. Addresses are shortened here and link to the explorer.')));

  root.append(section('Likely automated activity', 'Addresses whose pattern over the 30 days matches at least one simple, published rule.',
    h('div', { class: 'tiles' },
      tile('Addresses', fmt.int(a.addresses), `${fmt.pct(a.share_of_addresses, 2)} of traders`), tile('Share of swaps', fmt.pct(a.share_of_swaps, 1), `${fmt.num(a.swaps)} swaps`),
      tile('Share of volume', fmt.pct(a.share_of_volume, 1), fmt.usd(a.usd))),
    table([{ label: 'Rule', f: x => x.id }, { label: 'An address matches when it has', f: x => x.text }, { label: 'Addresses', n: true, f: x => fmt.int(a.by_rule[x.id]) }], a.rules),
    methodNote('These rules describe frequency and timing only. They flag arbitrage bots, market makers, routers and aggregator contracts alike, and they say nothing about intent. This dashboard does not label any address as wash trading.')));
}
