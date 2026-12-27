"""Outside sources used for history and cross-checks: DefiLlama (daily volume, fees, TVL, market share,
token prices) and GeckoTerminal (pool-level second opinion, rate limited, optional)."""
import datetime as dt
import time

from .net import FetchError, Throttle, http_json

LLAMA = "https://api.llama.fi"
COINS = "https://coins.llama.fi"
GT = "https://api.geckoterminal.com/api/v2"
SLUGS = {"v2": "uniswap-v2", "v3": "uniswap-v3", "v4": "uniswap-v4"}
_GT_THROTTLE = Throttle(3.0)
_LL_THROTTLE = Throttle(0.6)


def _day(ts):
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%d")


def llama_series(kind, slug):
    """{day: usd} for Avalanche from a protocol's daily chart. kind: 'dexs' (volume) or 'fees'."""
    j = http_json(f"{LLAMA}/summary/{kind}/{slug}", throttle=_LL_THROTTLE)
    out = {}
    for ts, chains in j.get("totalDataChartBreakdown") or []:
        v = chains.get("Avalanche")
        if v is None:
            continue
        out[_day(ts)] = float(sum(v.values())) if isinstance(v, dict) else float(v)
    return out


def llama_tvl(slug):
    """{day: usd}: the last value DefiLlama recorded for each UTC day on Avalanche."""
    j = http_json(f"{LLAMA}/protocol/{slug}", throttle=_LL_THROTTLE, timeout=120)
    rows = (j.get("chainTvls", {}).get("Avalanche", {}) or {}).get("tvl") or []
    out = {}
    for r in rows:
        out[_day(r["date"])] = float(r["totalLiquidityUSD"])
    return out


def llama_dex_overview():
    """{day: {protocol name: usd}} for every DEX DefiLlama tracks on Avalanche."""
    j = http_json(f"{LLAMA}/overview/dexs/Avalanche?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=false",
                  throttle=_LL_THROTTLE, timeout=120)
    return {_day(ts): {k: float(v) for k, v in row.items()} for ts, row in j.get("totalDataChartBreakdown") or []}


def llama_prices(addrs):
    """{address: {"price", "symbol", "confidence"}} current prices from DefiLlama coins."""
    out = {}
    addrs = [a for a in addrs if a != "0x0000000000000000000000000000000000000000"]
    for i in range(0, len(addrs), 60):
        q = ",".join("avax:" + a for a in addrs[i:i + 60])
        j = http_json(f"{COINS}/prices/current/{q}", throttle=_LL_THROTTLE)
        for k, v in (j.get("coins") or {}).items():
            out[k.split(":")[1].lower()] = {"price": v.get("price"), "symbol": v.get("symbol"), "confidence": v.get("confidence")}
    return out


def llama_price_history(addr, start_day, days):
    """{day: usd} daily prices for one token (price at 00:00 UTC of each day)."""
    ts = int(dt.datetime.fromisoformat(start_day + "T00:00:00+00:00").timestamp())
    out = {}
    for off in range(0, days, 400):
        j = http_json(f"{COINS}/chart/avax:{addr}?start={ts + off * 86400}&span={min(400, days - off)}&period=1d", throttle=_LL_THROTTLE)
        for c in (j.get("coins") or {}).values():
            for p in c.get("prices", []):
                out[_day(p["timestamp"])] = p["price"]
    return out


def gt_pool(addr):
    try:
        j = http_json(f"{GT}/networks/avax/pools/{addr}", throttle=_GT_THROTTLE, tries=5, base_delay=6.0)
        a = j["data"]["attributes"]
        return {"tvl": float(a.get("reserve_in_usd") or 0), "vol24": float(a["volume_usd"]["h24"]), "name": a.get("name")}
    except (FetchError, KeyError, TypeError, ValueError):
        return None


_GT_CANDLES = {}


def gt_daily_volume(addr, limit=40):
    """{day: usd} daily volume candles for a pool (40 days, kept for the rest of the run). GeckoTerminal allows
    about 30 calls a minute without a key, so a refused call waits and tries again a few times."""
    if addr in _GT_CANDLES:
        return _GT_CANDLES[addr]
    try:
        j = http_json(f"{GT}/networks/avax/pools/{addr}/ohlcv/day?limit={max(limit, 40)}&aggregate=1", throttle=_GT_THROTTLE, tries=5, base_delay=6.0)
        _GT_CANDLES[addr] = {_day(r[0]): float(r[5]) for r in j["data"]["attributes"]["ohlcv_list"]}
        return _GT_CANDLES[addr]
    except (FetchError, KeyError, TypeError, ValueError):
        return None


def gt_dex_pools(dex, pages=2):
    """Top pools of a GeckoTerminal DEX listing: [{"addr","name","vol24","tvl"}]."""
    out = []
    for p in range(1, pages + 1):
        try:
            j = http_json(f"{GT}/networks/avax/dexes/{dex}/pools?page={p}&sort=h24_volume_usd_desc", throttle=_GT_THROTTLE, tries=3)
        except FetchError:
            break
        for x in j.get("data") or []:
            a = x["attributes"]
            out.append({"addr": a["address"].lower(), "name": a.get("name"), "vol24": float(a["volume_usd"]["h24"] or 0),
                        "tvl": float(a.get("reserve_in_usd") or 0)})
        time.sleep(0.1)
    return out
