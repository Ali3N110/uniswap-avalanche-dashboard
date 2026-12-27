"""v4 liquidity against the chain, tick by tick.

Every stored v4 liquidity change adds its amount to the gross liquidity of both ticks of its range, adds it to
the net liquidity of the lower tick and takes it from the net liquidity of the upper tick. That is exactly what
the PoolManager keeps per tick, and StateView.getTickLiquidity returns it. If the replay of the stored changes
gives the chain's numbers at every tick, no liquidity change that still matters is missing or doubled, whoever
owns the position.

A tick that differs is repaired from the chain where that is possible: positions held through the
PositionManager are compared one by one (StateView.getPositionLiquidity) and the block of the missing change
is found by bisection; for other owners the pool's ModifyLiquidity logs of the blocks synced since the last
check are read again. The check fails only when a tick still differs after that.
"""
import os
import time

from . import chain, net, store, sync
from . import config as C


def replay(store_dir):
    """({pool: {tick: [gross, net, last block]}}, {(pool, tl, tu, token id): [(block, liquidity after)]})"""
    ticks, ev = {}, {}
    for month in store.months_present(store_dir, "liquidity"):
        for r in store.iter_month(store_dir, "liquidity", month):
            if r["ver"] != 4 or r["dliq"] is None or r["tl"] is None:
                continue
            d = int(r["dliq"])
            p = ticks.setdefault(r["pool"], {})
            lo = p.setdefault(r["tl"], [0, 0, 0])
            hi = p.setdefault(r["tu"], [0, 0, 0])
            lo[0] += d
            lo[1] += d
            hi[0] += d
            hi[1] -= d
            lo[2] = max(lo[2], r["block"])
            hi[2] = max(hi[2], r["block"])
            if r["token_id"] is not None:
                ev.setdefault((r["pool"], r["tl"], r["tu"], int(r["token_id"])), []).append((r["block"], r["li"], d))
    positions = {}
    for key, rows in ev.items():
        rows.sort()
        run, steps = 0, []
        for block, _, d in rows:
            run += d
            if steps and steps[-1][0] == block:
                steps[-1] = (block, run)
            else:
                steps.append((block, run))
        positions[key] = steps
    return ticks, positions


def read_ticks(pairs, block, size=40):
    """{(pool, tick): (gross, net)} from StateView at a block; a pair that could not be read is left out."""
    calls = [chain._call(C.V4_STATEVIEW, C.SEL["v4_getTickLiquidity"] + pool[2:] + (tick % (1 << 256)).to_bytes(32, "big").hex(), block)
             for pool, tick in pairs]
    out = {}
    for k, r in zip(pairs, net.rpc_batch(calls, size=size)):
        if r and len(r) >= 2 + 128:
            out[k] = (chain._u(r, 0), chain._s(r, 1))
    return out


def _repair(root, real, positions, block, prev, log, max_scan_blocks):
    p = sync.paths(root)
    _, v4, _ = sync.load_registries(p["state"])
    bad = set(real)
    pools = sorted({pool for pool, _ in real})
    cands = [(k, s) for k, s in positions.items() if (k[0], k[1]) in bad or (k[0], k[2]) in bad]
    calls = [chain._call(C.V4_STATEVIEW, C.SEL["v4_getPositionLiquidity"] + k[0][2:] + sync.v4_position_id(C.V4_POSM, k[1], k[2], k[3])[2:], block)
             for k, _ in cands]
    txs = []
    for (k, steps), r in zip(cands, net.rpc_batch(calls, size=5)):
        if r is None or int(r, 16) == steps[-1][1]:
            continue
        pos = {"pool": k[0], "tl": k[1], "tu": k[2], "token_id": k[3], "steps": steps}
        first = (v4.get(k[0]) or {}).get("block") or steps[0][0] - 1
        txs += sync.find_missing_v4_change(pos, first, log, check_block=block)
    if not txs and prev and block - prev <= max_scan_blocks:
        # not a PositionManager position: read the pools' ModifyLiquidity logs of the blocks synced since the last check
        have = set()
        for month in store.months_present(p["store"], "liquidity"):
            for r in store.iter_month(p["store"], "liquidity", month):
                if r["ver"] == 4 and r["block"] >= prev - C.OVERLAP_BLOCKS:
                    have.add((r["tx"], r["li"]))
        for lo in range(prev - C.OVERLAP_BLOCKS, block + 1, 100):
            got = net.rpc("eth_getLogs", [{"fromBlock": hex(lo), "toBlock": hex(min(lo + 99, block)), "address": C.V4_POOLMANAGER,
                                           "topics": [C.TOPIC["v4_modify"], pools]}], throttle=net.LOGS_THROTTLE)
            txs += [l["transactionHash"].lower() for l in got if (l["transactionHash"].lower(), net._hx(l["logIndex"])) not in have]
        log(f"v4 ticks: ModifyLiquidity logs of {len(pools)} pools read again for blocks {prev - C.OVERLAP_BLOCKS}-{block}: {len(set(txs))} transactions not in the store")
    txs = sorted(set(txs))
    if txs:
        sync.add_transactions(root, txs, log)
    return txs


def check(root, block, log=print, repair=True, max_scan_blocks=30000):
    """Compare every tick that holds liquidity (and every tick touched since the last check) with the chain.
    `block` is the block the store ends at. Writes state/check_v4_ticks.json and returns its content."""
    p = sync.paths(root)
    state_file = os.path.join(p["state"], "v4_ticks_checked.json")
    prev = (store.jload(state_file) or {}).get("block", 0)
    added, rounds = [], 0
    while True:
        ticks, positions = replay(p["store"])
        pairs = [(pool, t) for pool, tt in ticks.items() for t, v in tt.items() if v[0] != 0 or v[2] > prev]
        want = {(pool, t): (ticks[pool][t][0], ticks[pool][t][1]) for pool, t in pairs}
        got = read_ticks(pairs, "latest")
        unread = len(pairs) - len(got)
        diff = [k for k in pairs if k in got and got[k] != want[k]]
        real = []
        if diff:
            # the store ends at `block`: a tick changed after it differs for that reason alone, so the ticks that
            # differ are read once more at exactly that block
            again = read_ticks(diff, block, size=5)
            real = [k for k in diff if k in again and again[k] != want[k]]
            unread += len(diff) - len(again)
            log(f"v4 ticks: {len(diff)} differ at the latest block, {len(real)} of them at block {block}")
        if not real or not repair or rounds >= 2:
            break
        fixed = _repair(root, real, positions, block, prev, log, max_scan_blocks)
        if not fixed:
            break
        added += fixed
        rounds += 1
    n_pools = len({pool for pool, _ in pairs})
    detail = (f"{len(pairs):,} ticks of {n_pools:,} v4 pools: replayed gross and net liquidity against StateView.getTickLiquidity, "
              f"{len(pairs) - len(real) - unread:,} equal, {len(real)} different, {unread} not read")
    if added:
        detail += f"; {len(added)} transactions the discovery had missed were read from the chain and merged in this run"
    if real:
        detail += "; first: " + ", ".join(f"{pool[:12]} tick {t}" for pool, t in real[:4])
    checks = [{"group": "completeness", "name": "v4: every tick holds the liquidity the chain reports", "hard": True,
               "ok": not real and len(pairs) > unread, "detail": detail, "value": len(pairs) - len(real) - unread, "different": len(real), "unread": unread,
               "note": "covers every position, also those not held through the PositionManager"}]
    out = {"as_of": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "block": block, "checks": checks,
           "different": [[pool, t] for pool, t in real[:50]], "repaired_txs": added}
    store.jdump(os.path.join(p["state"], "check_v4_ticks.json"), out, indent=1)
    if not real and not unread:
        store.jdump(state_file, {"block": block})
    log(detail)
    return out
