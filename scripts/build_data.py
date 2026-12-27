#!/usr/bin/env python3
"""Build every JSON file the site reads.

  python scripts/build_data.py            incremental sync, snapshot, aggregate, validate, publish
  python scripts/build_data.py --no-sync  rebuild from the store as it is (still reads the chain snapshot)

Exit codes: 0 published, 1 error, 2 validation failed. On 1 and 2 the data folder keeps the last good
files; only health.json is rewritten so the page can say that it is showing older data.
"""
import argparse
import datetime as dt
import hashlib
import os
import re
import shutil
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uni import chain, db, external, net, positions, price, store, sync, tvl, v4check, validate  # noqa: E402
from uni import config as C  # noqa: E402
from uni import derive_a as A, derive_b as B, derive_c as P, derive_d as L  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, STATE, STORE = (os.path.join(ROOT, x) for x in ("data", "state", "store"))
REPO = "Ali3N110/uniswap-avalanche-dashboard"
RELEASE_TAG = "data"
N_POOL_PAGES = 40
_NAME_OK = re.compile(r"[^A-Za-z0-9 _.\-:()]")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def utc_day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def chunked(fn, items, size=400, workers=3):
    items = list(items)
    parts = [items[i:i + size] for i in range(0, len(items), size)]
    out = [None] * len(parts)

    def work(i):
        out[i] = fn(parts[i])

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, range(len(parts))))
    return out


def load_tokens(addrs):
    path = os.path.join(STATE, "tokens.json")
    tok = store.jload(path, {})
    need = sorted(a for a in set(addrs) if a not in tok)
    if need:
        log(f"token metadata for {len(need)} new tokens")
        for part in chunked(chain.token_meta, need, 300):
            for a, m in part.items():
                tok[a] = {"sym": m["sym"], "dec": m["dec"]}
        store.jdump(path, tok)
    for m in tok.values():
        m["sym"] = chain.safe_text(m.get("sym"))
    tok[C.NATIVE] = {"sym": "AVAX", "dec": 18}
    for a, (label, _) in C.TRUSTED.items():
        if a in tok:
            tok[a] = dict(tok[a], label=label)
    return tok


def snapshot(v3, v4, v2, reuse=False):
    """Chain state at the latest block: pool balances and prices, v4 pool state, v2 reserves, fee settings.
    Every pool carries the block it was read at; "block" is the highest of them, and the sync that follows
    runs up to exactly that block, so the stored events and the snapshot describe the same moment."""
    path = os.path.join(STORE, "snapshot.json.gz")
    if reuse:
        snap = store.jload(path)
        if snap and not snap.get("pm_all"):
            # a snapshot written before every v4 currency was read: read the PoolManager balances now and say so
            toks = sorted({t for p in v4.values() for t in (p["t0"], p["t1"])})
            head = net.head_block()
            snap["pm"] = {t: b for t, b in zip(toks, chain.balances([(t, C.V4_POOLMANAGER) for t in toks], "latest")) if b}
            snap.update(pm_all=True, pm_block=head)
            store.jdump(path, _str_ints(snap))
            snap = store.jload(path)
        if snap:
            return snap
    t = time.time()
    s3 = chain.v3_state_latest(v3)
    s4 = chain.v4_state_latest(v4)
    r2 = chain.v2_reserves_latest(v2)
    # what the PoolManager holds of every currency a v4 pool was ever opened for (zero balances are dropped)
    toks = sorted({t for p in v4.values() for t in (p["t0"], p["t1"])})
    pm = {t: b for t, b in zip(toks, chain.balances([(t, C.V4_POOLMANAGER) for t in toks], "latest")) if b}
    top = max([s["blk"] for s in s3.values()] + [s["blk"] for s in s4.values()] + [r[2] for r in r2.values()])
    snap = {"block": top, "ts": net.block_ts(top), "v3": s3, "v4": s4, "v2": r2, "fees": chain.fee_settings("latest"), "pm": pm, "pm_all": True}
    store.jdump(path, _str_ints(snap))
    log(f"snapshot at block {top}: {len(s3)} v3 pools, {len(s4)} v4 pools, {len(r2)} v2 pairs with reserves, {time.time() - t:.0f}s")
    return store.jload(path)


def _str_ints(o):
    """JSON numbers above 2^53 lose precision in some readers, so big integers are stored as strings."""
    if isinstance(o, dict):
        return {k: _str_ints(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_str_ints(v) for v in o]
    if isinstance(o, int) and not isinstance(o, bool) and abs(o) > 2 ** 53:
        return str(o)
    return o


def _i(x):
    return None if x is None else int(x)


def contract_names(addrs):
    """Verified source names from Routescan for a few contracts. Cached; untrusted text, sanitised here and
    escaped again in the page."""
    path = os.path.join(STATE, "contract_names.json")
    cache = store.jload(path, {})
    need = [a for a in addrs if a and a not in cache]
    for a in need[:120]:
        try:
            j = net.http_json(f"{net.ROUTESCAN}?module=contract&action=getsourcecode&address={a}", throttle=net.RS_THROTTLE, tries=3)
            r = j.get("result")
            name = r[0].get("ContractName") if isinstance(r, list) and r else ""
        except (net.FetchError, AttributeError, IndexError, TypeError):
            continue
        cache[a] = _NAME_OK.sub("", name or "")[:40]
    if need:
        store.jdump(path, cache)
    return {a: cache[a] for a in addrs if cache.get(a)}


def write_usd(con):
    """Copy the USD value of every row back into the monthly store files (the public CSV downloads).
    File and table are both in (block, log index) order, so they are walked side by side."""
    changed = []
    for table, tname in (("swaps", "swaps"), ("liquidity", "liq")):
        for m in store.months_present(STORE, table):
            cur = con.execute(f"select block, li, usd from {tname} where day like ? order by block, li", (m + "%",))
            w = store.MonthWriter(STORE, table, m)
            dirty = False
            try:
                for r in store.iter_month(STORE, table, m):
                    b, li, u = cur.fetchone()
                    if (b, li) != (r["block"], r["li"]):
                        raise RuntimeError(f"store and table out of step in {table}-{m} at {(r['block'], r['li'])}")
                    u = None if u is None else round(u, 4)
                    if (r["usd"] is None) != (u is None) or (u is not None and abs(r["usd"] - u) > 5e-5):
                        r["usd"] = u
                        dirty = True
                    w.write(r)
            except BaseException:
                w.abort()
                raise
            if dirty:
                w.close()
                changed.append(f"{table}-{m}")
            else:
                w.abort()
    return changed


def release_index(cov):
    files = []
    for table in ("swaps", "liquidity"):
        for m in store.months_present(STORE, table):
            p = store.path(STORE, table, m)
            with open(p, "rb") as f:
                h = hashlib.sha256(f.read()).hexdigest()
            files.append({"file": os.path.basename(p), "table": table, "month": m, "bytes": os.path.getsize(p), "sha256": h,
                          "rows": cov[table].get(m), "url": f"https://github.com/{REPO}/releases/download/{RELEASE_TAG}/{os.path.basename(p)}"})
    return files


def pool_page(cx, pid, meta, state, positions_open, names):
    ver, t0, t1, fee, sp, name, d0, d1, hooks, cts = meta
    days = cx.days
    agg = {r[0]: r[1:] for r in cx.q("""select day, coalesce(sum(usd),0), coalesce(sum(fee_usd),0), count(*), count(distinct trader)
                                        from swaps where pool=? and day between ? and ? group by day""", pid, cx.first, cx.D)}
    last_px = {r[0]: r[1] for r in cx.q("""select day, px from (select day, px, row_number() over (partition by day order by block desc, li desc) rn
                                           from swaps where pool=? and px is not null and day between ? and ?) where rn=1""", pid, cx.first, cx.D)}
    cur, px = None, []
    for d in days:
        cur = last_px.get(d, cur)
        px.append(None if cur is None else float(f"{cur:.8g}"))
    share = cx.lp_share.get(pid, 1.0)
    hist = cx.pool_tvl.get(pid, {})
    out = {"id": pid, "ver": ver, "name": name, "t0": t0, "t1": t1, "sym0": cx.sym(t0), "sym1": cx.sym(t1), "fee": fee,
           "dynamic_fee": 1 if ver == 4 and fee == C.V4_DYNAMIC_FEE_FLAG else 0, "hooks": hooks, "created": utc_day(cts) if cts else None,
           "lp_share": round(share, 6), "tvl": A.rnd(cx.tvl_now.get(pid), 0),
           "daily": {"dates": days, "vol": [A.rnd(agg[d][0]) if d in agg else 0 for d in days],
                     "lp_fees": [A.rnd(agg[d][1] * share) if d in agg else 0 for d in days],
                     "swaps": [agg[d][2] if d in agg else 0 for d in days], "traders": [agg[d][3] if d in agg else 0 for d in days],
                     "tvl": [A.rnd(hist.get(d)) for d in days], "price": px},
           "price_note": f"{cx.sym(t1)} per {cx.sym(t0)}, pool price after the last swap of each UTC day"}
    out["trades"] = [[ts, None if f0 is None else float(f"{f0:.8g}"), None if f1 is None else float(f"{f1:.8g}"), A.rnd(usd), trader, tx, li]
                     for ts, f0, f1, usd, trader, tx, li in cx.q(
                         "select ts, f0, f1, usd, trader, tx, li from swaps where pool=? order by block desc, li desc limit 100", pid)]
    out["lp_events"] = [[ts, kind, None if f0 is None else float(f"{f0:.8g}"), None if f1 is None else float(f"{f1:.8g}"), A.rnd(usd), lp, tx, li, tl, tu]
                        for ts, kind, f0, f1, usd, lp, tx, li, tl, tu in cx.q(
                            """select ts, kind, f0, f1, usd, lp, tx, li, tl, tu from liq where pool=? and kind in ('add','remove','collect')
                               order by block desc, li desc limit 100""", pid)]
    st = state or {}
    spx, tick, liq = _i(st.get("sqrtp")), st.get("tick"), _i(st.get("liq"))
    out["liquidity"] = None
    if ver in (3, 4) and spx and d0 is not None and d1 is not None:
        try:
            out["liquidity"] = P.liquidity_bins(cx, pid, ver, spx, tick, sp, liq, d0, d1, cx.tok_px_val.get(t0), cx.tok_px_val.get(t1))
        except net.FetchError as e:
            log(f"liquidity bins failed for {pid}: {e}")
    mine = [p for p in positions_open if p["pool"] == pid and p["liq"] > 0]
    out["positions"] = {"open": len(mine), "lps": len({p["lp"] for p in mine})}
    return out


def build(args):
    t_start = time.time()
    rep = validate.Report()
    sync_out = None
    window = store.jload(os.path.join(STATE, "window.json"))
    v3, v4, v2 = sync.load_registries(STATE)
    if args.no_sync:
        snap = snapshot(v3, v4, v2, reuse=True)
    else:
        # 1. catch up, so that pools created since the last run are known
        sync_out = [sync.incremental(ROOT, log=log)]
        v3, v4, v2 = sync.load_registries(STATE)
        # 2. read the chain at the latest block, 3. bring the store to exactly that block
        snap = snapshot(v3, v4, v2)
        while net.head_block() < snap["block"] + C.MIN_LAG_BLOCKS:
            time.sleep(5)
        sync_out.append(sync.incremental(ROOT, to_block=snap["block"], log=log))
        v3n, v4n, v2n = sync.load_registries(STATE)
        if len(v3n) != len(v3) or len(v4n) != len(v4):
            log(f"pools created during the build: v3 +{len(v3n) - len(v3)}, v4 +{len(v4n) - len(v4)} (they get their state on the next run)")
        v3, v4, v2 = v3n, v4n, v2n
        # position ids are consecutive: an id without a mint is a transaction the discovery source did not return
        fix = sync.repair_missing_mints(ROOT, log)
        if fix["missing"]:
            log(f"mint repair: {fix}")
            sync_out[-1]["mint_repair"] = fix
            v3, v4, v2 = sync.load_registries(STATE)
        # a v4 position with more liquidity removed than added is missing an addition: find it on chain
        fix = sync.repair_negative_v4_positions(ROOT, log)
        if fix["found"]:
            log(f"v4 liquidity repair: {fix}")
            sync_out[-1]["v4_liquidity_repair"] = fix
        # every v4 tick against the chain; a tick that differs is repaired from the chain where possible
        tk = v4check.check(ROOT, snap["block"], log)
        if tk["repaired_txs"]:
            sync_out[-1]["v4_tick_repair"] = tk["repaired_txs"]
        # swap chain test over the whole store; a pair the chain contradicts is repaired from the chain
        import verify_continuity
        code = verify_continuity.main()
        fixed = (store.jload(os.path.join(STATE, "check_continuity.json")) or {}).get("repaired_txs") or []
        log(f"swap chain test: {'passed' if code == 0 else 'FAILED'}, {len(fixed)} transactions added from the chain")
        if fixed:
            sync_out[-1]["swap_chain_repair"] = fixed
    cp = store.jload(os.path.join(STATE, "checkpoint.json"))
    S = cp["block"]
    today = utc_day(time.time())
    D = tvl.add_days(utc_day(cp["ts"]), -1)
    first = window["trade_start"]
    # ---- open v3 positions, read first --------------------------------------------------------------
    # Positions touched since the last run are read at the snapshot block, so positions and pool state describe
    # the same moment. This comes before the heavy local work: a call pinned to a block is as fast as "latest"
    # for some minutes and very slow once the block is about a thousand blocks old.
    liq_rows = [r for m in store.months_present(STORE, "liquidity") for r in store.read_month(STORE, "liquidity", m)]
    nft = store.jload(os.path.join(STORE, "nft_transfers.json.gz"), [])
    pos_path = os.path.join(STORE, "positions_v3.json.gz")
    since = (store.jload(pos_path) or {}).get("ts", 0) - 6 * 3600   # everything touched since the last position read
    touched = {e["token_id"] for e in nft if e["ver"] == 3 and e["ts"] > since}
    touched |= {r["token_id"] for r in liq_rows if r["ver"] == 3 and r["token_id"] is not None and r["ts"] > since}
    is_direct = lambda r: r["ver"] == 3 and r["owner"] != C.V3_NFPM and r["kind"] in ("add", "remove")  # noqa: E731
    direct = {(r["pool"], r["owner"], r["tl"], r["tu"]) for r in liq_rows if is_direct(r)}
    direct |= {tuple(k2) for k2 in store.jload(os.path.join(STATE, "v3_direct_keys.json"), [])}
    touched_direct = {(r["pool"], r["owner"], r["tl"], r["tu"]) for r in liq_rows if is_direct(r) and r["ts"] > since}
    st3 = positions.update_v3(pos_path, v3, "latest" if args.no_sync else S, cp["ts"], touched, direct, touched_direct, log=log)

    # v2: nearly every pair holds dust (an unknown token against a few wei of WAVAX). Metadata of new tokens is
    # read only for pairs that hold at least 1 USD of a trusted token; the rest cannot matter to any figure.
    llama_px = external.llama_prices(sorted(C.TRUSTED))
    base = load_tokens(set(C.TRUSTED))

    def v2_trusted_usd(a):
        best = 0.0
        for t, res in ((v2[a]["t0"], snap["v2"][a][0]), (v2[a]["t1"], snap["v2"][a][1])):
            dec = (base.get(t) or {}).get("dec")
            usd = 1.0 if t in C.STABLES else (llama_px.get(t) or {}).get("price")
            if t in C.TRUSTED and dec is not None and usd:
                best = max(best, int(res) / 10 ** dec * usd)
        return best

    tokens = load_tokens({t for reg in (v3, v4) for p in reg.values() for t in (p["t0"], p["t1"])}
                         | {t for a in snap["v2"] if a in v2 and v2_trusted_usd(a) >= 1.0 for t in (v2[a]["t0"], v2[a]["t1"])})

    con = db.build(STORE, v3, v4, v2, tokens, log=log, path=os.path.join(STORE, "build.sqlite"))
    px = price.hourly_prices(con)
    priced = price.apply_usd(con, px, log=log)
    con.executescript("create index s_pool_day on swaps(pool, day); create index s_day_usd on swaps(day, usd);")
    changed = write_usd(con) if not args.no_store_write else []
    log(f"store files rewritten with USD: {len(changed)}")

    cx = A.Ctx(con, D, first, px, tokens, snap, cp)
    cx.v4 = v4
    cx.v4_seed, cx.start_block = sync.load_v4_seeds(STATE), window["trade_start_block"]
    # share of the swap fee that stays with LPs, from the protocol-fee switches read on chain at the snapshot block
    fee_on = {"v3": 0, "v4": 0}
    for pid, s in snap["v3"].items():
        fp = s.get("fee_protocol") or 0
        if fp:
            f0, f1 = fp % 16, fp >> 4
            cx.lp_share[pid] = 1 - (((1 / f0) if f0 else 0) + ((1 / f1) if f1 else 0)) / 2
            fee_on["v3"] += 1
    for pid, s in snap["v4"].items():
        pf = s.get("protocol_fee") or 0
        if pf:
            a, b = pf & 0xFFF, pf >> 12
            lpf = s.get("lp_fee") or 0
            tot = [(x + lpf * (1e6 - x) / 1e6) for x in (a, b)]
            cx.lp_share[pid] = sum(((t - x) / t) if t else 1 for t, x in zip(tot, (a, b))) / 2
            fee_on["v4"] += 1
    v2_fee_on = snap["fees"]["v2_fee_to"] not in (None, C.NATIVE)
    if v2_fee_on:
        for pid in v2:
            cx.lp_share[pid] = 5 / 6

    seeds = {r[0]: r[1] for r in con.execute("""select pool, sqrtp from (select pool, sqrtp, row_number() over
                                                (partition by pool order by block, li) rn from swaps where ver=3) where rn=1""")}
    snap3 = {a: {"b0": _i(s["b0"]), "b1": _i(s["b1"]), "sqrtp": _i(s["sqrtp"]), "tick": s["tick"], "liq": _i(s["liq"]), "blk": s["blk"]}
             for a, s in snap["v3"].items()}
    state4 = {a: {"sqrtp": _i(s["sqrtp"]), "tick": s["tick"], "liq": _i(s["liq"]), "blk": s["blk"]} for a, s in snap["v4"].items()}
    res2 = {a: (_i(r[0]), _i(r[1])) for a, r in snap["v2"].items() if a in v2}
    P.compute_tvl(cx, snap3, state4, res2, liq_rows, seeds, log=log, confirm=external.llama_prices)

    # ---- positions (read earlier, right after the sync) ---------------------------------------------
    owner4 = {}
    for e in nft:
        if e["ver"] == 4:
            owner4[e["token_id"]] = e["to"]
    open_pos = positions.open_positions(st3, liq_rows, owner4)
    sp_now = {a: s["sqrtp"] for a, s in snap3.items()}
    sp_now.update({a: s["sqrtp"] for a, s in state4.items()})
    tick_now = {a: s["tick"] for a, s in snap3.items()}
    tick_now.update({a: s["tick"] for a, s in state4.items()})
    liq_now = {a: s["liq"] for a, s in snap3.items()}
    liq_now.update({a: s["liq"] for a, s in state4.items()})
    cov = positions.coverage(open_pos, tick_now, liq_now)
    # v3 pools whose in-range liquidity the known positions do not explain: `backfill.py direct` looks for
    # positions opened without the position manager before the trade window
    gaps = sorted(p for p, (_, liq_pool, pct) in cov.items() if p in v3 and liq_pool and pct is not None and abs(pct - 100) > 0.5
                  and v3[p]["block"] < window["trade_start_block"] and cx.tvl_now.get(p, 0) >= 1000)
    store.jdump(os.path.join(STATE, "coverage_gaps.json"), gaps)

    # ---- outside sources -----------------------------------------------------------------------------
    llama = {"vol": {}, "fees": {}, "tvl": {}}
    llama_latest = {}
    for v, slug in external.SLUGS.items():
        llama["vol"][v] = {d: x for d, x in external.llama_series("dexs", slug).items() if d <= D}
        llama["fees"][v] = {d: x for d, x in external.llama_series("fees", slug).items() if d <= D}
        full = external.llama_tvl(slug)
        llama["tvl"][v] = {d: x for d, x in full.items() if d <= D}
        if full:
            llama_latest[v] = (max(full), full[max(full)])
    overview = external.llama_dex_overview()

    # ---- derive --------------------------------------------------------------------------------------
    own = A.daily_own(cx)
    k = A.kpis(cx, own)
    mk = A.market(overview, D)
    lb = A.llama_block(llama["vol"], llama["fees"], llama["tvl"], D)
    main = [r[0] for r in cx.q("select pool from swaps where day between ? and ? and usd is not null group by pool order by sum(usd) desc limit ?",
                               *cx.win(30), N_POOL_PAGES)]
    for pid, _ in sorted(((p, v) for p, v in cx.tvl_now.items() if cx.pool_ver.get(p) in (3, 4)), key=lambda x: -x[1])[:N_POOL_PAGES]:
        if pid not in main and len(main) < N_POOL_PAGES + 15:
            main.append(pid)
    top_lps = {}
    for p in open_pos:
        if p["pool"] in main[:25]:
            top_lps[p["lp"]] = top_lps.get(p["lp"], 0) + 1
    tr = L.traders(cx)
    routing_to = [r[0] for r in cx.q("select txto from swaps where day between ? and ? group by txto order by sum(usd) desc limit 60", *cx.win(30))]
    names = {} if args.no_names else contract_names([a for a in routing_to if a not in C.UNISWAP_ROUTERS])
    lps, lp_counts = L.lp_state(cx, open_pos, cov, main[:25], sp_now, tick_now, {})
    lp_names = {} if args.no_names else contract_names([t["lp"] for c in lps["concentration"] for t in c["top"]])
    for c in lps["concentration"]:
        for t in c["top"]:
            t["label"] = lp_names.get(t["lp"])
    table = P.pool_table(cx, lp_counts)
    trades = B.trades(cx)
    pos_hist = L.build_positions(liq_rows, set(), {e["token_id"] for e in nft if e["ver"] == 3 and e["frm"] == C.NATIVE})
    start_ts = int(dt.datetime.fromisoformat(first + "T00:00:00+00:00").timestamp())
    pmeta = {r[0]: r[1:] for r in cx.q("select id, ver, t0, t1, fee, sp, name, d0, d1, hooks, created_ts from pools")}

    a30, b30 = cx.win(30)
    tp = cx.q("""select s.pool, p.name, p.ver, sum(s.usd) from swaps s join pools p on p.id=s.pool where s.day between ? and ?
                 group by s.pool order by 4 desc limit 1""", a30, b30)
    tot30 = sum(own["vol"][cx.days.index(a30):]) if a30 >= first else None
    top_pool = {"name": tp[0][1], "ver": tp[0][2], "vol": tp[0][3], "share": tp[0][3] / tot30 * 100} if tp and tot30 else None
    finds = A.findings(cx, k, mk, top_pool, tr["concentration"])

    # v4 total from PoolManager balances of trusted tokens (a second basis next to position principal)
    last_hour = max(px[C.WAVAX]) if px.get(C.WAVAX) else None
    pm_usd = 0.0
    for t, bal in snap["pm"].items():
        p = price.token_usd(px, t, last_hour) if t in C.TRUSTED or t == C.NATIVE else None
        if bal is not None and p is not None and tokens.get(t, {}).get("dec") is not None:
            pm_usd += int(bal) / 10 ** tokens[t]["dec"] * p

    v2rows = []
    v2agg = {r[0]: r[1:] for r in cx.q("select pool, coalesce(sum(usd),0), count(*) from swaps where ver=2 and day between ? and ? group by pool", a30, b30)}
    for pid in set(snap["v2"]) | set(v2agg):
        tv = cx.tvl_now.get(pid)
        if (tv or 0) < 100 and pid not in v2agg:
            continue
        m = pmeta[pid]
        v2rows.append({"id": pid, "name": m[5], "t0": m[1], "t1": m[2], "tvl": A.rnd(tv, 0), "vol_30d": A.rnd(v2agg.get(pid, (0, 0))[0], 2),
                       "swaps_30d": v2agg.get(pid, (0, 0))[1], "partial": 1 if pid in cx.pool_tvl_partial else 0})
    v2rows.sort(key=lambda r: -(r["tvl"] or 0))
    v2tvl = sum(v for p, v in cx.tvl_now.items() if cx.pool_ver.get(p) == 2 and p not in cx.pool_tvl_partial)
    v2_out = {"pairs_created": len(v2), "pairs_with_reserves": len(snap["v2"]), "tvl_both_sides_priced": A.rnd(v2tvl, 0),
              "vol_30d": A.rnd(sum(v[0] for v in v2agg.values()), 2), "swaps_30d": sum(v[1] for v in v2agg.values()),
              "protocol_fee_on": v2_fee_on, "rows": v2rows[:40], "window": [a30, b30]}

    # ---- v4 TVL: PoolManager balances against DefiLlama and against position principal ----------------
    rec = None
    if snap.get("pm_all") and llama_latest.get("v4"):
        held = {t: int(bal) for t, bal in snap["pm"].items() if bal and int(bal) > 0}
        try:
            ll_px = external.llama_prices(sorted(held) + [C.WAVAX])
        except net.FetchError as e:
            ll_px = None
            log(f"v4 TVL reconciliation skipped: {e}")
        if ll_px is not None:
            rows4, n_priced = [], 0
            for t, bal in held.items():
                dec = 18 if t == C.NATIVE else (tokens.get(t) or {}).get("dec")
                if dec is None:
                    continue
                amt = bal / 10 ** dec
                lp = (ll_px.get(C.WAVAX if t == C.NATIVE else t) or {}).get("price")
                n_priced += 1 if lp else 0
                own_val = cx.tok_px_val.get(t) if cx.tok_px_val.get(t) is not None else (cx.tok_px_val.get(C.WAVAX) if t == C.NATIVE else None)
                pool_px = cx.tok_px_now.get(t) if cx.tok_px_now.get(t) is not None else (cx.tok_px_now.get(C.WAVAX) if t == C.NATIVE else None)
                rows4.append({"token": t, "sym": cx.sym(t), "amount": amt, "llama_px": lp, "llama_usd": amt * lp if lp else 0.0, "own_px": pool_px,
                              "own_usd": amt * own_val if own_val is not None else 0.0, "trusted": t in C.TRUSTED or t == C.NATIVE})
            rows4.sort(key=lambda r: -r["llama_usd"])
            rec = {"block": snap.get("pm_block", S), "llama_day": llama_latest["v4"][0], "llama_tvl": llama_latest["v4"][1],
                   "pm_at_llama": sum(r["llama_usd"] for r in rows4), "pm_at_own": sum(r["own_usd"] for r in rows4),
                   "principal": sum(v for p, v in cx.tvl_now.items() if cx.pool_ver.get(p) == 4),
                   "tokens_held": len(held), "tokens_priced_by_llama": n_priced,
                   "top": [dict(r, amount=float(f"{r['amount']:.8g}"), llama_usd=A.rnd(r["llama_usd"], 0), own_usd=A.rnd(r["own_usd"], 0),
                                llama_px=None if r["llama_px"] is None else float(f"{r['llama_px']:.6g}"),
                                own_px=None if r["own_px"] is None else float(f"{r['own_px']:.6g}")) for r in rows4[:12]]}
            top4 = rec["top"][0] if rec["top"] else None
            if top4 and rec["pm_at_llama"] and not top4["trusted"] and top4["llama_usd"] / rec["pm_at_llama"] >= 0.5:
                finds.append({"id": "v4_tvl_one_token", "value": top4["llama_usd"],
                              "text": f"DefiLlama shows {A._usd(rec['llama_tvl'])} of v4 TVL on Avalanche ({rec['llama_day']}). {A._usd(top4['llama_usd'])} of the "
                                      f"PoolManager's balance ({top4['llama_usd'] / rec['pm_at_llama'] * 100:.0f}%) is one token, {top4['sym']}, at DefiLlama's price. "
                                      f"Valued through trusted pools, v4 positions hold {A._usd(rec['principal'])}."})

    def settle(days):
        """Own daily volume of the largest v3 pools against GeckoTerminal daily candles, for the days where
        DefiLlama disagrees. A day that was settled stays settled (state/settled_days.json) while its own
        figure does not change, so a later run does not depend on GeckoTerminal answering again."""
        path = os.path.join(STATE, "settled_days.json")
        cache = store.jload(path, {})
        top = [r[0] for r in cx.q("""select pool from swaps where ver = 3 and day between ? and ? and usd is not null
                                     group by pool order by sum(usd) desc limit 8""", *cx.win(30))]
        got, need = {}, []
        for d in days:
            tot = cx.q("select coalesce(sum(usd),0) from swaps where ver = 3 and day = ?", d)[0][0]
            c = cache.get(d)
            if c and tot and abs(c["own_total"] / tot - 1) < 0.001:
                got[d] = c
            elif tot:
                need.append((d, tot))
        if need:
            candles = {p: external.gt_daily_volume(p) for p in top}
            for d, tot in need:
                pools = [p for p in top if candles.get(p) and d in candles[p]]
                if not pools:
                    continue
                own_sum = cx.q(f"select coalesce(sum(usd),0) from swaps where day = ? and pool in ({','.join('?' * len(pools))})", d, *pools)[0][0]
                gt_sum = sum(candles[p][d] for p in pools)
                got[d] = {"own": round(own_sum, 2), "gt": round(gt_sum, 2), "cover": round(own_sum / tot * 100, 2), "pools": len(pools),
                          "own_total": round(tot, 2), "checked": iso(time.time())}
                if gt_sum and abs(own_sum / gt_sum - 1) <= 0.03 and got[d]["cover"] >= 90:
                    cache[d] = got[d]
            store.jdump(path, cache, indent=1)
        return got

    # ---- validation ----------------------------------------------------------------------------------
    validate.integrity(rep, cx, v3, v4, v2, nft)
    validate.totals(rep, cx, own, table, trades)
    validate.jumps(rep, cx, own)
    validate.external(rep, cx, own, llama, settle)
    validate.v4_tvl(rep, rec)
    validate.prices(rep, cx, llama_px, last_hour)
    validate.gecko(rep, cx, main, {p: m[5] for p, m in pmeta.items()}, cx.pool_ver)
    validate.freshness(rep, cp["ts"], time.time(), D, today)
    c = {n: i for i, n in enumerate(table["cols"])}
    low = []
    for r in table["rows"][:25]:
        cv = cov.get(r[c["id"]])
        if r[c["ver"]] in (3, 4) and cv and cv[2] is not None and abs(cv[2] - 100) > 0.5 and (r[c["tvl"]] or 0) > 10000:
            low.append(f"{r[c['name']]} v{r[c['ver']]} {cv[2]:.1f}%")
    rep.add("positions", "known positions explain the in-range liquidity of the main pools", not low,
            ("coverage away from 100%: " + ", ".join(low)) if low else "every main pool is within 0.5% of its own liquidity() reading", hard=False)
    for name in ("contracts", "second_decode", "completeness", "continuity", "v4_ticks", "live"):   # headlines are recomputed after every build, see fold_checks.py
        extra = store.jload(os.path.join(STATE, f"check_{name}.json"))
        if extra:
            for chk in extra.get("checks", []):
                rep.checks.append(dict(chk, as_of=extra.get("as_of")))

    # ---- write ---------------------------------------------------------------------------------------
    cov_rows = {"swaps": {}, "liquidity": {}}
    for m, n in con.execute("select substr(day,1,7), count(*) from swaps group by 1"):
        cov_rows["swaps"][m] = n
    for m, n in con.execute("select substr(day,1,7), count(*) from liq group by 1"):
        cov_rows["liquidity"][m] = n
    n_sw = {v: n for v, n in con.execute("select ver, count(*) from swaps group by ver")}
    n_lq = {v: n for v, n in con.execute("select ver, count(*) from liq group by ver")}
    first4 = con.execute("select min(day) from swaps where ver=4").fetchone()[0]
    first4_liq = con.execute("select min(day) from liq where ver=4").fetchone()[0]
    meta = {
        "generated_at": iso(time.time()), "last_complete_day": D, "last_block": S, "last_block_time": iso(cp["ts"]),
        "trade_data_start": first, "trade_data_start_block": window["trade_start_block"], "repo": REPO,
        "coverage": {
            "v3_trades_and_liquidity": {"from": first, "to_block": S, "swaps": n_sw.get(3, 0), "liquidity_events": n_lq.get(3, 0)},
            "v2_trades_and_liquidity": {"from": first, "to_block": S, "swaps": n_sw.get(2, 0), "liquidity_events": n_lq.get(2, 0),
                                        "note": f"pairs that held at least ${C.V2_BACKFILL_MIN_USD} of a trusted token at the first backfill; "
                                                f"every pair from block {window['backfill_head']:,} on"},
            "v4_trades_and_liquidity": {"from": first4, "to_block": S, "swaps": n_sw.get(4, 0), "liquidity_events": n_lq.get(4, 0),
                                        "liquidity_from": first4_liq,
                                        "note": f"swaps from the trade start; liquidity changes from the first PoolManager block ({first4_liq}), "
                                                "without token amounts before the trade start"},
            "daily_history": {k2: v for k2, v in lb["starts"].items()},
            "pools": {"v3": len(v3), "v4": len(v4), "v2": len(v2)},
        },
        "downloads": release_index(cov_rows),
        "fee_settings": {"v2_fee_to": snap["fees"]["v2_fee_to"], "v2_protocol_fee_on": v2_fee_on, "v3_pools_with_protocol_fee": fee_on["v3"],
                         "v4_pools_with_protocol_fee": fee_on["v4"], "v3_factory_owner": snap["fees"]["v3_factory_owner"],
                         "v4_protocol_fee_controller": snap["fees"]["v4_protocol_fee_controller"], "read_at_block": S},
        "pricing": {"unpriced_swaps": priced["unpriced_swaps"], "swaps": priced["swaps"],
                    "trusted": {a: {"label": lab, "kind": kind} for a, (lab, kind) in C.TRUSTED.items()},
                    "derived_tokens": len(cx.ref_pool), "min_liquidity_usd": C.MIN_PRICE_LIQ_USD,
                    "derived_confirmed": len(cx.px_confirmed), "confirm_tolerance_pct": C.DERIVED_CONFIRM_TOL * 100,
                    "capped": [{"token": x, "sym": cx.sym(x), "counted_pct": round(f * 100, 2)} for x, f in sorted(cx.tvl_cap.items(), key=lambda kv: kv[1])]},
        "sync": sync_out, "contracts": {"v2_factory": C.V2_FACTORY, "v3_factory": C.V3_FACTORY, "v3_position_manager": C.V3_NFPM,
                                        "v4_pool_manager": C.V4_POOLMANAGER, "v4_position_manager": C.V4_POSM, "v4_state_view": C.V4_STATEVIEW},
        "build_seconds": None,
    }
    out = {
        "kpis.json": {"as_of": D, "kpis": k, "findings": finds, "tvl_v4_poolmanager_trusted": A.rnd(pm_usd, 0),
                      "tvl_v2": A.rnd(v2tvl, 0),
                      "v4_tvl_reconcile": None if rec is None else dict(rec, llama_tvl=A.rnd(rec["llama_tvl"], 0), pm_at_llama=A.rnd(rec["pm_at_llama"], 0),
                                                                        pm_at_own=A.rnd(rec["pm_at_own"], 0), principal=A.rnd(rec["principal"], 0))},
        "overview.json": {"own": own, "llama": lb, "market": mk},
        "trades.json": dict(trades, tokens=B.tokens_view(cx), impact=B.impact(cx, [(p, pmeta[p][5], pmeta[p][0]) for p in main[:12] if pmeta[p][0] != 2]),
                            routing=B.routing(cx, names), routed=B.routed(cx)),
        "pools.json": {"table": table, "fee_tiers": P.fee_tiers(cx, table), "new_pools": P.new_pools(cx), "hooks": P.hooks_v4(cx), "v2": v2_out,
                       "pages": main},
        "liquidity.json": dict(L.liquidity_tables(cx), daily=L.liquidity_daily(cx), state=lps, lifetimes=L.lifetimes(pos_hist),
                               lp_vs_hold=L.lp_vs_hold(cx, pos_hist, start_ts), jit=L.jit(cx, liq_rows),
                               coverage={"pools_checked": len(cov), "note": "known in-range liquidity divided by the pool's liquidity() at the snapshot block"}),
        "traders.json": tr,
    }
    live_pools = {}
    for pid, m in pmeta.items():
        if m[0] == 2 and pid not in snap["v2"]:
            continue
        live_pools[pid] = [m[0], m[5], m[1], m[2], m[6], m[7], m[3]]
    out["live.json"] = {"as_of_block": S, "cols": ["ver", "name", "t0", "t1", "d0", "d1", "fee"], "pools": live_pools,
                        "prices": {t: float(f"{p:.8g}") for t, p in cx.tok_px_now.items() if p}, "stables": sorted(C.STABLES),
                        "trusted": {a: kind for a, (_, kind) in C.TRUSTED.items()}, "syms": {a: cx.sym(a) for m in live_pools.values() for a in (m[2], m[3])},
                        "v4_sqrtp": {a: str(s["sqrtp"]) for a, s in state4.items() if s.get("sqrtp")},
                        "whale_usd": C.WHALE_USD, "topics": C.TOPIC, "rpc": C.PUBLIC_RPC, "explorer": C.EXPLORER,
                        "contracts": {"v3_factory": C.V3_FACTORY, "v2_factory": C.V2_FACTORY, "v4_pool_manager": C.V4_POOLMANAGER,
                                      "v3_nfpm": C.V3_NFPM, "v4_posm": C.V4_POSM}}
    pages = {}
    for pid in main:
        st = snap3.get(pid) or state4.get(pid)
        pages[pid] = pool_page(cx, pid, pmeta[pid], st, open_pos, {})

    val = {"generated_at": meta["generated_at"], "as_of": D, "summary": rep.summary(), "checks": rep.checks}
    ok = not rep.failed or args.trial   # --trial: local debugging of the page on unfinished data, never used by the Action
    meta["build_seconds"] = round(time.time() - t_start)
    health = {"status": ("trial" if rep.failed else "ok") if ok else "validation_failed", "generated_at": meta["generated_at"], "last_success": meta["generated_at"] if ok else None,
              "last_block": S, "last_block_time": iso(cp["ts"]), "last_complete_day": D, "failed_checks": [c["name"] for c in rep.failed],
              "warnings": [c["name"] for c in rep.warnings], "summary": rep.summary()}
    if not ok:
        prev = store.jload(os.path.join(DATA, "health.json")) or {}
        health["last_success"] = prev.get("last_success")
        store.jdump(os.path.join(DATA, "validation_failed.json"), val, indent=1)
        store.jdump(os.path.join(DATA, "health.json"), dict(prev, status="stale", failed_checks=health["failed_checks"],
                                                              last_attempt=meta["generated_at"]), indent=1)
        for chk in rep.failed:
            log("FAILED:", chk["group"], "|", chk["name"], "|", chk["detail"])
        return 2
    stage = os.path.join(DATA, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(os.path.join(stage, "pools"))
    out["meta.json"], out["validation.json"], out["health.json"] = meta, val, health
    for name, obj in out.items():
        store.jdump(os.path.join(stage, name), obj, indent=1 if name in ("meta.json", "health.json", "validation.json", "kpis.json") else None)
    for pid, obj in pages.items():
        store.jdump(os.path.join(stage, "pools", pid + ".json"), obj)
    os.makedirs(os.path.join(DATA, "pools"), exist_ok=True)
    for old in os.listdir(os.path.join(DATA, "pools")):
        if old[:-5] not in pages:
            os.remove(os.path.join(DATA, "pools", old))
    for dirpath, _, files in os.walk(stage):
        for f in files:
            src = os.path.join(dirpath, f)
            dst = os.path.join(DATA, os.path.relpath(src, stage))
            os.replace(src, dst)
    shutil.rmtree(stage, ignore_errors=True)
    if os.path.exists(os.path.join(DATA, "validation_failed.json")):
        os.remove(os.path.join(DATA, "validation_failed.json"))
    for chk in rep.warnings:
        log("warning:", chk["group"], "|", chk["name"], "|", chk["detail"])
    log(f"published: {rep.summary()}, {len(pages)} pool pages, {meta['build_seconds']}s, rpc {net.STATS}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sync", action="store_true")
    ap.add_argument("--no-store-write", action="store_true")
    ap.add_argument("--no-names", action="store_true")
    ap.add_argument("--trial", action="store_true")
    args = ap.parse_args()
    try:
        return build(args)
    except Exception:  # noqa: BLE001 any failure keeps the last good data
        traceback.print_exc()
        prev = store.jload(os.path.join(DATA, "health.json")) or {}
        if prev:
            store.jdump(os.path.join(DATA, "health.json"), dict(prev, status="stale", last_attempt=iso(time.time()),
                                                                  error="build failed before validation"), indent=1)
        return 1


if __name__ == "__main__":
    sys.exit(main())
