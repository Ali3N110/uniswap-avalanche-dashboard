"""Skeptical recompute of every headline figure and finding, by a second code path.

It reads the raw monthly CSV files and nothing the pipeline derived from them: no SQLite, no pipeline USD
column, no pipeline prices. Swaps are valued with DefiLlama hourly prices (the pipeline uses prices from
Uniswap pools), counts are recounted from the rows, market share is recomputed from a fresh DefiLlama
download, and pool balances at the end of the last day are read from the chain at that block.
The results are compared with data/kpis.json.

Usage: python scripts/verify_headlines.py [--no-archive]
Writes state/check_headlines.json, which build_data.py adds to data/validation.json on its next run.
"""
import argparse
import csv
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE, STATE, DATA = os.path.join(ROOT, "store"), os.path.join(ROOT, "state"), os.path.join(ROOT, "data")
RPC = os.environ.get("AVAX_RPC_URL", "https://api.avax.network/ext/bc/C/rpc")
NATIVE = "0x0000000000000000000000000000000000000000"
WAVAX = "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7"
POOL_MANAGER = "0x06380c0e0912312b5150364b9dc4542ba0dbbc85"
TOL = {"volume": 1.5, "lp_fees": 2.0, "share": 0.05, "top_pool": 2.0, "top10": 0.75, "tvl_v3": 2.0}


def get(url, body=None, tries=7):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (compatible; onchain-data-verify)"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            # a rate limit says how long to stay away; asking again earlier only renews it
            wait = e.headers.get("Retry-After") if e.code == 429 else None
            time.sleep(min(4000, int(wait)) + 1 if wait and wait.isdigit() else min(40, 3 * (i + 1)))
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            time.sleep(min(40, 3 * (i + 1)))
    raise RuntimeError("no answer from " + url.split("?")[0])


def jload(p):
    op = gzip.open if p.endswith(".gz") else open
    with op(p, "rt", encoding="utf-8-sig") as f:
        return json.load(f)


def day_of(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def ts_of(day):
    return int(dt.datetime.fromisoformat(day + "T00:00:00+00:00").timestamp())


def add_days(day, n):
    return (dt.date.fromisoformat(day) + dt.timedelta(days=n)).isoformat()


def hourly_prices(addr, start_ts, end_ts):
    """{hour start: usd} from DefiLlama."""
    out, t = {}, start_ts
    while t < end_ts:
        j = get(f"https://coins.llama.fi/chart/avax:{addr}?start={t}&span=400&period=1h")
        pts = (j.get("coins", {}).get("avax:" + addr) or {}).get("prices") or []
        for p in pts:
            out[int(p["timestamp"]) // 3600 * 3600] = float(p["price"])
        t += 400 * 3600
        time.sleep(0.7)
    return out


def price_at(series, ts):
    h = ts // 3600 * 3600
    for k in range(0, 13):     # this hour, else the closest earlier hour within half a day
        if h - 3600 * k in series:
            return series[h - 3600 * k]
    return None


def rpc_batch(calls, size=20):
    out = []
    for i in range(0, len(calls), size):
        part = calls[i:i + size]
        res = get(RPC, [{"jsonrpc": "2.0", "id": k, "method": m, "params": p} for k, (m, p) in enumerate(part)])
        by = {x["id"]: x for x in res} if isinstance(res, list) else {}
        out += [(by.get(k) or {}).get("result") for k in range(len(part))]
        time.sleep(0.3)
    return out


def block_at(ts):
    """Last block with timestamp <= ts, by bisection on block headers."""
    hi = int(get(RPC, {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []})["result"], 16)
    lo = hi - 400000
    while lo < hi:
        mid = (lo + hi + 1) // 2
        b = get(RPC, {"jsonrpc": "2.0", "id": 1, "method": "eth_getBlockByNumber", "params": [hex(mid), False]})["result"]
        if int(b["timestamp"], 16) <= ts:
            lo = mid
        else:
            hi = mid - 1
    return lo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-archive", action="store_true")
    args = ap.parse_args()
    kp = jload(os.path.join(DATA, "kpis.json"))
    meta = jload(os.path.join(DATA, "meta.json"))
    D = kp["as_of"]
    trusted = {a: v["kind"] for a, v in meta["pricing"]["trusted"].items()}
    tokens = jload(os.path.join(STATE, "tokens.json"))
    dec = {a: t.get("dec") for a, t in tokens.items()}
    dec[NATIVE] = 18
    pools = {}
    for name in ("v3_pools.json", "v4_pools.json", "v2_pairs.json.gz"):
        for a, p in jload(os.path.join(STATE, name)).items():
            pools[a] = (p["t0"], p["t1"])
    first30 = add_days(D, -29)
    t_start, t_end = ts_of(first30), ts_of(D) + 86400
    px = {}
    for a, kind in trusted.items():
        if kind != "stable":
            px[a] = hourly_prices(a, t_start - 86400, t_end)
    px[NATIVE] = px[WAVAX]
    print("DefiLlama hourly prices:", {a[:8]: len(s) for a, s in px.items()}, flush=True)

    def usd(pool, a0, a1, ts):
        t0, t1 = pools[pool]
        k0, k1 = trusted.get(t0) or ("avax" if t0 == NATIVE else None), trusted.get(t1) or ("avax" if t1 == NATIVE else None)
        vals = []
        for tok, kind, amt in ((t0, k0, a0), (t1, k1, a1)):
            if kind is None or dec.get(tok) is None:
                continue
            p = 1.0 if kind == "stable" else price_at(px[tok], ts)
            if p is not None:
                vals.append((kind == "stable", abs(amt) / 10 ** dec[tok] * p))
        if not vals:
            return None
        stable = [v for s, v in vals if s]
        return stable[0] if stable else sum(v for _, v in vals) / len(vals)   # stable side first, else the mean of both sides

    wins = {"24H": (D, D), "7D": (add_days(D, -6), D), "30D": (first30, D)}
    acc = {w: {"vol": 0.0, "fees": 0.0, "swaps": 0, "traders": set(), "pools": set(), "unpriced": 0} for w in wins}
    pool_vol, trader_vol = {}, {}
    months = sorted({first30[:7], D[:7]})
    for m in months:
        p = os.path.join(STORE, f"swaps-{m}.csv.gz")
        with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            h = next(rd)
            ix = {c: h.index(c) for c in ("ts", "pool", "a0", "a1", "fee", "trader")}
            for row in rd:
                ts = int(row[ix["ts"]])
                if not t_start <= ts < t_end:
                    continue
                day, pool = day_of(ts), row[ix["pool"]]
                v = usd(pool, int(row[ix["a0"]]), int(row[ix["a1"]]), ts)
                fee = int(row[ix["fee"]]) & 0x7FFFFF
                for w, (a, b) in wins.items():
                    if a <= day <= b:
                        x = acc[w]
                        x["swaps"] += 1
                        x["traders"].add(row[ix["trader"]])
                        x["pools"].add(pool)
                        if v is None:
                            x["unpriced"] += 1
                        else:
                            x["vol"] += v
                            x["fees"] += v * fee / 1e6
                if v is not None:
                    pool_vol[pool] = pool_vol.get(pool, 0.0) + v
                    trader_vol[row[ix["trader"]]] = trader_vol.get(row[ix["trader"]], 0.0) + v
    checks = []

    def add(name, ok, detail, hard=True, **kw):
        checks.append(dict(group="headline recompute", name=name, ok=bool(ok), hard=hard, detail=detail, **kw))

    def close(name, mine, theirs, tol, unit="$", hard=True):
        if mine is None or theirs is None or not theirs:
            return add(name, False, f"not comparable: recompute {mine}, published {theirs}", hard)
        diff = (mine / theirs - 1) * 100
        add(name, abs(diff) <= tol, f"recompute {unit}{mine:,.2f} vs published {unit}{theirs:,.2f} ({diff:+.2f}%, tolerance {tol}%)", hard,
            value=round(mine, 2), ref=theirs, diff_pct=round(diff, 3), tol_pct=tol)

    fee_on = meta["fee_settings"]["v3_pools_with_protocol_fee"] + meta["fee_settings"]["v4_pools_with_protocol_fee"] + (1 if meta["fee_settings"]["v2_protocol_fee_on"] else 0)
    for w in wins:
        k, x = kp["kpis"][w], acc[w]
        close(f"{w} volume, valued with DefiLlama hourly prices", x["vol"], k["volume"]["v"], TOL["volume"])
        add(f"{w} swap count recounted from the raw files", x["swaps"] == k["swaps"]["v"], f"recount {x['swaps']:,} vs published {k['swaps']['v']:,.0f}")
        add(f"{w} traders recounted from the raw files", len(x["traders"]) == k["traders"]["v"], f"recount {len(x['traders']):,} vs published {k['traders']['v']:,}")
        add(f"{w} active pools recounted from the raw files", len(x["pools"]) == k["active_pools"]["v"], f"recount {len(x['pools']):,} vs published {k['active_pools']['v']:,}")
        close(f"{w} LP fees, volume times each swap's fee" + (" (before protocol fees)" if fee_on else ""), x["fees"], k["lp_fees"]["v"], TOL["lp_fees"],
              hard=not fee_on)
    # derived tiles: the arithmetic, from the published series
    ov = jload(os.path.join(DATA, "overview.json"))["own"]
    i_of = {d: i for i, d in enumerate(ov["dates"])}
    for w, n in (("24H", 1), ("7D", 7), ("30D", 30)):
        a, b = wins[w]
        tv = ov["tvl"][i_of[a]: i_of[b] + 1]
        k = kp["kpis"][w]
        if all(t is not None for t in tv) and k["vol_tvl"]["v"] is not None:
            avg = sum(tv) / n
            add(f"{w} volume / TVL and fee APR follow from the published volume, fees and TVL",
                abs(k["volume"]["v"] / n / avg - k["vol_tvl"]["v"]) < 2e-4 and abs(k["lp_fees"]["v"] / n * 365 / avg * 100 - k["fee_apr"]["v"]) < 2e-3,
                f"volume/TVL {k['volume']['v'] / n / avg:.4f} vs {k['vol_tvl']['v']}, fee APR {k['lp_fees']['v'] / n * 365 / avg * 100:.3f}% vs {k['fee_apr']['v']}%")
        add(f"{w} TVL tile equals the last day of the TVL series", k["tvl"]["v"] is not None and abs(k["tvl"]["v"] - ov["tvl"][i_of[D]]) < 0.01,
            f"tile {k['tvl']['v']} vs series {ov['tvl'][i_of[D]]}")

    # findings
    f = {x["id"]: x for x in kp["findings"]}
    if "volume_7d" in f:
        close("finding: 7-day volume", acc["7D"]["vol"], f["volume_7d"]["value"], TOL["volume"])
    if "top_pool_30d" in f:
        top = max(pool_vol.items(), key=lambda kv: kv[1])
        close("finding: busiest pool over 30 days", top[1], f["top_pool_30d"]["value"], TOL["top_pool"])
        names = {r[0]: r[2] for r in jload(os.path.join(DATA, "pools.json"))["table"]["rows"]}
        add("finding: the busiest pool is the same pool", names.get(top[0], "?") in f["top_pool_30d"]["text"], f"recompute says {names.get(top[0], top[0])}")
    if "trader_concentration_30d" in f or True:
        tr = jload(os.path.join(DATA, "traders.json"))["concentration"]
        tot = sum(trader_vol.values())
        mine = sum(sorted(trader_vol.values(), reverse=True)[:10]) / tot * 100
        add("top 10 traders' share of 30-day volume", abs(mine - tr["top10"]) <= TOL["top10"], f"recompute {mine:.2f}% vs published {tr['top10']:.2f}% (tolerance {TOL['top10']} points)")
    if "share_30d" in f:
        j = get("https://api.llama.fi/overview/dexs/Avalanche?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=false&dataType=dailyVolume")
        uni = tot_all = 0.0
        for ts, row in j.get("totalDataChartBreakdown", []):
            d = day_of(int(ts))
            if first30 <= d <= D:
                for name, v in row.items():
                    tot_all += v or 0
                    if name.startswith("Uniswap"):
                        uni += v or 0
        mine = uni / tot_all * 100 if tot_all else None
        add("finding: Uniswap share of Avalanche DEX volume, 30 days, from a fresh DefiLlama download",
            mine is not None and abs(mine - f["share_30d"]["value"]) <= TOL["share"], f"recompute {mine:.3f}% vs published {f['share_30d']['value']:.3f}%")
    if "lp_fees_30d" in f:
        close("finding: 30-day LP fees", acc["30D"]["fees"], f["lp_fees_30d"]["value"], TOL["lp_fees"], hard=not fee_on)

    rc = kp.get("v4_tvl_reconcile")
    if "v4_tvl_one_token" in f and rc and rc.get("top"):
        t = rc["top"][0]
        try:
            raw = rpc_batch([("eth_call", [{"to": t["token"], "data": "0x70a08231" + "0" * 24 + POOL_MANAGER[2:]}, "latest"]),
                             ("eth_call", [{"to": t["token"], "data": "0x313ce567"}, "latest"])])
            coin = get(f"https://coins.llama.fi/prices/current/avax:{t['token']}").get("coins", {}).get(f"avax:{t['token']}") or {}
            mine = int(raw[0], 16) / 10 ** int(raw[1], 16) * coin["price"]
            close(f"finding: {t['sym']} held by the v4 PoolManager, balance read again, fresh DefiLlama price", mine, f["v4_tvl_one_token"]["value"], 10, hard=False)
            tv = get("https://api.llama.fi/tvl/uniswap-v4")
            add("finding: the token is most of DefiLlama's v4 TVL on Avalanche", mine / rc["llama_tvl"] >= 0.5,
                f"{t['sym']} ${mine:,.0f} against DefiLlama v4 TVL on Avalanche ${rc['llama_tvl']:,.0f} ({rc['llama_day']}); all chains ${float(tv):,.0f}", hard=False)
        except (RuntimeError, KeyError, TypeError, ValueError) as e:
            add("finding: largest token in DefiLlama's v4 TVL", False, f"not checked: {e}", hard=False)

    # balances at the end of the last complete day, read from the chain at that block
    if not args.no_archive:
        try:
            blk = block_at(ts_of(D) + 86399)
            table = jload(os.path.join(DATA, "pools.json"))["table"]
            c = {n: i for i, n in enumerate(table["cols"])}
            top = [r for r in sorted(table["rows"], key=lambda r: -(r[c["tvl"]] or 0)) if r[c["ver"]] == 3 and not r[c["tvl_partial"]]][:25]
            calls = []
            for r in top:
                for t in (r[c["t0"]], r[c["t1"]]):
                    calls.append(("eth_call", [{"to": t, "data": "0x70a08231" + "0" * 24 + r[c["id"]][2:]}, hex(blk)]))
            res = rpc_batch(calls)
            end_ts = ts_of(D) + 86399
            mine = theirs = 0.0
            used = 0
            for i, r in enumerate(top):
                page = os.path.join(DATA, "pools", r[c["id"]] + ".json")
                if not os.path.exists(page):
                    continue
                pg = jload(page)
                own = pg["daily"]["tvl"][pg["daily"]["dates"].index(D)]
                vals = []
                for j2, t in enumerate((r[c["t0"]], r[c["t1"]])):
                    raw = res[2 * i + j2]
                    kind = trusted.get(t)
                    p = 1.0 if kind == "stable" else (price_at(px[t], end_ts) if t in px else None)
                    if raw is None or len(raw) < 66 or p is None or dec.get(t) is None:
                        vals = None
                        break
                    vals.append(int(raw, 16) / 10 ** dec[t] * p)
                if vals is None or own is None:
                    continue
                mine += sum(vals)
                theirs += own
                used += 1
            if used >= 5:
                close(f"v3 TVL of {used} large pools at the end of {D}: balances read at block {blk:,}, DefiLlama prices", mine, theirs, TOL["tvl_v3"], hard=False)
            else:
                add("v3 pool balances at the end of the last day", False, f"only {used} pools could be read at block {blk}; archive state not served", hard=False)
        except RuntimeError as e:
            add("v3 pool balances at the end of the last day", False, f"not checked: {e}", hard=False)

    out = {"as_of": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "data_as_of": D, "kpis_generated_at": meta["generated_at"], "checks": checks,
           "recompute": {w: {"volume": round(x["vol"], 2), "lp_fees": round(x["fees"], 2), "swaps": x["swaps"], "traders": len(x["traders"]),
                             "active_pools": len(x["pools"]), "unpriced_swaps": x["unpriced"]} for w, x in acc.items()},
           "method": "raw CSV rows, DefiLlama hourly prices, stable side first else mean of both sides"}
    with open(os.path.join(STATE, "check_headlines.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(out, fh, indent=1)
    for ch in checks:
        print("PASS" if ch["ok"] else ("FAIL" if ch["hard"] else "NOTE"), "|", ch["name"], "|", ch["detail"])
    return 0 if all(ch["ok"] or not ch["hard"] for ch in checks) else 2


if __name__ == "__main__":
    sys.exit(main())
