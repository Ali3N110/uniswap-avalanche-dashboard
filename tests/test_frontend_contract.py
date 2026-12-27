"""Contract between the pipeline and the page: the published data files have the shape the JavaScript reads.
Runs on the files in data/ (after a build). Shapes here mirror assets/app.js and assets/tabs/*.js."""
import json
import math
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
PERIODS = ("24H", "7D", "30D")
TOP = {
    "kpis.json": ["as_of", "kpis", "findings"],
    "overview.json": ["own", "llama", "market"],
    "trades.json": ["cols", "recent", "largest", "pools", "size", "heatmap", "tokens", "impact", "routing", "routed"],
    "pools.json": ["table", "fee_tiers", "new_pools", "hooks", "v2", "pages"],
    "liquidity.json": ["window", "largest", "by_pool", "by_token", "daily", "state", "lifetimes", "lp_vs_hold", "jit"],
    "traders.json": ["dates", "active", "new", "returning", "cohorts", "top", "concentration", "automated"],
    "live.json": ["as_of_block", "cols", "pools", "prices", "stables", "trusted", "syms", "v4_sqrtp", "whale_usd", "topics", "rpc", "explorer", "contracts"],
    "meta.json": ["generated_at", "last_complete_day", "last_block", "trade_data_start", "repo", "coverage", "downloads", "fee_settings", "pricing", "contracts"],
    "validation.json": ["generated_at", "summary", "checks"],
    "health.json": ["status", "generated_at", "last_success", "last_block", "last_complete_day", "failed_checks", "warnings"],
}
LIVE_TOPICS = ["v3_swap", "v3_mint", "v3_burn", "v2_swap", "v2_mint", "v2_burn", "v4_swap", "v4_modify", "v4_init", "v3_created", "v2_created"]


def load(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)


def walk(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, o


@unittest.skipUnless(os.path.exists(os.path.join(DATA, "meta.json")), "no data files yet (run scripts/build_data.py)")
class Contract(unittest.TestCase):
    def test_top_level_keys(self):
        for name, keys in TOP.items():
            d = load(name)
            for k in keys:
                self.assertIn(k, d, f"{name} lacks {k}")

    def test_no_nan_and_no_markup(self):
        # json.load accepts NaN and Infinity, a browser does not; text from tokens and APIs must not carry markup
        for name in TOP:
            with open(os.path.join(DATA, name), encoding="utf-8") as f:
                raw = f.read()
            self.assertIsNone(re.search(r"\b(NaN|Infinity)\b", raw), f"{name} holds NaN or Infinity")
        for name in ("pools.json", "trades.json", "live.json"):
            for path, v in walk(load(name)):
                if isinstance(v, str):
                    self.assertNotRegex(v, r"[<>]", f"{name}{path} holds markup characters")
                elif isinstance(v, float):
                    self.assertTrue(math.isfinite(v), f"{name}{path}")

    def test_kpis(self):
        k = load("kpis.json")
        self.assertEqual(sorted(k["kpis"]), sorted(PERIODS))
        for p in PERIODS:
            for m in ("volume", "tvl", "lp_fees", "swaps", "traders", "active_pools", "vol_tvl"):
                self.assertIn(m, k["kpis"][p], f"{p} lacks {m}")
                self.assertIn("v", k["kpis"][p][m])
                self.assertIn("chg", k["kpis"][p][m])
        self.assertTrue(k["findings"])
        for f in k["findings"]:
            self.assertTrue(f["text"])
            self.assertNotIn("\u2014", f["text"])
            self.assertNotIn("\u2013", f["text"])

    def test_overview_columns(self):
        ov = load("overview.json")
        n = len(ov["own"]["dates"])
        self.assertGreater(n, 60)
        for key, col in ov["own"].items():
            if isinstance(col, list):
                self.assertEqual(len(col), n, f"own.{key}")
        self.assertEqual(ov["own"]["dates"], sorted(set(ov["own"]["dates"])))
        self.assertLessEqual(ov["own"]["dates"][-1], load("meta.json")["last_complete_day"])

    def test_trades(self):
        t = load("trades.json")
        self.assertEqual(len(t["cols"]), 8)
        for r in t["recent"][:500]:
            self.assertEqual(len(r), 8)
            self.assertLess(r[1], len(t["pools"]))
        for r in t["pools"]:
            self.assertEqual(len(r), 7)
        for p in PERIODS:
            self.assertIn(p, t["largest"])
            self.assertIn(p, t["size"])
            usd = [r[4] for r in t["largest"][p]]
            self.assertEqual(usd, sorted(usd, reverse=True), f"largest {p} is not sorted")

    def test_pools(self):
        p = load("pools.json")
        cols = p["table"]["cols"]
        self.assertEqual(len(cols), len(set(cols)))
        ids = set()
        for r in p["table"]["rows"]:
            self.assertEqual(len(r), len(cols))
            ids.add(r[cols.index("id")])
        self.assertEqual(len(ids), len(p["table"]["rows"]), "a pool appears twice")
        self.assertTrue(p["pages"])
        for pid in p["pages"]:
            page = load(f"pools/{pid}.json")
            n = len(page["daily"]["dates"])
            for key, col in page["daily"].items():
                self.assertEqual(len(col), n, f"{pid} daily.{key}")
            for r in page["trades"]:
                self.assertEqual(len(r), 7)
            for r in page["lp_events"]:
                self.assertEqual(len(r), 10)
            if page["liquidity"]:
                for b in page["liquidity"]["bins"]:
                    self.assertEqual(len(b), len(page["liquidity"]["cols"]))

    def test_traders_and_liquidity(self):
        t = load("traders.json")
        n = len(t["dates"])
        for k in ("active", "new", "returning"):
            self.assertEqual(len(t[k]), n)
        for a, nw, rt in zip(t["active"], t["new"], t["returning"]):
            self.assertEqual(a, nw + rt, "active = new + returning")
        lq = load("liquidity.json")
        n = len(lq["daily"]["dates"])
        for key, col in lq["daily"].items():
            if isinstance(col, list):
                self.assertEqual(len(col), n, f"liquidity daily.{key}")

    def test_live_registry(self):
        lv = load("live.json")
        self.assertEqual(lv["rpc"], "https://api.avax.network/ext/bc/C/rpc")
        for k in LIVE_TOPICS:
            self.assertRegex(lv["topics"][k], r"^0x[0-9a-f]{64}$")
        for k in ("v3_factory", "v2_factory", "v4_pool_manager"):
            self.assertRegex(lv["contracts"][k], r"^0x[0-9a-f]{40}$")
        self.assertGreater(len(lv["pools"]), 100)
        for pid, row in lv["pools"].items():
            self.assertEqual(len(row), len(lv["cols"]))
            self.assertEqual(pid, pid.lower())

    def test_validation_and_health(self):
        v = load("validation.json")
        self.assertGreater(len(v["checks"]), 20)
        for c in v["checks"]:
            for k in ("group", "name", "ok", "hard", "detail"):
                self.assertIn(k, c)
        h = load("health.json")
        self.assertIn(h["status"], ("ok", "warn", "stale"))
        if h["status"] != "stale":
            self.assertFalse([c for c in v["checks"] if c["hard"] and not c["ok"]], "a hard check failed but the data was published")

    def test_meta(self):
        m = load("meta.json")
        self.assertRegex(m["trade_data_start"], r"^\d{4}-\d\d-\d\d$")
        for d in m["downloads"]:
            self.assertRegex(d["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(d["url"].startswith("https://github.com/"))
        for a, t in m["pricing"]["trusted"].items():
            self.assertIn("label", t)
            self.assertIn("kind", t)


if __name__ == "__main__":
    unittest.main()
