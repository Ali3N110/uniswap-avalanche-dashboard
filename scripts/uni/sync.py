"""Shared by the first backfill and the incremental runs: receipts -> rows -> monthly store files and registries."""
import os

from . import chain, ingest, store
from . import config as C


def paths(root):
    return {"state": os.path.join(root, "state"), "store": os.path.join(root, "store")}


def load_registries(state_dir):
    return (store.jload(os.path.join(state_dir, "v3_pools.json"), {}),
            store.jload(os.path.join(state_dir, "v4_pools.json"), {}),
            store.jload(os.path.join(state_dir, "v2_pairs.json.gz"), {}))


def relevant_fn(v3, v2):
    keep = set(v3) | set(v2) | {C.V3_FACTORY, C.V2_FACTORY, C.V3_NFPM, C.V4_POOLMANAGER, C.V4_POSM}
    return keep.__contains__


def load_v4_seeds(state_dir):
    """Pool prices read on chain just before the trade start block (see backfill.py v4seed)."""
    return {p: int(v) for p, v in (store.jload(os.path.join(state_dir, "v4_seed_prices.json")) or {}).items() if int(v)}


def seed_v4_prices(store_dir, v4_pools, before_block=None, need=None, seeds=None, start_block=0):
    """sqrtPriceX96 of v4 pools just before `before_block` (or at the end of the store): the last stored
    swap; else, for a pool created before the trade start block, the price read on chain at that block; else
    the Initialize price of a pool created inside the window. A pool older than the window with neither has no
    known price. `need` limits the search to those pool ids, so that only the newest monthly files are read
    when every needed pool traded recently."""
    out = {i: int(p["sqrtp0"]) for i, p in v4_pools.items() if p["block"] >= start_block}
    out.update(seeds or {})
    best = {}
    want = set(need) if need is not None else None
    for m in reversed(store.months_present(store_dir, "swaps")):
        if want is not None and not (want - set(best)):
            break
        for r in store.read_month(store_dir, "swaps", m):
            if r["ver"] == 4 and (before_block is None or r["block"] < before_block):
                k = (r["block"], r["li"])
                if r["pool"] not in best or k > best[r["pool"]][0]:
                    best[r["pool"]] = (k, r["sqrtp"])
    for i, (_, sp) in best.items():
        out[i] = sp
    return out


SCAN_TOPICS = ("v3_swap", "v3_mint", "v3_burn", "v3_collect", "v3_flash", "v3_collect_protocol", "v3_set_fee_protocol",
               "v2_swap", "v2_mint", "v2_burn")


def discover(frm, to, v3, v2, log=print):
    """Transactions in [frm, to] that touched Uniswap, found through Routescan. Returns
    ({tx: None}, {block: ts}, {routescan log keys}, new pool addresses seen, counts).
    Address scans: PoolManager, v3 position manager, both factories, v4 position manager transfers.
    Topic scans: every v3/v2 pool event on the chain, kept only when the emitter is in a factory registry
    (other DEXs use the same event signatures)."""
    from . import net
    from .decode import decode
    txs, ts_of, keys = {}, {}, set()
    counts = {}
    v3 = dict(v3)
    v2 = dict(v2)

    def take(l, label):
        b = net._hx(l["blockNumber"])
        ts_of[b] = net._hx(l["timeStamp"])
        t = l["transactionHash"].lower()
        txs[t] = b
        if not label.endswith("_factory"):
            keys.add((t, net._hx(l["logIndex"])))
        counts[label] = counts.get(label, 0) + 1

    for label, addr, topic in (("v3_factory", C.V3_FACTORY, C.TOPIC["v3_created"]), ("v2_factory", C.V2_FACTORY, C.TOPIC["v2_created"])):
        for page in net.routescan_iter(frm, to, addr, topic):
            net.repair_logs(page)
            for l in page:
                k, r = decode(l)
                if k == "v3_created":
                    v3[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "fee": r["fee"], "sp": r["spacing"], "block": r["block"], "ts": r["ts"]}
                elif k == "v2_created":
                    v2[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "block": r["block"], "ts": r["ts"], "i": r["index"]}
                take(l, label)
    for label, addr, topic in (("v4_poolmanager", C.V4_POOLMANAGER, None), ("v3_nfpm", C.V3_NFPM, None),
                               ("v4_posm_transfer", C.V4_POSM, C.TOPIC["erc721_transfer"])):
        for page in net.routescan_iter(frm, to, addr, topic):
            for l in page:
                take(l, label)
    foreign = 0
    for name in SCAN_TOPICS:
        for page in net.routescan_iter(frm, to, None, C.TOPIC[name]):
            for l in page:
                a = l["address"].lower()
                if a in v3 or a in v2:
                    take(l, name)
                else:
                    foreign += 1
    counts["foreign_same_topic"] = foreign
    log(f"discover {frm}-{to}: {len(txs)} txs, {len(keys)} logs, {foreign} same-topic logs from other DEXs ignored")
    return txs, ts_of, keys, v3, v2, counts


def incremental(root, to_block=None, log=print):
    """Bring the store from its checkpoint up to head - SAFE_LAG_BLOCKS, or to `to_block`. Rows inside the
    overlap are replaced by their (block, log index), so a rerun never duplicates anything."""
    from . import net
    from . import receipts as R
    p = paths(root)
    cp = store.jload(os.path.join(p["state"], "checkpoint.json"))
    if not cp:
        raise RuntimeError("no checkpoint: run the backfill first")
    to = to_block if to_block is not None else net.head_block() - C.SAFE_LAG_BLOCKS
    frm = cp["block"] - C.OVERLAP_BLOCKS
    if to <= cp["block"]:
        log("incremental: nothing new")
        return {"from": frm, "to": cp["block"], "new_blocks": 0, "skipped": True}
    v3, v4, v2 = load_registries(p["state"])
    txs, ts_of, rs_keys, v3n, v2n, counts = discover(frm, to, v3, v2, log)
    for a in set(v3n) - set(v3):
        v3[a] = v3n[a]
    for a in set(v2n) - set(v2):
        v2[a] = v2n[a]
    order = sorted(txs, key=lambda t: txs[t])
    recs = R.fetch(order, relevant_fn(v3, v2), workers=3)
    recs.sort(key=lambda r: (r["block"], r["logs"][0]["li"] if r["logs"] else 0))
    need = set()
    for r in recs:
        for l in r["logs"]:
            if l["a"] == C.V4_POOLMANAGER and len(l["t"]) > 1:
                need.add(l["t"][1])
    window = store.jload(os.path.join(p["state"], "window.json")) or {}
    ctx = ingest.Context(v3, v4, v2, ts_of, seed_v4_prices(p["store"], v4, frm, need, load_v4_seeds(p["state"]),
                                                           window.get("trade_start_block", 0)))
    rc_keys = set()
    for rec in recs:
        if rec["status"] == 1:
            for l in rec["logs"]:
                if compare_scope(l, v3, v2):
                    rc_keys.add((rec["tx"], l["li"]))
        ingest.process(rec, ctx)
    out = finalize(ctx, p["store"], p["state"], log)
    to_ts = net.block_ts(to)
    store.jdump(os.path.join(p["state"], "checkpoint.json"), {"block": to, "ts": to_ts})
    out.update({"from": frm, "to": to, "to_ts": to_ts, "new_blocks": to - cp["block"], "txs": len(txs), "discovery": counts,
                "phantom_at_routescan": len(rs_keys - rc_keys), "missing_at_routescan": len(rc_keys - rs_keys)})
    return out


def compare_scope(l, v3, v2_scanned, by_topic=True):
    """Receipt logs that the discovery queries should also have returned (used to compare the two sources).
    by_topic: pools were found through topic scans (incremental runs); otherwise through per-address scans
    that return every event of the pool (first backfill)."""
    a = l["a"]
    if a in (C.V3_NFPM, C.V4_POOLMANAGER):
        return True
    if a == C.V4_POSM:
        return bool(l["t"]) and l["t"][0] == C.TOPIC["erc721_transfer"]
    t0 = l["t"][0] if l["t"] else None
    if a in v3:
        return t0 in _SCAN3 if by_topic else True
    if a in v2_scanned:
        return t0 in _SCAN2 if by_topic else True
    return False


_SCAN3 = {C.TOPIC[n] for n in SCAN_TOPICS if n.startswith("v3")}
_SCAN2 = {C.TOPIC[n] for n in SCAN_TOPICS if n.startswith("v2")}


def finalize(ctx, store_dir, state_dir, log=print):
    """Resolve position owners, write the rows, update registries. Returns a summary dict."""
    v3, v4, v2 = ctx.v3, ctx.v4, ctx.v2
    v3.update(ctx.new_v3)
    v4.update(ctx.new_v4)
    v2.update(ctx.new_v2)
    # NFT transfer history (all of it, old and new) decides who owned a position at each log
    nft_path = os.path.join(store_dir, "nft_transfers.json.gz")
    nft = {(e["tx"], e["li"]): e for e in store.jload(nft_path, [])}
    for e in ctx.nft:
        nft[(e["tx"], e["li"])] = e
    nft_all = sorted(nft.values(), key=lambda e: (e["block"], e["li"]))
    known = {(e["ver"], e["token_id"]) for e in nft_all}
    own_path = os.path.join(store_dir, "owners.json.gz")
    owner_now = store.jload(own_path, {})
    for ver in (3, 4):
        need = sorted({r["token_id"] for r in ctx.liq if r["ver"] == ver and r["token_id"] is not None
                       and (ver, r["token_id"]) not in known and f"{ver}:{r['token_id']}" not in owner_now})
        if need:
            log(f"ownerOf for {len(need)} v{ver} position NFTs minted before the data starts")
            for t, o in chain.owners_of(ver, need).items():
                owner_now[f"{ver}:{t}"] = o or ""
    src = ingest.resolve_lp(ctx.liq, nft_all, {k: v for k, v in owner_now.items() if v})
    touched = {"swaps": store.merge(store_dir, "swaps", ctx.swaps), "liquidity": store.merge(store_dir, "liquidity", ctx.liq)}
    store.jdump(nft_path, nft_all)
    store.jdump(own_path, owner_now)
    misc_path = os.path.join(store_dir, "misc.json.gz")
    misc = {(e["tx"], e["li"]): e for e in store.jload(misc_path, [])}
    for e in ctx.misc:
        misc[(e["tx"], e["li"])] = e
    store.jdump(misc_path, sorted(misc.values(), key=lambda e: (e["block"], e["li"])))
    store.jdump(os.path.join(state_dir, "v3_pools.json"), v3)
    store.jdump(os.path.join(state_dir, "v4_pools.json"), v4)
    store.jdump(os.path.join(state_dir, "v2_pairs.json.gz"), v2)
    return {"touched": touched, "lp_source": src, "stats": ctx.stats, "new_v3": len(ctx.new_v3), "new_v4": len(ctx.new_v4),
            "new_v2": len(ctx.new_v2), "swaps": len(ctx.swaps), "liquidity": len(ctx.liq)}


# ---- position ids: a second completeness test of the discovery source ---------------------------------
def missing_mints(nft_events):
    """Position NFT ids are handed out one by one. An id with no mint in the store means the discovery
    source did not return that mint transaction. Returns [(version, id, block of the mint before, block of
    the mint after)]. v4 ids are checked from 1; v3 ids from the first mint the store holds."""
    out = []
    for ver in (3, 4):
        m = {}
        for e in nft_events:
            if e["ver"] == ver and e["frm"] == C.NATIVE:
                m[int(e["token_id"])] = e["block"]
        ids = sorted(m)
        if not ids:
            continue
        prev = (0, None) if ver == 4 else (ids[0], m[ids[0]])
        for i in ids:
            for gap in range(prev[0] + 1, i):
                out.append((ver, gap, prev[1], m[i]))
            prev = (i, m[i])
    return out


def find_mint(ver, token_id, lo, hi, log=print):
    """Transaction hash of the mint of one position id, read from the C-Chain itself. v4: the block is found
    by bisecting PositionManager.nextTokenId() over [lo, hi], then one eth_getLogs call reads that block.
    v3 has no such counter, so the span is read in steps of 100 blocks."""
    from . import net
    addr = C.V4_POSM if ver == 4 else C.V3_NFPM
    topics = [C.TOPIC["erc721_transfer"], "0x" + "0" * 64, None, "0x" + hex(token_id)[2:].rjust(64, "0")]
    lo = lo if lo is not None else (hi - 5000)

    def logs(a, b):
        return net.rpc("eth_getLogs", [{"fromBlock": hex(a), "toBlock": hex(b), "address": addr, "topics": topics}], throttle=net.LOGS_THROTTLE)

    if ver == 4:
        a, b = lo, hi            # nextTokenId > token_id holds at b and (normally) not at a - 1
        while a < b:
            mid = (a + b) // 2
            res = net.eth_call(addr, C.SEL["nextTokenId"], mid)
            if res and int(res, 16) > token_id:
                b = mid
            else:
                a = mid + 1
        got = logs(a, a)
        log(f"mint of v4 position {token_id}: block {a}, {len(got)} log")
        return [l["transactionHash"].lower() for l in got], {a}
    out, blocks = [], set()
    for a in range(lo, hi + 1, 100):
        got = logs(a, min(a + 99, hi))
        for l in got:
            out.append(l["transactionHash"].lower())
            blocks.add(net._hx(l["blockNumber"]))
        if out:
            break
    log(f"mint of v3 position {token_id}: {len(out)} log in blocks {lo}-{hi}")
    return out, blocks


def add_transactions(root, txs, log=print):
    """Bring transactions the discovery missed into the store: receipts from the RPC, the usual decoding,
    the usual merge by (transaction, log index). Rows before the trade start are stored like the rest of the
    early v4 liquidity history, without token amounts."""
    from . import net
    from . import receipts as R
    p = paths(root)
    v3, v4, v2 = load_registries(p["state"])
    window = store.jload(os.path.join(p["state"], "window.json")) or {}
    start = window.get("trade_start_block", 0)
    recs = R.fetch(sorted(set(txs)), relevant_fn(v3, v2), workers=1)
    recs.sort(key=lambda r: (r["block"], r["logs"][0]["li"] if r["logs"] else 0))
    ts_of = {r["block"]: net.block_ts(r["block"]) for r in recs}
    out = []
    for early in (True, False):
        part = [r for r in recs if (r["block"] < start) == early]
        if not part:
            continue
        seeds = {}
        if not early:
            need = {l["t"][1] for r in part for l in r["logs"] if l["a"] == C.V4_POOLMANAGER and len(l["t"]) > 1}
            seeds = seed_v4_prices(p["store"], v4, part[0]["block"], need, load_v4_seeds(p["state"]), start)
        ctx = ingest.Context(v3, v4, v2, ts_of, seeds)
        for rec in part:
            ingest.process(rec, ctx)
        out.append(finalize(ctx, p["store"], p["state"], log))
    return out


def repair_missing_mints(root, log=print, limit=25):
    """Find position ids without a mint, read their mint transactions from the chain and merge them.
    Returns {"missing": n, "repaired": n, "left": [...]}."""
    p = paths(root)
    nft = store.jload(os.path.join(p["store"], "nft_transfers.json.gz"), [])
    gaps = missing_mints(nft)
    if not gaps:
        return {"missing": 0, "repaired": 0, "left": []}
    log(f"position ids without a mint in the store: {len(gaps)} (first: v{gaps[0][0]} id {gaps[0][1]})")
    txs = []
    for ver, tid, lo, hi in gaps[:limit]:
        found, _ = find_mint(ver, tid, lo, hi, log)
        txs += found
    if txs:
        add_transactions(root, txs, log)
    left = missing_mints(store.jload(os.path.join(p["store"], "nft_transfers.json.gz"), []))
    return {"missing": len(gaps), "repaired": len(gaps) - len(left), "left": [[v, i] for v, i, _, _ in left[:20]], "txs": sorted(set(txs))}


def v4_position_id(owner, tl, tu, salt):
    """Key of a position inside a v4 pool: keccak256 of owner (20 bytes), both ticks (int24) and the salt."""
    from .keccak import keccak256
    raw = bytes.fromhex(owner[2:]) + (tl % (1 << 24)).to_bytes(3, "big") + (tu % (1 << 24)).to_bytes(3, "big") + salt.to_bytes(32, "big")
    return "0x" + keccak256(raw).hex()


def negative_v4_positions(store_dir):
    """Positions held through the v4 PositionManager whose stored liquidity changes go below zero at some
    point: a removal without the addition that came before it. Returns [{pool, tl, tu, token_id, steps}],
    steps = [(block, liquidity after that block)]."""
    by = {}
    for month in store.months_present(store_dir, "liquidity"):
        for r in store.iter_month(store_dir, "liquidity", month):
            if r["ver"] == 4 and r["token_id"] is not None and r["dliq"] is not None:
                by.setdefault((r["pool"], r["tl"], r["tu"], int(r["token_id"])), []).append((r["block"], r["li"], int(r["dliq"])))
    out = []
    for (pool, tl, tu, tid), ev in by.items():
        ev.sort()
        run, low, steps = 0, 0, []
        for block, _, d in ev:
            run += d
            low = min(low, run)
            if steps and steps[-1][0] == block:
                steps[-1] = (block, run)
            else:
                steps.append((block, run))
        if low < 0:
            out.append({"pool": pool, "tl": tl, "tu": tu, "token_id": tid, "steps": steps})
    return out


def find_missing_v4_change(pos, first_block, log=print, check_block=None):
    """Locate one liquidity change of a position that the store does not hold. The position's liquidity on
    chain (StateView.getPositionLiquidity at a block) is compared with the stored history just before each
    stored change; the first block where the two differ is then found by bisection and its logs are read.
    Returns transaction hashes, or [] when chain and store agree everywhere."""
    from . import net
    pid = v4_position_id(C.V4_POSM, pos["tl"], pos["tu"], pos["token_id"])
    data = C.SEL["v4_getPositionLiquidity"] + pos["pool"][2:] + pid[2:]

    def chain(block):
        res = net.eth_call(C.V4_STATEVIEW, data, block)
        return int(res, 16) if res and res != "0x" else 0

    # state just before each stored change: (block before which to look, liquidity the store expects there)
    # with check_block, the state at that block counts as one more stored change, so a change missing after
    # the last stored one is found too
    steps = pos["steps"] + ([(check_block + 1, None)] if check_block else [])
    before = [(first_block - 1, 0)] + steps[:-1]
    differs = lambda i: chain(steps[i][0] - 1) != before[i][1]  # noqa: E731
    # once a change is missing, chain and store differ before every later stored change, so the first
    # stored change with a difference is found by bisection over the stored changes
    lo, hi = 0, len(steps) - 1
    if not differs(hi):
        return []
    while lo < hi:
        mid = (lo + hi) // 2
        if differs(mid):
            hi = mid
        else:
            lo = mid + 1
    prev_block, prev_liq = before[lo]
    a, b = prev_block + 1, steps[lo][0] - 1          # chain differs from the store at b, agrees at a - 1
    while a < b:
        mid = (a + b) // 2
        if chain(mid) != prev_liq:
            b = mid
        else:
            a = mid + 1
    got = net.rpc("eth_getLogs", [{"fromBlock": hex(a), "toBlock": hex(a), "address": C.V4_POOLMANAGER,
                                   "topics": [C.TOPIC["v4_modify"], pos["pool"]]}], throttle=net.LOGS_THROTTLE)
    log(f"v4 position {pos['token_id']} in {pos['pool'][:12]}: liquidity changed in block {a} without a stored event, {len(got)} log")
    return sorted({l["transactionHash"].lower() for l in got})


def repair_negative_v4_positions(root, log=print, limit=4, rounds=3):
    """Find the liquidity changes behind every v4 position whose stored history goes below zero, read their
    transactions from the chain and merge them. Reads of old blocks are slow on the public RPC, so this is
    limited to a few positions per run. Returns {"found": n, "repaired": n, "left": [...], "txs": [...]}."""
    p = paths(root)
    neg = negative_v4_positions(p["store"])
    if not neg:
        return {"found": 0, "repaired": 0, "left": [], "txs": []}
    _, v4, _ = load_registries(p["state"])
    log(f"v4 positions with more liquidity removed than added: {len(neg)}")
    txs = []
    for pos in neg[:limit]:
        first = (v4.get(pos["pool"]) or {}).get("block") or pos["steps"][0][0] - 1
        for _ in range(rounds):
            found = find_missing_v4_change(pos, first, log)
            if not found:
                break
            add_transactions(root, found, log)
            txs += found
            again = [x for x in negative_v4_positions(p["store"]) if (x["pool"], x["tl"], x["tu"], x["token_id"]) == (pos["pool"], pos["tl"], pos["tu"], pos["token_id"])]
            if not again:
                break
            pos = again[0]
    left = negative_v4_positions(p["store"])
    return {"found": len(neg), "repaired": len(neg) - len(left), "left": [[x["pool"], x["token_id"]] for x in left[:20]], "txs": sorted(set(txs))}
