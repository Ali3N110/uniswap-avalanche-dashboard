"""In-memory SQLite view of the store, used for every aggregation. Exact integers stay in the CSV files;
SQLite holds whole-token floats (f0, f1) for sums and USD maths."""
import os
import sqlite3

from . import config as C
from . import store

SCHEMA = """
create table swaps(block int, ts int, day text, hour int, tx text, li int, ver int, pool text, f0 real, f1 real,
  sqrtp text, tick int, fee int, sender text, trader text, txto text, usd real, fee_usd real, px real, move_bps real);
create table liq(block int, ts int, day text, tx text, li int, ver int, pool text, kind text, owner text, tl int, tu int,
  dliq real, f0 real, f1 real, token_id text, lp text, trader text, txto text, usd real);
create table pools(id text primary key, ver int, t0 text, t1 text, fee int, sp int, hooks text, created_block int,
  created_ts int, cat text, name text, d0 int, d1 int, ref int, dyn int);
create table tokens(addr text primary key, sym text, dec int, kind text);
"""


def category(t0, t1):
    """Trade category of a pool, by token address. Any token outside the trusted list makes it long-tail."""
    k0, k1 = C.TRUSTED.get(t0, (None, None))[1], C.TRUSTED.get(t1, (None, None))[1]
    if k0 is None or k1 is None:
        return "longtail"
    if k0 == "stable" and k1 == "stable":
        return "stable"
    if k0 in ("btc", "eth") or k1 in ("btc", "eth"):
        return "btceth"
    return "avax" if (k0 in ("avax", "lst") or k1 in ("avax", "lst")) else "stable"


_PRIO = {"stable": 0, "avax": 1, "btc": 2, "eth": 3, "lst": 4, "fx": 5}


def ref_side(t0, t1):
    """Which token of a pool carries the USD value of a swap: 0, 1 or None (no trusted token: unpriced)."""
    k0, k1 = C.TRUSTED.get(t0, (None, None))[1], C.TRUSTED.get(t1, (None, None))[1]
    if k0 is None and k1 is None:
        return None
    if k1 is None:
        return 0
    if k0 is None:
        return 1
    return 0 if _PRIO[k0] <= _PRIO[k1] else 1


def fee_label(ver, fee):
    if ver == 4 and fee == C.V4_DYNAMIC_FEE_FLAG:
        return "dynamic"
    return f"{fee / 10000:g}%"


def pool_name(tokens, t0, t1, ver, fee):
    s = lambda a: tokens.get(a, {}).get("label") or tokens.get(a, {}).get("sym") or "?"  # noqa: E731
    return f"{s(t0)}/{s(t1)} {fee_label(ver, fee)}"


def build(store_dir, v3, v4, v2, tokens, months=None, log=print, path=":memory:"):
    """path: a file keeps memory use low (the tables hold millions of rows). It is rebuilt on every run."""
    if path != ":memory:":
        for ext in ("", "-journal", "-wal", "-shm"):
            if os.path.exists(path + ext):
                os.remove(path + ext)
    con = sqlite3.connect(path)
    con.executescript("pragma journal_mode=off; pragma synchronous=off; pragma temp_store=file; pragma cache_size=-262144;")
    con.executescript(SCHEMA)
    con.executemany("insert into tokens values(?,?,?,?)",
                    [(a, m.get("label") or m["sym"], m["dec"], C.TRUSTED.get(a, (None, None))[1]) for a, m in tokens.items()])
    dec = {a: m["dec"] for a, m in tokens.items()}
    prow = []
    meta = {}
    for ver, reg in ((3, v3), (4, v4), (2, v2)):
        for i, p in reg.items():
            fee = p.get("fee", 3000)
            d0, d1 = dec.get(p["t0"]), dec.get(p["t1"])
            meta[i] = (d0, d1)
            prow.append((i, ver, p["t0"], p["t1"], fee, p.get("sp"), p.get("hooks") if p.get("hooks") not in (None, C.NATIVE) else None,
                         p.get("block"), p.get("ts"), category(p["t0"], p["t1"]), pool_name(tokens, p["t0"], p["t1"], ver, fee), d0, d1,
                         ref_side(p["t0"], p["t1"]), 1 if ver == 4 and fee == C.V4_DYNAMIC_FEE_FLAG else 0))
    con.executemany("insert into pools values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", prow)

    def f(a, d):
        return None if a is None or d is None else a / 10 ** d

    for m in (months or store.months_present(store_dir, "swaps")):
        rows = store.iter_month(store_dir, "swaps", m)
        con.executemany("insert into swaps values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            (r["block"], r["ts"], store.day_of(r["ts"]), r["ts"] // 3600, r["tx"], r["li"], r["ver"], r["pool"],
             f(r["a0"], meta.get(r["pool"], (None, None))[0]), f(r["a1"], meta.get(r["pool"], (None, None))[1]),
             None if r["sqrtp"] is None else str(r["sqrtp"]), r["tick"], r["fee"], r["sender"], r["trader"], r["txto"], None, None, None, None)
            for r in rows))
    for m in store.months_present(store_dir, "liquidity"):
        rows = store.iter_month(store_dir, "liquidity", m)
        con.executemany("insert into liq values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            (r["block"], r["ts"], store.day_of(r["ts"]), r["tx"], r["li"], r["ver"], r["pool"], r["kind"], r["owner"], r["tl"], r["tu"],
             None if r["dliq"] is None else float(r["dliq"]), f(r["a0"], meta.get(r["pool"], (None, None))[0]),
             f(r["a1"], meta.get(r["pool"], (None, None))[1]), None if r["token_id"] is None else str(r["token_id"]), r["lp"], r["trader"],
             r["txto"], None) for r in rows))
    mrows = []
    for e in store.jload(os.path.join(store_dir, "misc.json.gz"), []):
        d0, d1 = meta.get(e["pool"], (None, None))
        if e["kind"] == "flash":
            x0, x1 = f(int(e["paid0"]), d0), f(int(e["paid1"]), d1)
        elif e["kind"] in ("collect_protocol", "donate"):
            x0, x1 = f(int(e["a0"]), d0), f(int(e["a1"]), d1)
        else:
            x0 = x1 = None
        mrows.append((e["block"], e["ts"], store.day_of(e["ts"]), e["tx"], e["li"], e["ver"], e["pool"], e["kind"], x0, x1))
    con.execute("create table misc(block int, ts int, day text, tx text, li int, ver int, pool text, kind text, f0 real, f1 real)")
    con.executemany("insert into misc values(?,?,?,?,?,?,?,?,?,?)", mrows)
    con.executescript("""
      create index s_pool on swaps(pool, block, li); create index s_day on swaps(day); create index s_trader on swaps(trader);
      create index s_tx on swaps(tx); create index l_pool on liq(pool, block, li); create index l_day on liq(day);
    """)
    n = con.execute("select count(*), (select count(*) from liq) from swaps").fetchone()
    log(f"db: {n[0]} swaps, {n[1]} liquidity rows, {len(prow)} pools")
    return con
