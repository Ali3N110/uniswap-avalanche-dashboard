"""First backfill, in resumable parts. Raw logs are cached under store/raw (not committed); every part can be
stopped and restarted and continues where it left off.

  python scripts/backfill.py plan          fix the block window (trade start block, backfill head)
  python scripts/backfill.py registry      v3 pools, v2 pairs (factory events, full history)
  python scripts/backfill.py v4            every PoolManager log since deployment (full v4 history)
  python scripts/backfill.py v3            every log of every v3 factory pool since the trade start block
  python scripts/backfill.py nfpm          v3 position manager logs since the trade start block
  python scripts/backfill.py v2            logs of v2 pairs that hold reserves, since the trade start block
"""
import calendar
import gzip
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uni import config as C  # noqa: E402
from uni import net  # noqa: E402
from uni.decode import decode  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "store", "raw")
STATE = os.path.join(ROOT, "state")
KEEP = ("address", "topics", "data", "blockNumber", "timeStamp", "logIndex", "transactionHash", "transactionIndex")


def jload(path, default=None):
    if not os.path.exists(path):
        return default
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def jdump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    op = gzip.open if path.endswith(".gz") else open
    with op(path + ".tmp", "wt", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def slim(l):
    return {k: l[k] for k in KEEP}


def fetch_to_file(path, frm, to, address=None, topic0=None, repair=True):
    """Stream one query into a gzip JSONL file, atomically. Returns the number of logs."""
    if os.path.exists(path):
        return -1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    n = 0
    with gzip.open(path + ".tmp", "wt", encoding="utf-8") as f:
        for page in net.routescan_iter(frm, to, address, topic0):
            if repair:
                net.repair_logs(page)
            for l in page:
                f.write(json.dumps(slim(l), separators=(",", ":")) + "\n")
            n += len(page)
    os.replace(path + ".tmp", path)
    return n


def read_raw(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def plan():
    p = os.path.join(STATE, "window.json")
    w = jload(p)
    if w:
        print("window already fixed:", w)
        return w
    ts = calendar.timegm(time.strptime(C.TRADE_START, "%Y-%m-%d"))
    head = net.head_block()
    w = {"trade_start": C.TRADE_START, "trade_start_block": net.block_at(ts, 1, head), "backfill_head": head - C.SAFE_LAG_BLOCKS,
         "backfill_head_ts": net.block_ts(head - C.SAFE_LAG_BLOCKS)}
    assert net.block_ts(w["trade_start_block"]) >= ts > net.block_ts(w["trade_start_block"] - 1)
    jdump(p, w)
    print("window:", w)
    return w


def registry():
    w = plan()
    head = w["backfill_head"]
    # v3 pools: every PoolCreated the factory ever emitted
    p3 = os.path.join(RAW, "v3_factory.jsonl.gz")
    n = fetch_to_file(p3, 0, head, C.V3_FACTORY, C.TOPIC["v3_created"])
    pools = {}
    for l in read_raw(p3):
        k, r = decode(l)
        assert k == "v3_created" and r["addr"] == C.V3_FACTORY, l
        pools[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "fee": r["fee"], "sp": r["spacing"], "block": r["block"], "ts": r["ts"]}
    jdump(os.path.join(STATE, "v3_pools.json"), pools)
    print("v3 pools:", len(pools), "(fetched" if n >= 0 else "(cached", ")")
    # v2 pairs
    p2 = os.path.join(RAW, "v2_factory.jsonl.gz")
    n = fetch_to_file(p2, 0, head, C.V2_FACTORY, C.TOPIC["v2_created"])
    pairs = {}
    for l in read_raw(p2):
        k, r = decode(l)
        assert k == "v2_created" and r["addr"] == C.V2_FACTORY, l
        pairs[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "block": r["block"], "ts": r["ts"], "i": r["index"]}
    # The factory counts its pairs, so the list can be proven complete. Routescan missed one PairCreated
    # log (pair 87) on 2026-12-27; any gap is filled from the chain itself (creation block unknown).
    from uni.keccak import selector
    n_chain = int(net.eth_call(C.V2_FACTORY, C.SEL["allPairsLength"], head), 16)
    have = {v["i"] for v in pairs.values()}
    filled = 0
    for i in range(1, n_chain + 1):
        if i in have:
            continue
        a = "0x" + net.eth_call(C.V2_FACTORY, selector("allPairs(uint256)") + hex(i - 1)[2:].rjust(64, "0"))[-40:]
        t0 = "0x" + net.eth_call(a, C.SEL["token0"])[-40:]
        t1 = "0x" + net.eth_call(a, C.SEL["token1"])[-40:]
        pairs[a] = {"t0": t0, "t1": t1, "block": None, "ts": None, "i": i, "from_chain": True}
        filled += 1
    assert len(pairs) == n_chain, (len(pairs), n_chain)
    jdump(os.path.join(STATE, "v2_pairs.json.gz"), pairs)
    print("v2 pairs:", len(pairs), "= allPairsLength", n_chain, "| filled from chain:", filled)


def v4():
    w = plan()
    head = w["backfill_head"]
    first = jload(os.path.join(STATE, "v4_first_block.json"))
    if not first:
        r = net._rs_page(0, head, C.V4_POOLMANAGER, None, 1)
        first = int(r[0]["blockNumber"], 16)
        jdump(os.path.join(STATE, "v4_first_block.json"), first)
    # Topic scans (an address-only scan of the PoolManager over its whole history takes many hours at Routescan).
    # Initialize and ModifyLiquidity: full history, so every position can be replayed. Swaps and the rest: from the
    # trade start block, like v3 and v2.
    start = w["trade_start_block"]
    total = 0
    for name, frm, step in (("v4_init", first, 10_000_000), ("v4_modify", first, 2_000_000), ("v4_swap", start, 500_000),
                            ("v4_donate", start, 10_000_000), ("v4_protocol_fee", start, 10_000_000)):
        for a in range(frm, head + 1, step):
            b = min(a + step - 1, head)
            path = os.path.join(RAW, "v4", f"{name}-{a}-{b}.jsonl.gz")
            t = time.time()
            n = fetch_to_file(path, a, b, C.V4_POOLMANAGER, C.TOPIC[name])
            if n >= 0:
                total += n
                print(f"{name} {a}-{b}: {n} logs in {time.time() - t:.0f}s", flush=True)
    print("v4 done, new logs:", total)


def _pool_swaps(frm, to, pool):
    """One Routescan page (up to 1000 logs, oldest first) of the v4 Swap logs of one pool in a block range."""
    q = (f"module=logs&action=getLogs&fromBlock={frm}&toBlock={to}&page=1&offset=1000&address={C.V4_POOLMANAGER}"
         f"&topic0={C.TOPIC['v4_swap']}&topic0_1_opr=and&topic1={pool}")
    for attempt in range(6):
        net.STATS["routescan"] += 1
        j = net.http_json(f"{net.ROUTESCAN}?{q}", throttle=net.RS_THROTTLE)
        r = j.get("result")
        if isinstance(r, list):
            return [l for l in r if len(l.get("topics") or []) > 1 and l["topics"][1].lower() == pool]
        if "No records" in str(r or j.get("message")):
            return []
        time.sleep(3 * (attempt + 1))
    raise net.FetchError(f"routescan: {str(j)[:200]}")


def _last_swap_before(pool, first, start):
    """The last Swap log of a v4 pool before block `start`, or None. Most pools have fewer than 1000 swaps in
    their whole earlier life, so one query answers; a busy pool is searched in windows that grow backwards
    from the trade start, paging forward inside the first window that holds a swap."""
    logs = _pool_swaps(first, start - 1, pool)
    if len(logs) < 1000:
        return logs[-1] if logs else None
    for width in (20_000, 200_000, 2_000_000, start - first):
        frm = max(first, start - width)
        logs = _pool_swaps(frm, start - 1, pool)
        while len(logs) == 1000:
            nxt = _pool_swaps(net._hx(logs[-1]["blockNumber"]), start - 1, pool)
            if not nxt or (nxt[-1]["transactionHash"], nxt[-1]["logIndex"]) == (logs[-1]["transactionHash"], logs[-1]["logIndex"]):
                break
            logs = nxt
        if logs:
            return logs[-1]
    return None


def v4seed(workers=2):
    """sqrtPriceX96 just before the trade start block for every v4 pool that then held liquidity or changes its
    liquidity later: the price after the pool's last swap before that block, or its Initialize price when it
    never traded before. Routescan only finds the log; the price is decoded from the transaction's RPC receipt.
    The pipeline needs it to value v4 liquidity changes and positions until the pool's first swap inside the
    window. (Reading getSlot0 at the old block gives the same number but takes hours on the public RPC; the
    pools that were read that way are compared at the end.)"""
    w = plan()
    start = w["trade_start_block"]
    first = jload(os.path.join(STATE, "v4_first_block.json"))
    d = os.path.join(RAW, "v4")
    init, liq, touched = {}, {}, set()
    for f in sorted(os.listdir(d)):
        if f.startswith("v4_init-"):
            for l in read_raw(os.path.join(d, f)):
                if net._hx(l["blockNumber"]) < start:
                    init[l["topics"][1].lower()] = l
        elif f.startswith("v4_modify-"):
            for l in read_raw(os.path.join(d, f)):
                k, r = decode(l)
                if k != "v4_modify":
                    continue
                if r["block"] < start:
                    liq[r["pool"]] = liq.get(r["pool"], 0) + r["dliq"]
                else:
                    touched.add(r["pool"])
    need = sorted(p for p in init if liq.get(p, 0) > 0 or p in touched)
    cand_path = os.path.join(RAW, "v4_seed_logs.json")
    cand = jload(cand_path, {})
    todo = [p for p in need if p not in cand]
    print(f"v4 pools created before the window: {len(init)}; need a price at block {start - 1}: {len(need)}; to look up: {len(todo)}", flush=True)
    lock = threading.Lock()
    t0 = time.time()

    def work(p):
        l = _last_swap_before(p, first, start)
        with lock:
            cand[p] = slim(l) if l else None
            if len(cand) % 100 == 0:
                jdump(cand_path, cand)
                print(f"  {len(cand)}/{len(need)} pools, {time.time() - t0:.0f}s", flush=True)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, todo))
    jdump(cand_path, cand)
    src = {p: (cand[p] or init[p]) for p in need}
    txs = sorted({l["transactionHash"].lower() for l in src.values()})
    recs = {}
    for i in range(0, len(txs), 40):
        part = txs[i:i + 40]
        for t, rec in zip(part, net.rpc_batch([("eth_getTransactionReceipt", [t]) for t in part], size=40, allow_error=False)):
            if not rec or net._hx(rec["status"]) != 1:
                raise net.FetchError(f"v4seed: no successful receipt for {t}")
            recs[t] = rec
    seeds, n_swap, n_init = {}, 0, 0
    for p, l in src.items():
        rec = recs[l["transactionHash"].lower()]
        hit = [x for x in rec["logs"] if net._hx(x["logIndex"]) == net._hx(l["logIndex"])]
        if not hit:
            raise net.FetchError(f"v4seed: log {l['transactionHash']}:{l['logIndex']} is not in the receipt")
        x = hit[0]
        kind, r = decode({"address": x["address"].lower(), "topics": [t.lower() for t in x["topics"]], "data": x["data"],
                          "blockNumber": x["blockNumber"], "timeStamp": "0x0", "logIndex": x["logIndex"], "transactionHash": x["transactionHash"]})
        if kind not in ("v4_swap", "v4_init") or r["pool"] != p or x["address"].lower() != C.V4_POOLMANAGER or r["block"] >= start:
            raise net.FetchError(f"v4seed: unexpected log for pool {p}: {kind}")
        seeds[p] = str(r["sqrtp"])
        n_swap += kind == "v4_swap"
        n_init += kind == "v4_init"
    jdump(os.path.join(STATE, "v4_seed_prices.json"), seeds)
    print(f"v4 seeds: {len(seeds)} ({n_swap} from the last swap before the window, {n_init} from Initialize)")
    arch = jload(os.path.join(RAW, "v4_seed_archive.json"), {})
    both = [p for p in arch if p in seeds and arch[p] != "0"]
    same = sum(1 for p in both if arch[p] == seeds[p])
    print(f"compared with getSlot0 read at block {start - 1}: {same} of {len(both)} equal")
    jdump(os.path.join(STATE, "v4_seed_check.json"), {"block": start - 1, "pools_read_with_getSlot0": len(both), "equal": same,
                                                     "different": [p for p in both if arch[p] != seeds[p]][:20]})


def v3(workers=2):
    w = plan()
    start, head = w["trade_start_block"], w["backfill_head"]
    pools = jload(os.path.join(STATE, "v3_pools.json"))
    todo = [p for p in pools if not os.path.exists(os.path.join(RAW, "v3", p + ".jsonl.gz"))]
    print(f"v3: {len(todo)} of {len(pools)} pools to fetch, blocks {start}-{head}", flush=True)
    done = {"n": 0, "logs": 0}
    lock = threading.Lock()
    t0 = time.time()

    def work(p):
        frm = max(start, pools[p]["block"])
        n = fetch_to_file(os.path.join(RAW, "v3", p + ".jsonl.gz"), frm, head, p) if frm <= head else 0
        with lock:
            done["n"] += 1
            done["logs"] += max(n, 0)
            if done["n"] % 100 == 0:
                print(f"  {done['n']}/{len(todo)} pools, {done['logs']} logs, {time.time() - t0:.0f}s", flush=True)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, todo))
    print("v3 done:", done, f"{time.time() - t0:.0f}s")


def nfpm():
    w = plan()
    start, head = w["trade_start_block"], w["backfill_head"]
    step = 1000000
    for a in range(start, head + 1, step):
        b = min(a + step - 1, head)
        n = fetch_to_file(os.path.join(RAW, "nfpm", f"nfpm-{a}-{b}.jsonl.gz"), a, b, C.V3_NFPM)
        if n >= 0:
            print(f"nfpm {a}-{b}: {n} logs", flush=True)
    print("nfpm done")


def v2(workers=2):
    w = plan()
    start, head = w["trade_start_block"], w["backfill_head"]
    live = jload(os.path.join(STATE, "v2_live_pairs.json"))
    if live is None:
        # reserves are read at the latest block: calls pinned to an old block are far slower on the public RPC
        from uni import chain
        pairs = jload(os.path.join(STATE, "v2_pairs.json.gz"))
        live = {a: [str(r[0]), str(r[1]), r[2]] for a, r in chain.v2_reserves_latest(pairs).items()}
        jdump(os.path.join(STATE, "v2_live_pairs.json"), live)
    print("v2 pairs with both reserves non-zero:", len(live), flush=True)
    # Nearly every pair holds dust on both sides, so reserves alone do not narrow the scope. The backfill takes
    # the pairs that hold a trusted token worth at least V2_BACKFILL_MIN_USD: only those can be valued at all.
    scope = jload(os.path.join(STATE, "v2_scope.json"))
    if scope is None:
        from uni import chain, external
        pairs = jload(os.path.join(STATE, "v2_pairs.json.gz"))
        meta = chain.token_meta(sorted(t for t in C.TRUSTED if t != C.NATIVE))
        px = external.llama_prices(sorted(C.TRUSTED))
        scope = {}
        for a, r in live.items():
            best = 0.0
            for t, res in ((pairs[a]["t0"], int(r[0])), (pairs[a]["t1"], int(r[1]))):
                dec = (meta.get(t) or {}).get("dec")
                usd = 1.0 if t in C.STABLES else (px.get(t) or {}).get("price")
                if t in C.TRUSTED and dec is not None and usd:
                    best = max(best, res / 10 ** dec * usd)
            if best >= C.V2_BACKFILL_MIN_USD:
                scope[a] = round(best, 2)
        jdump(os.path.join(STATE, "v2_scope.json"), scope)
    print(f"v2 pairs holding at least ${C.V2_BACKFILL_MIN_USD} of a trusted token: {len(scope)}", flush=True)
    d2 = os.path.join(RAW, "v2")
    for f in (os.listdir(d2) if os.path.isdir(d2) else []):     # files of an earlier, wider scope
        if f.split(".")[0] not in scope:
            os.remove(os.path.join(d2, f))
    todo = [p for p in scope if not os.path.exists(os.path.join(RAW, "v2", p + ".jsonl.gz"))]

    def work(p):
        fetch_to_file(os.path.join(RAW, "v2", p + ".jsonl.gz"), start, head, p)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, todo))
    print("v2 done:", len(todo), "pairs fetched")


def relevant_fn():
    """Emitters whose logs are kept from a receipt: every v3 factory pool, every v2 factory pair and the
    fixed Uniswap contracts."""
    keep = set(jload(os.path.join(STATE, "v3_pools.json"))) | set(jload(os.path.join(STATE, "v2_pairs.json.gz")))
    keep |= {C.V3_FACTORY, C.V2_FACTORY, C.V3_NFPM, C.V4_POOLMANAGER, C.V4_POSM}
    return keep.__contains__


def raw_files():
    out = []
    for sub in ("v3", "nfpm", "v4", "v2", "posm"):   # posm: a v4 position NFT can change hands without any PoolManager log
        d = os.path.join(RAW, sub)
        if os.path.isdir(d):
            out += [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl.gz")]
    return out


def receipts(loop=False):
    """Fetch the receipt of every transaction found so far. With `loop`, keep going until the discovery
    parts have finished (run it next to them)."""
    from uni import receipts as R
    cache = R.Cache(os.path.join(RAW, "receipts"))
    rel = relevant_fn()
    scanned = set()
    while True:
        files = [f for f in raw_files() if f not in scanned]
        todo = []
        seen = set()
        for f in files:
            for l in read_raw(f):
                t = l["transactionHash"].lower()
                if t not in cache.have and t not in seen:
                    seen.add(t)
                    todo.append((net._hx(l["blockNumber"]), t))
            scanned.add(f)
        if todo:
            # v4 history before the trade window first (small, needed to replay positions), then newest first,
            # so the most recent days are complete at any moment
            start = plan()["trade_start_block"]
            todo.sort(key=lambda x: (0, 0) if x[0] < start else (1, -x[0]))
            todo = [t for _, t in todo]
            t0 = time.time()
            print(f"receipts: {len(todo)} to fetch ({len(cache.have)} cached)", flush=True)

            def on_batch(i, n, recs):
                cache.add(recs)
                if i % 250 == 0:
                    print(f"  {i}/{n} batches, {time.time() - t0:.0f}s, retries {net.STATS['retries']}", flush=True)

            # RECEIPT_ENDPOINTS="url|workers|interval,url|workers|interval" spreads the download over several nodes
            eps = [(u, int(n), float(iv)) for u, n, iv in (e.split("|") for e in os.environ.get("RECEIPT_ENDPOINTS", "").split(",") if e)]
            R.fetch(todo, rel, workers=int(os.environ.get("RECEIPT_WORKERS", "3")), on_batch=on_batch, keep=False, endpoints=eps or None)
            cache.flush()
        elif not loop or os.path.exists(os.path.join(RAW, "discovery.done")):
            if not [f for f in raw_files() if f not in scanned]:
                break
        else:
            time.sleep(30)
    print("receipts done:", len(cache.have))


def done():
    open(os.path.join(RAW, "discovery.done"), "w").close()


def direct():
    """Positions opened on a v3 pool without the position manager before the trade window (vaults, market
    makers). For the pools listed in state/coverage_gaps.json their Mint logs are searched at Routescan from
    the pool's creation to the trade start. The result is only a list of candidate keys
    (pool, owner, tickLower, tickUpper): build_data.py reads the liquidity of every key from the pool itself."""
    start = plan()["trade_start_block"]
    pools = jload(os.path.join(STATE, "v3_pools.json"))
    gaps = jload(os.path.join(STATE, "coverage_gaps.json"), [])
    path = os.path.join(STATE, "v3_direct_keys.json")
    keys = {tuple(k) for k in jload(path, [])}
    s24 = lambda t: (int(t, 16) + 2 ** 255) % 2 ** 256 - 2 ** 255  # noqa: E731 topics are sign-extended to 256 bits
    for p in gaps:
        if p not in pools or pools[p]["block"] >= start:
            continue
        n = m = 0
        step = 2000000    # one query over the whole life of a busy pool does not come back
        for a in range(pools[p]["block"], start, step):
            b = min(a + step, start) - 1
            raw = os.path.join(RAW, "direct", f"{p}-{a}-{b}.jsonl.gz")
            # no repair against receipts: a listed log only names a candidate key, the chain decides
            fetch_to_file(raw, a, b, p, C.TOPIC["v3_mint"], repair=False)
            for l in read_raw(raw):
                n += 1
                owner = "0x" + l["topics"][1][-40:].lower()
                if owner != C.V3_NFPM:
                    m += 1
                    keys.add((p, owner, s24(l["topics"][2]), s24(l["topics"][3])))
        print(f"direct {p}: {n} mint logs before the window, {m} without the position manager", flush=True)
    jdump(path, sorted(keys))
    print("direct position keys:", len(keys))


def posm():
    """v4 PositionManager NFT transfers, full history, so a position NFT that changed hands is attributed
    to its holder at each event."""
    w = plan()
    first = jload(os.path.join(STATE, "v4_first_block.json"))
    n = fetch_to_file(os.path.join(RAW, "posm", f"posm-{first}-{w['backfill_head']}.jsonl.gz"), first, w["backfill_head"],
                      C.V4_POSM, C.TOPIC["erc721_transfer"])
    print("posm transfer logs:", n)


def merge():
    """Receipts -> monthly store files, streaming (one UTC day of receipts in memory at a time).
    Also compares what Routescan listed with what the receipts hold."""
    import shutil
    from uni import chain, ingest, store, sync
    from uni import receipts as R
    w = plan()
    store_dir = os.path.join(ROOT, "store")
    ts_of, rs_keys = {}, set()

    import zlib

    def key(tx, li, addr, topics, data):
        """Compact key of one log: first 64 bits of the transaction hash, the log index and a checksum of
        its content (emitter, topics, data). Two sources agree on a log only when all three are equal."""
        data = data if data and data != "0x" else ""    # empty data comes as "" from Routescan and "0x" from the RPC
        c = zlib.crc32(f"{addr}|{','.join(topics)}|{data}".lower().encode())
        return (int(tx[2:18], 16) << 56) | (li << 32) | c

    for f in raw_files():
        for l in read_raw(f):
            ts_of[net._hx(l["blockNumber"])] = net._hx(l["timeStamp"])
            rs_keys.add(key(l["transactionHash"].lower(), net._hx(l["logIndex"]), l["address"], l["topics"], l["data"]))
    print("routescan logs:", len(rs_keys), "blocks:", len(ts_of), flush=True)

    # pass 1: bucket receipts by UTC day on disk; collect NFT transfers and the NFT ids that appear
    bdir = os.path.join(RAW, "buckets")
    shutil.rmtree(bdir, ignore_errors=True)
    os.makedirs(bdir)
    buf, buffered, n = {}, 0, 0
    nft, ids3, minted3 = [], set(), set()
    t_transfer = C.TOPIC["erc721_transfer"]
    t_nfpm = {C.TOPIC["nfpm_inc"], C.TOPIC["nfpm_dec"], C.TOPIC["nfpm_collect"]}

    def flush():
        for day, lines in buf.items():
            with open(os.path.join(bdir, day + ".jsonl"), "a", encoding="utf-8") as f:
                f.writelines(lines)
        buf.clear()

    orphans = 0
    for rec in R.Cache(os.path.join(RAW, "receipts")):
        if rec["block"] not in ts_of:
            # fetched for a discovery query that is no longer part of the backfill (no listed log in this block)
            orphans += 1
            continue
        day = store.day_of(ts_of[rec["block"]])
        buf.setdefault(day, []).append(json.dumps(rec, separators=(",", ":")) + "\n")
        buffered += 1
        n += 1
        if buffered >= 40000:
            flush()
            buffered = 0
        if rec["status"] != 1:
            continue
        for l in rec["logs"]:
            if l["a"] == C.V3_NFPM and l["t"]:
                if l["t"][0] == t_transfer and len(l["t"]) == 4:
                    tid = int(l["t"][3], 16)
                    frm = "0x" + l["t"][1][-40:]
                    nft.append({"block": rec["block"], "ts": ts_of[rec["block"]], "tx": rec["tx"], "li": l["li"], "ver": 3, "token_id": tid,
                                "frm": frm, "to": "0x" + l["t"][2][-40:]})
                    if frm == C.NATIVE:
                        minted3.add(tid)
                elif l["t"][0] in t_nfpm:
                    ids3.add(int(l["t"][1], 16))
            elif l["a"] == C.V4_POSM and l["t"] and l["t"][0] == t_transfer and len(l["t"]) == 4:
                nft.append({"block": rec["block"], "ts": ts_of[rec["block"]], "tx": rec["tx"], "li": l["li"], "ver": 4,
                            "token_id": int(l["t"][3], 16), "frm": "0x" + l["t"][1][-40:], "to": "0x" + l["t"][2][-40:]})
    flush()
    days = sorted(f[:-6] for f in os.listdir(bdir))
    print(f"receipts bucketed: {n} into {len(days)} days; NFT transfers {len(nft)}; receipts outside the discovery scope skipped: {orphans}", flush=True)
    nft.sort(key=lambda e: (e["block"], e["li"]))
    need = sorted(ids3 - minted3)
    owner_now = {}
    print(f"ownerOf for {len(need)} v3 position NFTs minted before the data starts", flush=True)
    for i in range(0, len(need), 2000):
        for t, o in chain.owners_of(3, need[i:i + 2000]).items():
            if o:
                owner_now[f"3:{t}"] = o

    for t in ("swaps", "liquidity"):
        for m in store.months_present(store_dir, t):
            os.remove(store.path(store_dir, t, m))
    v3p, _, v2p = sync.load_registries(STATE)
    live2 = set(jload(os.path.join(STATE, "v2_scope.json")) or {})
    # v2 scope of the first backfill: pairs that held a trusted token worth at least V2_BACKFILL_MIN_USD when it
    # ran. Events of other pairs that happen to sit in a fetched receipt are left out, so the rule is the same
    # for every pair.
    ctx = ingest.Context(v3p, {}, {a: v2p[a] for a in live2 if a in v2p}, ts_of)
    in_scope = matched = 0
    missed_by_emitter, missed_examples = {}, []
    writers, counts, src = {}, {"swaps": 0, "liquidity": 0}, {}
    misc = []

    def out(table, rows):
        for r in rows:
            m = store.month_of(r["ts"])
            if (table, m) not in writers:
                for (t2, m2) in [k for k in writers if k[0] == table and k[1] != m]:
                    writers.pop((t2, m2)).close()
                writers[(table, m)] = store.MonthWriter(store_dir, table, m)
            writers[(table, m)].write(r)
            counts[table] += 1

    start = w["trade_start_block"]
    pm_full = {C.TOPIC["v4_init"], C.TOPIC["v4_modify"]}
    pm_window = {C.TOPIC["v4_swap"], C.TOPIC["v4_donate"], C.TOPIC["v4_protocol_fee"]}

    def scanned(l, block):
        """Receipt logs that the discovery queries of this backfill should also have returned."""
        a, t0 = l["a"], (l["t"][0] if l["t"] else None)
        if a == C.V4_POOLMANAGER:
            return t0 in pm_full or (t0 in pm_window and block >= start)
        if a == C.V4_POSM:
            return t0 == t_transfer
        return block >= start and (a == C.V3_NFPM or a in v3p or a in live2)

    seed4 = {p: int(v) for p, v in (jload(os.path.join(STATE, "v4_seed_prices.json")) or {}).items() if int(v)}
    seeded = False
    dropped = {"swaps_before_window": 0, "v3_v2_liquidity_before_window": 0}
    for day in days:
        with open(os.path.join(bdir, day + ".jsonl"), encoding="utf-8") as f:
            recs = [json.loads(line) for line in f]
        if not seeded and day >= w["trade_start"]:
            # from here on v4 liquidity changes are valued: start from the pool prices read on chain just
            # before the trade start block (Initialize and Swap events inside the window take over from there)
            ctx.v4_sqrtp = dict(seed4)
            seeded = True
        # block order, then position inside the block (log indexes are block-wide)
        recs.sort(key=lambda r: (r["block"], r["logs"][0]["li"] if r["logs"] else 0))
        for rec in recs:
            if rec["status"] == 1:
                for l in rec["logs"]:
                    if scanned(l, rec["block"]):
                        in_scope += 1
                        if key(rec["tx"], l["li"], l["a"], l["t"], l["d"]) in rs_keys:
                            matched += 1
                        else:
                            e = "v3 pool" if l["a"] in v3p else ("v2 pair" if l["a"] in live2 else l["a"])
                            missed_by_emitter[e] = missed_by_emitter.get(e, 0) + 1
                            if len(missed_examples) < 8:
                                missed_examples.append([rec["tx"], l["li"], l["a"]])
            ingest.process(rec, ctx)
        # Scope. Before the trade start block only v4 liquidity changes are kept (full history, needed to replay
        # positions); they carry no token amounts because the pool price at that time is not tracked. Swaps
        # and v3/v2 events that happen to sit in those old receipts are dropped, so every dataset starts clean.
        if day <= w["trade_start"]:
            n_sw, n_lq = len(ctx.swaps), len(ctx.liq)
            ctx.swaps = [r for r in ctx.swaps if r["block"] >= start]
            ctx.liq = [r for r in ctx.liq if r["block"] >= start or r["ver"] == 4]
            dropped["swaps_before_window"] += n_sw - len(ctx.swaps)
            dropped["v3_v2_liquidity_before_window"] += n_lq - len(ctx.liq)
            for r in ctx.liq:
                if r["block"] < start:
                    r["a0"] = r["a1"] = None
            ctx.misc = [m for m in ctx.misc if m["block"] >= start]
        for k2, v in ingest.resolve_lp(ctx.liq, nft, owner_now).items():
            src[k2] = src.get(k2, 0) + v
        ctx.swaps.sort(key=lambda r: (r["block"], r["li"]))
        ctx.liq.sort(key=lambda r: (r["block"], r["li"]))
        out("swaps", ctx.swaps)
        out("liquidity", ctx.liq)
        misc += ctx.misc
        ctx.swaps.clear()
        ctx.liq.clear()
        ctx.misc.clear()
        ctx.nft.clear()
        if day[-2:] in ("01", "15"):
            print(f"  {day}: swaps {counts['swaps']}, liquidity {counts['liquidity']} (cumulative)", flush=True)
    for wr in writers.values():
        wr.close()
    v3p.update(ctx.new_v3)
    v2p.update(ctx.new_v2)
    store.jdump(os.path.join(store_dir, "nft_transfers.json.gz"), nft)
    store.jdump(os.path.join(store_dir, "owners.json.gz"), owner_now)
    store.jdump(os.path.join(store_dir, "misc.json.gz"), sorted(misc, key=lambda e: (e["block"], e["li"])))
    store.jdump(os.path.join(STATE, "v3_pools.json"), v3p)
    store.jdump(os.path.join(STATE, "v4_pools.json"), ctx.new_v4)
    store.jdump(os.path.join(STATE, "v2_pairs.json.gz"), v2p)
    summary = {"swaps": counts["swaps"], "liquidity": counts["liquidity"], "stats": ctx.stats, "lp_source": src, "v4_pools": len(ctx.new_v4),
               "new_v3": len(ctx.new_v3), "new_v2": len(ctx.new_v2), "receipts": n, "window": w, "dropped_out_of_scope": dropped,
               "v4_seed_prices": len(seed4),
               "routescan_vs_receipts": {
                   "routescan_logs": len(rs_keys), "receipt_logs_in_scope": in_scope, "phantom_at_routescan": len(rs_keys) - matched,
                   "missing_at_routescan": in_scope - matched, "missing_by_emitter": missed_by_emitter, "missing_examples": missed_examples,
                   "note": "A log counts as the same only when transaction, log index, emitter, topics and data are all equal. "
                           "phantom = listed by Routescan but absent from the RPC receipt, or part of a failed transaction (never stored). "
                           "missing = present in the RPC receipt of a transaction Routescan did list, but not returned by the Routescan query (stored)."}}
    jdump(os.path.join(STATE, "backfill_report.json"), summary)
    jdump(os.path.join(STATE, "checkpoint.json"), {"block": w["backfill_head"], "ts": w["backfill_head_ts"]})
    shutil.rmtree(bdir, ignore_errors=True)
    print(json.dumps(summary, indent=1)[:3500])


if __name__ == "__main__":
    for cmd in sys.argv[1:]:
        {"plan": plan, "registry": registry, "v4": v4, "v4seed": v4seed, "direct": direct, "v3": v3, "nfpm": nfpm, "v2": v2, "done": done, "posm": posm, "merge": merge,
         "receipts": receipts, "receipts-loop": lambda: receipts(True)}[cmd]()
        print("stats", net.STATS, flush=True)
