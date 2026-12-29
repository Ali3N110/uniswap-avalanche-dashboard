# Decision log

Choices made while building this dashboard where the brief left room. The rule for each one: take the most
accurate option that the free data sources allow, say what it costs, and never fill a gap with a guess.

## Data sources and what counts as the record

1. **Receipts are the record, Routescan only finds transactions.** Every stored swap and liquidity event is
   decoded from `eth_getTransactionReceipt` on the public C-Chain RPC. Routescan's logs API is used to learn
   which transactions to fetch. Reason: during the backfill Routescan listed logs that are not in the
   receipts and missed a v2 `PairCreated` log. `state/backfill_report.json` and every run in `meta.json`
   count both kinds of difference.
2. **Registry first, by factory.** A v3 pool exists for this project only if the Uniswap v3 factory emitted
   its `PoolCreated` event. Pharaoh and other DEXs run the same pool code and emit the same `Swap` topic;
   their logs are dropped by construction. `tests/test_pipeline.py` proves it with two Pharaoh pools, and
   `scripts/verify_receipts.py` asks the factory on chain (`getPool`, `getPair`) for every sampled pool.
   The v2 pair list was checked against `allPairsLength()`.
3. **No Dune, Flipside, The Graph or any key.** Only keyless endpoints: C-Chain RPC, Routescan, DefiLlama,
   GeckoTerminal.

## Depth

4. **Trade-level data starts on 2026-09-01 (block 94,159,928).** That is 117 days at the first backfill,
   more than the 90 days asked for, and it is a clean month boundary. It grows forward with every run.
5. **v4: liquidity changes from the first PoolManager block, swaps from the trade start.** Scanning the
   PoolManager's whole history by address at Routescan would take many hours; scanning by event topic is
   fast. `Initialize` and `ModifyLiquidity` are fetched for the full history, so every v4 position can be
   replayed. Swaps, `Donate` and `ProtocolFeeUpdated` start at the trade start block like v3 and v2.
   v4 liquidity rows before the trade start carry no token amounts, because the pool price at those logs is
   not tracked.
6. **v4 pool price at the start of the window is the price after the pool's last earlier swap.** For every v4
   pool created before the trade start block that held liquidity then or changes it later, the last `Swap`
   log before that block is found at Routescan and decoded from its RPC receipt; a pool that never traded
   before uses its `Initialize` price. Liquidity changes and position values use that price until the pool's
   first swap inside the window. Reading `StateView.getSlot0` at the old block gives the same number but
   takes hours on the public RPC; the pools that were read that way are compared in
   `state/v4_seed_check.json`. A pool created inside the window starts from its `Initialize` price.
7. **v2: pairs holding at least $100 of a trusted token at the first backfill; every pair afterwards.**
   12,270 pairs exist and 12,226 of them hold dust on both sides, so "has reserves" does not narrow anything,
   and one Routescan scan per pair would take hours. For the backfill window only pairs that held a trusted
   token worth $100 or more when it ran are indexed (`state/v2_scope.json`); pairs without a trusted token
   cannot be valued in any case. From the backfill head on, topic scans cover every pair. v2 volume on
   Avalanche is tiny (about $135 in 30 days at DefiLlama on 2026-12-27), so v2 gets one compact view.
8. **History charts use DefiLlama, KPIs use the own index.** The long daily series per version (since
   2023-07-12 for v3) come from DefiLlama and are labelled as such. Every KPI tile, table and finding with a
   trade-level definition comes from the own index and is cross-checked against DefiLlama in
   `validation.json`.
9. **Site data is small, full data is in a GitHub Release.** The page loads summaries and recent rows. Every
   swap and liquidity event sits in monthly gzip CSV files attached to the `data` release, with SHA-256
   hashes in `meta.json`. The repository itself holds no event files.

## Definitions

10. **Amounts are the pool's balance change.** Positive means the pool received the token. v3 and v2 report
    it that way; v4 reports the swapper's side and is negated.
11. **Volume is per pool.** A trade through two pools counts in both. The Trades tab adds a routed view where
    token flows are netted per transaction; it only sees hops inside Uniswap.
12. **Trader = transaction sender.** Not the `sender` or `recipient` of the event, which is usually a router.
13. **LP = owner of the position.** For a position NFT (v3 NonfungiblePositionManager, v4 PositionManager)
    it is the holder of the NFT at that log, from the NFT's `Transfer` events; for an NFT minted before the
    data starts, the holder now; for a burned NFT, the transaction sender. Direct positions belong to the
    contract that holds them.
14. **Open positions are read from the chain, not inferred.** v3: `positions(tokenId)` for every NFT (full
    scan weekly, touched ids every run) plus `pool.positions(key)` for positions held directly by contracts
    seen in events. A direct position opened before the trade window has no event in the data, so for every
    pool whose in-range liquidity the known positions do not explain, `backfill.py direct` lists the pool's
    earlier `Mint` logs at Routescan to find candidate keys; the liquidity of each key is then read from the
    pool itself. v4: replay of every `ModifyLiquidity`. For each main pool the known in-range liquidity is
    compared with the pool's own `liquidity()`; that coverage is shown on the page.
15. **Pricing.** Tokens are identified by address. Stablecoins on the trusted list count as 1 USD and fail
    the build when DefiLlama shows more than 2% off. Other trusted tokens get an hourly volume-weighted price
    from Uniswap pools against stablecoins, or through AVAX. In an hour without a trade a wrapped or staked
    token (sAVAX, stAVAX, WBTC.e) keeps its last ratio to the asset it tracks; a frozen USD price was 32% and
    48% off DefiLlama for sAVAX and WBTC.e in the first trial. A swap is valued by its trusted side. A token
    outside the list is priced only through its deepest pool against a trusted token, with at least $10,000
    of that token in the pool. Pools with no trusted token are left out of USD totals and counted as unpriced.
    **A derived price needs a second opinion before it counts in full for balances.** In the first trial one
    pool (USDC/WH2C 1%, 47,565 USDC against 2.6M WH2C, no trade in 30 days, no price at DefiLlama) added
    $1.9M to v3 TVL at its own price. Rule: a derived price counts in full when DefiLlama's price for the
    token is within 5% of it. Otherwise the token is valued at most at the trusted-token value that stands
    against it in Uniswap pools, per day and now. DefiLlama only confirms; the price itself stays the pool
    price. If DefiLlama is down, every derived token falls under the cap for that run. The tokens under the
    cap are listed in `meta.json` (`pricing.capped`) and on the Methodology tab.
16. **Price before a pool's first swap in the window.** A reference pool has no observed price before its
    first swap inside the window; the first observed price is used for those days. This only affects the
    daily TVL of long-tail pools in the first days of the window.
17. **USAT is a trusted stablecoin.** `0x9a5926fd88f747c357738b1e82afb46ab80f0a6b`, 6 decimals, checked on
    chain and at DefiLlama ($0.9988 on 2026-12-27). It is one side of the largest v3 pool by volume.
18. **stAVAX.** `0xa25eaf2906fa1a3a13edac9b9657108af7b703e3` reports the symbol stAVAX on chain and is
    labelled that way.
19. **Pair types, in this order:** long tail (a token outside the trusted list), stablecoin pair (USD
    stablecoins and EURC only), BTC and ETH pair, AVAX pair.
20. **TVL.** v3: `balanceOf(pool)` for both tokens at the snapshot block, earlier days by subtracting every
    later token movement. This includes uncollected fees, as DefiLlama does. v4 per pool: principal of open
    positions; the PoolManager's balances of trusted tokens are a second figure checked against DefiLlama.
    The headline TVL is v3 plus v4; v2 is shown apart.
21. **Protocol fee.** Read on chain every run: v2 `feeTo`, v3 `slot0.feeProtocol` per pool, v4
    `getSlot0.protocolFee` per pool. Nothing is assumed from Ethereum.
22. **v4 LP fee payouts are not observable** in events, so LP against holding covers v3 only.
23. **Survival of a new pool:** at day N it holds at least $1,000 and had a swap in the 7 days before.
24. **Likely automated:** 1,000 or more swaps in 30 days, or 200 or more on one UTC day, or 20 or more
    same-block round trips in one pool. Frequency and timing only; no address is labelled as wash trading.
25. **Routing labels.** Uniswap's own routers are labelled from the official deployment list. Any other
    contract gets the name its deployer verified at Routescan, sanitised and marked as such, or no label.
26. **Findings.** Generated from the numbers, each states a change and a date and never a cause. The Overview
    shows the first four.

## Consistency of a run

27. **Snapshot at the latest block, then sync to it.** Calls pinned to an old block are very slow on the
    public RPC. Each run reads pool state at "latest" (every batch bracketed by `eth_blockNumber`), waits
    until the head is 40 blocks past the snapshot block and syncs the store to exactly that block.
28. **Incremental runs overlap by 600 blocks** and replace rows by (block, log index), so a rerun never
    duplicates data.
29. **A failed run publishes nothing.** Every upload, the state commit and the page deployment come after
    the last check. When a check fails, the release, the repository and the page keep the last good data, and
    the page marks it as stale once it is more than 9 hours old.
29a. **Page data is deployed, not committed.** The JSON files change on every run; committing them four times
    a day would grow the repository by megabytes a day. The Action deploys them with the page through GitHub
    Pages and keeps the last good copy as `site-data.tar.gz` in the `data` release, which a code-only
    deployment reuses. The repository holds code and `state/` only.

## Rate limits

30. **A long lockout is waited out, not worked around.** During the first backfill api.avax.network answered
    HTTP 429 with `Retry-After` of about 3,200 seconds after two heavy jobs ran at the same time. The pipeline
    now sleeps for the full `Retry-After` (up to `MAX_RETRY_AFTER`, default 4,000 s) and gives up above it.
    Only one RPC-heavy job runs at a time. A second lockout followed a burst of 8 batch requests a second
    after three hours at 4.5 a second, and a request sent during the lockout started the hour again. The
    default pace is now 4 batch requests a second (`RPC_INTERVAL=0.25`), and the verify scripts wait out a
    `Retry-After` the same way.
31. **Every stored receipt comes from api.avax.network.** During the lockout two other keyless public nodes
    were tried for the receipt download (ZAN and 1RPC). Both ran into their own free quotas within minutes
    and were dropped; no receipt from them is in the store. The backfill kept to one node and waited. Each
    receipt is still checked on its own: the returned hash must equal the requested one, and every log
    Routescan lists is compared with the receipt by transaction, log index, emitter, topics and data
    (`state/backfill_report.json`).
32. **Requests carry a generic client name**, with no project or account name in the User-Agent.

## Checks before publishing

33. **Second decode.** `scripts/verify_receipts.py` draws random swaps and liquidity events, downloads their
    receipts again and decodes them with separate code (own HTTP client, byte-level decoder, event topics
    written as literals). The pipeline's Keccak output matches those literals for every topic.
34. **Completeness.** `scripts/verify_completeness.py` compares the store with `eth_getLogs` on random
    100-block ranges, log by log, and reports how Routescan differs on the same ranges.
35. **Headline recompute.** `scripts/verify_headlines.py` recomputes every KPI and finding from the raw CSV
    files with DefiLlama hourly prices instead of pool prices.
36. **Live feed.** The page's feed engine (`assets/live-core.js`) runs in Node for 15 minutes
    (`scripts/verify_live.mjs`) and is compared with a separate pass over the same blocks
    (`scripts/verify_live.py`).
37. **Tolerances** are written in `scripts/uni/validate.py` next to each check, with the reason. Soft checks
    (GeckoTerminal, v4 against DefiLlama, single-day differences) are published as notes, not hidden.
37a. **DefiLlama is compared day by day, and a disputed day needs a third source.** Over 2026-11-27 to
    2026-12-26 the own v3 index and DefiLlama agree within 0.2% on the typical day, but on 8 of the 30 days
    DefiLlama's daily volume is 8% to 73% lower, and on 6 days its fee figure is lower although its volume
    for the same day matches. On every one of those days GeckoTerminal's daily candles for the largest v3
    pools match the own index within 1%. So the hard checks are: median daily difference at most 2%, at
    least 20 of 30 days within 5%, the sum over the agreeing days within 1.5%, and every disputed day
    within 3% of GeckoTerminal on pools that hold at least 90% of that day's volume. The plain 30-day sum
    against DefiLlama stays in the table as a note (it was +6.1% for volume). A day that could not be
    settled because GeckoTerminal did not answer is a note; a day where GeckoTerminal disagrees fails the
    run. Settled days are remembered in `state/settled_days.json`.
37b. **v4 TVL: both readings are published.** DefiLlama's v4 figure is the PoolManager's balance of every
    token times DefiLlama's price. On 2026-12-27 that was $7.78M, of which $7.26M was one token (mevUSDC,
    `0x4dc1ce9b9f9ef00c144bfad305f16c62293dc0e8`): 371.9M units at DefiLlama's $0.0195, sitting in v4 pools
    that traded $74 since 2026-09-01 at prices around a hundred thousand times lower. The own figure (position
    principal at prices from trusted pools) was $0.48M. The build reads the PoolManager balance of every v4
    currency, checks that the balances at DefiLlama prices reproduce DefiLlama's figure and that position
    principal matches the balances at own prices, and shows the largest balances on the Liquidity tab. The
    figures and the token are read again on every run; none is written into the page.
37c. **Three completeness tests that do not trust the discovery source.** Routescan left out one whole
    transaction of the early v4 history (the mint of position 6595, block 80,240,818, found because the
    position's removal had no matching add). Since then: (1) `scripts/verify_continuity.py` checks every
    pair of consecutive swaps with unchanged liquidity against the pool's own formula and settles the rest
    on chain; a pair the chain contradicts is repaired by reading the pool's Swap logs between the two swaps
    with `eth_getLogs` and merging the transactions the store lacks, and the run fails only if the pair is
    still broken afterwards; (2) position ids must be consecutive, and a missing mint is located with
    `PositionManager.nextTokenId()` at earlier blocks and added from its receipt
    (`sync.repair_missing_mints`); (3) replayed v4 liquidity must equal the chain at every tick of every pool (`StateView.getTickLiquidity`,
    gross and net; `scripts/uni/v4check.py`), which covers positions of any owner, and the ranges that hold
    the current price must add up to `StateView.getLiquidity`.
    A v4 position whose stored changes go below zero is missing an addition; it is located by comparing
    `StateView.getPositionLiquidity` at earlier blocks with the stored history and bisecting to the block
    (`sync.repair_negative_v4_positions`). Not covered: a swap missing between two swaps where the
    liquidity changed.
37d. **A large single transaction is flagged, not removed.** On 2026-12-20 one transaction made six swaps
    worth $393,835 in PAIR/USDC 1% (three in, three out) and paid $3,938 in swap fees, 6% of all v3 fees of
    the 30 days. It is a real swap on a factory pool, so it counts. The check table names the largest
    transaction of each run so a reader can judge the fee figures of that pool and tier.
37e. **Routescan allows a limited number of calls a day without a key.** The first backfill used it up; the
    calls then return HTTP 429 until the next day. A run that meets this stops before publishing. A normal
    run needs a few dozen calls.
## Presentation

37f. **Hourly ticks, a refresh about every 6 hours.** GitHub started only two of the first scheduled runs, 15 hours
    apart. The workflow now ticks every hour and `scripts/should_refresh.py` skips a tick while the published
    data is under 5 hours old, while another run is active, or for 3 hours after a failed run.
37g. **A timer starts the next refresh.** The hourly schedule was not enough either: its first run came 9 hours
    after the change. Each refresh now ends by starting `refresh-timer.yml`, which waits 300 minutes on the wait
    timer of the `refresh-timer` environment and then starts the next refresh. The hourly schedule stays as the
    backup in case the chain breaks. No key or outside service is involved.
38. **Independent project.** No Uniswap logo, no copy of the Uniswap interface. The mark is two arrows on an
    Avalanche-red tile. The footer and the Methodology tab state that the project is not affiliated.
39. **Untrusted text.** Token symbols, contract names and API strings are cut to printable ASCII in the
    pipeline, without the characters that carry meaning in HTML or spreadsheets, and reach the page through
    `textContent` only. CSV exports prefix any text cell that a spreadsheet would read as a formula.
40. **Live tab is provisional** and labelled so. It never feeds a figure on another tab.
