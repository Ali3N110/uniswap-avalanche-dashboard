// Methodology: sources, coverage, definitions, the checks of the last run, downloads, limits.
export async function mount(root, app) {
  const { h, fmt, link, tile, section, table } = app;
  const [val, meta] = [await app.load('validation.json'), app.meta];
  const cov = meta.coverage, fs = meta.fee_settings, pr = meta.pricing, repo = 'https://github.com/' + meta.repo;
  const ext = (href, text) => h('a', { href, target: '_blank', rel: 'noopener' }, text);
  const P = (...kids) => h('p', null, kids);
  const UL = items => h('ul', null, items.map(i => h('li', null, i)));
  const s = val.summary;

  root.append(h('div', { class: 'prose' },
    h('h2', { style: { fontSize: '18px', marginBottom: '6px' } }, 'How this dashboard is built'),
    P('An independent, open-source index of Uniswap v2, v3 and v4 on the Avalanche C-Chain. It is not affiliated with or endorsed by Uniswap Labs or the Uniswap Foundation. A Python pipeline (standard library only) runs on GitHub Actions about every 6 hours, reads the chain, checks the result and commits small JSON files that this static page loads. There is no server and no API key. Code, decisions and tests are in the ', ext(repo, 'repository'), '.'),
    P('All days are UTC. The current, unfinished day is never shown in daily figures. Nothing is interpolated: a missing value stays empty.')));

  root.append(section('Coverage', null, table([
    { label: 'Dataset', f: x => x[0] }, { label: 'From', f: x => x[1] }, { label: 'Through', f: x => x[2] }, { label: 'Rows', n: true, f: x => x[3] }, { label: 'Note', f: x => x[4] || '' },
  ], [
    ['v3 swaps and liquidity events', cov.v3_trades_and_liquidity.from, 'block ' + fmt.int(meta.last_block), `${fmt.int(cov.v3_trades_and_liquidity.swaps)} swaps, ${fmt.int(cov.v3_trades_and_liquidity.liquidity_events)} liquidity events`, `every pool of the v3 factory (${fmt.int(cov.pools.v3)} pools)`],
    ['v4 swaps and liquidity events', cov.v4_trades_and_liquidity.from, 'block ' + fmt.int(meta.last_block), `${fmt.int(cov.v4_trades_and_liquidity.swaps)} swaps, ${fmt.int(cov.v4_trades_and_liquidity.liquidity_events)} liquidity events`, `${cov.v4_trades_and_liquidity.note} (${fmt.int(cov.pools.v4)} pools)`],
    ['v2 swaps and liquidity events', cov.v2_trades_and_liquidity.from, 'block ' + fmt.int(meta.last_block), `${fmt.int(cov.v2_trades_and_liquidity.swaps)} swaps, ${fmt.int(cov.v2_trades_and_liquidity.liquidity_events)} liquidity events`, `${cov.v2_trades_and_liquidity.note} (${fmt.int(cov.pools.v2)} pairs created)`],
    ['Daily volume, fees and TVL by version', `v3 ${cov.daily_history.vol_v3 || 'n/a'}, v2 ${cov.daily_history.vol_v2 || 'n/a'}, v4 ${cov.daily_history.vol_v4 || 'n/a'}`, meta.last_complete_day, '', 'DefiLlama series, used for the long history charts on the Overview tab'],
    ['Avalanche DEX volume by venue', '', meta.last_complete_day, '', 'DefiLlama DEX overview for Avalanche'],
  ])));

  root.append(h('div', { class: 'prose sec' },
    h('h2', { style: { fontSize: '16px' } }, 'Sources'),
    UL([
      ['Avalanche C-Chain public RPC (api.avax.network). Every stored event is decoded from the transaction receipt returned by the RPC. Pool state, balances, positions and fee switches are read with eth_call.'],
      ['Routescan logs API, used only to find which transactions to fetch. Its log data is not stored: during the backfill it returned a few logs that do not exist on chain and left out a few that do, so receipts from the RPC are the record and three tests look for anything it missed (see Completeness below).'],
      ['DefiLlama: daily volume, fees and TVL of Uniswap v2, v3 and v4 on Avalanche, Avalanche DEX volume by venue, and token prices for cross-checks.'],
      ['GeckoTerminal: pool volume and TVL of the main pools, as a cross-check only.'],
    ]),
    h('h2', { style: { fontSize: '16px', marginTop: '18px' } }, 'Definitions'),
    h('h3', null, 'Which pools count'),
    P('A v3 pool counts only if the Uniswap v3 factory created it (PoolCreated event of ', link.addr(meta.contracts.v3_factory), '). Other DEXs on Avalanche use the same pool code and emit the same events; their pools are rejected, and a test proves it against Pharaoh pools. v2 pairs come from the v2 factory ', link.addr(meta.contracts.v2_factory), '. v4 pools live inside one PoolManager ', link.addr(meta.contracts.v4_pool_manager), ' and are identified by the PoolId of their Initialize event. Native AVAX in v4 is the zero address and is priced as WAVAX.'),
    h('h3', null, 'Swaps, transactions and volume'),
    P('A swap is one Swap event in one pool. A transaction can contain several swaps. Volume is counted per pool: a trade routed through two pools adds its size in both, as on most DEX dashboards. The Trades tab also shows routed volume, where each transaction is counted once by netting its token flows.'),
    h('h3', null, 'Traders and LPs'),
    P('A trader is the address that sent the transaction. An LP is the owner of a position: for a position held as an NFT, the holder of the NFT at that moment, not the position manager contract. An address is not a person. It can be a bot, a relayer, a vault or a smart account.'),
    h('h3', null, 'USD values'),
    P(`Tokens are identified by contract address, never by symbol. Stablecoins on the trusted list count as 1 USD, and every run fails if DefiLlama shows one more than 2% away from that. Other trusted tokens (AVAX, staked AVAX, BTC, ETH, EURC) get an hourly volume-weighted price from Uniswap pools against stablecoins, or through AVAX when no stablecoin pool traded. In an hour without a trade, a wrapped or staked token (sAVAX, stAVAX, WBTC.e) keeps its last ratio to the asset it tracks. A swap is valued by its trusted side at that hour's price. A token outside the list is priced only through its deepest pool against a trusted token, and only if that pool holds at least ${fmt.usd(pr.min_liquidity_usd)} of the trusted token. Such a price counts in full for balances when DefiLlama's price for the token is within ${pr.confirm_tolerance_pct}% of it (${fmt.int(pr.derived_confirmed)} of ${fmt.int(pr.derived_tokens)} tokens now). Without that confirmation the token is valued at most at the trusted-token value that stands against it in Uniswap pools, so one pool cannot add millions to TVL with a price nobody else quotes${(pr.capped || []).length ? ' (now limited: ' + pr.capped.map(c => c.sym + ' counted at ' + c.counted_pct + '%').join(', ') + ')' : ''}. Swaps in pools with no trusted token have no USD value and are left out of every USD total: ${fmt.int(pr.unpriced_swaps)} of ${fmt.int(pr.swaps)} swaps in the data.`),
    table([{ label: 'Trusted token', f: x => x[1].label }, { label: 'Kind', f: x => x[1].kind }, { label: 'Address', f: x => link.addr(x[0], x[0]) }], Object.entries(pr.trusted)),
    h('h3', null, 'TVL'),
    P('v3: token balances held by each pool contract, read on chain at the last update, and rebuilt for earlier days from every token movement. This includes fees that LPs have not collected yet, as DefiLlama does. v4: per pool, the principal of open positions at the pool price. v2: pair reserves. A pool with one priced token counts that side only and is marked. The v4 figure here can be far below DefiLlama\'s: DefiLlama multiplies every token the PoolManager holds by its own price for it, while a token outside the trusted list counts here only as far as a trusted pool backs its price. Every run reads all PoolManager balances and compares both readings; the Liquidity tab shows the result token by token.'),
    h('h3', null, 'Completeness'),
    P('Three tests look for events the index could have missed, and none of them trusts the source that found the transactions. First, the swap chain: when two consecutive swaps of a pool report the same liquidity, the amount the second one paid out must follow from the two prices and that liquidity, in whole numbers, exactly as the pool computes it. A swap missing between them would break the equation. Pairs that do not fit are checked on chain one by one. Second, position ids: the v3 and v4 position managers number positions one by one, so an id without a mint in the data is a missing transaction; it is then read from the chain and added. Third, v4 liquidity: every liquidity change since the first PoolManager block is replayed, and at every tick of every pool the gross and net liquidity must be the numbers the chain reports, which covers every position whoever owns it. A difference is repaired from the chain: the position is compared with the chain at earlier blocks until the block of the missing change is found. The Checks table below shows the counts of the last run. What these tests cannot see is a swap missing between two swaps where the liquidity changed; the table states how many pairs that leaves.'),
    h('h3', null, 'Fees and the protocol fee'),
    P(`LP fees are volume times the fee of each swap, less any protocol fee. For dynamic-fee v4 pools the fee is taken from each Swap event. Protocol-fee switches are read on chain every run, not copied from Ethereum. At block ${fmt.int(fs.read_at_block)}: v2 feeTo is ${fs.v2_protocol_fee_on ? 'set, so 1/6 of the 0.30% fee goes to the protocol' : 'not set, so LPs keep the full 0.30%'}; ${fmt.int(fs.v3_pools_with_protocol_fee)} v3 pools and ${fmt.int(fs.v4_pools_with_protocol_fee)} v4 pools have a protocol fee switched on.`),
    h('h3', null, 'Fee APR, LP against holding'),
    P('Fee APR is LP fees per day times 365 over average TVL. It is a fees-only average over all liquidity in a pool and not a return: it ignores price moves and range. The LP against holding table uses closed positions only and states its sample. Neither is a forecast or advice.'),
    h('h3', null, 'Pair types'),
    P('Long tail: either token is outside the trusted list. Stablecoin pair: both are trusted stablecoins, USD ones or EURC. BTC and ETH pair: one side is BTC.b, WBTC.e or WETH.e. AVAX pair: the remaining pairs with AVAX, WAVAX or staked AVAX. The rules are applied in that order.'),
    h('h3', null, 'Live tab'),
    P('The Live tab is read by your browser from the public RPC and is provisional. It is not used for any figure on the other tabs.')));

  // checks
  const mark = c => c.ok ? h('span', { class: 'buy' }, '\u2713 pass') : c.hard ? h('span', { class: 'sell' }, '\u2715 fail') : h('span', { style: { color: 'var(--warn)' } }, '! note');
  root.append(section(`Checks of the last run: ${s.passed} of ${s.checks} passed, ${s.warnings} notes`,
    `Run of ${fmt.dt(val.generated_at)}, data through ${val.as_of}. A failed hard check stops publication and the page keeps the last good data. Notes are soft checks outside their tolerance, shown with the reason.`,
    table([{ label: 'Area', f: c => c.group }, { label: 'Check', f: c => c.name }, { label: 'Result', f: mark },
      { label: 'Detail', f: c => h('span', { style: { whiteSpace: 'normal' } }, c.detail + (c.note ? ' ' + c.note : '') + (c.as_of ? ` (checked ${String(c.as_of).slice(0, 10)})` : '')) }], val.checks, { height: 620 })));

  // downloads
  const dl = meta.downloads || [];
  root.append(section('Download the full data', 'Every swap and liquidity event of the index as gzip CSV, one file per month, attached to a GitHub Release. The files grow with every run.',
    table([{ label: 'File', f: d => ext(d.url, d.file) }, { label: 'Table', f: d => d.table }, { label: 'Month', f: d => d.month }, { label: 'Rows', n: true, f: d => fmt.int(d.rows) },
      { label: 'Size', n: true, f: d => (d.bytes / 1048576).toFixed(1) + ' MB' }, { label: 'SHA-256', f: d => h('span', { class: 'mono', title: d.sha256 }, d.sha256.slice(0, 16) + '\u2026') }], dl, { height: 380, empty: 'No files listed yet.' }),
    h('p', { class: 'note', style: { marginTop: '6px' } }, 'Columns are described in the repository README. Amounts are the pool\'s balance change: positive means the pool received the token.')));

  root.append(h('div', { class: 'prose sec' },
    h('h2', { style: { fontSize: '16px' } }, 'Known limits'),
    UL([
      [`Trade-level data starts on ${meta.trade_data_start}. Traders and LPs who were active before that date look new in the first weeks.`],
      ['v4 fee payouts to LPs are not visible in events, so LP against holding covers v3 only, and v4 liquidity amounts are computed from the liquidity change and the pool price.'],
      ['Hooks in v4 can change swap amounts or hold funds. Volume is what the PoolManager reports; funds a hook keeps outside positions are not in pool TVL.'],
      ['v4 swaps start with the trade data; v4 liquidity changes go back to the first PoolManager block but carry no token amounts before the trade start.'],
      ['v2 history covers pairs that held at least $100 of a trusted token at the first backfill, and every pair after it. Most v2 pairs hold tokens with no reliable price.'],
      ['Routing labels are contract names published by their deployers. They are shown as written and can be wrong or generic.'],
      ['Hops through other DEXs in the same transaction are not seen, so routed volume is routed volume inside Uniswap only.'],
      ['The long history charts on the Overview tab are DefiLlama series. On some days DefiLlama\'s daily volume or fee figure for v3 is far below both this index and GeckoTerminal; the Checks table lists those days. Market share uses DefiLlama for every venue, so Uniswap\'s share carries the same gaps.'],
      ['The public RPC and Routescan limit how much can be read. A run that hits a limit waits or stops, and the page then shows the last good data with its age.'],
      ['Findings on the Overview tab are generated from the numbers and describe changes, not causes.'],
    ]),
    P('Nothing here is investment advice. Volume is not profit, and a past fee rate is not a promised return.'),
    P(ext(repo, 'Repository'), ' · ', ext(repo + '/blob/main/docs/DECISIONS.md', 'Decision log'), ' · ', ext('data/validation.json', 'validation.json'), ' · ', ext('data/health.json', 'health.json'))));
}
