"""Open liquidity positions, read from the chain.

v3 NFT positions: NonfungiblePositionManager.positions(tokenId) for every existing token, then ownerOf for
the ones that hold liquidity. The first run scans every id; later runs re-read only the ids touched by new
events (every mint, increase, decrease and transfer is an event), and a full rescan is forced when the
state is older than FULL_RESCAN_DAYS.

v3 direct positions (minted on the pool by a contract, without an NFT): the key (owner, tickLower,
tickUpper) comes from Mint events, the liquidity from pool.positions(key) on chain.

v4 positions: the PoolManager event history is complete from its first block, so net liquidity per
(pool, owner, range) is the sum of its ModifyLiquidity deltas.

Every pool gets a coverage figure: the liquidity of the known positions that are in range, divided by the
pool's own liquidity() at the same block. 100% means no position is missing.
"""
from concurrent.futures import ThreadPoolExecutor

from . import chain, net, store
from . import config as C
from .keccak import keccak256, selector

FULL_RESCAN_DAYS = 7
SEL_POS = selector("positions(uint256)")
SEL_POOL_POS = selector("positions(bytes32)")
SEL_SUPPLY = selector("totalSupply()")


def _blk(b):
    return hex(b) if isinstance(b, int) else b


def _read_ids(ids, block):
    """{id: (t0, t1, fee, tl, tu, liq)} for ids that exist; ids that were burned are left out."""
    calls = [("eth_call", [{"to": C.V3_NFPM, "data": SEL_POS + hex(i)[2:].rjust(64, "0")}, _blk(block)]) for i in ids]
    out = {}
    for i, r in zip(ids, net.rpc_batch(calls)):
        if r and len(r) >= 2 + 64 * 8:
            w = lambda k: r[2 + 64 * k: 66 + 64 * k]  # noqa: E731
            s = lambda k: (int(w(k), 16) - (1 << 256)) if int(w(k), 16) >> 255 else int(w(k), 16)  # noqa: E731
            out[i] = ("0x" + w(2)[-40:], "0x" + w(3)[-40:], int(w(4), 16), s(5), s(6), int(w(7), 16))
    return out


def _parallel(fn, chunks, workers=3):
    out = [None] * len(chunks)

    def work(i):
        out[i] = fn(chunks[i])

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, range(len(chunks))))
    return out


def full_scan(block, log=print):
    supply = int(net.eth_call(C.V3_NFPM, SEL_SUPPLY, block), 16)
    found, start, step, empty = {}, 1, 6000, 0
    # ids are handed out in order: the scan ends when every token of totalSupply() has been seen, or after two
    # empty steps in a row (12,000 ids without a token)
    while empty < 2 and len(found) < supply:
        chunks = [list(range(a, min(a + 500, start + step))) for a in range(start, start + step, 500)]
        got = 0
        for part in _parallel(lambda ids: _read_ids(ids, block), chunks):
            found.update(part)
            got += len(part)
        start += step
        empty = empty + 1 if got == 0 else 0
        log(f"  nfpm scan: ids < {start}, {len(found)}/{supply} tokens")
    if abs(len(found) - supply) > max(50, supply * 0.002):
        raise RuntimeError(f"nfpm scan found {len(found)} tokens, totalSupply says {supply}")
    return found, max(found) if found else 0


def key_direct(owner, tl, tu):
    b = bytes.fromhex(owner[2:]) + (tl & 0xFFFFFF).to_bytes(3, "big") + (tu & 0xFFFFFF).to_bytes(3, "big")
    return keccak256(b).hex()


def read_direct(keys, block):
    """keys: [(pool, owner, tl, tu)] -> [liquidity or None]"""
    calls = [("eth_call", [{"to": p, "data": SEL_POOL_POS + key_direct(o, tl, tu)}, _blk(block)]) for p, o, tl, tu in keys]
    return [int(r[2:66], 16) if r and len(r) >= 66 else None for r in net.rpc_batch(calls)]


def update_v3(state_path, v3_pools, block, block_ts, touched_ids, direct_keys, touched_direct, log=print):
    """Returns the state dict: {"block", "ts", "full_ts", "max_id", "nft": {id: [pool, tl, tu, liq, owner]},
    "direct": {"pool|owner|tl|tu": liq}}. Only positions with liquidity are kept."""
    st = store.jload(state_path)
    by_key = {(p["t0"], p["t1"], p["fee"]): a for a, p in v3_pools.items()}
    full = st is None or block_ts - st.get("full_ts", 0) > FULL_RESCAN_DAYS * 86400
    if full:
        # the weekly scan of every id takes minutes, longer than a pinned block stays fast: it reads the latest
        # state, and what changed since the snapshot is read again at the next run's snapshot block
        block = "latest"
        found, max_id = full_scan(block, log)
        st = {"nft": {}, "direct": (st or {}).get("direct", {}), "max_id": max_id, "full_ts": block_ts}
        ids = sorted(found)
    else:
        ids = sorted(set(int(i) for i in touched_ids))
        found = {}
        for part in _parallel(lambda c: _read_ids(c, block), [ids[i:i + 500] for i in range(0, len(ids), 500)]):
            found.update(part)
        st["max_id"] = max([st.get("max_id", 0)] + ids)
    live = [i for i in ids if i in found and found[i][5] > 0]
    owners = {}
    for part in _parallel(lambda c: chain.owners_of(3, c, block), [live[i:i + 500] for i in range(0, len(live), 500)]):
        owners.update(part)
    unknown_pool = 0
    for i in ids:
        st["nft"].pop(str(i), None)
        f = found.get(i)
        if not f or f[5] == 0:
            continue
        pool = by_key.get((f[0], f[1], f[2]))
        if pool is None:
            unknown_pool += 1
            continue
        st["nft"][str(i)] = [pool, f[3], f[4], str(f[5]), owners.get(i)]
    # direct positions
    # every key on a full scan; otherwise the keys with an event since the last read and the keys never read
    seen = set(st.get("direct_seen", []))
    names = {"|".join(map(str, k)): k for k in direct_keys}
    want = sorted(set(direct_keys) if full else set(touched_direct) | {k for n, k in names.items() if n not in seen})
    for part_keys in [want[i:i + 2000] for i in range(0, len(want), 2000)]:
        for k, liq in zip(part_keys, read_direct(part_keys, block)):
            name = "|".join(map(str, k))
            if liq is None:
                continue      # no answer for this key: keep what was known and read it again next time
            seen.add(name)
            if liq:
                st["direct"][name] = str(liq)
            else:
                st["direct"].pop(name, None)
    st["direct_seen"] = sorted(seen)
    st["block"], st["ts"] = block, block_ts
    st["unknown_pool"] = unknown_pool
    store.jdump(state_path, st)
    log(f"positions v3: {'full scan' if full else str(len(ids)) + ' ids re-read'}, {len(st['nft'])} NFT positions with liquidity, "
        f"{len(st['direct'])} direct positions, {unknown_pool} NFTs of pools outside the registry")
    return st


def open_positions(st3, liq_rows, nft_owner4):
    """One list of open positions: {"ver","pool","tl","tu","liq","lp","kind"}. kind: nft or direct."""
    out = []
    for tid, (pool, tl, tu, liq, owner) in st3["nft"].items():
        out.append({"ver": 3, "pool": pool, "tl": tl, "tu": tu, "liq": int(liq), "lp": owner, "kind": "nft", "id": tid})
    for name, liq in st3["direct"].items():
        pool, owner, tl, tu = name.split("|")
        out.append({"ver": 3, "pool": pool, "tl": int(tl), "tu": int(tu), "liq": int(liq), "lp": owner, "kind": "direct", "id": None})
    net4 = {}
    for r in liq_rows:
        if r["ver"] == 4 and r["dliq"]:
            k = (r["pool"], r["owner"], r["tl"], r["tu"], r["token_id"])
            net4[k] = net4.get(k, 0) + r["dliq"]
    for (pool, owner, tl, tu, tid), liq in net4.items():
        if liq > 0:
            lp = nft_owner4.get(tid) if tid is not None else owner
            out.append({"ver": 4, "pool": pool, "tl": tl, "tu": tu, "liq": liq, "lp": lp or owner, "kind": "nft" if tid is not None else "direct",
                        "id": None if tid is None else str(tid)})
    return out


def coverage(positions, tick_now, liq_now):
    """{pool: (known in-range liquidity, pool liquidity, percent)}"""
    acc = {}
    for p in positions:
        t = tick_now.get(p["pool"])
        if t is not None and p["tl"] <= t < p["tu"]:
            acc[p["pool"]] = acc.get(p["pool"], 0) + p["liq"]
    out = {}
    for pool, L in liq_now.items():
        if L is None:
            continue
        k = acc.get(pool, 0)
        out[pool] = (k, L, (k / L * 100) if L else (100.0 if k == 0 else None))
    return out
