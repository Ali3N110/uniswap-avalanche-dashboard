"""Liquidity and LPs tab, Traders tab."""
import datetime as dt
import statistics

from . import amm
from . import config as C
from .derive_a import rnd
from .price import token_usd
from .tvl import add_days


# ---- positions ---------------------------------------------------------------------------------------
def build_positions(liq_rows, full_pools, minted):
    """Replay liquidity rows (exact integers, ascending) into positions.
    A position is complete when its whole history is in the data: every v4 position, every v3 position in a
    pool whose liquidity history was loaded from pool creation (full_pools), and every v3 NFT position whose
    NFT was minted inside the data (minted = {token_id})."""
    pos = {}
    for r in liq_rows:
        if r["ver"] == 2:
            continue
        tid = r["token_id"]
        k = (r["ver"], r["pool"], "nft", tid) if tid is not None else (r["ver"], r["pool"], r["owner"], r["tl"], r["tu"])
        p = pos.get(k)
        if p is None:
            p = pos[k] = {"ver": r["ver"], "pool": r["pool"], "tl": r["tl"], "tu": r["tu"], "liq": 0, "lp": r["lp"], "first": r["ts"],
                          "first_kind": r["kind"], "closed": None, "adds": [], "removes": [], "collects": [], "nft": tid is not None,
                          "complete": r["ver"] == 4 or r["pool"] in full_pools or (tid is not None and tid in minted), "last": r["ts"]}
        p["last"] = r["ts"]
        p["lp"] = r["lp"] or p["lp"]
        if r["kind"] == "add":
            p["liq"] += r["dliq"] or 0
            p["adds"].append((r["ts"], r["a0"], r["a1"], r["block"], r["li"]))
            p["closed"] = None
        elif r["kind"] == "remove":
            p["liq"] += r["dliq"] or 0
            p["removes"].append((r["ts"], r["a0"], r["a1"], r["block"], r["li"]))
            if p["liq"] <= 0:
                p["closed"] = r["ts"]
        elif r["kind"] == "collect":
            p["collects"].append((r["ts"], r["a0"], r["a1"], r["block"], r["li"]))
    return pos


def _range_bucket(tl, tu, spacing):
    if spacing and tl <= amm.MIN_TICK + spacing and tu >= amm.MAX_TICK - spacing:
        return "full range"
    w = (1.0001 ** (tu - tl) - 1) * 100
    for hi, name in ((1, "up to 1%"), (5, "1% to 5%"), (20, "5% to 20%"), (100, "20% to 100%")):
        if w <= hi:
            return name
    return "over 100%"


RANGE_ORDER = ["up to 1%", "1% to 5%", "5% to 20%", "20% to 100%", "over 100%", "full range"]


def lp_state(cx, positions, cov, main_pools, sp_now, tick_now, names):
    """Open positions at the snapshot block (read from the chain, see positions.py): counts, in-range share,
    range width, concentration per main pool. USD is the principal at the current pool price; fees that
    were earned but not collected are not part of it."""
    meta = {r[0]: r[1:] for r in cx.q("select id, ver, t0, t1, d0, d1, sp, name from pools")}
    per_pool = {}
    tot = {3: {"open": 0, "lps": set()}, 4: {"open": 0, "lps": set()}}
    inr = {"in": 0.0, "out": 0.0, "n_in": 0, "n_out": 0}
    width = {k: [0, 0.0] for k in RANGE_ORDER}
    lp_counts = {}
    for p in positions:
        if p["liq"] <= 0:
            continue
        m = meta.get(p["pool"])
        if not m:
            continue
        ver, t0, t1, d0, d1, spc, name = m
        tot[ver]["open"] += 1
        tot[ver]["lps"].add(p["lp"])
        lp_counts.setdefault(p["pool"], set()).add(p["lp"])
        sp = sp_now.get(p["pool"])
        p0, p1 = cx.tok_px_val.get(t0), cx.tok_px_val.get(t1)
        if not sp or d0 is None or d1 is None or (p0 is None and p1 is None):
            continue
        x0, x1 = amm.amounts_for_liquidity(sp, p["tl"], p["tu"], p["liq"])
        usd = (x0 / 10 ** d0) * (p0 or 0) + (x1 / 10 ** d1) * (p1 or 0)
        tk = tick_now.get(p["pool"])
        in_range = tk is not None and p["tl"] <= tk < p["tu"]
        inr["in" if in_range else "out"] += usd
        inr["n_in" if in_range else "n_out"] += 1
        b = width[_range_bucket(p["tl"], p["tu"], spc)]
        b[0] += 1
        b[1] += usd
        if p["pool"] in main_pools:
            e = per_pool.setdefault(p["pool"], {"usd": {}, "in": 0.0, "tot": 0.0, "n": 0})
            e["usd"][p["lp"]] = e["usd"].get(p["lp"], 0.0) + usd
            e["tot"] += usd
            e["in"] += usd if in_range else 0
            e["n"] += 1
    conc = []
    for pid in main_pools:
        e = per_pool.get(pid)
        m = meta.get(pid)
        if not e or not m or e["tot"] <= 0:
            continue
        ranked = sorted(e["usd"].items(), key=lambda x: -x[1])
        tv = cx.tvl_now.get(pid)
        c = cov.get(pid)

        def share(n):
            return rnd(sum(v for _, v in ranked[:n]) / e["tot"] * 100, 2)

        conc.append({"pool": pid, "name": m[6], "ver": m[0], "positions": e["n"], "lps": len(ranked), "position_usd": rnd(e["tot"], 0),
                     "tvl": rnd(tv, 0), "coverage_pct": rnd(c[2], 2) if c and c[2] is not None else None,
                     "in_range_pct": rnd(e["in"] / e["tot"] * 100, 2),
                     "top1": share(1), "top5": share(5), "top10": share(10),
                     "top": [{"lp": a, "usd": rnd(v, 0), "share": rnd(v / e["tot"] * 100, 2), "label": names.get(a)} for a, v in ranked[:5]]})
    conc.sort(key=lambda x: -(x["position_usd"] or 0))
    tv = inr["in"] + inr["out"]
    return ({"open_positions": {f"v{v}": tot[v]["open"] for v in (3, 4)}, "lps_with_open": {f"v{v}": len(tot[v]["lps"]) for v in (3, 4)},
             "in_range": {"usd_in": rnd(inr["in"], 0), "usd_out": rnd(inr["out"], 0), "pct_in": rnd(inr["in"] / tv * 100, 2) if tv else None,
                          "positions_in": inr["n_in"], "positions_out": inr["n_out"]},
             "range_width": [{"bucket": k, "positions": width[k][0], "usd": rnd(width[k][1], 0)} for k in RANGE_ORDER],
             "concentration": conc}, {k: len(v) for k, v in lp_counts.items()})


def lifetimes(pos):
    xs = [p["closed"] - p["first"] for p in pos.values() if p["complete"] and p["closed"] and p["first_kind"] == "add"]
    bk = [(3600, "under 1 hour"), (86400, "1 hour to 1 day"), (7 * 86400, "1 to 7 days"), (30 * 86400, "7 to 30 days"), (None, "over 30 days")]
    out, lo = [], 0
    for hi, name in bk:
        out.append({"bucket": name, "positions": sum(1 for x in xs if x >= lo and (hi is None or x < hi))})
        lo = hi or lo
    return {"closed_positions": len(xs), "median_hours": rnd(statistics.median(xs) / 3600, 2) if xs else None, "buckets": out}


def lp_vs_hold(cx, pos, start_ts):
    """Closed v3 NFT positions whose whole life is inside the trade data and whose two tokens are both trusted.
    deposit = tokens added, valued when added. hold = the same tokens valued at the close.
    out = everything collected (principal and fees), valued when collected. fees = collected minus principal
    removed. net vs hold = out - hold; price effect = principal removed (valued at removal) - hold."""
    meta = {r[0]: r[1:] for r in cx.q("select id, t0, t1, d0, d1, name from pools where ver=3")}
    rows = []
    skipped = {"not_trusted_pair": 0, "no_price": 0, "uncollected": 0}
    for p in pos.values():
        if p["ver"] != 3 or not p["nft"] or not p["closed"] or p["first_kind"] != "add" or p["first"] < start_ts or not p["complete"]:
            continue
        m = meta.get(p["pool"])
        if not m or m[0] not in C.TRUSTED or m[1] not in C.TRUSTED or m[2] is None or m[3] is None:
            skipped["not_trusted_pair"] += 1
            continue
        t0, t1, d0, d1, name = m

        def val(ts, a0, a1):
            p0, p1 = token_usd(cx.px, t0, ts // 3600), token_usd(cx.px, t1, ts // 3600)
            if p0 is None or p1 is None:
                return None
            return a0 / 10 ** d0 * p0 + a1 / 10 ** d1 * p1

        dep = [val(ts, a0, a1) for ts, a0, a1, *_ in p["adds"]]
        hold = val(p["closed"], sum(a[1] for a in p["adds"]), sum(a[2] for a in p["adds"]))
        prin = [val(ts, a0, a1) for ts, a0, a1, *_ in p["removes"]]
        col = [val(ts, a0, a1) for ts, a0, a1, *_ in p["collects"]]
        if None in dep or hold is None or None in prin or None in col:
            skipped["no_price"] += 1
            continue
        c0, c1 = sum(a[1] for a in p["collects"]), sum(a[2] for a in p["collects"])
        r0, r1 = sum(a[1] for a in p["removes"]), sum(a[2] for a in p["removes"])
        if c0 < r0 or c1 < r1 or not p["collects"] or max(a[0] for a in p["collects"]) < p["closed"]:
            skipped["uncollected"] += 1   # principal still owed inside the pool: the result is not final
            continue
        fees = val(p["closed"], c0 - r0, c1 - r1)
        d = sum(dep)
        if d < 10:
            continue
        rows.append({"pool": p["pool"], "name": name, "deposit": d, "hold": hold, "out": sum(col), "fees": fees,
                     "price_effect": sum(prin) - hold, "net": sum(col) - hold, "days": (p["closed"] - p["first"]) / 86400})
    if not rows:
        return {"sample": 0, "skipped": skipped}
    D = sum(r["deposit"] for r in rows)

    def w(k):
        return rnd(sum(r[k] for r in rows) / D * 100, 3)

    by = {}
    for r in rows:
        e = by.setdefault(r["pool"], {"pool": r["pool"], "name": r["name"], "n": 0, "deposit": 0.0, "fees": 0.0, "price_effect": 0.0, "net": 0.0})
        e["n"] += 1
        for k in ("deposit", "fees", "price_effect", "net"):
            e[k] += r[k]
    pools = []
    for e in sorted(by.values(), key=lambda x: -x["deposit"])[:15]:
        pools.append({"pool": e["pool"], "name": e["name"], "positions": e["n"], "deposit": rnd(e["deposit"], 0),
                      "fees_pct": rnd(e["fees"] / e["deposit"] * 100, 3), "price_effect_pct": rnd(e["price_effect"] / e["deposit"] * 100, 3),
                      "net_pct": rnd(e["net"] / e["deposit"] * 100, 3)})
    nets = [r["net"] / r["deposit"] * 100 for r in rows]
    return {"sample": len(rows), "deposit_usd": rnd(D, 0), "fees_pct": w("fees"), "price_effect_pct": w("price_effect"), "net_pct": w("net"),
            "median_net_pct": rnd(statistics.median(nets), 3), "share_beating_hold": rnd(sum(1 for x in nets if x > 0) / len(nets) * 100, 1),
            "median_days": rnd(statistics.median(r["days"] for r in rows), 2), "pools": pools, "skipped": skipped}


def jit(cx, liq_rows):
    """Liquidity added and removed by the same position inside one block, with a swap in that pool between
    the two events (by log order). 30 days, v3 and v4."""
    a, b = cx.win(30)
    t0 = int(dt.datetime.fromisoformat(a + "T00:00:00+00:00").timestamp())
    t1 = int(dt.datetime.fromisoformat(b + "T00:00:00+00:00").timestamp()) + 86400
    by = {}
    for r in liq_rows:
        if r["ver"] != 2 and t0 <= r["ts"] < t1 and r["kind"] in ("add", "remove"):
            by.setdefault((r["block"], r["pool"]), []).append(r)
    hits = []
    for (block, pool), rs in by.items():
        adds = [r for r in rs if r["kind"] == "add"]
        rems = [r for r in rs if r["kind"] == "remove"]
        if not adds or not rems:
            continue
        for ad in adds:
            for rm in rems:
                if rm["li"] > ad["li"] and rm["tl"] == ad["tl"] and rm["tu"] == ad["tu"] and (rm["token_id"] == ad["token_id"]) and rm["owner"] == ad["owner"]:
                    sw = cx.q("select count(*), coalesce(sum(usd),0) from swaps where pool=? and block=? and li>? and li<?", pool, block, ad["li"], rm["li"])[0]
                    if sw[0]:
                        hits.append((pool, block, ad["lp"], sw[0], sw[1], ad["tx"]))
    pools = {}
    for pool, block, lp, n, usd, tx in hits:
        e = pools.setdefault(pool, [0, 0.0])
        e[0] += 1
        e[1] += usd
    tot = cx.q("select coalesce(sum(usd),0) from swaps where day between ? and ? and ver in (3,4)", a, b)[0][0]
    names = {r[0]: r[1] for r in cx.q("select id, name from pools")}
    return {"window": [a, b], "events": len(hits), "swap_usd": rnd(sum(h[4] for h in hits), 0), "lps": len({h[2] for h in hits}),
            "share_of_volume": rnd(sum(h[4] for h in hits) / tot * 100, 4) if tot else None,
            "pools": [{"pool": p, "name": names.get(p), "events": v[0], "swap_usd": rnd(v[1], 0)} for p, v in sorted(pools.items(), key=lambda x: -x[1][1])[:10]],
            "examples": [{"tx": h[5], "pool": h[0], "name": names.get(h[0]), "swap_usd": rnd(h[4], 0)} for h in sorted(hits, key=lambda h: -h[4])[:10]]}


def liquidity_daily(cx):
    """Adds, removals and net per UTC day and version, USD at the time of each event.
    v3 removals are the principal released by Burn events; v4 amounts are computed from the liquidity delta and
    the pool price at that log. Pools with one trusted token count only that side."""
    out = {"dates": cx.days}
    by = {}
    for d, v, kind, usd, n in cx.q("""select day, ver, kind, coalesce(sum(usd),0), count(*) from liq where day between ? and ?
                                      and kind in ('add','remove') group by day, ver, kind""", cx.first, cx.D):
        by[(d, v, kind)] = (usd, n)
    for v in (2, 3, 4):
        out[f"add_v{v}"] = [rnd(by.get((d, v, "add"), (0, 0))[0], 0) for d in cx.days]
        out[f"remove_v{v}"] = [rnd(by.get((d, v, "remove"), (0, 0))[0], 0) for d in cx.days]
        out[f"events_v{v}"] = [by.get((d, v, "add"), (0, 0))[1] + by.get((d, v, "remove"), (0, 0))[1] for d in cx.days]
    out["add"] = [sum(out[f"add_v{v}"][i] for v in (2, 3, 4)) for i in range(len(cx.days))]
    out["remove"] = [sum(out[f"remove_v{v}"][i] for v in (2, 3, 4)) for i in range(len(cx.days))]
    out["net"] = [a - r for a, r in zip(out["add"], out["remove"])]
    lps = {}
    first = {}
    for d, lp in cx.q("select day, lp from liq where kind in ('add','remove') and lp is not null group by day, lp order by day"):
        first.setdefault(lp, d)
        if d >= cx.first and d <= cx.D:
            e = lps.setdefault(d, [0, 0])
            e[0] += 1
            e[1] += 1 if first[lp] == d else 0
    out["lps_active"] = [lps.get(d, [0, 0])[0] for d in cx.days]
    out["lps_new"] = [lps.get(d, [0, 0])[1] for d in cx.days]
    out["lps_returning"] = [a - n for a, n in zip(out["lps_active"], out["lps_new"])]
    return out


def liquidity_tables(cx):
    a, b = cx.win(30)
    largest = [{"ts": ts, "ver": ver, "pool": pool, "name": name, "kind": kind, "usd": rnd(usd, 0), "lp": lp, "tx": tx}
               for ts, ver, pool, name, kind, usd, lp, tx in cx.q(
                   """select l.ts, l.ver, l.pool, p.name, l.kind, l.usd, l.lp, l.tx from liq l join pools p on p.id=l.pool
                      where l.day between ? and ? and l.kind in ('add','remove') and l.usd is not null order by l.usd desc limit 40""", a, b)]
    by_pool = [{"pool": pool, "name": name, "ver": ver, "add": rnd(ad, 0), "remove": rnd(rm, 0), "net": rnd(ad - rm, 0), "events": n}
               for pool, name, ver, ad, rm, n in cx.q(
                   """select l.pool, p.name, l.ver, coalesce(sum(case when l.kind='add' then l.usd end),0),
                      coalesce(sum(case when l.kind='remove' then l.usd end),0), count(*) from liq l join pools p on p.id=l.pool
                      where l.day between ? and ? and l.kind in ('add','remove') group by l.pool""", a, b)]
    by_pool.sort(key=lambda r: -abs(r["net"]))
    tok = {}
    for t0, t1, kind, f0, f1, hour in cx.q("""select p.t0, p.t1, l.kind, l.f0, l.f1, l.ts/3600 from liq l join pools p on p.id=l.pool
                                               where l.day between ? and ? and l.kind in ('add','remove') and l.f0 is not null""", a, b):
        s = 1 if kind == "add" else -1
        for t, f in ((t0, f0), (t1, f1)):
            p = token_usd(cx.px, t, hour) if t in C.TRUSTED else None
            if p is None or not f:
                continue
            k = C.WAVAX if t == C.NATIVE else t
            e = tok.setdefault(k, [0.0, 0.0])
            e[0 if s > 0 else 1] += abs(f) * p
    by_token = [{"token": t, "sym": cx.sym(t), "add": rnd(v[0], 0), "remove": rnd(v[1], 0), "net": rnd(v[0] - v[1], 0)}
                for t, v in sorted(tok.items(), key=lambda x: -abs(x[1][0] - x[1][1]))]
    return {"window": [a, b], "largest": largest, "by_pool": by_pool[:25], "by_token": by_token}


# ---- traders -----------------------------------------------------------------------------------------
RULES = [
    {"id": "R1", "text": "1,000 or more swaps in the 30 days"},
    {"id": "R2", "text": "200 or more swaps on a single UTC day"},
    {"id": "R3", "text": "20 or more round trips: the address swapped the same pool in both directions within one block"},
]


def traders(cx):
    out = {"dates": cx.days}
    first = {r[0]: r[1] for r in cx.q("select trader, min(day) from swaps group by trader")}
    act = {r[0]: r[1] for r in cx.q("select day, count(distinct trader) from swaps where day between ? and ? group by day", cx.first, cx.D)}
    new = {}
    for t, d in first.items():
        new[d] = new.get(d, 0) + 1
    out["active"] = [act.get(d, 0) for d in cx.days]
    out["new"] = [new.get(d, 0) for d in cx.days]
    out["returning"] = [a - n for a, n in zip(out["active"], out["new"])]
    # weekly cohorts: complete ISO weeks (Monday to Sunday) inside the data
    def monday(d):
        x = dt.date.fromisoformat(d)
        return (x - dt.timedelta(days=x.weekday())).isoformat()

    w0 = monday(cx.first)
    if w0 < cx.first:
        w0 = add_days(w0, 7)
    weeks = []
    w = w0
    while add_days(w, 6) <= cx.D:
        weeks.append(w)
        w = add_days(w, 7)
    wk_of = {}
    for t, d in cx.q("select distinct trader, day from swaps where day between ? and ?", w0, cx.D):
        wk_of.setdefault(t, set()).add(monday(d))
    cohorts = []
    for i, wk in enumerate(weeks):
        members = [t for t, d in first.items() if d >= cx.first and monday(d) == wk and d >= wk]
        if not members:
            continue
        ret = []
        for j in range(1, min(9, len(weeks) - i)):
            tw = weeks[i + j]
            ret.append(rnd(sum(1 for t in members if tw in wk_of.get(t, ())) / len(members) * 100, 2))
        cohorts.append({"week": wk, "size": len(members), "retention": ret})
    out["cohorts"] = cohorts
    out["cohort_note"] = ("A trader's cohort is the week of its first swap in this dataset, which starts on " + cx.first +
                          ". Addresses active before that date look new in the first weeks.")
    a, b = cx.win(30)
    rows = cx.q("""select trader, coalesce(sum(usd),0), count(*), count(distinct pool), count(distinct day), count(distinct tx)
                   from swaps where day between ? and ? group by trader order by 2 desc""", a, b)
    tot = sum(r[1] for r in rows) or 1
    n1000 = {r[0] for r in rows if r[2] >= 1000}
    n200 = {r[0] for r in cx.q("select trader from swaps where day between ? and ? group by trader, day having count(*) >= 200", a, b)}
    rt = {r[0] for r in cx.q("""select trader from (select trader, pool, block from swaps where day between ? and ? and f0 is not null
                                group by trader, pool, block having min(f0) < 0 and max(f0) > 0) group by trader having count(*) >= 20""", a, b)}
    flagged = n1000 | n200 | rt
    out["top"] = [{"trader": t, "usd": rnd(usd, 0), "share": rnd(usd / tot * 100, 3), "swaps": n, "pools": pools, "days": days, "txs": txs,
                   "rules": [x for x, s in (("R1", n1000), ("R2", n200), ("R3", rt)) if t in s]} for t, usd, n, pools, days, txs in rows[:100]]

    def top(n):
        return rnd(sum(r[1] for r in rows[:n]) / tot * 100, 2)

    out["concentration"] = {"window": [a, b], "traders": len(rows), "top1": top(1), "top10": top(10), "top100": top(100), "usd": rnd(tot, 0)}
    fl = [r for r in rows if r[0] in flagged]
    out["automated"] = {"window": [a, b], "rules": RULES, "addresses": len(fl), "share_of_addresses": rnd(len(fl) / len(rows) * 100, 2) if rows else None,
                        "swaps": sum(r[2] for r in fl), "share_of_swaps": rnd(sum(r[2] for r in fl) / (sum(r[2] for r in rows) or 1) * 100, 2),
                        "usd": rnd(sum(r[1] for r in fl), 0), "share_of_volume": rnd(sum(r[1] for r in fl) / tot * 100, 2),
                        "by_rule": {"R1": len(n1000), "R2": len(n200), "R3": len(rt)}}
    return out
