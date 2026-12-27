"""Transaction receipts from the C-Chain RPC: the canonical record every stored event is decoded from.

Routescan is only used to discover which transactions touched Uniswap contracts. The events themselves,
the sender (from) and the called contract (to) come from eth_getTransactionReceipt, so a log that exists
only at the indexer (a reverted inner call) can never enter the data, and a log the indexer missed inside
a known transaction is still picked up.
"""
import gzip
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import net

BATCH = 40  # larger batches return HTTP 500 on api.avax.network


def slim(rec, relevant):
    """Keep only what the pipeline needs. `relevant(address)` says whether a log's emitter matters."""
    logs = []
    for l in rec["logs"]:
        a = l["address"].lower()
        if relevant(a):
            logs.append({"a": a, "t": [x.lower() for x in l["topics"]], "d": l["data"], "li": net._hx(l["logIndex"])})
    return {"tx": rec["transactionHash"].lower(), "block": net._hx(rec["blockNumber"]), "from": rec["from"].lower(),
            "to": (rec.get("to") or "").lower(), "status": net._hx(rec["status"]), "logs": logs}


def _one(chunk, relevant, url=None, throttle=None):
    res = net.rpc_batch([("eth_getTransactionReceipt", [t]) for t in chunk], size=BATCH, allow_error=False, url=url, throttle=throttle)
    if any(r is None for r in res):
        missing = [t for t, r in zip(chunk, res) if r is None]
        raise net.FetchError(f"no receipt for {missing[:2]}")
    for t, r in zip(chunk, res):
        if r["transactionHash"].lower() != t:
            raise net.FetchError(f"receipt of another transaction returned for {t}")
    return [slim(r, relevant) for r in res]


def fetch(txs, relevant, workers=3, on_batch=None, keep=True, endpoints=None):
    """Receipts for a list of transaction hashes, slimmed. Raises if any receipt is missing.
    `endpoints` ([(url, workers, seconds between requests)]) spreads the first backfill over several C-Chain
    nodes; each has its own pacing, and a node that fails keeps retrying its batch while the others go on.
    With keep=False the receipts are only passed to on_batch (the backfill writes them to its cache)."""
    txs = list(txs)
    chunks = [txs[i:i + BATCH] for i in range(0, len(txs), BATCH)]
    out = [None] * len(chunks)
    lock = threading.Lock()
    done = [0]

    def finish(i, recs):
        with lock:
            if keep:
                out[i] = recs
            done[0] += 1
            if on_batch:
                on_batch(done[0], len(chunks), recs)

    if not endpoints:
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(lambda i: finish(i, _one(chunks[i], relevant)), range(len(chunks))))
        return [r for part in out for r in part] if keep else None

    import queue
    q = queue.Queue()
    for i in range(len(chunks)):
        q.put(i)
    failed = []

    def worker(url, throttle):
        strikes = 0
        while not failed:
            try:
                i = q.get_nowait()
            except queue.Empty:
                return
            while True:
                try:
                    finish(i, _one(chunks[i], relevant, url, throttle))
                    strikes = 0
                    break
                except net.FetchError as e:
                    strikes += 1
                    if strikes >= 6:      # this node is out: hand the batch back and stop using it
                        q.put(i)
                        print(f"  giving up on {url.split('/')[2]}: {e}", flush=True)
                        return
                    time.sleep(30 * strikes)

    threads = []
    for url, n, interval in endpoints:
        th = net.Throttle(interval)
        for _ in range(n):
            t = threading.Thread(target=worker, args=(url, th), daemon=True)
            t.start()
            threads.append(t)
    for t in threads:
        t.join()
    if not q.empty():
        raise net.FetchError(f"{q.qsize()} receipt batches left: every node gave up")
    return [r for part in out for r in part] if keep else None


class Cache:
    """Append-only receipt cache for the first backfill (store/raw/receipts/part-*.jsonl.gz)."""

    def __init__(self, directory):
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self.have = set()
        self.parts = sorted(f for f in os.listdir(directory) if f.startswith("part-") and f.endswith(".jsonl.gz"))
        for p in self.parts:
            with gzip.open(os.path.join(directory, p), "rt", encoding="utf-8") as f:
                for line in f:
                    self.have.add(line[7:73])  # {"tx":"0x<64 hex>"
                    assert line.startswith('{"tx":"0x') and line[73] == '"', line[:80]
        self.buf = []
        self.lock = threading.Lock()

    def add(self, recs):
        with self.lock:
            self.buf += recs
            for r in recs:
                self.have.add(r["tx"])
            if len(self.buf) >= 4000:
                self._flush()

    def _flush(self):
        if not self.buf:
            return
        name = f"part-{len(self.parts):05d}.jsonl.gz"
        p = os.path.join(self.dir, name)
        with gzip.open(p + ".tmp", "wt", encoding="utf-8") as f:
            for r in self.buf:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
        os.replace(p + ".tmp", p)
        self.parts.append(name)
        self.buf = []

    def flush(self):
        with self.lock:
            self._flush()

    def __iter__(self):
        for p in self.parts:
            with gzip.open(os.path.join(self.dir, p), "rt", encoding="utf-8") as f:
                for line in f:
                    yield json.loads(line)
