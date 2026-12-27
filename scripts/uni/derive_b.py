"""Trades tab: recent trades, largest trades, size distribution, hourly heatmap, tokens, price impact, routing."""
import statistics

from . import config as C
from .derive_a import rnd
from .price import _key, token_usd

BUCKETS = [(0, 10, "under $10"), (10, 100, "$10 to $100"), (100, 1000, "$100 to $1K"), (1000, 10000, "$1K to $10K"),
           (10000, 100000, "$10K to $100K"), (100000, None, "$100K and more")]


class PoolIndex:
    """Compact pool dictionary shared by the trade tables of one JSON file."""

    def __init__(self, cx):
        self.cx, self.ids, self.rows = cx, {}, []
        self.meta = {r[0]: r[1:] for r in cx.q("select id, ver, t0, t1, fee, name, dyn from pools")}

    def idx(self, pool):
        if pool not in self.ids:
            ver, t0, t1, fee, name, dyn = self.meta[pool]
            self.ids[pool] = len(self.rows)
            self.rows.append([pool, ver, name, self.cx.sym(t0), self.cx.sym(t1), t0, t1])
        return self.ids[pool]


def _trade(pi, r):
    ts, ver, pool, f0, f1, usd, trader, tx, txto, li = r
    return [ts, pi.idx(pool), None if f0 is None else float(f"{f0:.8g}"), None if f1 is None else float(f"{f1:.8g}"),
            rnd(usd), trader, tx, li]


SEL = "select ts, ver, pool, f0, f1, usd, trader, tx, txto, li from swaps"


def trades(cx, n_recent=4000):
    pi = PoolIndex(cx)
    out = {"cols": ["ts", "pool", "amount0", "amount1", "usd", "trader", "tx", "log_index"],
           "note": "amount0 and amount1 are the pool's change: positive means the pool received that token (the trader sold it)."}
    out["recent"] = [_trade(pi, r) for r in cx.q(SEL + " order by block desc, li desc limit ?", n_recent)]
    out["largest"] = {}
    for label, n in (("24H", 1), ("7D", 7), ("30D", 30)):
        a, b = cx.win(n)
        out["largest"][label] = [_trade(pi, r) for r in cx.q(SEL + " where day between ? and ? and usd is not null order by usd desc limit 30", a, b)]
    out["pools"] = pi.rows
    out["size"] = {}
    for label, n in (("24H", 1), ("7D", 7), ("30D", 30)):
        a, b = cx.win(n)
        vals = [r[0] for r in cx.q("select usd from swaps where day between ? and ? and usd is not null order by usd", a, b)]
        bk = []
        for lo, hi, name in BUCKETS:
            xs = [v for v in vals if v >= lo and (hi is None or v < hi)]
            bk.append({"bucket": name, "swaps": len(xs), "usd": rnd(sum(xs))})
        out["size"][label] = {"buckets": bk, "swaps": len(vals), "avg": rnd(sum(vals) / len(vals)) if vals else None,
                              "median": rnd(statistics.median(vals)) if vals else None,
                              "unpriced": cx.q("select count(*) from swaps where day between ? and ? and usd is null", a, b)[0][0]}
    a, b = cx.win(30)
    hm = {(int(w), int(h)): (n, usd) for w, h, n, usd in cx.q(
        "select strftime('%w', day), hour % 24, count(*), coalesce(sum(usd),0) from swaps where day between ? and ? group by 1, 2", a, b)}
    out["heatmap"] = {"window": [a, b], "weekdays": ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
                      "swaps": [[hm.get((w, h), (0, 0))[0] for h in range(24)] for w in range(7)],
                      "usd": [[rnd(hm.get((w, h), (0, 0))[1], 0) for h in range(24)] for w in range(7)]}
    return out


def tokens_view(cx, top=60):
    """Per token over 30 days. net_usd > 0 means traders bought more of the token than they sold."""
    a, b = cx.win(30)
    rows = cx.q("""
      with legs as (
        select p.t0 tok, s.pool pool, s.usd usd, s.f0 amt, s.trader trader from swaps s join pools p on p.id=s.pool where s.day between ?1 and ?2
        union all
        select p.t1, s.pool, s.usd, s.f1, s.trader from swaps s join pools p on p.id=s.pool where s.day between ?1 and ?2)
      select tok, count(*), coalesce(sum(usd),0), coalesce(sum(case when amt < 0 then usd when amt > 0 then -usd end),0),
             -coalesce(sum(amt),0), count(distinct trader), count(distinct pool) from legs group by tok order by 3 desc limit ?3""", a, b, top)
    main = {}
    for tok, pool, name, usd in cx.q("""
      with legs as (select p.t0 tok, s.pool, p.name, s.usd from swaps s join pools p on p.id=s.pool where s.day between ?1 and ?2
                    union all select p.t1, s.pool, p.name, s.usd from swaps s join pools p on p.id=s.pool where s.day between ?1 and ?2)
      select tok, pool, name, sum(usd) from legs group by tok, pool order by 4 desc""", a, b):
        if len(main.setdefault(tok, [])) < 3:
            main[tok].append([pool, name, rnd(usd, 0)])
    out = []
    for tok, n, usd, net_usd, net_amt, traders, pools in rows:
        kind = C.TRUSTED.get(tok, (None, None))[1]
        out.append({"token": tok, "sym": cx.sym(tok), "trusted": kind is not None, "kind": kind, "swaps": n, "usd": rnd(usd, 0),
                    "net_usd": rnd(net_usd, 0), "net_amount": float(f"{net_amt:.6g}"), "traders": traders, "pools": pools,
                    "px": rnd(cx.tok_px_now.get(tok), 8), "main_pools": main.get(tok, [])})
    return {"window": [a, b], "rows": out}


def impact(cx, pools):
    """Median price move per swap, by trade size, for the main v3 and v4 pools (30 days).
    The move is |price after / price before - 1| where 'before' is the price left by the previous swap in the
    same pool, so it is the pool's own price change caused by that swap."""
    a, b = cx.win(30)
    out = []
    for pool, name, ver in pools:
        rows = cx.q("select usd, move_bps from swaps where pool=? and day between ? and ? and usd is not null and move_bps is not null", pool, a, b)
        bk = []
        for lo, hi, label in BUCKETS[1:]:
            xs = [m for u, m in rows if u >= lo and (hi is None or u < hi)]
            bk.append({"bucket": label, "swaps": len(xs), "median_bps": rnd(statistics.median(xs), 3) if len(xs) >= 5 else None,
                       "p90_bps": rnd(sorted(xs)[int(len(xs) * 0.9)], 3) if len(xs) >= 20 else None})
        out.append({"pool": pool, "name": name, "ver": ver, "buckets": bk})
    return {"window": [a, b], "min_sample": 5, "pools": out}


def routing(cx, names):
    """Who called the swap: the contract the transaction was sent to (tx.to), 30 days.
    Official Uniswap routers are labelled from the Uniswap deployment pages. Any other contract shows its
    verified source name from Routescan when it has one; that name is the deployer's own label, not a judgement."""
    a, b = cx.win(30)
    rows = cx.q("""select txto, count(*), coalesce(sum(usd),0), count(distinct tx), count(distinct trader) from swaps
                   where day between ? and ? group by txto order by 3 desc""", a, b)
    tot = sum(r[2] for r in rows) or 1
    groups = {"uniswap": [0, 0.0, 0], "verified": [0, 0.0, 0], "unverified": [0, 0.0, 0]}
    out = []
    for txto, n, usd, txs, traders in rows:
        if txto in C.UNISWAP_ROUTERS:
            g, label = "uniswap", C.UNISWAP_ROUTERS[txto]
        elif names.get(txto):
            g, label = "verified", names[txto]
        else:
            g, label = "unverified", None
        groups[g][0] += n
        groups[g][1] += usd
        groups[g][2] += txs
        if len(out) < 40:
            out.append({"to": txto, "group": g, "label": label, "swaps": n, "usd": rnd(usd, 0), "share": rnd(usd / tot * 100, 2), "txs": txs, "traders": traders})
    return {"window": [a, b], "rows": out, "contracts": len(rows),
            "groups": {g: {"swaps": v[0], "usd": rnd(v[1], 0), "share": rnd(v[1] / tot * 100, 2), "txs": v[2]} for g, v in groups.items()}}


def routed(cx):
    """Per-pool volume counts every hop. Routed volume counts each transaction once: token amounts are netted
    across all Uniswap swaps in the transaction and the net input is valued (trusted tokens only)."""
    a, b = cx.win(30)
    per_pool = cx.q("select coalesce(sum(usd),0), count(*), count(distinct tx) from swaps where day between ? and ?", a, b)[0]
    con = cx.con
    con.execute("create temp table if not exists legs(tx text, tok text, amt real, hour int)")
    con.execute("delete from legs")
    con.execute("""insert into legs select s.tx, p.t0, s.f0, s.hour from swaps s join pools p on p.id=s.pool
                   where s.day between ? and ? and s.f0 is not null""", (a, b))
    con.execute("""insert into legs select s.tx, p.t1, s.f1, s.hour from swaps s join pools p on p.id=s.pool
                   where s.day between ? and ? and s.f1 is not null""", (a, b))
    dist = {}
    routed_usd = 0.0
    unpriced = 0

    def close(d, h, n):
        nonlocal routed_usd, unpriced
        vin = vout = 0.0
        ok_in = ok_out = False
        for tok, amt in d.items():
            p = token_usd(cx.px, tok, h) if tok in C.TRUSTED else None
            if p is None:
                continue
            if amt > 1e-12:
                vin += amt * p
                ok_in = True
            elif amt < -1e-12:
                vout += -amt * p
                ok_out = True
        v = vin if ok_in else (vout if ok_out else None)
        e = dist.setdefault(min(n // 2, 4), [0, 0.0])
        e[0] += 1
        if v is None:
            unpriced += 1
        else:
            e[1] += v
            routed_usd += v

    cur_tx, d, h, n = None, {}, None, 0
    # one transaction at a time: the query is ordered by transaction, so memory stays flat
    for tx, tok, amt, hh, cnt in con.execute("select tx, tok, sum(amt), min(hour), count(*) from legs group by tx, tok order by tx"):
        if tx != cur_tx:
            if cur_tx is not None:
                close(d, h, n)
            cur_tx, d, h, n = tx, {}, hh, 0
        k = _key(tok)
        d[k] = d.get(k, 0.0) + amt
        n += cnt
    if cur_tx is not None:
        close(d, h, n)
    con.execute("delete from legs")
    return {"window": [a, b], "per_pool_usd": rnd(per_pool[0], 0), "routed_usd": rnd(routed_usd, 0), "swaps": per_pool[1], "txs": per_pool[2],
            "unpriced_txs": unpriced, "hops": [{"hops": ("4+" if n == 4 else str(n)), "txs": dist[n][0], "routed_usd": rnd(dist[n][1], 0)} for n in sorted(dist)]}
