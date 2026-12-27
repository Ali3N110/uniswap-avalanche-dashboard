"""Separate check of a live-feed run. Reads state/live_run.json (written by scripts/verify_live.mjs, which runs
the page's own feed engine), downloads the same block range again with eth_getLogs in different chunks,
decodes it with the pipeline's Python decoder and compares the two sets: nothing missed, nothing repeated,
same pool, event type, raw amounts and sender.

Usage: python scripts/verify_live.py [state/live_run.json]
Writes state/check_live.json.
"""
import datetime as dt
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from uni import config as C  # noqa: E402
from uni import net, store  # noqa: E402
from uni.decode import decode  # noqa: E402

STATE = os.path.join(ROOT, "state")
NAMES = ("v3_swap", "v3_mint", "v3_burn", "v2_swap", "v2_mint", "v2_burn", "v4_swap", "v4_modify", "v3_created", "v2_created", "v4_init")


def main():
    run = store.jload(sys.argv[1] if len(sys.argv) > 1 else os.path.join(STATE, "live_run.json"))
    a, b = run["from_block"], run["to_block"]
    live = store.jload(os.path.join(ROOT, "data", "live.json"))
    pools = {p: m[0] for p, m in live["pools"].items()}      # the registry the page started with
    topics = [C.TOPIC[n] for n in NAMES]
    logs = []
    step = 73                                                # not the feed's own chunking
    for x in range(a, b + 1, step):
        logs += net.rpc("eth_getLogs", [{"fromBlock": hex(x), "toBlock": hex(min(b, x + step - 1)), "topics": [topics]}], throttle=net.LOGS_THROTTLE)
    want = {}
    for l in sorted(logs, key=lambda l: (int(l["blockNumber"], 16), int(l["logIndex"], 16))):
        kind, r = decode(dict(l, timeStamp=None))
        if kind is None:
            continue
        addr = r["addr"]
        if kind == "v3_created" and addr == C.V3_FACTORY:
            pools[r["pool"]] = 3
        elif kind == "v2_created" and addr == C.V2_FACTORY:
            pools[r["pool"]] = 2
        elif kind == "v4_init" and addr == C.V4_POOLMANAGER:
            pools[r["pool"]] = 4
        elif kind in ("v3_swap", "v3_mint", "v3_burn") and pools.get(addr) == 3:
            if kind == "v3_burn" and r["liq"] == 0:
                continue
            want[(r["block"], r["li"])] = (3, {"v3_swap": "swap", "v3_mint": "add", "v3_burn": "remove"}[kind], addr, r["a0"], r["a1"], r["tx"])
        elif kind in ("v2_swap", "v2_mint", "v2_burn") and pools.get(addr) == 2:
            want[(r["block"], r["li"])] = (2, {"v2_swap": "swap", "v2_mint": "add", "v2_burn": "remove"}[kind], addr, r["a0"], r["a1"], r["tx"])
        elif kind == "v4_swap" and addr == C.V4_POOLMANAGER and pools.get(r["pool"]) == 4:
            want[(r["block"], r["li"])] = (4, "swap", r["pool"], r["a0"], r["a1"], r["tx"])
        elif kind == "v4_modify" and addr == C.V4_POOLMANAGER and pools.get(r["pool"]) == 4 and r["dliq"]:
            want[(r["block"], r["li"])] = (4, "add" if r["dliq"] > 0 else "remove", r["pool"], None, None, r["tx"])
    got = {}
    repeated = 0
    for e in run["rows"]:
        k = (e["block"], e["li"])
        repeated += k in got
        got[k] = e
    missed = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    wrong = []
    for k in sorted(set(want) & set(got)):
        w, e = want[k], got[k]
        raw = (None if e["raw0"] is None else int(e["raw0"]), None if e["raw1"] is None else int(e["raw1"]))
        if (w[0], w[1], w[2], w[5]) != (e["ver"], e["kind"], e["pool"], e["tx"]) or (w[3] is not None and (w[3], w[4]) != raw):
            wrong.append({"key": k, "feed": [e["ver"], e["kind"], e["pool"], e["raw0"], e["raw1"]], "check": [w[0], w[1], w[2], str(w[3]), str(w[4])]})
    # the sender of a sample of transactions, from receipts
    txs = sorted({e["tx"] for e in run["rows"]})[:120]
    recs = net.rpc_batch([("eth_getTransactionReceipt", [t]) for t in txs]) if txs else []
    frm = {t: r["from"].lower() for t, r in zip(txs, recs) if r}
    bad_sender = [e["tx"] for e in run["rows"] if e["tx"] in frm and frm[e["tx"]] != e["trader"]]
    mins = run["minutes"]
    ok = not missed and not extra and not wrong and not repeated and not run["repeated"] and not bad_sender and not run["gaps"] and len(want) > 0
    by = {}
    for w in want.values():
        by[f"v{w[0]} {w[1]}"] = by.get(f"v{w[0]} {w[1]}", 0) + 1
    detail = (f"the page's feed engine ran {mins} minutes over blocks {a:,} to {b:,} ({run['polls']} polls, {run['errors']} failed polls that were repeated): "
              f"{len(got)} events shown, {len(want)} found by a separate eth_getLogs pass with the Python decoder "
              f"({', '.join(f'{k} {v}' for k, v in sorted(by.items()))}); missed {len(missed)}, extra {len(extra)}, repeated {repeated + run['repeated']}, "
              f"different content {len(wrong)}, wrong sender {len(bad_sender)} of {len(frm)} checked transactions")
    out = {"as_of": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "checks": [{"group": "live feed", "name": f"{mins}-minute live feed run against a separate pass over the same blocks", "ok": ok, "hard": False, "detail": detail}],
           "missed": missed[:50], "extra": extra[:50], "wrong": wrong[:50], "run": {k: v for k, v in run.items() if k != "rows"}}
    store.jdump(os.path.join(STATE, "check_live.json"), out, indent=1)
    print("PASS" if ok else "FAIL", "|", detail)
    for x in (missed + extra)[:10]:
        print("  ", x, want.get(x) or got.get(x))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
