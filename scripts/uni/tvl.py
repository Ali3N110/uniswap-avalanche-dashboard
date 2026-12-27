"""Pool balances and TVL.

v3: TVL of a pool = its token0 and token1 balances (balanceOf the pool), so it includes fees that LPs have
earned but not collected and any protocol fees not yet withdrawn. This is the same basis DefiLlama uses.
History: balance at the end of day D = balance at the snapshot block minus every token movement after D
(swaps, mints, collects, flash-loan fees, protocol-fee withdrawals). scripts/validate checks a sample of
these reconstructed balances against archive balanceOf calls.

v4: all pools share one PoolManager, so a pool has no balance of its own. Pool TVL = the principal of its
open positions at the pool price (uncollected fees are NOT included; this is stated on the page). The
version total is also read as the PoolManager's token balances, which do include fees and hook funds.

v2: reserves from getReserves at the snapshot block.
"""
import datetime as dt

from . import amm


def day_range(a, b):
    d0, d1 = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
    return [(d0 + dt.timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def add_days(d, n):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


def day_end_hour(d):
    return int(dt.datetime.fromisoformat(d + "T00:00:00+00:00").timestamp()) // 3600 + 23


def v3_balance_history(con, snap, days, today):
    """{pool: {day: (bal0, bal1)}} in whole tokens for every day in `days`, plus the flows used.
    snap: {pool: {"b0","b1"}} raw balances at the snapshot block. Days after the last complete day ("today")
    are folded into the starting point."""
    dec = {r[0]: (r[1], r[2]) for r in con.execute("select id, d0, d1 from pools where ver=3")}
    flow = {}

    def add(pool, day, f0, f1):
        if f0 is None or f1 is None:
            return
        d = flow.setdefault(pool, {}).setdefault(day, [0.0, 0.0])
        d[0] += f0
        d[1] += f1

    # Each pool was read at its own block ("blk"); only movements up to that block belong to its history.
    con.execute("create temp table if not exists snapblk(pool text primary key, blk int)")
    con.execute("delete from snapblk")
    con.executemany("insert into snapblk values(?,?)", [(p, s.get("blk") or 10 ** 12) for p, s in snap.items()])
    for pool, day, f0, f1 in con.execute("""select s.pool, s.day, sum(s.f0), sum(s.f1) from swaps s join snapblk b on b.pool = s.pool
                                            where s.ver=3 and s.block <= b.blk group by s.pool, s.day"""):
        add(pool, day, f0, f1)
    for pool, day, kind, f0, f1 in con.execute("""select s.pool, s.day, s.kind, sum(s.f0), sum(s.f1) from liq s join snapblk b on b.pool = s.pool
                                                  where s.ver=3 and s.kind in ('add','collect') and s.block <= b.blk group by s.pool, s.day, s.kind"""):
        s = 1 if kind == "add" else -1
        add(pool, day, s * (f0 or 0), s * (f1 or 0))
    for pool, day, kind, f0, f1 in con.execute("""select s.pool, s.day, s.kind, s.f0, s.f1 from misc s join snapblk b on b.pool = s.pool
                                                  where s.ver=3 and s.kind in ('flash','collect_protocol') and s.block <= b.blk"""):
        s = 1 if kind == "flash" else -1
        add(pool, day, s * (f0 or 0), s * (f1 or 0))
    out = {}
    rdays = list(reversed(days))
    for pool, s in snap.items():
        d0, d1 = dec.get(pool, (None, None))
        if d0 is None or d1 is None or s["b0"] is None or s["b1"] is None:
            continue
        b0, b1 = s["b0"] / 10 ** d0, s["b1"] / 10 ** d1
        fl = flow.get(pool, {})
        for d, (x0, x1) in fl.items():
            if d > days[-1]:  # the unfinished current day
                b0 -= x0
                b1 -= x1
        hist = {}
        for d in rdays:
            hist[d] = (b0, b1)
            if d in fl:
                b0 -= fl[d][0]
                b1 -= fl[d][1]
        out[pool] = hist
    return out


def v4_position_history(liq_rows, swap_last, v4_pools, days, dec):
    """Principal of open v4 positions per pool at the end of each day.
    liq_rows: store rows (exact integers) for ver 4, ascending. swap_last: {pool: {day: sqrtPriceX96 of the
    last swap on or before that day}} as a carried-forward lookup function. Returns {pool: {day: (bal0, bal1)}}
    and the final position map {pool: {(tl, tu): liquidity}}."""
    by_pool = {}
    for r in liq_rows:
        if r["ver"] == 4 and r["dliq"]:
            by_pool.setdefault(r["pool"], []).append(r)
    out, final = {}, {}
    for pool, rows in by_pool.items():
        d0, d1 = dec.get(pool, (None, None))
        if d0 is None or d1 is None:
            continue
        pos = {}
        i = 0
        hist = {}
        last_key, last_val = None, (0.0, 0.0)
        for d in days:
            end = int(dt.datetime.fromisoformat(d + "T00:00:00+00:00").timestamp()) + 86400
            changed = False
            while i < len(rows) and rows[i]["ts"] < end:
                k = (rows[i]["tl"], rows[i]["tu"])
                pos[k] = pos.get(k, 0) + rows[i]["dliq"]
                if not pos[k]:
                    del pos[k]
                i += 1
                changed = True
            sp = swap_last(pool, d)
            key = sp
            if changed or key != last_key:
                a0 = a1 = 0
                if sp:
                    for (tl, tu), L in pos.items():
                        if L > 0:
                            x0, x1 = amm.amounts_for_liquidity(sp, tl, tu, L)
                            a0 += x0
                            a1 += x1
                last_val = (a0 / 10 ** d0, a1 / 10 ** d1)
                last_key = key
            hist[d] = last_val
        while i < len(rows):  # the unfinished current day
            k = (rows[i]["tl"], rows[i]["tu"])
            pos[k] = pos.get(k, 0) + rows[i]["dliq"]
            if not pos[k]:
                del pos[k]
            i += 1
        out[pool] = hist
        final[pool] = pos
    return out, final


def value(bal, p0, p1):
    """(usd, partial). partial is True when one side has no price and is left out."""
    b0, b1 = bal
    if p0 is None and p1 is None:
        return None, True
    v = (b0 * p0 if p0 is not None else 0.0) + (b1 * p1 if p1 is not None else 0.0)
    return v, (p0 is None or p1 is None)
