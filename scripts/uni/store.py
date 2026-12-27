"""Trade-level store: one gzip CSV per UTC month and table. The same files are published as GitHub Release
assets, so the store and the public download are one thing.

Amounts a0 and a1 are raw integers (token base units) from the pool's point of view:
positive = the pool received the token, negative = the pool paid it out.
"""
import csv
import datetime as dt
import gzip
import io
import json
import os

SWAP_COLS = ["block", "ts", "tx", "li", "ver", "pool", "a0", "a1", "sqrtp", "tick", "liq", "fee", "sender",
             "recipient", "trader", "txto", "usd"]
LIQ_COLS = ["block", "ts", "tx", "li", "ver", "pool", "kind", "owner", "tl", "tu", "dliq", "a0", "a1", "token_id",
            "lp", "trader", "txto", "usd"]
COLS = {"swaps": SWAP_COLS, "liquidity": LIQ_COLS}
INT_COLS = {"block", "ts", "li", "ver", "tick", "fee", "tl", "tu"}
BIG_COLS = {"a0", "a1", "sqrtp", "liq", "dliq"}  # exact integers, can exceed 64 bits


def month_of(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m")


def day_of(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def path(store_dir, table, month):
    return os.path.join(store_dir, f"{table}-{month}.csv.gz")


def months_present(store_dir, table):
    if not os.path.isdir(store_dir):
        return []
    return sorted(f[len(table) + 1:-7] for f in os.listdir(store_dir) if f.startswith(table + "-") and f.endswith(".csv.gz"))


def _parse(col, v):
    if v == "":
        return None
    if col in INT_COLS or col in BIG_COLS:
        return int(v)
    if col == "usd":
        return float(v)
    return v


def iter_month(store_dir, table, month):
    """Rows of one monthly file, one dict at a time (the files can hold a million rows)."""
    p = path(store_dir, table, month)
    if not os.path.exists(p):
        return
    cols = COLS[table]
    with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        if head != cols:
            raise ValueError(f"{p}: unexpected header {head}")
        for row in r:
            yield {c: _parse(c, v) for c, v in zip(cols, row)}


def read_month(store_dir, table, month):
    return list(iter_month(store_dir, table, month))


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


class MonthWriter:
    """Streaming writer for one monthly file: rows must arrive in (block, log index) order. Atomic: the
    file appears only on close(). Rejects a repeated (tx, log index)."""

    def __init__(self, store_dir, table, month):
        os.makedirs(store_dir, exist_ok=True)
        self.cols, self.p = COLS[table], path(store_dir, table, month)
        self.raw = open(self.p + ".tmp", "wb")
        self.gz = gzip.GzipFile(fileobj=self.raw, mode="wb", mtime=0, compresslevel=6)
        self.txt = io.TextIOWrapper(self.gz, encoding="utf-8", newline="")
        self.w = csv.writer(self.txt, lineterminator="\n")
        self.w.writerow(self.cols)
        self.last, self.n = (-1, -1), 0

    def write(self, r):
        k = (r["block"], r["li"])
        if k <= self.last:  # log indexes are block-wide, so (block, li) identifies a log
            raise ValueError(f"{'duplicate log' if k == self.last else 'rows out of order'} in {self.p}: {k} after {self.last} ({r['tx']})")
        self.last = k
        self.w.writerow([_fmt(r.get(c)) for c in self.cols])
        self.n += 1

    def close(self):
        self.txt.flush()
        self.txt.detach()
        self.gz.close()
        self.raw.close()
        os.replace(self.p + ".tmp", self.p)
        return self.n

    def abort(self):
        try:
            self.txt.detach()
            self.gz.close()
            self.raw.close()
        finally:
            if os.path.exists(self.p + ".tmp"):
                os.remove(self.p + ".tmp")


def write_month(store_dir, table, month, rows):
    """Atomic write, sorted by (block, li), duplicates on (tx, li) rejected."""
    os.makedirs(store_dir, exist_ok=True)
    cols = COLS[table]
    rows = sorted(rows, key=lambda r: (r["block"], r["li"]))
    seen = set()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        k = (r["tx"], r["li"])
        if k in seen:
            raise ValueError(f"duplicate log {k} in {table}-{month}")
        seen.add(k)
        w.writerow([_fmt(r.get(c)) for c in cols])
    p = path(store_dir, table, month)
    with open(p + ".tmp", "wb") as raw:
        # mtime=0 keeps the file byte-identical when the rows did not change
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=6) as gz:
            gz.write(buf.getvalue().encode("utf-8"))
    os.replace(p + ".tmp", p)
    return len(rows)


def merge(store_dir, table, new_rows):
    """Upsert rows into their monthly files. A row replaces an existing one with the same (tx, li).
    Returns {month: (rows_before, rows_after)} for the months that were touched."""
    by_month = {}
    for r in new_rows:
        by_month.setdefault(month_of(r["ts"]), {})[(r["block"], r["li"])] = r
    out = {}
    for m, d in sorted(by_month.items()):
        rows = [d[k] for k in sorted(d)]
        w = MonthWriter(store_dir, table, m)
        try:
            i, before = 0, 0
            for old in iter_month(store_dir, table, m):  # streaming merge: both sides are in (block, li) order
                before += 1
                ko = (old["block"], old["li"])
                while i < len(rows) and (rows[i]["block"], rows[i]["li"]) < ko:
                    w.write(rows[i])
                    i += 1
                if i < len(rows) and (rows[i]["block"], rows[i]["li"]) == ko:
                    if rows[i]["tx"] != old["tx"]:
                        raise ValueError(f"log {ko} belongs to two transactions: {old['tx']} and {rows[i]['tx']}")
                    w.write(rows[i])
                    i += 1
                else:
                    w.write(old)
            for r in rows[i:]:
                w.write(r)
        except BaseException:
            w.abort()
            raise
        out[m] = (before, w.close())
    return out


def jload(p, default=None):
    if not os.path.exists(p):
        return default
    op = gzip.open if p.endswith(".gz") else open
    with op(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def jdump(p, obj, indent=None):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    s = json.dumps(obj, separators=(",", ":") if indent is None else None, indent=indent, allow_nan=False)
    if p.endswith(".gz"):
        with open(p + ".tmp", "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
                gz.write(s.encode("utf-8"))
    else:
        with open(p + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write(s)
    os.replace(p + ".tmp", p)
