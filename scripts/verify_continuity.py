"""Swap chain test: a completeness proof for swaps that leans on the pools' own arithmetic.

A v3 or v4 Swap event carries the pool price and the in-range liquidity after the swap. When two consecutive
stored swaps of a pool report the same liquidity, the second one started exactly at the price the first one
ended at, so the amount it paid out follows from the two prices and the liquidity (the pool's own formula,
SqrtPriceMath, in whole numbers). A swap missing from the store between the two would break that equation.

Every pair of consecutive swaps is put in one of four groups:
  tested   same liquidity, the paid-out amount matches the two prices: nothing is missing between them
  open     the liquidity changed (a position was added or removed, or the swap crossed a tick): not testable here
  crossed  same liquidity, but the amount does not match. That happens when a swap passes through a whole
           position of somebody else (a range order) and ends at the same liquidity, and it would also happen
           if a swap were missing. Each such pair is settled on chain: the pool price one block before the
           second swap must be the price the last stored swap before that block ended at, and the pool's Swap
           logs in the block of the second swap must be the ones in the store.
  broken   the chain disagrees: an event is missing from the store

A broken pair is repaired from the chain: the pool's Swap logs between the two swaps are read with
eth_getLogs, transactions the store does not hold are fetched and merged, and the test runs once more.
The check fails only when a pair is still broken after that.

Usage: python scripts/verify_continuity.py [--no-chain] [--no-repair]   writes state/check_continuity.json
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uni import chain, net, store, sync  # noqa: E402
from uni import config as C  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE, STATE = os.path.join(ROOT, "store"), os.path.join(ROOT, "state")
Q96 = 1 << 96
CACHE = os.path.join(STATE, "continuity_settled.json")


def expected_out(prev_sp, sp, liq):
    """(token index paid out, amount, slack) for a move from prev_sp to sp at constant liquidity, rounded down
    like the pool. slack: what one unit of the price is worth, because an exact-output swap pays exactly what
    was asked for, which can be a little less than the two rounded prices imply."""
    if sp < prev_sp:
        return 1, liq * (prev_sp - sp) // Q96, liq // Q96 + 2
    if sp > prev_sp:
        return 0, (liq * Q96 * (sp - prev_sp) // sp) // prev_sp, liq * Q96 // (sp * prev_sp) + 2
    return None, 0, 2


def scan(hooked):
    last = {}                       # pool -> (sqrtp, liq, block)
    n = {v: {"links": 0, "tested": 0, "open": 0, "crossed": 0} for v in (3, 4)}
    usd = {"tested": 0.0, "open": 0.0, "crossed": 0.0}
    cand, hook_skipped, first_block, last_block = [], 0, None, None
    for m in store.months_present(STORE, "swaps"):
        for r in store.iter_month(STORE, "swaps", m):
            v = r["ver"]
            if v not in (3, 4) or r["sqrtp"] is None or r["liq"] is None:
                continue
            if v == 4 and r["pool"] in hooked:
                hook_skipped += 1       # a hook can change what the swapper pays or receives, so the amounts prove nothing
                continue
            first_block = first_block or r["block"]
            last_block = r["block"]
            pool, sp, liq = r["pool"], r["sqrtp"], r["liq"]
            prev = last.get(pool)
            last[pool] = (sp, liq, r["block"])
            if prev is None:
                continue
            c = n[v]
            c["links"] += 1
            val = r["usd"] or 0.0
            if liq != prev[1] or liq == 0:
                c["open"] += 1
                usd["open"] += val
                continue
            side, exp, slack = expected_out(prev[0], sp, liq)
            got = -(r["a1"] if side == 1 else r["a0"]) if side is not None else 0
            other_ok = side is None or (r["a0"] if side == 1 else r["a1"]) >= 0
            if side is None or (other_ok and exp - slack <= got <= exp + 2):
                c["tested"] += 1
                usd["tested"] += val
            else:
                c["crossed"] += 1
                usd["crossed"] += val
                cand.append({"ver": v, "pool": pool, "block": r["block"], "li": r["li"], "tx": r["tx"], "expected": str(exp), "got": str(got),
                             "usd": round(val, 2), "prev_block": prev[2], "prev_sqrtp": str(prev[0])})
    return n, usd, cand, hook_skipped, first_block, last_block


def settle(cand, log=print):
    """Settle candidates on chain. Returns {key: {"ok": bool, "why": str}} for the ones it could read."""
    want = {(c["pool"], c["block"]) for c in cand}
    in_block, before = {}, {}       # (pool, block) -> [li of stored swaps]; (pool, block) -> sqrtp of the last stored swap in an earlier block
    last = {}
    for m in store.months_present(STORE, "swaps"):
        for r in store.iter_month(STORE, "swaps", m):
            if r["ver"] not in (3, 4) or r["sqrtp"] is None:
                continue
            k = (r["pool"], r["block"])
            if k in want:
                if k not in in_block:
                    in_block[k] = []
                    before[k] = last.get(r["pool"])
                in_block[k].append(r["li"])
            last[r["pool"]] = r["sqrtp"]
    keys = sorted(want, key=lambda k: k[1])
    ver = {c["pool"]: c["ver"] for c in cand}
    calls = []
    for pool, block in keys:
        if ver[pool] == 3:
            calls.append(chain._call(pool, C.SEL["slot0"], block - 1))
        else:
            calls.append(chain._call(C.V4_STATEVIEW, C.SEL["v4_getSlot0"] + pool[2:], block - 1))
    log(f"settling {len(keys)} pool blocks on chain")
    res = net.rpc_batch(calls, size=5, allow_error=True)   # reads of old blocks are slow: small batches answer, large ones time out
    price_ok = {}
    for k, r in zip(keys, res):
        if r and len(r) >= 66 and before.get(k) is not None:
            price_ok[k] = int(r[2:66], 16) == before[k]
    logs_ok = {}
    for i in range(0, len(keys), 10):               # single-block reads: 10 of them stay far below the 100 block limit
        part = keys[i:i + 10]
        batch = []
        for pool, block in part:
            f = {"fromBlock": hex(block), "toBlock": hex(block)}
            if ver[pool] == 3:
                f.update(address=pool, topics=[C.TOPIC["v3_swap"]])
            else:
                f.update(address=C.V4_POOLMANAGER, topics=[C.TOPIC["v4_swap"], pool])
            batch.append(("eth_getLogs", [f]))
        got = net.rpc_batch(batch, size=10, allow_error=True, throttle=net.LOGS_THROTTLE)
        for k, r in zip(part, got):
            if isinstance(r, list):
                logs_ok[k] = sorted(net._hx(l["logIndex"]) for l in r) == sorted(in_block[k])
    out = {}
    for c in cand:
        k = (c["pool"], c["block"])
        if k in price_ok and k in logs_ok:
            ok = price_ok[k] and logs_ok[k]
            why = "price before the block and the block's swap logs equal the store" if ok else (
                ("price before the block differs from the store" if not price_ok[k] else "") +
                ("; " if not price_ok[k] and not logs_ok[k] else "") + ("swap logs of the block differ from the store" if not logs_ok[k] else ""))
            out[f"{c['pool']}:{c['block']}:{c['li']}"] = {"ok": ok, "why": why}
    return out


def repair(broken, log=print, max_blocks=30000):
    """Read the Swap logs of each broken pair's pool between its two swaps and merge the transactions the
    store does not hold. Short spans first, at most max_blocks blocks in one run. Returns the hashes added."""
    spans = sorted({(c["pool"], c["ver"], c["prev_block"], c["block"]) for c in broken}, key=lambda x: x[3] - x[2])
    todo, budget = [], max_blocks
    for sp in spans:
        if sp[3] - sp[2] + 1 <= budget:
            todo.append(sp)
            budget -= sp[3] - sp[2] + 1
    if not todo:
        return []
    pools = {sp[0] for sp in todo}
    have = set()
    for m in store.months_present(STORE, "swaps"):
        for r in store.iter_month(STORE, "swaps", m):
            if r["pool"] in pools:
                have.add((r["tx"], r["li"]))
    txs = set()
    for pool, ver, a, b in todo:
        for lo in range(a, b + 1, 100):
            f = {"fromBlock": hex(lo), "toBlock": hex(min(lo + 99, b))}
            if ver == 3:
                f.update(address=pool, topics=[C.TOPIC["v3_swap"]])
            else:
                f.update(address=C.V4_POOLMANAGER, topics=[C.TOPIC["v4_swap"], pool])
            for l in net.rpc("eth_getLogs", [f], throttle=net.LOGS_THROTTLE):
                if (l["transactionHash"].lower(), net._hx(l["logIndex"])) not in have:
                    txs.add(l["transactionHash"].lower())
        log(f"repair {pool[:12]} blocks {a}-{b}: {len(txs)} transactions not in the store so far")
    if txs:
        sync.add_transactions(ROOT, sorted(txs), log)
    return sorted(txs)


def main(repaired=None):
    t = time.time()
    v4 = store.jload(os.path.join(STATE, "v4_pools.json"), {})
    hooked = {i for i, p in v4.items() if int(p.get("hooks") or "0x0", 16) != 0}
    n, usd, cand, hook_skipped, first_block, last_block = scan(hooked)
    cache = store.jload(CACHE, {})
    key = lambda c: f"{c['pool']}:{c['block']}:{c['li']}"  # noqa: E731
    todo = [c for c in cand if key(c) not in cache]
    if todo and "--no-chain" not in sys.argv:
        try:
            cache.update(settle(todo))
            store.jdump(CACHE, cache, indent=0)
        except net.FetchError as e:
            print("chain settlement not available:", e)
    settled = [c for c in cand if cache.get(key(c), {}).get("ok")]
    broken = [dict(c, why=cache[key(c)]["why"]) for c in cand if key(c) in cache and not cache[key(c)]["ok"]]
    if broken and repaired is None and "--no-chain" not in sys.argv and "--no-repair" not in sys.argv:
        try:
            added = repair(broken)
        except net.FetchError as e:
            added = []
            print("repair not available:", e)
        if added:
            for c in broken:
                cache.pop(key(c), None)
            store.jdump(CACHE, cache, indent=0)
            return main(repaired=added)
    pending = [c for c in cand if key(c) not in cache]
    tot = {k: n[3][k] + n[4][k] for k in n[3]}
    proven = tot["tested"] + len(settled)
    detail = (f"{tot['links']:,} pairs of consecutive swaps in v3 and hookless v4 pools, blocks {first_block:,} to {last_block:,}. "
              f"{tot['tested']:,} ({tot['tested'] / tot['links'] * 100:.1f}%) are consistent with the pool formula, so no swap is missing "
              f"between them. {tot['crossed']:,} do not fit the formula; {len(settled):,} of them were settled on chain as swaps that "
              f"passed through a whole position, {len(broken):,} point to a missing event, {len(pending):,} are not settled yet. "
              f"{tot['open']:,} pairs are not testable because the liquidity changed between them. "
              f"By volume: {usd['tested']:,.0f} USD tested, {usd['open']:,.0f} USD not testable. "
              f"{hook_skipped:,} swaps of v4 pools with hooks are left out.")
    checks = [{"group": "completeness", "name": "swap chain: each swap starts at the price the previous one ended at", "hard": True,
               "ok": not broken, "detail": detail, "value": proven, "tested": tot["tested"], "settled_on_chain": len(settled),
               "broken": len(broken), "pending": len(pending), "open": tot["open"], "tested_volume_usd": round(usd["tested"]),
               "open_volume_usd": round(usd["open"]),
               "note": "a swap missing from the store between two tested swaps would make the second one inconsistent"
                       + (f"; this run found {len(repaired)} transactions the discovery had missed, read them from the chain and merged them" if repaired else "")}]
    if pending:
        checks.append({"group": "completeness", "name": "swap chain: pairs waiting for their on-chain check", "hard": False, "ok": False,
                       "detail": f"{len(pending)} pairs that do not fit the formula could not be read on chain in this run", "value": len(pending)})
    out = {"as_of": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "checks": checks, "by_version": {str(k): v for k, v in n.items()},
           "volume_usd": {k: round(v) for k, v in usd.items()}, "broken": broken[:50], "repaired_txs": repaired or []}
    store.jdump(os.path.join(STATE, "check_continuity.json"), out, indent=1)
    print(detail)
    print(f"{time.time() - t:.0f}s")
    for b in broken[:20]:
        print("  broken:", b)
    return 0 if not broken else 2


if __name__ == "__main__":
    sys.exit(main())
