"""HTTP, JSON-RPC and Routescan helpers. Standard library only: timeouts, retries with backoff, pacing.

Limits measured on 2026-12-27 and enforced here:
- api.avax.network: eth_getLogs spans at most 100 blocks per request (and per batch) and about 10 calls a
  minute; a 429 locks every method out for up to 60 s. Other methods accept batches.
- Routescan logs: 1,000 rows per page, deep pages are slow, so paging moves a block cursor instead.
  Queries without an address may span at most 100,000 blocks.
"""
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; onchain-data-pipeline)"
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 522, 524}
RPC_URL = os.environ.get("AVAX_RPC_URL", "https://api.avax.network/ext/bc/C/rpc")
ROUTESCAN = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
STATS = {"http": 0, "retries": 0, "rpc_calls": 0, "routescan": 0}


class FetchError(RuntimeError):
    pass


class Throttle:
    """Minimum spacing between calls, shared across threads."""

    def __init__(self, interval):
        self.interval = interval
        self.lock = threading.Lock()
        self.next = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.interval
        if t > now:
            time.sleep(t - now)

    def penalize(self, seconds):
        with self.lock:
            self.next = max(self.next, time.monotonic() + seconds)


RS_THROTTLE = Throttle(float(os.environ.get("ROUTESCAN_INTERVAL", "0.55")))
# 4 batch requests a second: api.avax.network locked the first backfill out for an hour, twice, after bursts of 8 a second
RPC_THROTTLE = Throttle(float(os.environ.get("RPC_INTERVAL", "0.25")))
LOGS_THROTTLE = Throttle(7.0)  # eth_getLogs: about 10 a minute, keep a margin
MAX_RETRY_AFTER = int(os.environ.get("MAX_RETRY_AFTER", "4000"))  # longest lockout (seconds) worth waiting out


def http_json(url, body=None, tries=7, timeout=75, base_delay=2.0, throttle=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    last = None
    for attempt in range(tries):
        if throttle:
            throttle.wait()
        STATS["http"] += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in RETRY_STATUS:
                break
            ra = e.headers.get("Retry-After") if e.headers else None
            if ra and ra.isdigit() and int(ra) > 90:
                # a long lockout (api.avax.network answers 429 with Retry-After up to an hour after a burst):
                # wait it out in full instead of knocking on the door, or give up when it is longer than allowed
                if int(ra) > MAX_RETRY_AFTER:
                    raise FetchError(f"{url.split('?')[0]}: locked out for {ra} s (HTTP 429)")
                print(f"  {url.split('/')[2]} asks to wait {ra} s (HTTP 429); waiting", flush=True)
                if throttle:
                    throttle.penalize(int(ra) + 5)
                STATS["retries"] += 1
                time.sleep(int(ra) + 5 + random.random() * 5)
                last = None
                continue
            wait = int(ra) + 1 if ra and ra.isdigit() else base_delay * (2 ** attempt)
            if throttle:
                throttle.penalize(wait)
            STATS["retries"] += 1
            time.sleep(wait + random.random())
            continue
        except Exception as e:  # noqa: BLE001 network, timeout, bad JSON
            last = f"{type(e).__name__}: {e}"
        STATS["retries"] += 1
        time.sleep(base_delay * (2 ** attempt) + random.random())
    raise FetchError(f"{url.split('?')[0]}: {last}")


def rpc(method, params, throttle=None):
    STATS["rpc_calls"] += 1
    j = http_json(RPC_URL, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                  throttle=throttle or (LOGS_THROTTLE if method == "eth_getLogs" else RPC_THROTTLE))
    if "error" in j:
        raise FetchError(f"{method}: {j['error']}")
    return j["result"]


def rpc_batch(calls, size=40, allow_error=True, url=None, throttle=None):
    """calls: [(method, params)]. Returns results in order; a call that errors (e.g. a reverted eth_call)
    gives None when allow_error is set. Never used for eth_getLogs. `url` and `throttle` point one call at
    another C-Chain node (used by the first backfill only)."""
    url, throttle = url or RPC_URL, throttle or RPC_THROTTLE
    out = [None] * len(calls)
    for off in range(0, len(calls), size):
        size = min(size, 40)  # api.avax.network answers HTTP 500 to larger batches
        chunk = calls[off: off + size]
        body = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(chunk)]
        for attempt in range(5):
            STATS["rpc_calls"] += len(chunk)
            j = http_json(url, body, throttle=throttle, timeout=120)
            if isinstance(j, list) and len(j) == len(chunk):
                break
            time.sleep(2 * (attempt + 1))
        else:
            raise FetchError(f"rpc batch: bad response {str(j)[:200]}")
        for item in j:
            if "error" in item:
                if not allow_error:
                    raise FetchError(f"{chunk[item['id']][0]}: {item['error']}")
                continue
            out[off + item["id"]] = item["result"]
    return out


def eth_call(to, data, block="latest"):
    return rpc("eth_call", [{"to": to, "data": data}, block if isinstance(block, str) else hex(block)])


def head_block():
    return int(rpc("eth_blockNumber", []), 16)


def block_ts(n):
    return int(rpc("eth_getBlockByNumber", [hex(n), False])["timestamp"], 16)


def block_at(ts, lo=1, hi=None):
    """First block whose timestamp is >= ts (binary search)."""
    hi = hi or head_block()
    while lo < hi:
        mid = (lo + hi) // 2
        if block_ts(mid) < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


# ---- Routescan logs ----------------------------------------------------------------------------------
def _rs_page(frm, to, address, topic0, page):
    q = f"module=logs&action=getLogs&fromBlock={frm}&toBlock={to}&page={page}&offset=1000"
    if address:
        q += f"&address={address}"
    if topic0:
        q += f"&topic0={topic0}"
    for attempt in range(6):
        STATS["routescan"] += 1
        j = http_json(f"{ROUTESCAN}?{q}", throttle=RS_THROTTLE)
        r = j.get("result")
        if isinstance(r, list):
            return r
        msg = str(r or j.get("message"))
        if "No records" in msg:
            return []
        time.sleep(3 * (attempt + 1))  # 'Query Timeout', rate notes and similar come back as strings
    raise FetchError(f"routescan: {str(j)[:200]}")


def _key(l):
    return (l["transactionHash"], l["logIndex"])


def _hx(x):
    return 0 if x in ("0x", "", None) else int(x, 16)


def repair_logs(logs):
    """Routescan sometimes returns a log with empty data. Checked on 2026-12-27: tx 0xfb837b40...92c7ca
    shows a PoolCreated log at Routescan, while its RPC receipt holds no logs at all (the inner call
    reverted). Such phantom logs are removed in place; an empty-data log that does exist in the receipt
    gets its data from the receipt. Returns the number of logs fixed or dropped."""
    bad = [l for l in logs if l.get("data") in ("", "0x", None) and len(l.get("topics") or []) < 4 + 1
           and l["topics"][0] != "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"]
    if not bad:
        return 0
    txs = sorted({l["transactionHash"] for l in bad})
    recs = rpc_batch([("eth_getTransactionReceipt", [t]) for t in txs], size=40, allow_error=False)
    by = {}
    for t, rec in zip(txs, recs):
        if not rec:
            raise FetchError(f"repair: no receipt for {t}")
        for rl in rec["logs"]:
            by[(t, _hx(rl["logIndex"]))] = rl
    n = 0
    drop = set()
    for l in bad:
        rl = by.get((l["transactionHash"], _hx(l["logIndex"])))
        if not rl or rl["address"].lower() != l["address"].lower() or [x.lower() for x in rl["topics"]] != [x.lower() for x in l["topics"]]:
            drop.add(id(l))
            STATS["phantom_dropped"] = STATS.get("phantom_dropped", 0) + 1
            n += 1
        elif rl["data"] not in ("", "0x"):
            l["data"] = rl["data"]
            STATS["repaired"] = STATS.get("repaired", 0) + 1
            n += 1
    if drop:
        logs[:] = [l for l in logs if id(l) not in drop]
    return n


def routescan_logs(frm, to, address=None, topic0=None):
    """All logs in [frm, to] for an address and/or topic0, in ascending order, without duplicates."""
    out = []
    for page in routescan_iter(frm, to, address, topic0):
        out += page
    return out


def routescan_iter(frm, to, address=None, topic0=None):
    """Yields lists of new logs, page by page (same contract as routescan_logs, but streaming)."""
    if not address and to - frm + 1 > 100000:
        for a in range(frm, to + 1, 100000):
            yield from routescan_iter(a, min(a + 99999, to), None, topic0)
        return
    seen, cur = set(), frm
    while cur <= to:
        r = _rs_page(cur, to, address, topic0, 1)
        if r and int(r[0]["blockNumber"], 16) > int(r[-1]["blockNumber"], 16):
            raise FetchError("routescan: page not in ascending block order")
        rows = r
        if len(r) == 1000 and int(r[0]["blockNumber"], 16) == int(r[-1]["blockNumber"], 16):
            page = 2  # a single block filled the page: finish that block with real paging
            blk = int(r[0]["blockNumber"], 16)
            while True:
                more = _rs_page(blk, blk, address, topic0, page)
                rows = rows + more
                if len(more) < 1000:
                    break
                page += 1
            nxt = blk + 1
            full = True
        else:
            nxt = int(r[-1]["blockNumber"], 16) if r else to + 1
            full = len(r) == 1000
        new = []
        for l in rows:
            k = _key(l)
            if k not in seen:
                seen.add(k)
                new.append(l)
        if len(seen) > 6000:  # only the cursor block can repeat, so old keys are safe to forget
            seen = {_key(l) for l in rows if int(l["blockNumber"], 16) >= nxt}
        if new:
            yield new
        if not full:
            break
        cur = nxt
