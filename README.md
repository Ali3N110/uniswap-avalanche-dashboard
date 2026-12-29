# Uniswap on Avalanche: Trades, Liquidity and LPs

Live: https://ali3n110.github.io/uniswap-avalanche-dashboard/

An independent, open dashboard of Uniswap v2, v3 and v4 on the Avalanche C-Chain. It is built from on-chain
events, refreshed about every 6 hours by a GitHub Action, and every headline figure is checked against a second
source before it is published. It is not affiliated with Uniswap Labs or the Uniswap Foundation.

## Questions it answers

- Who trades on Uniswap on Avalanche: daily traders, cohorts, concentration, automated activity.
- Where the liquidity is: every pool, TVL, liquidity by price range, flows in and out.
- Whether LPs earn enough: LP fees, fee APR, in-range share, closed positions against holding.
- Whether Uniswap gains or loses ground: share of Avalanche DEX volume against Pharaoh, Blackhole, LFJ and others.

## Tabs

| Tab | What is in it |
|---|---|
| Overview | status line, findings, KPI tiles (24H, 7D, 30D), history by version, market share, pair types |
| Live | swaps, adds and removals as they land, read by the browser from the public RPC (provisional) |
| Trades | recent and largest trades, size distribution, hourly heatmap, tokens, price impact, routing |
| Pools | full sortable table, a page per main pool, fee tiers, new pools and survival, v4 hooks, v2 |
| Liquidity and LPs | flows, open positions, range, concentration, fee APR, LP against holding, just-in-time liquidity |
| Traders | daily active, new and returning, weekly cohorts, top traders, published rules for automated activity |
| Methodology | sources, coverage, definitions, the checks of the last run, downloads, limits |

## How it works

```
Routescan logs API  --->  which transactions touched Uniswap
C-Chain RPC         --->  receipt of each transaction  --->  decode  --->  monthly CSV files (GitHub Release "data")
C-Chain RPC         --->  pool state, balances, positions, fee switches (eth_call)
DefiLlama, GeckoTerminal ->  history charts and cross-checks
                                   |
                            scripts/build_data.py  --->  checks  --->  data/*.json  --->  static page
```

- `scripts/uni/` is the pipeline: Python standard library only, no keys, no server.
- `scripts/backfill.py` built the first dataset in resumable parts. `scripts/build_data.py` is the incremental run.
- The store (every swap and liquidity event) lives in the `data` release as `swaps-YYYY-MM.csv.gz` and
  `liquidity-YYYY-MM.csv.gz`. The Action downloads it, adds the new blocks, and uploads the files that changed.
- `data/` (the small JSON files the page loads) is built by the Action and deployed with the page. It is not
  committed, so the repository stays small; the last good copy is the `site-data.tar.gz` asset of the `data`
  release. `state/` holds registries and the checkpoint and is committed.
- The page is plain HTML, CSS and ES modules with uPlot. Text from tokens and APIs is written with
  `textContent` only.

## Accuracy

Each run writes [validation.json](https://ali3n110.github.io/uniswap-avalanche-dashboard/data/validation.json)
(every check with value, reference, difference and tolerance) and
[health.json](https://ali3n110.github.io/uniswap-avalanche-dashboard/data/health.json). A failed hard check stops
publication: the release, the repository and the page keep the last good data.

| Check | Script |
|---|---|
| Duplicates, gaps, wrong-factory pools, decimals, negative liquidity, totals that must add up, 10x moves, freshness | `scripts/uni/validate.py` |
| v3 volume and fees against DefiLlama day by day; a day where the two differ by more than 5% must match GeckoTerminal | `scripts/uni/validate.py` |
| v3 TVL against DefiLlama; v4 PoolManager balances at DefiLlama prices against DefiLlama, and against position principal at own prices | `scripts/uni/validate.py` |
| Main pools against GeckoTerminal; trusted token prices against DefiLlama; stablecoin pegs | `scripts/uni/validate.py` |
| Swap chain: consecutive swaps of a pool with unchanged liquidity must fit the pool's own formula, the rest is settled on chain | `scripts/verify_continuity.py` |
| Position ids are consecutive, v4 positions never go below zero, replayed v4 ranges equal the liquidity on chain; a gap is repaired from the chain | `scripts/uni/sync.py`, `scripts/uni/validate.py` |
| Random swaps and liquidity events decoded a second time from raw receipts with separate code | `scripts/verify_receipts.py` |
| Store against `eth_getLogs` on random block ranges, and Routescan against the RPC | `scripts/verify_completeness.py` |
| Every KPI and finding recomputed from the raw files with DefiLlama prices | `scripts/verify_headlines.py` |
| The page's live feed engine against a separate pass over the same blocks | `scripts/verify_live.mjs`, `scripts/verify_live.py` |
| Every tab mounts and every chart draws in a headless browser | `scripts/check_render.py` |
| Configured addresses on chain: code, and each periphery contract points at the configured factory or PoolManager | `scripts/check_contracts.py` |
| Unit tests: Keccak, decoders, factory rule against Pharaoh pools, tick math, store merge, owner resolution | `tests/` |

The reasons behind the choices are in [docs/DECISIONS.md](docs/DECISIONS.md).

## Data files

Download links with row counts and SHA-256 hashes are on the Methodology tab and in `data/meta.json` of the page.

`swaps-YYYY-MM.csv.gz`

| Column | Meaning |
|---|---|
| block, ts, tx, li | block number, block time (unix, UTC), transaction hash, log index |
| ver, pool | 2, 3 or 4; pool address (v2, v3) or PoolId (v4) |
| a0, a1 | change of the pool's balance in token0 and token1, raw units. Positive: the pool received the token |
| sqrtp, tick, liq | pool price (sqrtPriceX96), tick and active liquidity after the swap (v3, v4) |
| fee | swap fee in hundredths of a basis point. For v4 it is the fee of that swap |
| sender, recipient | as in the event |
| trader, txto | sender of the transaction and the contract it called |
| usd | value in USD, empty when the pool has no priced token |

`liquidity-YYYY-MM.csv.gz`

| Column | Meaning |
|---|---|
| kind | add, remove, collect (v3: payout of principal and fees) or poke (no liquidity change) |
| owner | position owner in the pool contract (the position manager for NFT positions) |
| tl, tu, dliq | tick range and change of liquidity |
| a0, a1 | token amounts, raw units. For v4 computed from the liquidity change and the pool price at that log |
| token_id | position NFT id, when there is one |
| lp | resolved owner: holder of the NFT at that log, or the direct owner |
| trader, txto, usd | as above |

## Run it locally

```
python -m unittest discover -s tests -v      # tests
python scripts/build_data.py                 # sync, build, validate (needs the store files in ./store)
python scripts/verify_receipts.py            # second decode of a random sample
python scripts/verify_continuity.py          # swap chain test
python scripts/verify_completeness.py        # store against eth_getLogs on random ranges
python scripts/verify_headlines.py           # recompute the headline figures
python scripts/fold_checks.py                # fold the separate checks into validation.json
python scripts/check_render.py               # headless render check
python -m http.server 8000                   # then open http://localhost:8000
```

Python 3.11 or newer. No packages to install.

## Known limits

- Trade-level data starts on 2026-09-01. Addresses active before that date look new in the first weeks.
- v4 swaps start with the trade data. v4 liquidity changes go back to the first PoolManager block but have no
  token amounts before the trade start.
- v4 fee payouts are not visible in events; LP against holding covers v3 only.
- Hooks in v4 can hold funds outside positions; those are not in pool TVL.
- v2 covers pairs that held at least $100 of a trusted token at the first backfill, and every pair after it.
- A token outside the trusted list whose pool price no outside source confirms is valued at most at the trusted
  value that stands against it, so TVL can be lower than a tracker that takes such a price as it is.
- DefiLlama's v4 TVL for Avalanche is far above the figure here because it prices every token the PoolManager
  holds. The Liquidity tab shows both readings and the tokens behind the difference.
- The history charts and market share use DefiLlama series. On some days its v3 volume or fee figure is far
  below both this index and GeckoTerminal; the check table lists those days.
- The completeness tests cannot see a swap missing between two swaps where the pool's liquidity changed.
- The public RPC and Routescan limit how much can be read without a key. A run that hits a limit stops and the
  page keeps the last good data with its age.
- Routing labels are contract names published by their deployers.
- The Live tab is provisional and is not used for any other figure.

An address is not a person, volume is not profit, and a fee APR is a past rate, not a promise. Nothing here
is investment advice.

## License

MIT. uPlot (MIT) is vendored in `assets/vendor`.
