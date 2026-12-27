"""Completeness check on random block ranges.

For N random 100-block ranges between the trade start block and the checkpoint it asks the RPC for every log
with a Uniswap pool event topic (eth_getLogs, no address filter), keeps the logs emitted by Uniswap contracts
and compares that set, log by log, with the rows in the store. It then asks Routescan for the same ranges and
compares its answer with the RPC.

Usage: python scripts/verify_completeness.py [--ranges 40] [--seed N] [--no-routescan]
Writes state/check_completeness.json, which build_data.py adds to data/validation.json.
"""
import argparse
import bisect
import csv
import datetime as dt
import gzip
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from uni import config as C  # noqa: E402
from uni import net, store, sync  # noqa: E402

STORE, STATE = os.path.join(ROOT, "store"), os.path.join(ROOT, "state")
POOL_TOPICS = ("v3_swap", "v3_mint", "v3_burn", "v3_collect", "v2_swap", "v2_mint", "v2_burn", "v4_swap", "v4_modify")
SPAN = 100


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ranges", type=int, default=40)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--no-routescan", action="store_true")
    args = ap.parse_args()
    window = store.jload(os.path.join(STATE, "window.json"))
    cp = store.jload(os.path.join(STATE, "checkpoint.json"))
    v3, v4, v2 = sync.load_registries(STATE)
    live2 = set(store.jload(os.path.join(STATE, "v2_scope.json")) or {})
    lo, hi = window["trade_start_block"], cp["block"]
    rng = random.Random(args.seed if args.seed is not None else cp["block"])
    width = (hi - lo + 1) // args.ranges
    ranges = []
    for i in range(args.ranges):   # one range in every slice of the window, at a random place inside it
        a = lo + i * width + rng.randrange(max(1, width - SPAN))
        ranges.append((a, min(a + SPAN - 1, hi)))
    starts = [a for a, _ in ranges]

    def which(block):
        i = bisect.bisect_right(starts, block) - 1
        return i if i >= 0 and block <= ranges[i][1] else None

    def ours(addr, name, block):
        """Is this log one the store must hold?"""
        if name.startswith("v4"):
            return addr == C.V4_POOLMANAGER
        if name.startswith("v3"):
            return addr in v3
        # v2: pairs that held reserves at the first backfill, and every pair after it
        return addr in v2 and (addr in live2 or block > window["backfill_head"])

    # ---- the store ----
    have = [dict() for _ in ranges]
    for table in ("swaps", "liquidity"):
        for m in store.months_present(STORE, table):
            with gzip.open(store.path(STORE, table, m), "rt", encoding="utf-8", newline="") as f:
                rd = csv.reader(f)
                head = next(rd)
                ib, il, iv = head.index("block"), head.index("li"), head.index("ver")
                ik = head.index("kind") if "kind" in head else None
                for row in rd:
                    i = which(int(row[ib]))
                    if i is not None:
                        have[i][(int(row[ib]), int(row[il]))] = f"v{row[iv]} " + ("swap" if ik is None else row[ik])
    print(f"store rows inside the {len(ranges)} ranges: {sum(len(h) for h in have)}", flush=True)

    # ---- the RPC ----
    topics = [C.TOPIC[n] for n in POOL_TOPICS]
    rpc_n = {n: 0 for n in POOL_TOPICS}
    missing, extra, foreign, rpc_sets = [], [], 0, []
    for i, (a, b) in enumerate(ranges):
        logs = net.rpc("eth_getLogs", [{"fromBlock": hex(a), "toBlock": hex(b), "topics": [topics]}], throttle=net.LOGS_THROTTLE)
        want = {}
        for l in logs:
            name = C.TOPIC_NAME[l["topics"][0]]
            blk, li = int(l["blockNumber"], 16), int(l["logIndex"], 16)
            if ours(l["address"].lower(), name, blk):
                want[(blk, li)] = (name, l["transactionHash"].lower())
                rpc_n[name] += 1
            else:
                foreign += 1
        rpc_sets.append(want)
        for k in sorted(set(want) - set(have[i])):
            missing.append({"block": k[0], "li": k[1], "event": want[k][0], "tx": want[k][1]})
        for k in sorted(set(have[i]) - set(want)):
            extra.append({"block": k[0], "li": k[1], "row": have[i][k]})
        if (i + 1) % 10 == 0:
            print(f"  rpc {i + 1}/{len(ranges)} ranges, {sum(rpc_n.values())} Uniswap logs, missing {len(missing)}, extra {len(extra)}", flush=True)
    total = sum(rpc_n.values())
    by = ", ".join(f"{n} {c}" for n, c in rpc_n.items() if c)
    checks = [{"group": "completeness", "name": "store equals eth_getLogs on random block ranges", "hard": True,
               "ok": total > 0 and not missing and not extra,
               "detail": f"{len(ranges)} random ranges of {SPAN} blocks between block {lo:,} and {hi:,}: the RPC returned {total:,} Uniswap pool logs "
                         f"({by}); {len(missing)} of them are missing from the store and the store has {len(extra)} rows the RPC does not return. "
                         f"{foreign:,} logs with the same topics came from pools of other DEXs and were ignored"}]

    # ---- Routescan against the RPC ----
    rs = {"phantom": [], "missing": [], "logs": 0}
    if not args.no_routescan:
        for i, (a, b) in enumerate(ranges):
            got = {}
            for name in POOL_TOPICS:
                for l in net.routescan_logs(a, b, None, C.TOPIC[name]):
                    blk, li = net._hx(l["blockNumber"]), net._hx(l["logIndex"])
                    if ours(l["address"].lower(), name, blk):
                        got[(blk, li)] = name
            rs["logs"] += len(got)
            rs["phantom"] += [{"block": k[0], "li": k[1], "event": got[k]} for k in sorted(set(got) - set(rpc_sets[i]))]
            rs["missing"] += [{"block": k[0], "li": k[1], "event": rpc_sets[i][k][0]} for k in sorted(set(rpc_sets[i]) - set(got))]
            if (i + 1) % 10 == 0:
                print(f"  routescan {i + 1}/{len(ranges)} ranges, {rs['logs']} logs", flush=True)
        checks.append({"group": "completeness", "name": "Routescan returns the same logs as the RPC on those ranges", "hard": False,
                       "ok": not rs["phantom"] and not rs["missing"],
                       "detail": f"Routescan returned {rs['logs']:,} Uniswap pool logs for the same ranges against {total:,} from the RPC: "
                                 f"{len(rs['missing'])} missing at Routescan, {len(rs['phantom'])} listed by Routescan but not by the RPC. "
                                 "Routescan is only used to find transactions; rows come from RPC receipts",
                       "note": "A log missing at Routescan matters only if no other log of the same transaction was listed."})
    out = {"as_of": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "checks": checks, "ranges": ranges, "rpc_logs_by_event": rpc_n,
           "missing_in_store": missing[:100], "extra_in_store": extra[:100], "routescan": {k: (v[:50] if isinstance(v, list) else v) for k, v in rs.items()}}
    store.jdump(os.path.join(STATE, "check_completeness.json"), out, indent=1)
    for c in checks:
        print("PASS" if c["ok"] else ("FAIL" if c["hard"] else "NOTE"), "|", c["name"], "|", c["detail"])
    for x in (missing + extra)[:15]:
        print("  ", x)
    return 0 if all(c["ok"] or not c["hard"] for c in checks) else 2


if __name__ == "__main__":
    sys.exit(main())
