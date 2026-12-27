"""Receipts -> rows. Receipts must be fed in ascending block order; logs are processed in log-index order,
so every v4 liquidity change is valued at the pool price that was in force at that exact log.

Factory rule: a v3 event is accepted only when its emitter is a pool created by the Uniswap v3 factory
(the registry is built from that factory's PoolCreated events). Pools of other DEXs emit the same Swap
topic and are ignored here by construction; tests/test_factory_rule.py checks this against Pharaoh.
"""
from . import amm
from . import config as C
from .decode import decode


class Context:
    def __init__(self, v3_pools, v4_pools, v2_pairs, ts_of_block, v4_sqrtp=None):
        self.v3, self.v4, self.v2 = v3_pools, v4_pools, v2_pairs
        self.ts = ts_of_block
        self.v4_sqrtp = v4_sqrtp or {}   # pool id -> sqrtPriceX96 after the last processed swap or init
        self.swaps, self.liq, self.misc, self.nft = [], [], [], []
        self.new_v3, self.new_v4, self.new_v2 = {}, {}, {}
        self.stats = {"receipts": 0, "failed_tx": 0, "foreign_logs": 0, "undecoded": 0, "unmatched_nfpm": 0, "v4_no_price": 0}


def _raw(l, rec):
    return {"address": l["a"], "topics": l["t"], "data": l["d"], "blockNumber": rec["block"], "timeStamp": None,
            "logIndex": l["li"], "transactionHash": rec["tx"]}


def process(rec, ctx):
    ctx.stats["receipts"] += 1
    if rec["status"] != 1:
        ctx.stats["failed_tx"] += 1
        return
    ts = ctx.ts.get(rec["block"])
    if ts is None:
        raise KeyError(f"no timestamp for block {rec['block']}")
    ev = []
    for l in sorted(rec["logs"], key=lambda x: x["li"]):
        kind, r = decode(_raw(l, rec))
        if kind is None:
            ctx.stats["undecoded"] += 1
            continue
        a = r["addr"]
        ok = ((kind.startswith("v3_") and kind != "v3_created" and (a in ctx.v3 or a in ctx.new_v3))
              or (kind == "v3_created" and a == C.V3_FACTORY) or (kind == "v2_created" and a == C.V2_FACTORY)
              or (kind.startswith("nfpm_") and a == C.V3_NFPM) or (kind.startswith("v4_") and a == C.V4_POOLMANAGER)
              or (kind.startswith("v2_") and kind != "v2_created" and (a in ctx.v2 or a in ctx.new_v2))
              or (kind == "nft_transfer" and a in (C.V3_NFPM, C.V4_POSM)))
        if not ok:
            ctx.stats["foreign_logs"] += 1
            continue
        r["ts"] = ts
        # a pool is registered as soon as its factory event is seen, so events of the same transaction
        # (the first mint usually is one) are accepted
        if kind == "v3_created":
            ctx.new_v3[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "fee": r["fee"], "sp": r["spacing"], "block": r["block"], "ts": ts}
        elif kind == "v2_created":
            ctx.new_v2[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "block": r["block"], "ts": ts, "i": r["index"]}
        ev.append((kind, r))
    nf = [(k, r) for k, r in ev if k.startswith("nfpm_")]
    used = set()

    def match(kind, r, keys):
        best = None
        for k, n in nf:
            if k == kind and id(n) not in used and n["li"] > r["li"] and all(n[x] == r[x] for x in keys):
                if best is None or n["li"] < best["li"]:
                    best = n
        if best is None:
            ctx.stats["unmatched_nfpm"] += 1
            return None
        used.add(id(best))
        return best["token_id"]

    common = {"trader": rec["from"], "txto": rec["to"], "usd": None}
    for kind, r in ev:
        b = {"block": r["block"], "ts": ts, "tx": r["tx"], "li": r["li"]}
        if kind == "v3_swap":
            ctx.swaps.append({**b, "ver": 3, "pool": r["addr"], "a0": r["a0"], "a1": r["a1"], "sqrtp": r["sqrtp"], "tick": r["tick"],
                              "liq": r["liq"], "fee": (ctx.v3.get(r["addr"]) or ctx.new_v3[r["addr"]])["fee"],
                              "sender": r["sender"], "recipient": r["recipient"], **common})
        elif kind == "v4_swap":
            ctx.v4_sqrtp[r["pool"]] = r["sqrtp"]
            ctx.swaps.append({**b, "ver": 4, "pool": r["pool"], "a0": r["a0"], "a1": r["a1"], "sqrtp": r["sqrtp"], "tick": r["tick"],
                              "liq": r["liq"], "fee": r["fee"], "sender": r["sender"], "recipient": None, **common})
        elif kind == "v2_swap":
            ctx.swaps.append({**b, "ver": 2, "pool": r["addr"], "a0": r["a0"], "a1": r["a1"], "sqrtp": None, "tick": None, "liq": None,
                              "fee": 3000, "sender": r["sender"], "recipient": r["recipient"], **common})
        elif kind in ("v3_mint", "v3_burn", "v3_collect"):
            nfpm = r["owner"] == C.V3_NFPM
            if kind == "v3_mint":
                k, tid, dl = "add", match("nfpm_inc", r, ("liq", "a0", "a1")) if nfpm else None, r["liq"]
            elif kind == "v3_burn":
                k = "remove" if r["liq"] else "poke"
                tid, dl = (match("nfpm_dec", r, ("liq", "a0", "a1")) if nfpm and r["liq"] else None), -r["liq"]
            else:
                k, tid, dl = "collect", (match("nfpm_collect", r, ("a0", "a1")) if nfpm else None), 0
            ctx.liq.append({**b, "ver": 3, "pool": r["addr"], "kind": k, "owner": r["owner"], "tl": r["tl"], "tu": r["tu"], "dliq": dl,
                            "a0": r["a0"], "a1": r["a1"], "token_id": tid, "lp": None, **common})
        elif kind == "v4_modify":
            sp = ctx.v4_sqrtp.get(r["pool"])
            a0 = a1 = None
            if sp is None:
                ctx.stats["v4_no_price"] += 1
            elif r["dliq"]:
                a0, a1 = amm.amounts_for_liquidity(sp, r["tl"], r["tu"], abs(r["dliq"]))
            k = "add" if r["dliq"] > 0 else ("remove" if r["dliq"] < 0 else "poke")
            tid = int(r["salt"], 16) if r["sender"] == C.V4_POSM else None
            ctx.liq.append({**b, "ver": 4, "pool": r["pool"], "kind": k, "owner": r["sender"], "tl": r["tl"], "tu": r["tu"], "dliq": r["dliq"],
                            "a0": a0, "a1": a1, "token_id": tid, "lp": None, **common})
        elif kind in ("v2_mint", "v2_burn"):
            ctx.liq.append({**b, "ver": 2, "pool": r["addr"], "kind": "add" if kind == "v2_mint" else "remove", "owner": r["sender"],
                            "tl": None, "tu": None, "dliq": None, "a0": r["a0"], "a1": r["a1"], "token_id": None, "lp": None, **common})
        elif kind == "v4_init":
            ctx.v4_sqrtp[r["pool"]] = r["sqrtp"]
            ctx.new_v4[r["pool"]] = {"t0": r["token0"], "t1": r["token1"], "fee": r["fee"], "sp": r["spacing"], "hooks": r["hooks"],
                                     "block": r["block"], "ts": ts, "sqrtp0": str(r["sqrtp"]), "tick0": r["tick"]}
        elif kind == "nft_transfer":
            ctx.nft.append({**b, "ver": 3 if r["addr"] == C.V3_NFPM else 4, "token_id": r["token_id"], "frm": r["frm"], "to": r["to"]})
        elif kind in ("v3_flash", "v3_collect_protocol", "v3_set_fee_protocol", "v3_init", "v4_donate", "v4_protocol_fee"):
            m = {**b, "ver": 4 if kind.startswith("v4") else 3, "pool": r.get("pool") or r["addr"], "kind": kind[3:]}
            for f in ("a0", "a1", "paid0", "paid1", "new0", "new1", "protocol_fee", "sqrtp", "tick"):
                if f in r:
                    m[f] = str(r[f]) if isinstance(r[f], int) and abs(r[f]) > 2 ** 53 else r[f]
            ctx.misc.append(m)


def resolve_lp(liq_rows, nft_events, owner_now):
    """Position owner for every liquidity row.
    NFT positions (v3 NonfungiblePositionManager, v4 PositionManager): the NFT holder at that log, taken from
    the NFT's Transfer events; for an NFT minted before the data starts, the current holder (owner_now), and
    if the NFT no longer exists, the transaction sender. Direct positions: the on-chain owner itself."""
    hist = {}
    for e in sorted(nft_events, key=lambda x: (x["block"], x["li"])):
        hist.setdefault((e["ver"], e["token_id"]), []).append((e["block"], e["li"], e["to"]))
    src = {"nft_transfer": 0, "owner_now": 0, "tx_sender": 0, "direct": 0}
    for r in liq_rows:
        tid = r.get("token_id")
        if tid is None:
            r["lp"] = r["owner"]
            src["direct"] += 1
            continue
        h = hist.get((r["ver"], tid))
        who = None
        if h:
            # the transfer that mints an NFT comes before the pool event in the same transaction for v4 and
            # after it for v3, so "at or before this log, else the first one in this block" covers both
            before = [x for x in h if (x[0], x[1]) <= (r["block"], r["li"])]
            who = before[-1][2] if before else (h[0][2] if h[0][0] == r["block"] else None)
            if who == C.NATIVE:  # burned NFT: owner just before the burn
                idx = [x[2] for x in h]
                who = next((x for x in reversed(idx[:len(before)]) if x != C.NATIVE), None)
        if who:
            src["nft_transfer"] += 1
        else:
            who = owner_now.get(f"{r['ver']}:{tid}")
            if who:
                src["owner_now"] += 1
            else:
                who = r["trader"]
                src["tx_sender"] += 1
        r["lp"] = who
    return src
