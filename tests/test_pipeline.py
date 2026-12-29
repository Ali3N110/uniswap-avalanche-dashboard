"""Offline unit tests of the pipeline. Run: python -m unittest discover -s tests -v"""
import importlib.util
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from uni import amm, db, ingest, store, validate  # noqa: E402
from uni import config as C  # noqa: E402
from uni.decode import decode  # noqa: E402
from uni.keccak import keccak256  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def w(v, signed=False):
    return (v % (1 << 256)).to_bytes(32, "big").hex() if signed else v.to_bytes(32, "big").hex()


def topic_addr(a):
    return "0x" + "0" * 24 + a[2:]


USDC = "0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e"
POOL = "0xfae3f424a0a47706811521e3ee268f00cfb5c45e"          # Uniswap v3 WAVAX/USDC 0.05%
PHARAOH_V3_POOL = "0xf01449c0ba930b6e2caca3def3ccbd7a3e589534"  # Pharaoh V3 WAVAX/USDC, factory 0xae6e5c62...
PHARAOH_CL_POOL = "0x184b487c7e811f1d9734d49e78293e00b3768079"  # Pharaoh CL USDt/USDC, factory 0xaaa32926...
ALICE, BOB = "0x" + "a1" * 20, "0x" + "b2" * 20


def v3_swap_log(pool, a0, a1, li=5, sqrtp=1 << 96, liq=10 ** 18, tick=-12):
    return {"a": pool, "t": [C.TOPIC["v3_swap"], topic_addr(ALICE), topic_addr(BOB)],
            "d": "0x" + w(a0, True) + w(a1, True) + w(sqrtp) + w(liq) + w(tick, True), "li": li}


def receipt(logs, block=100, tx="0x" + "11" * 32, status=1):
    return {"tx": tx, "block": block, "status": status, "from": ALICE, "to": BOB, "logs": logs}


class Keccak(unittest.TestCase):
    def test_known_vectors(self):
        self.assertEqual(keccak256(b"").hex(), "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(keccak256(b"abc").hex(), "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")
        self.assertEqual(keccak256(b"a" * 200).hex(), keccak256(b"a" * 200).hex())

    def test_topics_match_published_values(self):
        vr = load("verify_receipts")
        for k, lit in vr.LITERAL_TOPICS.items():
            self.assertEqual(C.TOPIC[k], lit, k)
        self.assertEqual(C.TOPIC["erc721_transfer"], "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef")
        self.assertEqual(C.SEL["balanceOf"], "0x70a08231")
        self.assertEqual(C.SEL["ownerOf"], "0x6352211e")


class Decode(unittest.TestCase):
    def raw(self, l, block=100):
        return {"address": l["a"], "topics": l["t"], "data": l["d"], "blockNumber": block, "timeStamp": None, "logIndex": l["li"],
                "transactionHash": "0x" + "11" * 32}

    def test_v3_swap_signs_are_the_pools_balance_change(self):
        kind, r = decode(self.raw(v3_swap_log(POOL, 5 * 10 ** 18, -29 * 10 ** 6)))
        self.assertEqual(kind, "v3_swap")
        self.assertEqual((r["a0"], r["a1"], r["tick"]), (5 * 10 ** 18, -29 * 10 ** 6, -12))
        self.assertEqual((r["sender"], r["recipient"]), (ALICE, BOB))

    def test_v4_swap_is_negated(self):
        pid = "0x" + "cd" * 32
        l = {"a": C.V4_POOLMANAGER, "t": [C.TOPIC["v4_swap"], pid, topic_addr(ALICE)],
             "d": "0x" + w(-7 * 10 ** 18, True) + w(40 * 10 ** 6, True) + w(1 << 96) + w(10 ** 12) + w(3, True) + w(500), "li": 1}
        kind, r = decode(self.raw(l))
        self.assertEqual(kind, "v4_swap")
        # the swapper paid 7 token0 and got 40 token1, so the pool received token0 and paid token1
        self.assertEqual((r["a0"], r["a1"], r["fee"], r["pool"]), (7 * 10 ** 18, -40 * 10 ** 6, 500, pid))

    def test_v2_swap_is_in_minus_out(self):
        l = {"a": POOL, "t": [C.TOPIC["v2_swap"], topic_addr(ALICE), topic_addr(BOB)], "d": "0x" + w(100) + w(0) + w(0) + w(250), "li": 2}
        kind, r = decode(self.raw(l))
        self.assertEqual((kind, r["a0"], r["a1"]), ("v2_swap", 100, -250))

    def test_negative_ticks_in_topics(self):
        l = {"a": POOL, "t": [C.TOPIC["v3_mint"], topic_addr(ALICE), "0x" + w(-887220, True), "0x" + w(887220)],
             "d": "0x" + w(int(ALICE, 16)) + w(123) + w(10) + w(20), "li": 3}
        kind, r = decode(self.raw(l))
        self.assertEqual((kind, r["tl"], r["tu"], r["liq"], r["a0"], r["a1"]), ("v3_mint", -887220, 887220, 123, 10, 20))

    def test_unknown_topic(self):
        self.assertEqual(decode(self.raw({"a": POOL, "t": ["0x" + "00" * 32], "d": "0x", "li": 0})), (None, None))


class FactoryRule(unittest.TestCase):
    """Other DEXs on Avalanche run the Uniswap v3 pool code and emit the same Swap topic. Their pools must not count."""

    def ctx(self):
        return ingest.Context({POOL: {"t0": C.WAVAX, "t1": USDC, "fee": 500, "sp": 10}}, {}, {}, {100: 1_800_000_000})

    def test_pharaoh_swaps_are_ignored(self):
        cx = self.ctx()
        ingest.process(receipt([v3_swap_log(PHARAOH_V3_POOL, 10 ** 18, -5 * 10 ** 6, li=1), v3_swap_log(PHARAOH_CL_POOL, 10 ** 6, -10 ** 6, li=2),
                                v3_swap_log(POOL, 2 * 10 ** 18, -11 * 10 ** 6, li=3)]), cx)
        self.assertEqual(len(cx.swaps), 1)
        self.assertEqual(cx.swaps[0]["pool"], POOL)
        self.assertEqual(cx.stats["foreign_logs"], 2)

    def test_pool_created_by_another_factory_is_not_registered(self):
        cx = self.ctx()
        other_factory = "0xae6e5c62328ade73ceefd42228528b70c8157d0d"
        created = {"a": other_factory, "t": [C.TOPIC["v3_created"], topic_addr(C.WAVAX), topic_addr(USDC), "0x" + w(500)],
                   "d": "0x" + w(10, True) + w(int(PHARAOH_V3_POOL, 16)), "li": 1}
        ingest.process(receipt([created, v3_swap_log(PHARAOH_V3_POOL, 1, -1, li=2)]), cx)
        self.assertEqual((cx.new_v3, cx.swaps), ({}, []))

    def test_pool_created_by_the_uniswap_factory_is_registered(self):
        cx = self.ctx()
        new = "0x" + "7e" * 20
        created = {"a": C.V3_FACTORY, "t": [C.TOPIC["v3_created"], topic_addr(C.WAVAX), topic_addr(USDC), "0x" + w(3000)],
                   "d": "0x" + w(60, True) + w(int(new, 16)), "li": 1}
        ingest.process(receipt([created, v3_swap_log(new, 5, -4, li=2)]), cx)
        self.assertIn(new, cx.new_v3)
        self.assertEqual((len(cx.swaps), cx.swaps[0]["fee"]), (1, 3000))

    def test_pharaoh_pools_are_not_in_the_committed_registry(self):
        reg = store.jload(os.path.join(ROOT, "state", "v3_pools.json"))
        if not reg:
            self.skipTest("registry not built yet")
        self.assertNotIn(PHARAOH_V3_POOL, reg)
        self.assertNotIn(PHARAOH_CL_POOL, reg)
        self.assertIn(POOL, reg)

    def test_failed_transactions_are_dropped(self):
        cx = self.ctx()
        ingest.process(receipt([v3_swap_log(POOL, 1, -1)], status=0), cx)
        self.assertEqual((cx.swaps, cx.stats["failed_tx"]), ([], 1))

    def test_trader_is_the_transaction_sender(self):
        cx = self.ctx()
        ingest.process(receipt([v3_swap_log(POOL, 1, -1)]), cx)
        self.assertEqual((cx.swaps[0]["trader"], cx.swaps[0]["txto"], cx.swaps[0]["sender"]), (ALICE, BOB, ALICE))


class V4Liquidity(unittest.TestCase):
    def test_amounts_use_the_price_at_that_log(self):
        pid = "0x" + "cd" * 32
        cx = ingest.Context({}, {pid: {}}, {}, {100: 1_800_000_000}, v4_sqrtp={pid: amm.sqrt_ratio_at_tick(0)})
        mod = lambda li: {"a": C.V4_POOLMANAGER, "t": [C.TOPIC["v4_modify"], pid, topic_addr(C.V4_POSM)],  # noqa: E731
                          "d": "0x" + w(-600, True) + w(600, True) + w(10 ** 18, True) + w(77), "li": li}
        swap = {"a": C.V4_POOLMANAGER, "t": [C.TOPIC["v4_swap"], pid, topic_addr(ALICE)],
                "d": "0x" + w(-1, True) + w(1, True) + w(amm.sqrt_ratio_at_tick(700)) + w(1) + w(700, True) + w(500), "li": 2}
        ingest.process(receipt([mod(1), swap, mod(3)]), cx)
        first, second = cx.liq
        self.assertEqual((first["kind"], first["token_id"], first["owner"]), ("add", 77, C.V4_POSM))
        self.assertTrue(first["a0"] > 0 and first["a1"] > 0)          # in range before the swap
        self.assertEqual(second["a0"], 0)                             # price above the range after the swap: token1 only
        self.assertGreater(second["a1"], first["a1"])


class Amm(unittest.TestCase):
    def test_tick_math_matches_the_contract_constants(self):
        self.assertEqual(amm.sqrt_ratio_at_tick(0), 1 << 96)
        self.assertEqual(amm.sqrt_ratio_at_tick(amm.MIN_TICK), 4295128739)
        self.assertEqual(amm.sqrt_ratio_at_tick(amm.MAX_TICK), 1461446703485210103287273052203988822378723970342)
        for t in (-200000, -1, 1, 12345, 500000):
            self.assertAlmostEqual(amm.sqrt_ratio_at_tick(t) / 2 ** 96, 1.0001 ** (t / 2), delta=1.0001 ** (t / 2) * 1e-9)

    def test_amounts_for_liquidity(self):
        L = 10 ** 18
        below = amm.amounts_for_liquidity(amm.sqrt_ratio_at_tick(-100), 0, 100, L)
        above = amm.amounts_for_liquidity(amm.sqrt_ratio_at_tick(200), 0, 100, L)
        inside = amm.amounts_for_liquidity(amm.sqrt_ratio_at_tick(50), 0, 100, L)
        self.assertTrue(below[0] > 0 and below[1] == 0)
        self.assertTrue(above[0] == 0 and above[1] > 0)
        self.assertTrue(0 < inside[0] < below[0] and 0 < inside[1] < above[1])
        self.assertEqual(amm.amounts_for_liquidity(1 << 96, -10, 10, 0), (0, 0))

    def test_price_from_sqrt_uses_decimals(self):
        self.assertAlmostEqual(amm.price_from_sqrt(1 << 96, 18, 6), 1e12)


class Store(unittest.TestCase):
    def row(self, block, li, a0=1, ts=1_793_500_000):
        return {"block": block, "ts": ts, "tx": f"0x{block:064x}", "li": li, "ver": 3, "pool": POOL, "a0": a0, "a1": -a0, "sqrtp": 2 ** 100, "tick": -5,
                "liq": 10 ** 30, "fee": 500, "sender": ALICE, "recipient": BOB, "trader": ALICE, "txto": BOB, "usd": None}

    def test_round_trip_keeps_big_integers(self):
        with tempfile.TemporaryDirectory() as d:
            store.merge(d, "swaps", [self.row(10, 1, a0=-(2 ** 200))])
            m = store.months_present(d, "swaps")[0]
            r = store.read_month(d, "swaps", m)[0]
            self.assertEqual((r["a0"], r["a1"], r["sqrtp"], r["liq"], r["usd"]), (-(2 ** 200), 2 ** 200, 2 ** 100, 10 ** 30, None))

    def test_merging_the_same_rows_twice_adds_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            rows = [self.row(10, 1), self.row(10, 4), self.row(12, 0)]
            store.merge(d, "swaps", rows)
            m = store.months_present(d, "swaps")[0]
            with open(store.path(d, "swaps", m), "rb") as f:
                before = f.read()
            out = store.merge(d, "swaps", rows + [self.row(11, 2)])
            self.assertEqual(out[m], (3, 4))
            again = store.merge(d, "swaps", rows)
            self.assertEqual(again[m], (4, 4))
            got = [(r["block"], r["li"]) for r in store.read_month(d, "swaps", m)]
            self.assertEqual(got, [(10, 1), (10, 4), (11, 2), (12, 0)])
            store.merge(d, "swaps", [])
            self.assertNotEqual(before, b"")

    def test_same_log_in_two_transactions_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            store.merge(d, "swaps", [self.row(10, 1)])
            clash = dict(self.row(10, 1), tx="0x" + "ff" * 32)
            with self.assertRaises(ValueError):
                store.merge(d, "swaps", [clash])
            self.assertEqual(len(store.read_month(d, "swaps", store.months_present(d, "swaps")[0])), 1)

    def test_writer_refuses_duplicates_and_disorder(self):
        with tempfile.TemporaryDirectory() as d:
            wtr = store.MonthWriter(d, "swaps", "2026-11")
            wtr.write(self.row(10, 1))
            with self.assertRaises(ValueError):
                wtr.write(self.row(10, 1))
            with self.assertRaises(ValueError):
                wtr.write(self.row(9, 7))
            wtr.abort()
            self.assertEqual(store.months_present(d, "swaps"), [])


class Rules(unittest.TestCase):
    def test_categories_go_by_address(self):
        usdt = next(a for a, (lab, k) in C.TRUSTED.items() if k == "stable" and a != USDC)
        btc = next(a for a, (lab, k) in C.TRUSTED.items() if k == "btc")
        fake_usdc = "0x" + "99" * 20   # a token that merely calls itself USDC
        self.assertEqual(db.category(USDC, usdt), "stable")
        self.assertEqual(db.category(C.WAVAX, USDC), "avax")
        self.assertEqual(db.category(btc, C.WAVAX), "btceth")
        self.assertEqual(db.category(fake_usdc, usdt), "longtail")
        self.assertEqual(db.category(C.NATIVE, USDC), "avax" if C.NATIVE in C.TRUSTED else "longtail")

    def test_reference_side(self):
        self.assertEqual(db.ref_side(C.WAVAX, USDC), 1)
        self.assertEqual(db.ref_side(USDC, C.WAVAX), 0)
        self.assertEqual(db.ref_side("0x" + "99" * 20, C.WAVAX), 1)
        self.assertIsNone(db.ref_side("0x" + "99" * 20, "0x" + "98" * 20))

    def test_dynamic_fee_label(self):
        self.assertEqual(db.fee_label(4, C.V4_DYNAMIC_FEE_FLAG), "dynamic")
        self.assertEqual(db.fee_label(3, 500), "0.05%")
        self.assertEqual(db.fee_label(3, 100), "0.01%")


class LpOwner(unittest.TestCase):
    def liq(self, block, li, tid, ver=3):
        return {"block": block, "li": li, "ver": ver, "token_id": tid, "owner": C.V3_NFPM, "trader": ALICE}

    def test_nft_holder_at_that_log(self):
        carol = "0x" + "c3" * 20
        nft = [{"block": 10, "li": 9, "ver": 3, "token_id": 7, "frm": C.NATIVE, "to": BOB},      # v3: minted after the pool event
               {"block": 20, "li": 1, "ver": 3, "token_id": 7, "frm": BOB, "to": carol}]
        rows = [self.liq(10, 5, 7), self.liq(15, 0, 7), self.liq(25, 0, 7), self.liq(30, 0, 99), self.liq(31, 0, 55), dict(self.liq(32, 0, None), owner=carol)]
        src = ingest.resolve_lp(rows, nft, {"3:99": carol})
        self.assertEqual([r["lp"] for r in rows], [BOB, BOB, carol, carol, ALICE, carol])
        self.assertEqual(src, {"nft_transfer": 3, "owner_now": 1, "tx_sender": 1, "direct": 1})


class Completeness(unittest.TestCase):
    def test_missing_mint_ids(self):
        from uni import sync
        mint = lambda ver, tid, block: {"ver": ver, "token_id": tid, "frm": C.NATIVE, "to": BOB, "block": block}  # noqa: E731
        nft = [mint(4, 1, 10), mint(4, 2, 11), mint(4, 4, 30), mint(3, 500, 5), mint(3, 501, 6), mint(3, 504, 9),
               {"ver": 3, "token_id": 502, "frm": BOB, "to": ALICE, "block": 8}]          # a transfer is not a mint
        self.assertEqual(sync.missing_mints(nft), [(3, 502, 6, 9), (3, 503, 6, 9), (4, 3, 11, 30)])
        self.assertEqual(sync.missing_mints([mint(4, 2, 11)]), [(4, 1, None, 11)])        # v4 ids start at 1
        self.assertEqual(sync.missing_mints([mint(3, 7, 1), mint(3, 8, 2)]), [])

    def test_swap_chain_formula(self):
        vc = load("verify_continuity")
        q96 = 1 << 96
        liq = 10 ** 18
        a, b = amm.sqrt_ratio_at_tick(100), amm.sqrt_ratio_at_tick(90)
        # price down: the pool pays token1, liquidity * (sqrt price change) / 2^96, rounded down
        side, out, slack = vc.expected_out(a, b, liq)
        self.assertEqual((side, out), (1, liq * (a - b) // q96))
        # price up: the pool pays token0, liquidity * 2^96 * (change) / (product of the two prices)
        side, out, slack = vc.expected_out(b, a, liq)
        self.assertEqual(side, 0)
        self.assertAlmostEqual(out / (liq * q96 * (a - b) / (a * b)), 1.0, places=12)
        self.assertEqual(vc.expected_out(a, a, liq)[:2], (None, 0))
        # two steps at the same liquidity pay the same as one step over both: a swap missing in between shows
        mid = amm.sqrt_ratio_at_tick(95)
        whole = vc.expected_out(a, b, liq)[1]
        self.assertLessEqual(abs(whole - vc.expected_out(a, mid, liq)[1] - vc.expected_out(mid, b, liq)[1]), 1)
        self.assertGreater(whole - vc.expected_out(mid, b, liq)[1], 10 ** 12)

    def test_v4_tick_replay(self):
        from uni import v4check
        pool = "0x" + "ab" * 32

        def row(block, li, tl, tu, dliq, tid=None):
            r = {c: None for c in store.COLS["liquidity"]}
            r.update(block=block, ts=1_760_000_000 + block, tx="0x" + f"{block:064x}", li=li, ver=4, pool=pool, kind="add" if dliq > 0 else "remove",
                     owner=C.V4_POSM if tid else BOB, tl=tl, tu=tu, dliq=dliq, token_id=tid)
            return r

        with tempfile.TemporaryDirectory() as d:
            store.merge(d, "liquidity", [row(10, 0, -60, 60, 500, 7), row(11, 0, 0, 60, 200), row(12, 0, -60, 60, -100, 7), row(12, 3, -60, 60, -400, 7)])
            ticks, positions = v4check.replay(d)
        # gross: liquidity that references the tick; net: what crossing the tick upwards adds to the pool
        self.assertEqual({t: v[:2] for t, v in ticks[pool].items()}, {-60: [0, 0], 0: [200, 200], 60: [200, -200]})
        self.assertEqual(ticks[pool][-60][2], 12)
        self.assertEqual(positions, {(pool, -60, 60, 7): [(10, 500), (12, 0)]})

class Report(unittest.TestCase):
    def test_tolerance_and_severity(self):
        rep = validate.Report()
        self.assertTrue(rep.compare("x", "inside", 103.0, 100.0, 5, "ref"))
        self.assertFalse(rep.compare("x", "outside hard", 110.0, 100.0, 5, "ref"))
        self.assertFalse(rep.compare("x", "outside soft", 110.0, 100.0, 5, "ref", hard=False))
        self.assertFalse(rep.compare("x", "missing hard", None, 100.0, 5, "ref"))
        self.assertEqual([c["name"] for c in rep.failed], ["outside hard", "missing hard"])
        self.assertEqual([c["name"] for c in rep.warnings], ["outside soft"])
        self.assertEqual(rep.summary(), {"checks": 4, "passed": 1, "failed_hard": 2, "warnings": 1})


class RefreshGate(unittest.TestCase):
    NOW = 1798520000

    def setUp(self):
        self.g = load("should_refresh")

    def run_at(self, hours_ago, **kw):
        import time
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.NOW - hours_ago * 3600))
        return dict({"id": 1, "status": "completed", "conclusion": "success", "updated_at": at}, **kw)

    def ask(self, age_h, runs=(), event="schedule"):
        last = None if age_h is None else self.NOW - age_h * 3600
        return self.g.decide(event, self.NOW, last, list(runs), own_id=99)[0]

    def test_age_decides(self):
        self.assertFalse(self.ask(4.9))
        self.assertTrue(self.ask(5.0))
        self.assertTrue(self.ask(None))

    def test_by_hand_always_runs(self):
        self.assertTrue(self.ask(0.1, [self.run_at(0, status="in_progress")], event="workflow_dispatch"))

    def test_timer_follows_the_same_rules_as_the_schedule(self):
        self.assertFalse(self.ask(4.9, event="timer"))
        self.assertTrue(self.ask(5.5, event="timer"))
        self.assertFalse(self.ask(9, [self.run_at(0, status="in_progress", conclusion=None)], event="timer"))

    def test_active_run_blocks_but_not_itself(self):
        self.assertFalse(self.ask(9, [self.run_at(0, status="in_progress", conclusion=None)]))
        self.assertTrue(self.ask(9, [self.run_at(0, id=99, status="in_progress", conclusion=None)]))

    def test_wait_after_failure(self):
        self.assertFalse(self.ask(9, [self.run_at(1, conclusion="failure")]))
        self.assertTrue(self.ask(9, [self.run_at(3.5, conclusion="failure")]))


if __name__ == "__main__":
    unittest.main()
