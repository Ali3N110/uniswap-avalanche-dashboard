"""Overview: daily totals, KPI tiles, market share, trade categories, findings."""
from .tvl import add_days, day_range

VERS = (2, 3, 4)


class Ctx:
    """Everything the derive steps share. last_day is the last complete UTC day."""

    def __init__(self, con, last_day, first_day, px, tokens, snap, checkpoint):
        self.con, self.D, self.first, self.px, self.tokens, self.snap, self.cp = con, last_day, first_day, px, tokens, snap, checkpoint
        self.days = day_range(first_day, last_day)
        self.lp_share = {}      # pool -> share of the swap fee that goes to LPs (1.0 when no protocol fee)
        self.pool_tvl = {}      # pool -> {day: usd}
        self.pool_tvl_partial = set()
        self.tvl_now = {}       # pool -> usd at the snapshot block
        self.tok_px_now = {}    # token -> usd now (trusted and derived)
        self.tok_px_val = {}    # the same, with the cap for derived prices no outside source confirms (used for balances)
        self.px_confirmed, self.tvl_cap = set(), {}
        self.tok_px_day = {}    # token -> {day: usd at the end of that day}
        self.pool_ver = {}      # pool -> 2, 3 or 4
        self.v4 = {}            # v4 registry (Initialize events)
        self.pos4 = {}          # v4 pool -> {(tickLower, tickUpper): liquidity}
        self.bal_now, self.bal_hist, self.ref_pool = {}, {}, {}
        self.v4_seed, self.start_block = {}, 0   # v4 pool prices just before the trade start block

    def win(self, n):
        return add_days(self.D, -(n - 1)), self.D

    def prev(self, n):
        return add_days(self.D, -(2 * n - 1)), add_days(self.D, -n)

    def q(self, sql, *a):
        return self.con.execute(sql, a).fetchall()

    def sym(self, a):
        t = self.tokens.get(a) or {}
        return t.get("label") or t.get("sym") or "?"


def col(days, d, default=None):
    return [d.get(x, default) for x in days]


def rnd(v, n=2):
    return None if v is None else round(v, n)


def pct(a, b):
    """Change of a against b in percent, None when b is missing or zero."""
    if a is None or b is None or b == 0:
        return None
    return round((a / b - 1) * 100, 2)


def daily_own(cx):
    """Own index, per UTC day and version, from the first trade-data day to the last complete day."""
    out = {"dates": cx.days}
    rows = cx.q("""select s.day, s.ver, count(*), coalesce(sum(s.usd),0), coalesce(sum(s.fee_usd),0), count(distinct s.trader),
                   count(distinct s.tx), sum(s.usd is null), count(distinct s.pool) from swaps s
                   where s.day between ? and ? group by s.day, s.ver""", cx.first, cx.D)
    by = {(d, v): r for d, v, *r in rows}
    for v in VERS:
        for i, name in enumerate(("swaps", "vol", "fees", "traders", "txs", "unpriced", "pools")):
            out[f"{name}_v{v}"] = [rnd(by[(d, v)][i], 2) if (d, v) in by else 0 for d in cx.days]
    lpf = {}
    for d, v, pool, fee in cx.q("select day, ver, pool, sum(fee_usd) from swaps where day between ? and ? and usd is not null group by day, ver, pool", cx.first, cx.D):
        lpf[(d, v)] = lpf.get((d, v), 0.0) + fee * cx.lp_share.get(pool, 1.0)
    for v in VERS:
        out[f"lpfees_v{v}"] = [rnd(lpf.get((d, v), 0.0)) for d in cx.days]
    tot = {d: r for d, *r in cx.q("""select day, count(*), coalesce(sum(usd),0), count(distinct trader), count(distinct tx), count(distinct pool)
                                    from swaps where day between ? and ? group by day""", cx.first, cx.D)}
    for i, name in enumerate(("swaps", "vol", "traders", "txs", "pools")):
        out[name] = [rnd(tot[d][i]) if d in tot else 0 for d in cx.days]
    out["fees"] = [rnd(sum(out[f"fees_v{v}"][i] for v in VERS)) for i in range(len(cx.days))]
    out["lpfees"] = [rnd(sum(out[f"lpfees_v{v}"][i] for v in VERS)) for i in range(len(cx.days))]
    for v in (3, 4):
        t = {}
        for pool, hist in cx.pool_tvl.items():
            if cx.pool_ver.get(pool) == v:
                for d, usd in hist.items():
                    if usd is not None:
                        t[d] = t.get(d, 0.0) + usd
        out[f"tvl_v{v}"] = [rnd(t.get(d)) for d in cx.days]
    out["tvl"] = [rnd((a or 0) + (b or 0)) if a is not None or b is not None else None for a, b in zip(out["tvl_v3"], out["tvl_v4"])]
    cats = {}
    for d, cat, usd in cx.q("select s.day, p.cat, sum(s.usd) from swaps s join pools p on p.id=s.pool where s.day between ? and ? group by s.day, p.cat", cx.first, cx.D):
        cats[(d, cat)] = usd or 0
    for c in ("stable", "avax", "btceth", "longtail"):
        out[f"cat_{c}"] = [rnd(cats.get((d, c), 0.0)) for d in cx.days]
    return out


def _sum(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) if xs else None


def kpis(cx, own):
    idx = {d: i for i, d in enumerate(cx.days)}

    def span(key, a, b):
        if a < cx.first:
            return None
        return _sum(own[key][idx[a]: idx[b] + 1])

    def distinct(what, a, b):
        if a < cx.first:
            return None
        return cx.q(f"select count(distinct {what}) from swaps where day between ? and ?", a, b)[0][0]

    def at(key, d):
        return own[key][idx[d]] if d in idx else None

    out = {}
    for label, n in (("24H", 1), ("7D", 7), ("30D", 30)):
        (a, b), (pa, pb) = cx.win(n), cx.prev(n)
        k = {}
        for key, name in (("vol", "volume"), ("lpfees", "lp_fees"), ("swaps", "swaps")):
            v, p = span(key, a, b), span(key, pa, pb)
            k[name] = {"v": rnd(v), "chg": pct(v, p)}
        for what, name in (("trader", "traders"), ("pool", "active_pools")):
            v, p = distinct(what, a, b), distinct(what, pa, pb)
            k[name] = {"v": v, "chg": pct(v, p)}
        tv, tp = at("tvl", cx.D), at("tvl", add_days(cx.D, -n))
        k["tvl"] = {"v": rnd(tv), "chg": pct(tv, tp)}
        avg_tvl = _sum(own["tvl"][idx[a]: idx[b] + 1]) / n if a >= cx.first and all(x is not None for x in own["tvl"][idx[a]: idx[b] + 1]) else None
        pavg = _sum(own["tvl"][idx[pa]: idx[pb] + 1]) / n if pa >= cx.first and all(x is not None for x in own["tvl"][idx[pa]: idx[pb] + 1]) else None
        turn = None if not avg_tvl or k["volume"]["v"] is None else k["volume"]["v"] / n / avg_tvl
        pturn = None if not pavg or span("vol", pa, pb) is None else span("vol", pa, pb) / n / pavg
        k["vol_tvl"] = {"v": rnd(turn, 4), "chg": pct(turn, pturn)}
        k["fee_apr"] = {"v": None if not avg_tvl or k["lp_fees"]["v"] is None else round(k["lp_fees"]["v"] / n * 365 / avg_tvl * 100, 3), "chg": None}
        k["window"] = [a, b]
        k["prev_window"] = [pa, pb] if pa >= cx.first else None
        out[label] = k
    return out


GROUPS = (("uniswap", ("Uniswap",)), ("pharaoh", ("Pharaoh",)), ("blackhole", ("Blackhole",)), ("lfj", ("Joe", "LFJ", "Trader Joe")))


def market(overview, last_day):
    """Daily Avalanche DEX volume by group (DefiLlama) and the trailing 7-day share of each group."""
    days = sorted(d for d in overview if d <= last_day)
    first = next((d for d in days if any(k.startswith("Uniswap") and v > 0 for k, v in overview[d].items())), days[0])
    days = day_range(first, last_day)
    out = {"dates": days}
    cols = {g: [] for g, _ in GROUPS}
    cols["other"], cols["total"] = [], []
    for d in days:
        row = overview.get(d)
        if row is None:
            for c in cols.values():
                c.append(None)
            continue
        acc = {g: 0.0 for g, _ in GROUPS}
        other = 0.0
        for name, v in row.items():
            for g, prefixes in GROUPS:
                if name.startswith(prefixes):
                    acc[g] += v
                    break
            else:
                other += v
        for g in acc:
            cols[g].append(round(acc[g], 2))
        cols["other"].append(round(other, 2))
        cols["total"].append(round(other + sum(acc.values()), 2))
    for g, c in cols.items():
        out["vol_" + g] = c
    for g in list(cols):
        if g == "total":
            continue
        share = []
        for i in range(len(days)):
            w = range(max(0, i - 6), i + 1)
            if i < 6 or any(cols["total"][j] is None for j in w):
                share.append(None)
                continue
            t = sum(cols["total"][j] for j in w)
            share.append(round(sum(cols[g][j] for j in w) / t * 100, 3) if t else None)
        out["share7_" + g] = share
    return out


def llama_block(vol, fees, tvl, last_day):
    """DefiLlama daily history per version, full length, complete days only. Missing days stay null."""
    first = min(min(d for d in s if s[d] is not None) for s in list(vol.values()) + list(tvl.values()) if s)
    days = day_range(first, last_day)
    out = {"dates": days}
    for name, src in (("vol", vol), ("fees", fees), ("tvl", tvl)):
        for v in ("v2", "v3", "v4"):
            s = src.get(v, {})
            start = min(s) if s else None
            out[f"{name}_{v}"] = [rnd(s.get(d)) if start and d >= start else None for d in days]
        tot = []
        for i in range(len(days)):
            xs = [out[f"{name}_{v}"][i] for v in ("v2", "v3", "v4")]
            tot.append(rnd(sum(x for x in xs if x is not None)) if any(x is not None for x in xs) else None)
        out[name] = tot
    out["starts"] = {f"{name}_{v}": (min(src[v]) if src.get(v) else None) for name, src in (("vol", vol), ("fees", fees), ("tvl", tvl)) for v in ("v2", "v3", "v4")}
    return out


def _usd(v):
    if v is None:
        return "n/a"
    a = abs(v)
    if a >= 1e9:
        return f"${v / 1e9:.2f}B"
    if a >= 1e6:
        return f"${v / 1e6:.2f}M"
    if a >= 1e3:
        return f"${v / 1e3:.1f}K"
    return f"${v:,.0f}"


def _dir(chg, up="up", down="down", flat="flat"):
    if chg is None:
        return None
    return flat if abs(chg) < 0.5 else (up if chg > 0 else down)


def findings(cx, k, mk, top_pool, conc):
    """Sentences built from the numbers. Each states a change, never a cause."""
    out = []
    a, b = k["7D"]["window"]
    v = k["7D"]["volume"]
    if v["v"] is not None:
        d = _dir(v["chg"])
        tail = f", {d} {abs(v['chg']):.1f}% from the 7 days before" if d and d != "flat" else (", about flat against the 7 days before" if d else "")
        out.append({"id": "volume_7d", "text": f"Uniswap pools on Avalanche traded {_usd(v['v'])} in the 7 days to {b}{tail}.", "value": v["v"], "chg": v["chg"]})
    idx = {d: i for i, d in enumerate(mk["dates"])}
    if cx.D in idx and idx[cx.D] >= 59:
        i = idx[cx.D]

        def share(lo, hi):
            t = sum(x or 0 for x in mk["vol_total"][lo:hi])
            return sum(x or 0 for x in mk["vol_uniswap"][lo:hi]) / t * 100 if t else None

        now, before = share(i - 29, i + 1), share(i - 59, i - 29)
        if now is not None and before is not None:
            d = "gained" if now - before > 0.05 else ("lost" if before - now > 0.05 else "held")
            txt = (f"Uniswap handled {now:.2f}% of Avalanche DEX volume in the 30 days to {cx.D}, against {before:.2f}% in the 30 days before"
                   f" ({'+' if now >= before else ''}{now - before:.2f} points, DefiLlama).")
            out.append({"id": "share_30d", "text": txt, "value": round(now, 3), "prev": round(before, 3), "direction": d})
    if top_pool:
        out.append({"id": "top_pool_30d", "text": f"The busiest pool over 30 days was {top_pool['name']} (v{top_pool['ver']}) with {_usd(top_pool['vol'])}, "
                    f"{top_pool['share']:.1f}% of all Uniswap volume on Avalanche.", "value": top_pool["vol"]})
    f30 = k["30D"]
    if f30["lp_fees"]["v"] is not None and f30["fee_apr"]["v"] is not None:
        out.append({"id": "lp_fees_30d", "text": f"LPs earned {_usd(f30['lp_fees']['v'])} in swap fees over 30 days, {f30['fee_apr']['v']:.2f}% a year on average TVL. "
                    "This is fees only; price moves can outweigh it.", "value": f30["lp_fees"]["v"]})
    if conc and conc.get("top10") is not None:
        out.append({"id": "trader_concentration_30d", "text": f"The 10 largest trading addresses made {conc['top10']:.1f}% of 30-day volume "
                    f"({conc['traders']:,} addresses traded in total).", "value": conc["top10"]})
    return out
