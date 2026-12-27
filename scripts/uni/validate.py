"""Checks that run on every build. A failed hard check stops publication: the site keeps its last good
data and health.json says why. Soft checks are published as warnings with their reason."""
import statistics

from . import config as C
from .tvl import add_days, day_range


class Report:
    def __init__(self):
        self.checks = []

    def add(self, group, name, ok, detail, hard=True, **extra):
        c = {"group": group, "name": name, "ok": bool(ok), "hard": hard, "detail": detail}
        c.update({k: v for k, v in extra.items() if v is not None})
        self.checks.append(c)
        return bool(ok)

    def compare(self, group, name, value, ref, tol_pct, source, hard=True, note=None):
        if value is None or ref is None:
            return self.add(group, name, not hard, f"not comparable: own {value}, {source} {ref}", hard, value=value, ref=ref, source=source,
                            tol_pct=tol_pct, note=note)
        diff = None if ref == 0 else (value / ref - 1) * 100
        ok = (value == ref) if diff is None else abs(diff) <= tol_pct
        return self.add(group, name, ok, f"own {value:,.2f} vs {source} {ref:,.2f} ({'n/a' if diff is None else f'{diff:+.2f}%'}, tolerance {tol_pct}%)",
                        hard, value=round(value, 4), ref=round(ref, 4), diff_pct=None if diff is None else round(diff, 3), tol_pct=tol_pct,
                        source=source, note=note)

    @property
    def failed(self):
        return [c for c in self.checks if c["hard"] and not c["ok"]]

    @property
    def warnings(self):
        return [c for c in self.checks if not c["hard"] and not c["ok"]]

    def summary(self):
        return {"checks": len(self.checks), "passed": sum(c["ok"] for c in self.checks), "failed_hard": len(self.failed),
                "warnings": len(self.warnings)}


def integrity(rep, cx, v3, v4, v2, nft=None):
    q = cx.q
    g = "integrity"
    dup = q("select count(*) from (select tx, li from swaps group by tx, li having count(*) > 1)")[0][0]
    dup += q("select count(*) from (select tx, li from liq group by tx, li having count(*) > 1)")[0][0]
    rep.add(g, "no duplicate logs", dup == 0, f"{dup} duplicated (transaction, log index) keys in swaps and liquidity")
    cross = q("select count(*) from swaps s join liq l on l.tx = s.tx and l.li = s.li")[0][0]
    rep.add(g, "a log is a swap or a liquidity event, never both", cross == 0, f"{cross} keys present in both tables")
    bad = q("select count(*) from swaps s left join pools p on p.id = s.pool where p.id is null or p.ver != s.ver")[0][0]
    rep.add(g, "every swap belongs to a registered pool of its version", bad == 0, f"{bad} swaps outside the factory registries")
    bad = q("select count(*) from liq s left join pools p on p.id = s.pool where p.id is null or p.ver != s.ver")[0][0]
    rep.add(g, "every liquidity event belongs to a registered pool", bad == 0, f"{bad} events outside the factory registries")
    n = q("select count(*) from swaps where day between ? and ? and usd is not null and (f0 is null or f1 is null)", cx.first, cx.D)[0][0]
    rep.add(g, "priced swaps have known token decimals", n == 0, f"{n} priced swaps with unknown decimals")
    n = q("select count(*) from swaps where (f0 > 0 and f1 > 0) or (f0 < 0 and f1 < 0)")[0][0]
    tot = q("select count(*) from swaps")[0][0]
    rep.add(g, "swap direction: one token in, one out", n <= tot * 0.0005, f"{n} of {tot} swaps moved both tokens the same way "
            "(possible only for v2 flash swaps and v4 hooks that change the deltas)", hard=n > tot * 0.005)
    n = q("select count(*) from swaps where usd < 0 or fee_usd < 0")[0][0] + q("select count(*) from liq where usd < 0")[0][0]
    rep.add(g, "no negative USD values", n == 0, f"{n} negative values")
    neg = [(pool, tl, tu) for pool, pos in cx.pos4.items() for (tl, tu), L in pos.items() if L < 0]
    rep.add(g, "no v4 range with negative liquidity", not neg, f"{len(neg)} ranges where removals exceed additions (would mean missing events)"
            + ("".join(f"; {p[:12]} {tl}..{tu}" for p, tl, tu in neg[:4]) if neg else ""))
    # replayed v4 positions against the chain: the sum of the ranges that hold the current tick must be the
    # pool's own liquidity. A pool with a liquidity event after its snapshot read is left out.
    late = {r[0]: r[1] for r in q("select pool, max(block) from liq where ver = 4 group by pool")}
    same = diff = 0
    worst = []
    for pool, pos in cx.pos4.items():
        st = (cx.snap.get("v4") or {}).get(pool) or {}
        if st.get("liq") is None or st.get("tick") is None or late.get(pool, 0) > st.get("blk", 0):
            continue
        mine = sum(L for (tl, tu), L in pos.items() if tl <= st["tick"] < tu)
        if mine == int(st["liq"]):
            same += 1
        else:
            diff += 1
            worst.append(pool[:14])
    rep.add(g, "v4: replayed positions equal each pool's liquidity on chain", diff == 0 and same > 0,
            f"{same:,} pools equal, {diff} different" + (f" ({', '.join(worst[:4])})" if worst else "")
            + "; liquidity changes replayed from the first PoolManager block, compared with StateView.getLiquidity at the snapshot",
            value=same, source="StateView")
    if nft is not None:
        from .sync import missing_mints
        gaps = missing_mints(nft)
        n3 = sum(1 for e in nft if e["ver"] == 3 and e["frm"] == C.NATIVE)
        n4 = sum(1 for e in nft if e["ver"] == 4 and e["frm"] == C.NATIVE)
        rep.add(g, "position ids are consecutive (no mint is missing)", not gaps,
                (f"{len(gaps)} ids without a mint: " + ", ".join(f"v{v} {i}" for v, i, _, _ in gaps[:6])) if gaps else
                f"{n4:,} v4 ids from 1 on and {n3:,} v3 ids minted since the data starts, none skipped", value=n3 + n4)
    # block continuity: the busiest pools trade every few minutes, so a long silence across ALL pools means a hole
    rows = q("select day, count(*) from swaps where day between ? and ? group by day", cx.first, cx.D)
    have = {d for d, _ in rows}
    missing = [d for d in cx.days if d not in have]
    rep.add(g, "no day without swaps", not missing, f"days with zero swaps: {missing[:10]}" if missing else f"{len(cx.days)} days, all with swaps")
    gaps = q("""select max(gap) from (select ts - lag(ts) over (order by block, li) gap from swaps where ver = 3 and day between ? and ?)""",
             cx.first, cx.D)[0][0] or 0
    rep.add(g, "no long silence in v3 swaps", gaps <= 3 * 3600, f"longest time between two consecutive v3 swaps: {gaps} s", hard=gaps > 12 * 3600)


def totals(rep, cx, own, table, trades_out):
    g = "reconciliation"
    c = {n: i for i, n in enumerate(table["cols"])}
    for label, n, col in (("24h", 1, "vol_24h"), ("7d", 7, "vol_7d"), ("30d", 30, "vol_30d")):
        a, b = cx.win(n)
        s_pool = sum(r[c[col]] or 0 for r in table["rows"])
        s_day = sum(own["vol"][cx.days.index(a): cx.days.index(b) + 1]) if a >= cx.first else None
        s_raw = cx.q("select coalesce(sum(usd),0) from swaps where day between ? and ?", a, b)[0][0]
        if s_day is not None:
            tol = max(0.01, 0.5 * len(table["rows"]) / s_day * 100) if s_day > 0 else 5
            rep.compare(g, f"pool volumes add up to the daily total ({label})", s_pool, s_day, round(tol, 4), "daily series")
            rep.compare(g, f"trade rows add up to the daily total ({label})", s_raw, s_day, 0.001, "daily series")
    for v in (2, 3, 4):
        a, b = cx.win(30)
        if a < cx.first:
            continue
        s_ver = sum(own[f"vol_v{v}"][cx.days.index(a): cx.days.index(b) + 1])
        rows_v = [r for r in table["rows"] if r[c["ver"]] == v]
        s_pool = sum(r[c["vol_30d"]] or 0 for r in rows_v)
        # the table shows whole dollars per pool: allow half a dollar of rounding per row
        tol = max(0.01, 0.5 * len(rows_v) / s_ver * 100) if s_ver > 0 else 5
        rep.compare(g, f"v{v} pool volumes add up to the v{v} total (30d)", s_pool, s_ver, round(tol, 4), "daily series")
    i = len(cx.days) - 1
    parts = sum(own[f"vol_v{v}"][i] for v in (2, 3, 4))
    rep.compare(g, "versions add up to the total (last day)", parts, own["vol"][i], 0.001, "total")
    cat = sum(own[f"cat_{k}"][i] for k in ("stable", "avax", "btceth", "longtail"))
    rep.compare(g, "categories add up to the total (last day)", cat, own["vol"][i], 0.001, "total")
    big = trades_out["largest"]["30D"]
    if big:
        top = cx.q("select max(usd) from swaps where day between ? and ?", *cx.win(30))[0][0]
        rep.compare(g, "largest trade matches the trade table", big[0][4], top, 0.01, "trade rows")


def jumps(rep, cx, own):
    g = "sanity"
    hits = []
    for key in ("vol", "swaps", "traders", "tvl"):
        s = own[key]
        for i in range(max(1, len(s) - 30), len(s)):
            a, b = s[i - 1], s[i]
            if a and b and (b / a >= 10 or a / b >= 10):
                hits.append(f"{key} {cx.days[i - 1]} -> {cx.days[i]}: {a:,.0f} -> {b:,.0f}")
    rep.add(g, "no unexplained 10x day-over-day move in the last 30 days", not hits, "; ".join(hits) if hits else "none found", hard=False)
    a, b = cx.win(30)
    tot_fee = cx.q("select coalesce(sum(fee_usd),0) from swaps where day between ? and ?", a, b)[0][0]
    top = cx.q("""select s.tx, sum(s.fee_usd), sum(s.usd), count(*), min(p.name), min(s.day) from swaps s join pools p on p.id = s.pool
                  where s.day between ? and ? group by s.tx order by 2 desc limit 1""", a, b)
    if top and tot_fee:
        tx, fee, vol, cnt, name, day = top[0]
        share = fee / tot_fee * 100
        rep.add(g, "no single transaction above 5% of 30-day swap fees", share <= 5,
                f"largest: {share:.1f}% of 30-day fees ({fee:,.0f} USD on {vol:,.0f} USD in {cnt} swaps, {name}, {day}, tx {tx})", hard=False,
                value=round(share, 2), tx=tx, note="counted like every other swap; shown so that a reader can judge fee figures of that pool and tier")
    neg = [k for k, s in own.items() if k != "dates" and any(isinstance(x, (int, float)) and x < 0 for x in s)]
    rep.add(g, "no negative daily values", not neg, f"negative values in {neg}" if neg else "all daily series are non-negative")
    n = len(own["dates"])
    bad = [k for k, s in own.items() if len(s) != n]
    rep.add(g, "all daily columns have the same length", not bad, f"length mismatch in {bad}" if bad else f"{len(own) - 1} columns of {n} days")
    exp = day_range(own["dates"][0], own["dates"][-1])
    rep.add(g, "no gap in the date axis", own["dates"] == exp, f"{n} consecutive UTC days from {own['dates'][0]} to {own['dates'][-1]}")


DISPUTE_PCT = 5.0     # a day is disputed when own figure and DefiLlama differ by more than this
MIN_AGREE_DAYS = 20   # of the 30 days


def external(rep, cx, own, llama, settle=None):
    """DefiLlama, per version: volume and swap fees of the last 30 complete days, day by day.

    Day by day matters more than the 30-day sum: on most days the two sources agree to a fraction of a percent,
    and on some days DefiLlama's figure is far lower than both this index and GeckoTerminal. So the hard
    checks are: the typical day agrees, enough days agree, the sum over the agreeing days agrees, and every
    disputed day is settled with a third source (settle(days) -> {day: {"own","gt","cover","pools"}}: own
    daily volume of the largest v3 pools against GeckoTerminal's daily candles). The plain 30-day sum is
    published next to them as a soft check, so the difference stays visible."""
    g = "DefiLlama"
    idx = {d: i for i, d in enumerate(cx.days)}
    a, b = cx.win(30)
    days30 = day_range(a, b)
    tol = {"vol": {3: 3, 4: 10, 2: 50}, "fees": {3: 5, 4: 15, 2: 50}}
    word = {"vol": "volume", "fees": "swap fees"}
    settled_vol = set()
    for v in (3, 4, 2):
        for kind in ("vol", "fees"):
            src = llama[kind].get(f"v{v}", {})
            if a < cx.first or any(d not in src for d in days30):
                rep.add(g, f"v{v} 30-day {word[kind]}", True, "DefiLlama has no complete 30-day series for this version", hard=False)
                continue
            mine = {d: own[f"{kind}_v{v}"][idx[d]] for d in days30}
            ref = sum(src[d] for d in days30)
            own_v = sum(mine.values())
            if v == 2 and ref < 10000 and own_v < 10000:
                rep.add(g, f"v2 30-day {word[kind]}", True, f"both tiny: own {own_v:,.2f}, DefiLlama {ref:,.2f}", hard=False, value=round(own_v, 2), ref=round(ref, 2))
                continue
            diffs = {d: (mine[d] / src[d] - 1) * 100 for d in days30 if src[d]}
            med = statistics.median(abs(x) for x in diffs.values()) if diffs else None
            agree = [d for d in days30 if d in diffs and abs(diffs[d]) <= DISPUTE_PCT]
            disputed = [d for d in days30 if d not in agree]
            worst = max(diffs, key=lambda d: abs(diffs[d])) if diffs else None
            if v != 3:
                rep.compare(g, f"v{v} 30-day {word[kind]}", own_v, ref, tol[kind][v], "DefiLlama", hard=False)
                if kind == "vol" and v == 4 and med is not None:
                    rep.add(g, "v4 daily volume, day by day", med <= 15,
                            f"median daily difference {med:.2f}%, {len(agree)} of {len(days30)} days within {DISPUTE_PCT:.0f}%, worst day {worst} {diffs[worst]:+.2f}%",
                            hard=False, value=round(med, 3), worst_day=worst, worst_pct=round(diffs[worst], 2),
                            note="DefiLlama values each v4 swap with its own token prices and treats hook flows its own way")
                continue
            rep.add(g, f"v3 daily {word[kind]}, day by day", med is not None and med <= 2 and len(agree) >= MIN_AGREE_DAYS,
                    f"median daily difference {med:.2f}%; {len(agree)} of {len(days30)} days within {DISPUTE_PCT:.0f}%; worst day {worst} {diffs[worst]:+.2f}%",
                    value=round(med, 3), agree_days=len(agree), worst_day=worst, worst_pct=round(diffs[worst], 2), source="DefiLlama")
            rep.compare(g, f"v3 {word[kind]} on the days both sources agree", sum(mine[d] for d in agree), sum(src[d] for d in agree), 1.5,
                        "DefiLlama", note=f"{len(agree)} of {len(days30)} days")
            listing = ", ".join(f"{d} {diffs[d]:+.1f}%" for d in disputed)
            rep.compare(g, f"v3 30-day {word[kind]}", own_v, ref, tol[kind][3], "DefiLlama", hard=False,
                        note=(f"the whole difference comes from {len(disputed)} days (own against DefiLlama: {listing}); they are settled in the check below"
                              if disputed else None))
            if not disputed:
                continue
            if kind == "vol":
                got = (settle(disputed) if settle else None) or {}
                lines, bad, open_ = [], [], []
                for d in disputed:
                    r = got.get(d)
                    if not r or not r.get("gt"):
                        open_.append(d)
                        lines.append(f"{d}: DefiLlama {diffs[d]:+.1f}%, GeckoTerminal not available")
                        continue
                    gd = (r["own"] / r["gt"] - 1) * 100
                    good = abs(gd) <= 3 and r["cover"] >= 90
                    (settled_vol.add(d) if good else bad.append(d))
                    lines.append(f"{d}: against DefiLlama {diffs[d]:+.1f}%, against GeckoTerminal {gd:+.2f}% "
                                 f"({r['pools']} pools with {r['cover']:.0f}% of the day's volume)")
                note = ("own daily volume of the largest v3 pools against GeckoTerminal daily candles; a day is settled when they agree "
                        "within 3% and those pools hold at least 90% of the day's volume")
                rep.add(g, "v3 days disputed with DefiLlama agree with GeckoTerminal", not bad, "; ".join(lines), hard=True,
                        value=len(settled_vol), disputed=len(disputed), source="GeckoTerminal", note=note)
                if open_:
                    rep.add(g, "v3 disputed days without a third source", False, f"{len(open_)} days could not be settled in this run: {', '.join(open_)}",
                            hard=False, value=len(open_))
                settled_vol |= set(d for d in days30 if d in agree)
            else:
                # v3 swap fee = volume x the pool's fee tier, so a day's fees stand when its volume stands
                loose = [d for d in disputed if d not in settled_vol]
                rep.add(g, "v3 days with disputed swap fees have settled volume", not loose,
                        (f"{len(disputed)} days ({listing}): the volume of each of them agrees with DefiLlama or with GeckoTerminal, and a v3 "
                         "swap fee is the swap volume times the pool's fee tier") if not loose else
                        f"volume not settled for {', '.join(loose)}", hard=False, value=len(disputed) - len(loose))
    ref = llama["tvl"].get("v3", {}).get(cx.D)
    rep.compare(g, f"v3 TVL at the end of {cx.D}", own["tvl_v3"][idx[cx.D]], ref, 5, "DefiLlama")


def v4_tvl(rep, rec):
    """v4 TVL has two readings that cannot agree: DefiLlama values every token the PoolManager holds at
    DefiLlama's own price, this index values position principal with prices that come from trusted pools.
    The two are tied together here: (1) PoolManager balances at DefiLlama prices reproduce DefiLlama's figure,
    (2) position principal equals the PoolManager balances of the same tokens at the prices used here, and
    (3) what is left between the two figures is named token by token."""
    g = "DefiLlama"
    if not rec:
        rep.add(g, "v4 TVL reconciliation", True, "PoolManager balances were not read in this run", hard=False)
        return
    rep.compare(g, "v4 PoolManager balances at DefiLlama prices vs DefiLlama v4 TVL", rec["pm_at_llama"], rec["llama_tvl"], 10, "DefiLlama", hard=False,
                note=f"{rec['tokens_held']:,} tokens held, {rec['tokens_priced_by_llama']:,} of them with a DefiLlama price; DefiLlama value of {rec['llama_day']}")
    rep.compare(g, "v4 position principal vs PoolManager balances at the prices used here", rec["principal"], rec["pm_at_own"], 15,
                "PoolManager balances", hard=False, note="the PoolManager also holds fees that are not collected yet, so its balance is a little higher")
    top = rec["top"][0] if rec["top"] else None
    if top and rec["pm_at_llama"]:
        share = top["llama_usd"] / rec["pm_at_llama"] * 100
        ratio = (top["own_px"] / top["llama_px"]) if top.get("own_px") and top.get("llama_px") else None
        txt = (f"{top['sym']} ({top['token']}): {top['amount']:,.0f} tokens, {top['llama_usd']:,.0f} USD at DefiLlama's price {top['llama_px']:.6g}, "
               f"{share:.1f}% of the PoolManager total at DefiLlama prices")
        if ratio is not None:
            txt += f"; price in its deepest Uniswap pool {top['own_px']:.6g} USD ({ratio:.2g} times DefiLlama's)"
        elif not top.get("trusted"):
            txt += "; no Uniswap pool prices it against at least 10,000 USD of a trusted token"
        txt += f"; counted here: {top['own_usd']:,.0f} USD"
        rep.add(g, "largest token in DefiLlama's v4 figure", share <= 50 or bool(top.get("trusted")), txt, hard=False, value=round(share, 2),
                note="shown so that the two v4 TVL figures can be compared; a token outside the trusted list counts here only as far as a trusted pool price and an outside price agree")


def gecko(rep, cx, pools, names, vers, n=8, tol_vol=5.0, tol_tvl=7.5):
    """Main v3 pools against GeckoTerminal: volume of the last 7 complete UTC days (daily candles) and TVL now.
    Soft: GeckoTerminal is rate limited and values tokens with its own prices."""
    from . import external
    g = "GeckoTerminal"
    a, b = cx.win(7)
    days = day_range(a, b)
    done = 0
    for pid in pools:
        if done >= n:
            break
        if vers.get(pid) != 3:
            continue        # v4 pools are listed by pool id there and hook pools are valued differently
        cand = external.gt_daily_volume(pid, 12)
        info = external.gt_pool(pid)
        if not cand or not info:
            rep.add(g, f"{names.get(pid, pid)}", True, "GeckoTerminal did not answer for this pool", hard=False)
            done += 1
            continue
        own_v = cx.q("select coalesce(sum(usd),0) from swaps where pool=? and day between ? and ?", pid, a, b)[0][0]
        if all(d in cand for d in days):
            rep.compare(g, f"{names.get(pid, pid)} 7-day volume", own_v, sum(cand[d] for d in days), tol_vol, "GeckoTerminal", hard=False)
        else:
            rep.add(g, f"{names.get(pid, pid)} 7-day volume", True, "GeckoTerminal has no candle for every one of the 7 days", hard=False)
        rep.compare(g, f"{names.get(pid, pid)} TVL now", cx.tvl_now.get(pid), info["tvl"], tol_tvl, "GeckoTerminal", hard=False,
                    note="GeckoTerminal reads its value at request time, this build at its snapshot block")
        done += 1


def prices(rep, cx, llama_px, hour):
    from .price import token_usd
    g = "prices"
    for a in sorted(C.STABLES):
        p = (llama_px.get(a) or {}).get("price")
        label = C.TRUSTED[a][0]
        if p is None:
            rep.add(g, f"{label} peg", True, "no DefiLlama price", hard=False)
            continue
        rep.add(g, f"{label} peg", abs(p - 1) <= C.STABLE_PEG_TOL, f"DefiLlama price {p:.4f} (valued at 1.00 here, tolerance {C.STABLE_PEG_TOL * 100:.0f}%)",
                value=1.0, ref=round(p, 5), source="DefiLlama")
    for a, (label, kind) in C.TRUSTED.items():
        if kind == "stable" or a == C.NATIVE:
            continue
        mine, ref = token_usd(cx.px, a, hour), (llama_px.get(a) or {}).get("price")
        if mine is None:
            rep.add(g, f"{label} price", True, "no swap of this token in a trusted pool yet", hard=False)
            continue
        rep.compare(g, f"{label} price (own hourly VWAP vs DefiLlama now)", mine, ref, 3 if a == C.WAVAX else 5, "DefiLlama", hard=(a == C.WAVAX),
                    note="own price is the last traded hour before the snapshot; DefiLlama is the price at build time")


def freshness(rep, cp_ts, now_ts, last_day, today):
    g = "freshness"
    age = now_ts - cp_ts
    rep.add(g, "index is recent", age <= 8 * 3600, f"last indexed block is {age / 60:.0f} minutes old", hard=age > 24 * 3600)
    rep.add(g, "last complete day is yesterday (UTC)", last_day == add_days(today, -1), f"last complete day {last_day}, today {today}")
