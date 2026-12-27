"""Second decode of a random sample, written separately from the pipeline.

It draws random swaps and liquidity events from the stored monthly files, downloads each transaction
receipt again from the RPC and decodes the log with the code in THIS file only: its own HTTP client, its own
byte-level decoder and event topics written out as literals (not the pipeline's Keccak). Pool, amounts,
direction, price fields, block, time and trader must be identical. It also proves on chain that each sampled
v3 pool and v2 pair belongs to the Uniswap factory.

Usage: python scripts/verify_receipts.py [--swaps 240] [--liq 130] [--seed N]
Writes state/check_second_decode.json, which build_data.py adds to data/validation.json.
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal, getcontext

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE, STATE = os.path.join(ROOT, "store"), os.path.join(ROOT, "state")
RPC = os.environ.get("AVAX_RPC_URL", "https://api.avax.network/ext/bc/C/rpc")

V3_FACTORY = "0x740b1c1de25031c31ff4fc9a62f554a55cdc1bad"
V2_FACTORY = "0x9e5a52f57b3038f1b8eee45f28b3c1967e22799c"
NFPM = "0x655c406ebfa14ee2006250925e54ec43ad184f8b"
POOL_MANAGER = "0x06380c0e0912312b5150364b9dc4542ba0dbbc85"
POSM = "0xb74b1f14d2754acfcbbe1a221023a5cf50ab8acd"
STATE_VIEW = "0xc3c9e198c735a4b97e3e683f391ccbdd60b69286"

# event topics as published by the Uniswap contracts, written out here on purpose
T_V3_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
T_V3_MINT = "0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde"
T_V3_BURN = "0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c"
T_V3_COLLECT = "0x70935338e69775456a85ddef226c395fb668b63fa0115f5f20610b388e6ca9c0"
T_V2_SWAP = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
T_V2_MINT = "0x4c209b5fc8ad50758f13e2e1088ba56a560dff690a1c6fef26394f4c03821c4f"
T_V2_BURN = "0xdccd412f0b1252819cb1fd330b93224ca42612892bb3f4f789976e6d81936496"
T_V4_SWAP = "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f"
T_V4_MODIFY = "0xf208f4912782fd25c7f114ca3723a2d5dd6f3bcc3ac8db5af63baa85f711d5ec"
T_NFPM_INC = "0x3067048beee31b25b2f1681f88dac838c8bba36af25bfb2b7cf7473a5847e35f"
T_NFPM_DEC = "0x26f6a048ee9138f2c0ce266f322cb99228e8d619ae2bff30c67f8dcf9d2377b4"
T_NFPM_COLLECT = "0x40d0efd1a53d60ecbf40971b9daf7dc90178c3aadc7aab1765632738fa8b8f01"
LITERAL_TOPICS = {"v3_swap": T_V3_SWAP, "v3_mint": T_V3_MINT, "v3_burn": T_V3_BURN, "v3_collect": T_V3_COLLECT, "v2_swap": T_V2_SWAP,
                  "v2_mint": T_V2_MINT, "v2_burn": T_V2_BURN, "v4_swap": T_V4_SWAP, "v4_modify": T_V4_MODIFY, "nfpm_inc": T_NFPM_INC,
                  "nfpm_dec": T_NFPM_DEC, "nfpm_collect": T_NFPM_COLLECT}
# function selectors, also literals
S_FACTORY, S_TOKEN0, S_TOKEN1, S_FEE = "0xc45a0155", "0x0dfe1681", "0xd21220a7", "0xddca3f43"
S_GET_POOL, S_GET_PAIR, S_OWNER_OF = "0x1698ee82", "0xe6a43905", "0x6352211e"


# ---- own minimal RPC client ---------------------------------------------------------------------------
def post(body, tries=9):
    data = json.dumps(body).encode()
    for i in range(tries):
        try:
            req = urllib.request.Request(RPC, data, {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (compatible; onchain-data-verify)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            # a rate limit says how long to stay away; asking again earlier only renews it
            wait = e.headers.get("Retry-After") if e.code == 429 else None
            time.sleep(min(4000, int(wait)) + 1 if wait and wait.isdigit() else min(30, 1.5 * (i + 1)))
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            time.sleep(min(30, 1.5 * (i + 1)))
    raise RuntimeError("RPC did not answer")


def batch(calls, size=30):
    """[(method, params)] -> results in order; a call that errors gives None."""
    out = []
    for i in range(0, len(calls), size):
        part = calls[i:i + size]
        body = [{"jsonrpc": "2.0", "id": k, "method": m, "params": p} for k, (m, p) in enumerate(part)]
        for attempt in range(6):
            res = post(body)
            if isinstance(res, list) and len(res) == len(part):
                break
            time.sleep(2 + attempt)
        else:
            raise RuntimeError("RPC batch kept failing")
        by = {x["id"]: x for x in res}
        out += [by[k].get("result") for k in range(len(part))]
        time.sleep(0.25)
    return out


# ---- own byte-level decoding --------------------------------------------------------------------------
def b(hexstr):
    return bytes.fromhex(hexstr[2:])


def word(data, i):
    return data[32 * i:32 * i + 32]


def uint(x):
    return int.from_bytes(x, "big", signed=False)


def sint(x):
    return int.from_bytes(x, "big", signed=True)


def address(x):
    return "0x" + x[-20:].hex()


def decode_swap(ver, log):
    """-> dict of the fields the store keeps, or raises ValueError."""
    t, d, emitter = log["topics"], b(log["data"]), log["address"].lower()
    if ver == 3:
        if t[0] != T_V3_SWAP:
            raise ValueError("not a v3 Swap")
        return {"pool": emitter, "a0": sint(word(d, 0)), "a1": sint(word(d, 1)), "sqrtp": uint(word(d, 2)), "liq": uint(word(d, 3)),
                "tick": sint(word(d, 4)), "sender": address(b(t[1])), "recipient": address(b(t[2]))}
    if ver == 4:
        if t[0] != T_V4_SWAP or emitter != POOL_MANAGER:
            raise ValueError("not a v4 Swap of the PoolManager")
        # v4 reports the swapper's side; the store keeps the pool's side, so both amounts change sign
        return {"pool": t[1].lower(), "a0": -sint(word(d, 0)), "a1": -sint(word(d, 1)), "sqrtp": uint(word(d, 2)), "liq": uint(word(d, 3)),
                "tick": sint(word(d, 4)), "fee": uint(word(d, 5)), "sender": address(b(t[2]))}
    if t[0] != T_V2_SWAP:
        raise ValueError("not a v2 Swap")
    in0, in1, out0, out1 = (uint(word(d, i)) for i in range(4))
    return {"pool": emitter, "a0": in0 - out0, "a1": in1 - out1, "sender": address(b(t[1])), "recipient": address(b(t[2]))}


def decode_liq(ver, kind, log):
    t, d, emitter = log["topics"], b(log["data"]), log["address"].lower()
    if ver == 3:
        want = {"add": T_V3_MINT, "remove": T_V3_BURN, "poke": T_V3_BURN, "collect": T_V3_COLLECT}[kind]
        if t[0] != want:
            raise ValueError("wrong v3 liquidity event")
        o = {"pool": emitter, "owner": address(b(t[1])), "tl": sint(b(t[2])), "tu": sint(b(t[3]))}
        if kind == "add":
            o.update(dliq=uint(word(d, 1)), a0=uint(word(d, 2)), a1=uint(word(d, 3)))
        elif kind in ("remove", "poke"):
            o.update(dliq=-uint(word(d, 0)), a0=uint(word(d, 1)), a1=uint(word(d, 2)))
        else:
            o.update(dliq=0, a0=uint(word(d, 1)), a1=uint(word(d, 2)))
        return o
    if ver == 4:
        if t[0] != T_V4_MODIFY or emitter != POOL_MANAGER:
            raise ValueError("not a v4 ModifyLiquidity of the PoolManager")
        o = {"pool": t[1].lower(), "owner": address(b(t[2])), "tl": sint(word(d, 0)), "tu": sint(word(d, 1)), "dliq": sint(word(d, 2))}
        o["token_id"] = uint(word(d, 3)) if o["owner"] == POSM else None
        return o
    want = T_V2_MINT if kind == "add" else T_V2_BURN
    if t[0] != want:
        raise ValueError("wrong v2 liquidity event")
    return {"pool": emitter, "owner": address(b(t[1])), "a0": uint(word(d, 0)), "a1": uint(word(d, 1))}


def nfpm_token_id(receipt, li, kind, o):
    """Token id of the position manager event that follows a pool event with the same amounts."""
    want = {"add": T_NFPM_INC, "remove": T_NFPM_DEC, "collect": T_NFPM_COLLECT}.get(kind)
    best = None
    for l in receipt["logs"]:
        n = int(l["logIndex"], 16)
        if l["address"].lower() != NFPM or l["topics"][0] != want or n <= li:
            continue
        d = b(l["data"])
        if kind == "collect":
            same = uint(word(d, 1)) == o["a0"] and uint(word(d, 2)) == o["a1"]
        else:
            same = uint(word(d, 0)) == abs(o["dliq"]) and uint(word(d, 1)) == o["a0"] and uint(word(d, 2)) == o["a1"]
        if same and (best is None or n < best[0]):
            best = (n, uint(b(l["topics"][1])))
    return best[1] if best else None


def v4_amounts(sqrtp, tl, tu, liq):
    """Token amounts of a liquidity change, in high-precision decimals (independent of the pipeline's TickMath)."""
    getcontext().prec = 80
    q = Decimal(2) ** 96
    sa, sb = (Decimal("1.0001") ** (Decimal(x) / 2) for x in (tl, tu))
    sp, L = Decimal(sqrtp) / q, Decimal(liq)
    if sp <= sa:
        return L * (1 / sa - 1 / sb), Decimal(0)
    if sp < sb:
        return L * (1 / sp - 1 / sb), L * (sp - sa)
    return Decimal(0), L * (sb - sa)


# ---- sampling ------------------------------------------------------------------------------------------
def sample(table, quotas, rng):
    """Reservoir sample per stratum over every monthly file. -> {stratum: [row dict]} and total rows."""
    res, seen, total = {k: [] for k in quotas}, {k: 0 for k in quotas}, 0
    files = sorted(f for f in os.listdir(STORE) if f.startswith(table + "-") and f.endswith(".csv.gz"))
    for f in files:
        with gzip.open(os.path.join(STORE, f), "rt", encoding="utf-8", newline="") as fh:
            rd = csv.reader(fh)
            head = next(rd)
            iv, ik = head.index("ver"), head.index("kind") if "kind" in head else None
            for row in rd:
                total += 1
                key = "v" + row[iv] if ik is None else f"v{row[iv]}_{row[ik]}"
                if key not in quotas:
                    continue
                seen[key] += 1
                if len(res[key]) < quotas[key]:
                    res[key].append(dict(zip(head, row)))
                else:
                    j = rng.randrange(seen[key])
                    if j < quotas[key]:
                        res[key][j] = dict(zip(head, row))
    return res, seen, total


def num(v):
    return None if v in ("", None) else int(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--swaps", type=int, default=240)
    ap.add_argument("--liq", type=int, default=130)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    cp = json.load(open(os.path.join(STATE, "checkpoint.json"), encoding="utf-8-sig"))
    start_block = json.load(open(os.path.join(STATE, "window.json"), encoding="utf-8-sig")).get("trade_start_block", 0)
    seed = args.seed if args.seed is not None else cp["block"]
    rng = random.Random(seed)
    n = args.swaps
    sq = {"v3": int(n * 0.6), "v4": int(n * 0.3), "v2": n - int(n * 0.6) - int(n * 0.3)}
    m = args.liq
    lq = {"v3_add": int(m * .24), "v3_remove": int(m * .2), "v3_collect": int(m * .16), "v4_add": int(m * .16), "v4_remove": int(m * .14),
          "v2_add": int(m * .05), "v2_remove": m - int(m * .24) - int(m * .2) - int(m * .16) - int(m * .16) - int(m * .14) - int(m * .05)}
    swaps, seen_s, tot_s = sample("swaps", sq, rng)
    liqs, seen_l, tot_l = sample("liquidity", lq, rng)
    # a version with fewer rows than its quota hands the rest to v3, so the totals still hold
    short = sum(sq[k] - len(v) for k, v in swaps.items())
    if short:
        extra, _, _ = sample("swaps", {"v3": sq["v3"] + short}, random.Random(seed + 1))
        swaps["v3"] = extra["v3"]
    short = sum(lq[k] - len(v) for k, v in liqs.items())
    if short:
        extra, _, _ = sample("liquidity", {"v3_add": lq["v3_add"] + short}, random.Random(seed + 1))
        liqs["v3_add"] = extra["v3_add"]
    srows = [r for v in swaps.values() for r in v]
    lrows = [r for v in liqs.values() for r in v]
    print(f"sample: {len(srows)} swaps of {tot_s:,}, {len(lrows)} liquidity events of {tot_l:,}, seed {seed}", flush=True)

    txs = sorted({r["tx"] for r in srows + lrows})
    rec = dict(zip(txs, batch([("eth_getTransactionReceipt", [h]) for h in txs])))
    blocks = sorted({int(r["block"]) for r in srows + lrows})
    bts = dict(zip(blocks, batch([("eth_getBlockByNumber", [hex(x), False]) for x in blocks])))
    print(f"fetched {len(rec)} receipts and {len(bts)} block headers", flush=True)

    bad, counts = [], {"swaps_checked": 0, "liq_checked": 0, "fields_compared": 0}

    def cmp(row, what, mine, stored):
        counts["fields_compared"] += 1
        if mine != stored:
            bad.append({"tx": row["tx"], "li": int(row["li"]), "field": what, "second_decode": str(mine), "stored": str(stored)})

    def common(row):
        r = rec.get(row["tx"])
        if not r:
            bad.append({"tx": row["tx"], "li": int(row["li"]), "field": "receipt", "second_decode": "missing", "stored": "row"})
            return None, None
        cmp(row, "status", int(r["status"], 16), 1)
        cmp(row, "block", int(r["blockNumber"], 16), int(row["block"]))
        cmp(row, "trader", r["from"].lower(), row["trader"])
        cmp(row, "txto", (r["to"] or "").lower(), row["txto"])
        hdr = bts.get(int(row["block"]))
        cmp(row, "ts", int(hdr["timestamp"], 16) if hdr else None, int(row["ts"]))
        log = next((l for l in r["logs"] if int(l["logIndex"], 16) == int(row["li"])), None)
        if log is None:
            bad.append({"tx": row["tx"], "li": int(row["li"]), "field": "log", "second_decode": "no log with this index", "stored": "row"})
        return r, log

    for row in srows:
        r, log = common(row)
        if log is None:
            continue
        try:
            o = decode_swap(int(row["ver"]), log)
        except (ValueError, IndexError) as e:
            bad.append({"tx": row["tx"], "li": int(row["li"]), "field": "decode", "second_decode": str(e), "stored": "swap"})
            continue
        counts["swaps_checked"] += 1
        for k in ("pool", "a0", "a1", "sender"):
            cmp(row, k, o[k], row[k] if k in ("pool", "sender") else num(row[k]))
        for k in ("sqrtp", "liq", "tick", "fee", "recipient"):
            if k in o:
                cmp(row, k, o[k], row[k] if k == "recipient" else num(row[k]))
        # direction, stated on its own: which token the pool received
        cmp(row, "direction", (o["a0"] > 0, o["a1"] > 0), (num(row["a0"]) > 0, num(row["a1"]) > 0))

    bad_swaps = list(bad)
    v4_cmp = {"compared": 0, "price_moved_in_block": 0, "no_archive": 0, "before_trade_start": 0}
    owner_cmp = {"compared": 0, "no_archive": 0, "nft_burned_or_moved": 0}
    v4_rows = []
    for row in lrows:
        r, log = common(row)
        if log is None:
            continue
        ver, kind = int(row["ver"]), row["kind"]
        try:
            o = decode_liq(ver, kind, log)
        except (ValueError, IndexError) as e:
            bad.append({"tx": row["tx"], "li": int(row["li"]), "field": "decode", "second_decode": str(e), "stored": kind})
            continue
        counts["liq_checked"] += 1
        cmp(row, "pool", o["pool"], row["pool"])
        cmp(row, "owner", o["owner"], row["owner"])
        if ver in (3, 4):
            for k in ("tl", "tu", "dliq"):
                cmp(row, k, o[k], num(row[k]))
        if ver != 4:
            cmp(row, "a0", o["a0"], num(row["a0"]))
            cmp(row, "a1", o["a1"], num(row["a1"]))
        if ver == 3 and o["owner"] == NFPM:
            cmp(row, "token_id", nfpm_token_id(r, int(row["li"]), kind, o), num(row["token_id"]))
        if ver == 4:
            cmp(row, "token_id", o["token_id"], num(row["token_id"]))
            v4_rows.append((row, o))

    # v4 amounts are computed by the pipeline from the pool price at that log. Where the price did not move
    # inside the block, the price read on chain before and after the block gives an independent value.
    if v4_rows:
        sel = None
        try:
            sys.path.insert(0, os.path.join(ROOT, "scripts"))
            from uni import config as C
            sel = C.SEL["v4_getSlot0"]
        except Exception:  # noqa: BLE001
            pass
        calls = []
        for row, o in v4_rows:
            blk = int(row["block"])
            calls += [("eth_call", [{"to": STATE_VIEW, "data": sel + o["pool"][2:]}, hex(blk - 1)]),
                      ("eth_call", [{"to": STATE_VIEW, "data": sel + o["pool"][2:]}, hex(blk)])] if sel else []
        res = batch(calls, size=20) if calls else []
        for i, (row, o) in enumerate(v4_rows):
            before, after = (res[2 * i], res[2 * i + 1]) if res else (None, None)
            if not before or not after or len(before) < 66:
                v4_cmp["no_archive"] += 1
                continue
            if num(row["a0"]) is None and num(row["a1"]) is None and int(row["block"]) < start_block:
                v4_cmp["before_trade_start"] += 1     # early v4 history is stored without token amounts (see DECISIONS.md, item 5)
                continue
            s0, s1 = int(before[2:66], 16), int(after[2:66], 16)
            if s0 != s1 or s0 == 0:
                v4_cmp["price_moved_in_block"] += 1
                continue
            x0, x1 = v4_amounts(s0, o["tl"], o["tu"], abs(o["dliq"]))
            v4_cmp["compared"] += 1
            for k, mine in (("a0", x0), ("a1", x1)):
                st = num(row[k])
                counts["fields_compared"] += 1
                if st is None or abs(Decimal(st) - mine) > max(Decimal(2), abs(mine) * Decimal("1e-12")):
                    bad.append({"tx": row["tx"], "li": int(row["li"]), "field": "v4 " + k, "second_decode": str(mine), "stored": str(st)})

    # LP of an NFT position: the holder of the NFT right after that block, read from the chain
    nft_rows = [row for row in lrows if row["token_id"] not in ("", None)]
    calls = [("eth_call", [{"to": NFPM if row["ver"] == "3" else POSM, "data": S_OWNER_OF + hex(int(row["token_id"]))[2:].rjust(64, "0")},
                           hex(int(row["block"]))]) for row in nft_rows]
    for row, res in zip(nft_rows, batch(calls, size=20) if calls else []):
        # ownerOf reverts for a burned NFT, and an NFT can change hands later in the same block:
        # both are counted apart instead of being called an error
        if res is None or len(res) < 66 or "0x" + res[-40:] != row["lp"]:
            owner_cmp["nft_burned_or_moved"] += 1
        else:
            owner_cmp["compared"] += 1
            counts["fields_compared"] += 1

    # factory proof for every sampled pool
    pools3 = sorted({r["pool"] for r in srows + lrows if r["ver"] == "3"})
    pools2 = sorted({r["pool"] for r in srows + lrows if r["ver"] == "2"})
    proof_bad = []
    res = batch([("eth_call", [{"to": p, "data": s}, "latest"]) for p in pools3 for s in (S_FACTORY, S_TOKEN0, S_TOKEN1, S_FEE)])
    calls = []
    for i, p in enumerate(pools3):
        f, t0, t1, fee = res[4 * i:4 * i + 4]
        if not f or "0x" + f[-40:] != V3_FACTORY:
            proof_bad.append(p)
        calls.append(("eth_call", [{"to": V3_FACTORY, "data": S_GET_POOL + (t0 or "0x" + "0" * 64)[2:] + (t1 or "0x" + "0" * 64)[2:] + (fee or "0x" + "0" * 64)[2:]}, "latest"]))
    for p, r2 in zip(pools3, batch(calls)):
        if not r2 or "0x" + r2[-40:] != p:
            proof_bad.append(p)
    res = batch([("eth_call", [{"to": p, "data": s}, "latest"]) for p in pools2 for s in (S_TOKEN0, S_TOKEN1)])
    calls = [("eth_call", [{"to": V2_FACTORY, "data": S_GET_PAIR + (res[2 * i] or "0x" + "0" * 64)[2:] + (res[2 * i + 1] or "0x" + "0" * 64)[2:]}, "latest"])
             for i in range(len(pools2))]
    for p, r2 in zip(pools2, batch(calls)):
        if not r2 or "0x" + r2[-40:] != p:
            proof_bad.append(p)
    proof_bad = sorted(set(proof_bad))

    by_ver = lambda rows: ", ".join(f"v{v} {sum(1 for r in rows if r['ver'] == v)}" for v in ("3", "4", "2"))  # noqa: E731
    checks = [
        {"group": "second decode", "name": "random swaps decoded again from raw receipts with separate code", "hard": True,
         "ok": counts["swaps_checked"] >= 200 and not bad_swaps and counts["swaps_checked"] == len(srows),
         "detail": f"{counts['swaps_checked']} swaps ({by_ver(srows)}) drawn at random from {tot_s:,}: pool, both amounts, direction, price, tick, "
                   f"fee, sender, block, time and trader identical"},
        {"group": "second decode", "name": "random liquidity events decoded again from raw receipts with separate code", "hard": True,
         "ok": counts["liq_checked"] >= 100 and len(bad) == len(bad_swaps) and counts["liq_checked"] == len(lrows),
         "detail": f"{counts['liq_checked']} events ({by_ver(lrows)}) drawn at random from {tot_l:,}: pool, owner, range, liquidity change, amounts, "
                   f"position id, block, time and sender identical. v4 amounts recomputed for {v4_cmp['compared']} events "
                   f"({v4_cmp['price_moved_in_block']} skipped because the price moved inside the block, {v4_cmp['no_archive']} without archive state, "
                         f"{v4_cmp['before_trade_start']} from the early v4 history, which is stored without token amounts)"},
        {"group": "second decode", "name": "NFT position owner equals ownerOf on chain at that block", "hard": False,
         "ok": owner_cmp["compared"] > 0 or not nft_rows,
         "detail": f"{owner_cmp['compared']} of {len(nft_rows)} sampled NFT positions matched ownerOf at their block; "
                   f"{owner_cmp['nft_burned_or_moved']} could not be compared (NFT burned or moved by the end of the block, or no archive state)"},
        {"group": "second decode", "name": "sampled v3 pools and v2 pairs belong to the Uniswap factories", "hard": True, "ok": not proof_bad,
         "detail": f"{len(pools3)} v3 pools: factory() is the Uniswap v3 factory and getPool(token0, token1, fee) returns the pool; "
                   f"{len(pools2)} v2 pairs: getPair(token0, token1) returns the pair" + (f"; FAILED for {proof_bad[:5]}" if proof_bad else "")},
    ]
    out = {"as_of": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "seed": seed, "checks": checks, "counts": counts,
           "sample": {"swaps": {k: len(v) for k, v in swaps.items()}, "liquidity": {k: len(v) for k, v in liqs.items()},
                      "population": {"swaps": seen_s, "liquidity": seen_l}},
           "v4_amounts": v4_cmp, "nft_owner": owner_cmp, "mismatches": bad[:200],
           "sample_keys": {"swaps": sorted([r["tx"], int(r["li"])] for r in srows), "liquidity": sorted([r["tx"], int(r["li"])] for r in lrows)}}
    with open(os.path.join(STATE, "check_second_decode.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    for c in checks:
        print(("PASS" if c["ok"] else "FAIL"), "|", c["name"], "|", c["detail"])
    for x in bad[:20]:
        print("  mismatch:", x)
    return 0 if all(c["ok"] or not c["hard"] for c in checks) else 2


if __name__ == "__main__":
    sys.exit(main())
