"""USD pricing, from the indexed swaps themselves.

1. Stablecoins on the trusted list are 1 USD (their peg is checked against DefiLlama every run).
2. Every other trusted token gets an hourly volume-weighted price from swaps in pools that pair it with a
   stablecoin; if an hour has too little such volume, from pools that pair it with AVAX; else the last
   known price is carried forward. Before its first observation a token has no price.
3. A swap's USD value is the amount of its reference token (the more trusted side of the pool) times that
   token's price in the swap's hour. A pool with no trusted token is unpriced and stays out of USD totals.
4. A token outside the trusted list is priced only for TVL and the token view, from its deepest pool
   against a trusted token, and only if that pool holds at least MIN_PRICE_LIQ_USD of the trusted token.
"""
from . import amm
from . import config as C

AVAX_KEYS = (C.WAVAX, C.NATIVE)


def _key(t):
    return C.WAVAX if t == C.NATIVE else t


def hourly_prices(con):
    """{token: {hour: usd}} for trusted non-stable tokens, carried forward from the first observation."""
    rows = con.execute("""
      select p.t0, p.t1, s.hour, sum(abs(s.f0)), sum(abs(s.f1)) from swaps s join pools p on p.id = s.pool
      where s.f0 is not null and s.f1 is not null and s.f0 != 0 and s.f1 != 0 group by p.t0, p.t1, s.hour""").fetchall()
    trusted = set(C.TRUSTED)
    direct, via = {}, {}   # via: token -> anchor -> hour -> [anchor amount, token amount]
    for t0, t1, h, v0, v1 in rows:
        if t0 not in trusted or t1 not in trusted:
            continue
        for tok, vt, other, vo in ((t0, v0, t1, v1), (t1, v1, t0, v0)):
            if tok in C.STABLES:
                continue
            k, o = _key(tok), _key(other)
            if other in C.STABLES:
                d = direct.setdefault(k, {}).setdefault(h, [0.0, 0.0])
            elif k != C.WAVAX and o in (C.WAVAX, C.PEG_ANCHOR.get(k)) and o != k:
                d = via.setdefault(k, {}).setdefault(o, {}).setdefault(h, [0.0, 0.0])
            else:
                continue
            d[0] += vo
            d[1] += vt
    if not rows:
        return {}
    h_min, h_max = min(r[2] for r in rows), max(r[2] for r in rows)
    hours = range(h_min, h_max + 1)

    px = {}
    obs = {h: usd / amt for h, (usd, amt) in direct.get(C.WAVAX, {}).items() if usd >= C.MIN_HOUR_VOL_USD and amt > 0}
    last, px[C.WAVAX] = None, {}
    for h in hours:
        last = obs.get(h, last)
        if last is not None:
            px[C.WAVAX][h] = last

    # Anchors first (BTC.b before WBTC.e), so an anchor's price exists when its derivative is priced.
    todo = sorted((set(direct) | set(via)) - {C.WAVAX}, key=lambda k: (k in C.PEG_ANCHOR, k))
    for k in todo:
        anchor = C.PEG_ANCHOR.get(k)
        out, last_usd, last_ratio = {}, None, None
        for h in hours:
            p = None
            d = direct.get(k, {}).get(h)
            if d and d[0] >= C.MIN_HOUR_VOL_USD and d[1] > 0:
                p = d[0] / d[1]
            else:
                # an hour with no stablecoin volume: the anchor pool first, then the AVAX pools
                for o in (anchor, C.WAVAX):
                    v = via.get(k, {}).get(o, {}).get(h) if o else None
                    po = px.get(o, {}).get(h) if o else None
                    if v and po and v[1] > 0 and v[0] * po >= C.MIN_HOUR_VOL_USD:
                        p = v[0] * po / v[1]
                        break
            pa = px.get(anchor, {}).get(h) if anchor else None
            if p is not None:
                last_usd = p
                if pa:
                    last_ratio = p / pa
            elif anchor and last_ratio is not None and pa:
                # no trade this hour: a wrapped or staked token keeps its last ratio to the asset it tracks,
                # so its USD price follows that asset instead of freezing at an old level
                last_usd = last_ratio * pa
            if last_usd is not None:
                out[h] = last_usd
        px[k] = out
    px[C.NATIVE] = px[C.WAVAX]
    return px


def token_usd(px, token, hour):
    if token in C.STABLES:
        return 1.0
    s = px.get(_key(token))
    if not s:
        return None
    if hour in s:
        return s[hour]
    last = max(s)
    return s[last] if hour > last else None


def apply_usd(con, px, log=print):
    """Fill swaps.usd, fee_usd, px (token1 per token0 after the swap) and move_bps (price move caused by the
    swap, in basis points, from the previous swap's price in the same pool). Fill liq.usd."""
    pools = {r[0]: r[1:] for r in con.execute("select id, t0, t1, ref, d0, d1, ver from pools")}
    con.execute("create temp table u(rid integer primary key, usd real, fee_usd real, px real, move real)")
    cur = con.execute("select rowid, pool, hour, f0, f1, fee, sqrtp from swaps order by pool, block, li")
    upd = []
    last_pool, last_px = None, None

    def flush():
        con.cursor().executemany("insert into u values(?,?,?,?,?)", upd)
        upd.clear()

    for rid, pool, hour, f0, f1, fee, sqrtp in cur:
        if len(upd) >= 50000:
            flush()
        p = pools.get(pool)
        usd = None
        pxv = move = None
        if p:
            t0, t1, ref, d0, d1, ver = p
            if ref is not None and f0 is not None and f1 is not None:
                tp = token_usd(px, t1 if ref else t0, hour)
                if tp is not None:
                    usd = abs(f1 if ref else f0) * tp
            if sqrtp is not None and d0 is not None and d1 is not None:
                pxv = amm.price_from_sqrt(int(sqrtp), d0, d1)
            elif f0 and f1:
                pxv = abs(f1 / f0)  # v2: execution price
            if pool != last_pool:
                last_pool, last_px = pool, None
            if pxv and last_px and sqrtp is not None:
                move = abs(pxv / last_px - 1) * 1e4
            if pxv:
                last_px = pxv
        upd.append((rid, usd, None if usd is None else usd * fee / 1e6, pxv, move))
    flush()
    con.execute("update swaps set (usd, fee_usd, px, move_bps) = (select usd, fee_usd, px, move from u where u.rid = swaps.rowid)")
    con.execute("drop table u")
    n = con.execute("select count(*), sum(usd is null) from swaps").fetchone()
    log(f"usd: {n[0]} swaps, {n[1]} unpriced")
    upd = []
    for rid, pool, ts, f0, f1 in con.execute("select rowid, pool, ts, f0, f1 from liq where f0 is not null and f1 is not null"):
        p = pools.get(pool)
        if not p:
            continue
        p0, p1 = token_usd(px, p[0], ts // 3600), token_usd(px, p[1], ts // 3600)
        if p0 is not None and p1 is not None:
            upd.append((abs(f0) * p0 + abs(f1) * p1, rid))
        elif p[2] is not None:
            # one trusted side only: value that side, leave the other side out (recorded as partial)
            tp = p1 if p[2] else p0
            if tp is not None:
                upd.append((abs(f1 if p[2] else f0) * tp, rid))
    con.executemany("update liq set usd=? where rowid=?", upd)
    return {"swaps": n[0], "unpriced_swaps": n[1] or 0}


def daily_close(px, days_hours):
    """{token: {day: usd}} using the last hour of each UTC day. days_hours: {day: last hour index of that day}."""
    out = {}
    for t, s in px.items():
        out[t] = {d: token_usd(px, t, h) for d, h in days_hours.items()}
    return out
