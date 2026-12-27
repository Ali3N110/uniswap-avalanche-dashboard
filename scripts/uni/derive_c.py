"""Pools tab: TVL (now and daily), the pool table, pool pages, liquidity distribution, fee tiers, new pools, hooks, v2."""
import datetime as dt

from . import amm, chain, tvl
from . import config as C
from .derive_a import rnd
from .price import token_usd
from .tvl import add_days, day_end_hour, day_range


def compute_tvl(cx, snap3, state4, res2, liq_rows, seeds, log=print, confirm=None):
    """Fills cx.tok_px_now, cx.tok_px_val, cx.pool_tvl, cx.tvl_now, cx.bal_now, cx.pos4, cx.ref_pool.
    confirm(tokens) -> {token: {"price": usd}} from an outside source. See tvl.py for the method."""
    con = cx.con
    pools = {r[0]: r[1:] for r in con.execute("select id, ver, t0, t1, d0, d1, ref from pools")}
    cx.pool_ver = {i: p[0] for i, p in pools.items()}
    last_hour = max(cx.px[C.WAVAX]) if cx.px.get(C.WAVAX) else None
    px_now = {t: token_usd(cx.px, t, last_hour) for t in C.TRUSTED}
    day_hours = {d: day_end_hour(d) for d in cx.days}
    px_day = {t: {d: token_usd(cx.px, t, h) for d, h in day_hours.items()} for t in C.TRUSTED}

    # v4 positions (exact integers) and principal history
    dec4 = {i: (p[3], p[4]) for i, p in pools.items() if p[0] == 4}
    last_sp = {}
    for pool, day, sp in con.execute("""select pool, day, sqrtp from (select pool, day, sqrtp, row_number() over
                                        (partition by pool, day order by block desc, li desc) rn from swaps where ver=4) where rn=1"""):
        last_sp.setdefault(pool, {})[day] = int(sp)
    # price of a v4 pool before its first swap inside the window: the Initialize price for a pool created inside
    # the window, the price read on chain just before the trade start block for an older pool
    init4 = {i: int(p["sqrtp0"]) for i, p in cx.v4.items() if p["block"] >= cx.start_block}
    init4.update(cx.v4_seed)
    carried = {}

    def swap_last(pool, day):
        c = carried.get(pool)
        if c is None:
            c = carried[pool] = {"days": sorted(last_sp.get(pool, {})), "i": 0, "cur": init4.get(pool)}
        ds = c["days"]
        while c["i"] < len(ds) and ds[c["i"]] <= day:
            c["cur"] = last_sp[pool][ds[c["i"]]]
            c["i"] += 1
        return c["cur"]

    all4_days = cx.days   # positions are replayed from the first PoolManager block; values start with the trade data
    hist4, cx.pos4 = tvl.v4_position_history(liq_rows, swap_last, cx.v4, all4_days, dec4)
    bal_now = {}
    for pool, pos in cx.pos4.items():
        st = state4.get(pool) or {}
        sp = st.get("sqrtp")
        d0, d1 = dec4.get(pool, (None, None))
        if sp and d0 is not None and d1 is not None:
            a0 = a1 = 0
            for (tl, tu), L in pos.items():
                if L > 0:
                    x0, x1 = amm.amounts_for_liquidity(sp, tl, tu, L)
                    a0 += x0
                    a1 += x1
            bal_now[pool] = (a0 / 10 ** d0, a1 / 10 ** d1)
    for pool, s in snap3.items():
        _, t0, t1, d0, d1, _ = pools[pool]
        if d0 is not None and d1 is not None and s["b0"] is not None and s["b1"] is not None:
            bal_now[pool] = (s["b0"] / 10 ** d0, s["b1"] / 10 ** d1)
    for pool, r in res2.items():
        if r and pool in pools:
            _, t0, t1, d0, d1, _ = pools[pool]
            if d0 is not None and d1 is not None:
                bal_now[pool] = (r[0] / 10 ** d0, r[1] / 10 ** d1)
    cx.bal_now = bal_now

    # reference pool for every non-trusted token: its deepest v3 or v4 pool against a trusted token
    best = {}
    for pool, (b0, b1) in bal_now.items():
        ver, t0, t1, d0, d1, ref = pools[pool]
        if ver == 2 or ref is None:
            continue
        x, t, bt = (t1, t0, b0) if ref == 0 else (t0, t1, b1)
        if x in C.TRUSTED or px_now.get(t) is None:
            continue
        v = bt * px_now[t]
        if v >= C.MIN_PRICE_LIQ_USD and v > best.get(x, (0, None))[0]:
            best[x] = (v, pool)
    cx.ref_pool = {x: p for x, (_, p) in best.items()}
    sp_now = {p: s.get("sqrtp") for p, s in snap3.items()}
    sp_now.update({p: s.get("sqrtp") for p, s in state4.items()})
    px_last = {}
    refs = set(cx.ref_pool.values())
    for pool, day, pxv in con.execute("""select pool, day, px from (select pool, day, px, row_number() over
                                         (partition by pool, day order by block desc, li desc) rn from swaps where px is not null) where rn=1"""):
        if pool in refs:
            px_last.setdefault(pool, {})[day] = pxv
    for x, pool in cx.ref_pool.items():
        ver, t0, t1, d0, d1, ref = pools[pool]
        t = t0 if ref == 0 else t1
        conv = (lambda p: p) if x == t0 else (lambda p: 1 / p if p else None)   # px is token1 per token0
        sp = sp_now.get(pool)
        if sp:
            px_now[x] = conv(amm.price_from_sqrt(sp, d0, d1)) * px_now[t]
        cur = seeds.get(pool)
        cur = amm.price_from_sqrt(int(cur), d0, d1) if cur else None
        if ver == 4 and pool in init4:
            cur = amm.price_from_sqrt(init4[pool], d0, d1)
        series = {}
        for d in (all4_days if ver == 4 else cx.days):
            if d in px_last.get(pool, {}):
                cur = px_last[pool][d]
            if d in day_hours and cur and px_day[t].get(d) is not None:
                series[d] = conv(cur) * px_day[t][d]
        px_day[x] = series
    cx.tok_px_now, cx.tok_px_day = px_now, px_day

    hist3 = tvl.v3_balance_history(con, snap3, cx.days, None)
    cx.bal_hist = dict(hist3)
    cx.bal_hist.update(hist4)

    # A pool's own price for a token nobody else prices says little about what a large balance is worth: one
    # pool with 50,000 USDC and millions of an untraded token would add millions to TVL. A derived price counts
    # in full only when DefiLlama's price for the token agrees with it. Otherwise the token is valued at most at
    # the trusted-token value that stands against it in Uniswap pools.
    ext = {}
    if confirm and cx.ref_pool:
        try:
            ext = confirm(sorted(cx.ref_pool)) or {}
        except Exception as e:  # noqa: BLE001 an outside source that is down only makes the valuation more careful
            log(f"price confirmation not available: {e}")
    cx.px_confirmed = {x for x in cx.ref_pool if (ext.get(x) or {}).get("price") and px_now.get(x)
                       and abs(px_now[x] / ext[x]["price"] - 1) <= C.DERIVED_CONFIRM_TOL}
    capped = set(cx.ref_pool) - cx.px_confirmed
    holders = {}
    for pool, (_, t0, t1, *_r) in pools.items():
        for i, x in enumerate((t0, t1)):
            if x in capped:
                holders.setdefault(x, []).append((pool, i, t1 if i == 0 else t0))

    def cap_factor(x, bal_of, price_of):
        val = depth = 0.0
        for pool, i, other in holders.get(x, []):
            b = bal_of(pool)
            if not b:
                continue
            val += (b[i] or 0) * (price_of(x) or 0)
            if other in C.TRUSTED and price_of(other) is not None:
                depth += (b[1 - i] or 0) * price_of(other)
        return min(1.0, depth / val) if val > 0 else 1.0

    cap_now = {x: cap_factor(x, bal_now.get, px_now.get) for x in capped}
    val_now = dict(px_now)
    val_day = {t: dict(s) for t, s in px_day.items()}
    for x in capped:
        if val_now.get(x) is not None:
            val_now[x] = px_now[x] * cap_now[x]
        for d in list(val_day.get(x, {})):
            f = cap_factor(x, lambda p, d=d: cx.bal_hist.get(p, {}).get(d), lambda t, d=d: px_day.get(t, {}).get(d))
            val_day[x][d] = px_day[x][d] * f
    cx.tok_px_val, cx.tvl_cap = val_now, {x: f for x, f in cap_now.items() if f < 0.999}

    for pool, hist in cx.bal_hist.items():
        ver, t0, t1, *_ = pools[pool]
        s = {}
        for d in cx.days:
            if d not in hist:
                continue
            v, partial = tvl.value(hist[d], val_day.get(t0, {}).get(d), val_day.get(t1, {}).get(d))
            if v is not None and (v > 0.005 or hist[d][0] or hist[d][1]):
                s[d] = v
        if s:
            cx.pool_tvl[pool] = s
    for pool, bal in bal_now.items():
        ver, t0, t1, *_ = pools[pool]
        v, partial = tvl.value(bal, val_now.get(t0), val_now.get(t1))
        if v is not None:
            cx.tvl_now[pool] = v
            if partial and (bal[0] or bal[1]):
                cx.pool_tvl_partial.add(pool)
    log(f"tvl: {len(cx.tvl_now)} pools valued now, {len(cx.ref_pool)} derived token prices, v4 pools with positions {len(cx.pos4)}")


def store_day(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def _agg(cx, n):
    a, b = cx.win(n)
    return {r[0]: r[1:] for r in cx.q("""select pool, coalesce(sum(usd),0), coalesce(sum(fee_usd),0), count(*), count(distinct trader)
                                         from swaps where day between ? and ? group by pool""", a, b)}


def _avg_tvl(cx, pool, n):
    a, b = cx.win(n)
    h = cx.pool_tvl.get(pool, {})
    xs = [h[d] for d in day_range(a, b) if d in h]
    return sum(xs) / len(xs) if len(xs) == n else None


def pool_table(cx, lp_counts):
    a1, a7, a30 = _agg(cx, 1), _agg(cx, 7), _agg(cx, 30)
    rows = []
    cut = add_days(cx.D, -29)
    for pid, ver, t0, t1, fee, sp, hooks, cts, cat, name, dyn in cx.q(
            "select id, ver, t0, t1, fee, sp, hooks, created_ts, cat, name, dyn from pools"):
        tv = cx.tvl_now.get(pid)
        cday = store_day(cts) if cts else None
        if not ((tv or 0) >= 1 or pid in a30 or (cday and cday >= cut and ver != 2)):
            continue
        if ver == 2 and (tv or 0) < 1 and pid not in a30:
            continue
        v1, v7, v30 = a1.get(pid), a7.get(pid), a30.get(pid)
        share = cx.lp_share.get(pid, 1.0)
        apr = {}
        for n, agg in ((1, v1), (7, v7), (30, v30)):
            at = _avg_tvl(cx, pid, n)
            apr[n] = round(agg[1] * share / n * 365 / at * 100, 3) if agg and at and at >= 100 else None
        rows.append([pid, ver, name, t0, t1, cx.sym(t0), cx.sym(t1), fee, dyn, rnd(tv, 0), rnd(v1[0], 0) if v1 else 0, rnd(v7[0], 0) if v7 else 0,
                     rnd(v30[0], 0) if v30 else 0, rnd(v30[1] * share, 2) if v30 else 0,
                     rnd(v7[0] / 7 / _avg_tvl(cx, pid, 7), 4) if v7 and _avg_tvl(cx, pid, 7) else None,
                     apr[1], apr[7], apr[30], v30[2] if v30 else 0, v30[3] if v30 else 0, lp_counts.get(pid),
                     cday, hooks, cat, 1 if pid in cx.pool_tvl_partial else 0])
    rows.sort(key=lambda r: -(r[12] or 0) - (r[9] or 0) * 1e-9)
    return {"cols": ["id", "ver", "name", "t0", "t1", "sym0", "sym1", "fee", "dynamic_fee", "tvl", "vol_24h", "vol_7d", "vol_30d", "lp_fees_30d",
                     "vol_tvl_7d", "apr_24h", "apr_7d", "apr_30d", "swaps_30d", "traders_30d", "lps_open", "created", "hooks", "cat", "tvl_partial"],
            "rows": rows, "as_of": cx.D}


def fee_tiers(cx, table):
    """Pools that trade the same two tokens at different fees (v3 and v4 together), with 30-day activity."""
    c = {n: i for i, n in enumerate(table["cols"])}
    by = {}
    for r in table["rows"]:
        if r[c["ver"]] == 2:
            continue
        k = tuple(sorted((C.WAVAX if r[c["t0"]] == C.NATIVE else r[c["t0"]], C.WAVAX if r[c["t1"]] == C.NATIVE else r[c["t1"]])))
        by.setdefault(k, []).append(r)
    out = []
    for k, rs in by.items():
        act = [r for r in rs if (r[c["vol_30d"]] or 0) > 0]
        if len(act) < 2:
            continue
        tot = sum(r[c["vol_30d"]] for r in act)
        out.append({"pair": f"{cx.sym(k[0])}/{cx.sym(k[1])}", "vol_30d": rnd(tot, 0),
                    "pools": [{"id": r[c["id"]], "ver": r[c["ver"]], "fee": r[c["fee"]], "dynamic_fee": r[c["dynamic_fee"]], "tvl": r[c["tvl"]],
                               "vol_30d": r[c["vol_30d"]], "share": rnd(r[c["vol_30d"]] / tot * 100, 2), "lp_fees_30d": r[c["lp_fees_30d"]],
                               "apr_30d": r[c["apr_30d"]], "swaps_30d": r[c["swaps_30d"]]} for r in sorted(act, key=lambda r: -r[c["vol_30d"]])]})
    out.sort(key=lambda x: -x["vol_30d"])
    return out[:25]


def new_pools(cx):
    """Pools created per day (full history, from factory and PoolManager events) and how many of the pools
    created inside the trade-data window were still alive 7 and 30 days later.
    Alive at day N = TVL of at least 1,000 USD at the end of day N and at least one swap in the 7 days up to N."""
    rows = cx.q("select ver, created_ts, id from pools where created_ts is not null")
    first = min(store_day(r[1]) for r in rows)
    days = day_range(first, cx.D)
    idx = {d: i for i, d in enumerate(days)}
    out = {"dates": days, "v2": [0] * len(days), "v3": [0] * len(days), "v4": [0] * len(days)}
    for ver, ts, _ in rows:
        d = store_day(ts)
        if d in idx:
            out[f"v{ver}"][idx[d]] += 1
    out["total"] = [a + b + c for a, b, c in zip(out["v2"], out["v3"], out["v4"])]
    swap_days = {}
    for pool, day in cx.q("select distinct pool, day from swaps where ver in (3,4)"):
        swap_days.setdefault(pool, set()).add(day)
    surv = {}
    for n in (7, 30):
        tot = alive = 0
        for ver, ts, pid in rows:
            d = store_day(ts)
            if ver == 2 or d < cx.first or add_days(d, n) > cx.D:
                continue
            tot += 1
            end = add_days(d, n)
            t = cx.pool_tvl.get(pid, {}).get(end, 0)
            traded = any(x in swap_days.get(pid, ()) for x in day_range(add_days(end, -6), end))
            alive += 1 if t >= 1000 and traded else 0
        surv[f"d{n}"] = {"created": tot, "alive": alive, "pct": rnd(alive / tot * 100, 2) if tot else None,
                         "cohort": [cx.first, add_days(cx.D, -n)]}
    out["survival"] = surv
    return out


def hooks_v4(cx):
    a, b = cx.win(30)
    vol = {r[0]: r[1:] for r in cx.q("select pool, coalesce(sum(usd),0), count(*) from swaps where ver=4 and day between ? and ? group by pool", a, b)}
    tot = sum(v[0] for v in vol.values())
    rows, hooked = [], 0.0
    by_hook = {}
    n_pools = n_hook = n_dyn = 0
    for pid, name, hooks, dyn, fee in cx.q("select id, name, hooks, dyn, fee from pools where ver=4"):
        n_pools += 1
        n_dyn += dyn
        if not hooks:
            continue
        n_hook += 1
        v = vol.get(pid, (0.0, 0))
        hooked += v[0]
        h = by_hook.setdefault(hooks, {"hook": hooks, "pools": 0, "vol_30d": 0.0, "swaps_30d": 0, "tvl": 0.0, "dynamic_fee_pools": 0})
        h["pools"] += 1
        h["vol_30d"] += v[0]
        h["swaps_30d"] += v[1]
        h["tvl"] += cx.tvl_now.get(pid) or 0
        h["dynamic_fee_pools"] += dyn
        if v[0] > 0 or (cx.tvl_now.get(pid) or 0) >= 100:
            rows.append({"id": pid, "name": name, "hook": hooks, "dynamic_fee": dyn, "vol_30d": rnd(v[0], 0), "swaps_30d": v[1], "tvl": rnd(cx.tvl_now.get(pid), 0)})
    hk = sorted(by_hook.values(), key=lambda h: -h["vol_30d"])
    for h in hk:
        h["vol_30d"], h["tvl"] = rnd(h["vol_30d"], 0), rnd(h["tvl"], 0)
    return {"window": [a, b], "pools": n_pools, "pools_with_hooks": n_hook, "dynamic_fee_pools": n_dyn, "distinct_hooks": len(by_hook),
            "v4_vol_30d": rnd(tot, 0), "hook_vol_30d": rnd(hooked, 0), "hook_share": rnd(hooked / tot * 100, 2) if tot else None,
            "hooks": hk[:40], "rows": sorted(rows, key=lambda r: -(r["vol_30d"] or 0))[:60]}


def liquidity_bins(cx, pid, ver, sp, tick, spacing, liq, d0, d1, p0, p1, t0_is_base=True, max_bins=160):
    """Liquidity by price range around the current price. Each bin is one stretch between two initialised
    ticks, with the token amounts that sit there now valued in USD. v3 reads TickLens; v4 uses the positions
    rebuilt from the full event history."""
    if sp is None or tick is None or not spacing:
        return None
    if ver == 3:
        net = dict(chain.ticks_window(pid, tick, spacing, words=3 if spacing > 1 else 6))
    else:
        net = {}
        for (tl, tu), L in cx.pos4.get(pid, {}).items():
            net[tl] = net.get(tl, 0) + L
            net[tu] = net.get(tu, 0) - L
    ticks = sorted(t for t, n in net.items() if n)
    if not ticks:
        return None
    if ver == 4:
        liq = sum(n for t, n in net.items() if t <= tick)
    if liq is None:      # the pool's liquidity() read failed at the snapshot: no chart rather than a guess
        return None
    below = [t for t in ticks if t <= tick]
    above = [t for t in ticks if t > tick]
    # The active liquidity `liq` covers [below[-1], above[0]). Crossing a tick upwards adds its net
    # liquidity; crossing one downwards removes it.
    bins = []
    if below and above and liq > 0:
        bins.append((below[-1], above[0], liq))
    L = liq
    for i in range(min(len(above) - 1, max_bins // 2)):
        L += net[above[i]]
        if L > 0:
            bins.append((above[i], above[i + 1], L))
    L = liq
    for j in range(len(below) - 1, max(0, len(below) - 1 - max_bins // 2), -1):
        L -= net[below[j]]
        if L > 0:
            bins.append((below[j - 1], below[j], L))
    bins.sort()
    out = []
    for a, b, Lb in bins:
        x0, x1 = amm.amounts_for_liquidity(sp, a, b, Lb)
        f0, f1 = x0 / 10 ** d0, x1 / 10 ** d1
        usd = (f0 * p0 if p0 is not None else 0) + (f1 * p1 if p1 is not None else 0)
        out.append([a, b, float(f"{amm.price_at_tick(a, d0, d1):.8g}"), float(f"{amm.price_at_tick(b, d0, d1):.8g}"), rnd(usd, 2),
                    float(f"{f0:.6g}"), float(f"{f1:.6g}")])
    return {"cols": ["tick_lower", "tick_upper", "price_lower", "price_upper", "usd", "amount0", "amount1"], "bins": out,
            "current_tick": tick, "current_price": float(f"{amm.price_from_sqrt(sp, d0, d1):.8g}"),
            "source": "TickLens" if ver == 3 else "positions rebuilt from events"}
