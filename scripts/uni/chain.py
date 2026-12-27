"""On-chain state reads (eth_call in batches): token metadata, pool balances and prices, fee settings, NFT owners."""
import re

from . import config as C
from . import net

# printable ASCII without the characters that carry meaning in HTML, attributes or CSV formulas
_PRINTABLE = re.compile(r"[^\x20-\x7e]|[<>&\"'`\\]")


def safe_text(s, n=16):
    """The same filter for text that was stored before it was tightened."""
    return _PRINTABLE.sub("", s or "").strip().lstrip("=+-@ ")[:n] or "?"


def _w(res, i):
    return res[2 + 64 * i: 66 + 64 * i]


def _u(res, i=0):
    return int(_w(res, i), 16)


def _s(res, i=0):
    v = _u(res, i)
    return v - (1 << 256) if v >> 255 else v


def _addr(x):
    return x[2:].rjust(64, "0")


def _call(to, data, block):
    return ("eth_call", [{"to": to, "data": data}, hex(block) if isinstance(block, int) else block])


def latest_groups(groups, workers=3):
    """Run groups of eth_calls against the latest block and say which block each group was read at.

    The public RPC answers "latest" from its flat state and is fast; reads pinned to an older block are
    10 to 100 times slower. Each HTTP batch starts and ends with eth_blockNumber: if the two differ, a
    block arrived in between and the batch is read again, so all calls of one group see one block.
    groups: [[(to, data), ...], ...]  ->  [(block, [result or None, ...]), ...]
    """
    from concurrent.futures import ThreadPoolExecutor
    batches, cur, size = [], [], 0
    for gi, g in enumerate(groups):
        if len(g) > 38:
            raise ValueError("group too large for one batch")
        if size + len(g) > 38:
            batches.append(cur)
            cur, size = [], 0
        cur.append(gi)
        size += len(g)
    if cur:
        batches.append(cur)
    out = [None] * len(groups)

    def work(b):
        calls = [("eth_blockNumber", [])]
        for gi in b:
            calls += [("eth_call", [{"to": to, "data": data}, "latest"]) for to, data in groups[gi]]
        calls.append(("eth_blockNumber", []))
        # Blocks come about once a second. A busy node can take longer than that for a full batch, so after a
        # few misses the batch is halved (a smaller one fits between two blocks); a single group keeps trying.
        for _ in range(5 if len(b) > 1 else 40):
            res = net.rpc_batch(calls, size=40)
            if res[0] and res[0] == res[-1]:
                break
        else:
            if len(b) > 1:
                work(b[:len(b) // 2])
                work(b[len(b) // 2:])
                return
            raise net.FetchError("latest_groups: the head moved during 40 attempts in a row")
        blk, k = int(res[0], 16), 1
        for gi in b:
            n = len(groups[gi])
            out[gi] = (blk, res[k:k + n])
            k += n

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, batches))
    return out


def clean_symbol(raw):
    """Token symbols are untrusted text. Keep printable ASCII only, at most 16 characters."""
    if not raw or raw == "0x":
        return "?"
    h = raw[2:]
    try:
        if len(h) >= 192 and int(h[:64], 16) == 32:
            n = int(h[64:128], 16)
            b = bytes.fromhex(h[128:128 + 2 * min(n, 64)])
        else:
            b = bytes.fromhex(h[:64]).rstrip(b"\x00")
        s = _PRINTABLE.sub("", b.decode("utf-8", "replace")).strip().lstrip("=+-@ ")
    except (ValueError, UnicodeError):
        s = ""
    return s[:16] or "?"


def token_meta(addrs, block="latest"):
    """{address: {"sym": str, "dec": int or None}}. The native token (zero address) is AVAX with 18 decimals."""
    out = {}
    addrs = [a for a in addrs if a != C.NATIVE]
    calls = []
    for a in addrs:
        calls += [_call(a, C.SEL["symbol"], block), _call(a, C.SEL["decimals"], block)]
    res = net.rpc_batch(calls)
    for i, a in enumerate(addrs):
        sym, dec = res[2 * i], res[2 * i + 1]
        d = None
        if dec and len(dec) >= 66:
            d = int(dec[2:66], 16)
            if d > 36:
                d = None
        out[a] = {"sym": clean_symbol(sym), "dec": d}
    out[C.NATIVE] = {"sym": "AVAX", "dec": 18}
    for a, (label, _) in C.TRUSTED.items():
        if a in out:
            out[a]["label"] = label
    return out


def v3_state(pools, block):
    """pools: {addr: {"t0","t1"}} -> {addr: {"b0","b1","sqrtp","tick","fee_protocol","liq"}} at `block`."""
    addrs = list(pools)
    calls = []
    for a in addrs:
        p = pools[a]
        calls += [_call(p["t0"], C.SEL["balanceOf"] + _addr(a), block), _call(p["t1"], C.SEL["balanceOf"] + _addr(a), block),
                  _call(a, C.SEL["slot0"], block), _call(a, C.SEL["liquidity"], block)]
    res = net.rpc_batch(calls)
    out = {}
    for i, a in enumerate(addrs):
        b0, b1, s0, lq = res[4 * i: 4 * i + 4]
        ok = s0 and len(s0) >= 2 + 64 * 7
        out[a] = {"b0": _u(b0) if b0 and len(b0) >= 66 else None, "b1": _u(b1) if b1 and len(b1) >= 66 else None,
                  "sqrtp": _u(s0, 0) if ok else None, "tick": _s(s0, 1) if ok else None,
                  "fee_protocol": _u(s0, 5) if ok else None, "liq": _u(lq) if lq and len(lq) >= 66 else None}
    return out


def v3_state_latest(pools):
    """Like v3_state, at the latest block, with the block each pool was read at ("blk")."""
    addrs = list(pools)
    groups = [[(pools[a]["t0"], C.SEL["balanceOf"] + _addr(a)), (pools[a]["t1"], C.SEL["balanceOf"] + _addr(a)),
               (a, C.SEL["slot0"]), (a, C.SEL["liquidity"])] for a in addrs]
    out = {}
    for a, (blk, (b0, b1, s0, lq)) in zip(addrs, latest_groups(groups)):
        ok = s0 and len(s0) >= 2 + 64 * 7
        out[a] = {"blk": blk, "b0": _u(b0) if b0 and len(b0) >= 66 else None, "b1": _u(b1) if b1 and len(b1) >= 66 else None,
                  "sqrtp": _u(s0, 0) if ok else None, "tick": _s(s0, 1) if ok else None,
                  "fee_protocol": _u(s0, 5) if ok else None, "liq": _u(lq) if lq and len(lq) >= 66 else None}
    return out


def v4_state_latest(ids):
    ids = list(ids)
    groups = [[(C.V4_STATEVIEW, C.SEL["v4_getSlot0"] + i[2:]), (C.V4_STATEVIEW, C.SEL["v4_getLiquidity"] + i[2:])] for i in ids]
    out = {}
    for i, (blk, (s0, lq)) in zip(ids, latest_groups(groups)):
        ok = s0 and len(s0) >= 2 + 64 * 4
        out[i] = {"blk": blk, "sqrtp": _u(s0, 0) if ok else None, "tick": _s(s0, 1) if ok else None, "protocol_fee": _u(s0, 2) if ok else None,
                  "lp_fee": _u(s0, 3) if ok else None, "liq": _u(lq) if lq and len(lq) >= 66 else None}
    return out


def v2_reserves_latest(pairs):
    addrs = list(pairs)
    out = {}
    for a, (blk, (r,)) in zip(addrs, latest_groups([[(a, C.SEL["getReserves"])] for a in addrs])):
        if r and len(r) >= 130 and _u(r, 0) and _u(r, 1):
            out[a] = [_u(r, 0), _u(r, 1), blk]
    return out


def balances(token_holder_pairs, block):
    """[(token, holder)] -> [int or None]. The native token uses eth_getBalance."""
    calls = []
    for t, h in token_holder_pairs:
        if t == C.NATIVE:
            calls.append(("eth_getBalance", [h, hex(block) if isinstance(block, int) else block]))
        else:
            calls.append(_call(t, C.SEL["balanceOf"] + _addr(h), block))
    return [int(r, 16) if r and r != "0x" else None for r in net.rpc_batch(calls)]


def v4_state(ids, block):
    """{pool id: {"sqrtp","tick","protocol_fee","lp_fee","liq"}} from the StateView lens."""
    ids = list(ids)
    calls = []
    for i in ids:
        calls += [_call(C.V4_STATEVIEW, C.SEL["v4_getSlot0"] + i[2:], block), _call(C.V4_STATEVIEW, C.SEL["v4_getLiquidity"] + i[2:], block)]
    res = net.rpc_batch(calls)
    out = {}
    for k, i in enumerate(ids):
        s0, lq = res[2 * k], res[2 * k + 1]
        ok = s0 and len(s0) >= 2 + 64 * 4
        out[i] = {"sqrtp": _u(s0, 0) if ok else None, "tick": _s(s0, 1) if ok else None, "protocol_fee": _u(s0, 2) if ok else None,
                  "lp_fee": _u(s0, 3) if ok else None, "liq": _u(lq) if lq and len(lq) >= 66 else None}
    return out


def v2_reserves(pairs, block):
    addrs = list(pairs)
    res = net.rpc_batch([_call(a, C.SEL["getReserves"], block) for a in addrs])
    return {a: ((_u(r, 0), _u(r, 1)) if r and len(r) >= 130 else None) for a, r in zip(addrs, res)}


def owners_of(ver, token_ids, block="latest"):
    """Current NFT holders. A burned or unknown token id gives None."""
    c = C.V3_NFPM if ver == 3 else C.V4_POSM
    ids = list(token_ids)
    res = net.rpc_batch([_call(c, C.SEL["ownerOf"] + hex(t)[2:].rjust(64, "0"), block) for t in ids])
    return {t: ("0x" + r[-40:] if r and len(r) >= 66 else None) for t, r in zip(ids, res)}


def fee_settings(block):
    """Protocol-fee switches read from the chain (nothing is assumed from other networks)."""
    r = net.rpc_batch([_call(C.V2_FACTORY, C.SEL["feeTo"], block), _call(C.V3_FACTORY, C.SEL["owner"], block),
                       _call(C.V4_POOLMANAGER, C.SEL["protocolFeeController"], block), _call(C.V4_POOLMANAGER, C.SEL["owner"], block)])
    a = lambda x: "0x" + x[-40:] if x and len(x) >= 66 else None  # noqa: E731
    return {"v2_fee_to": a(r[0]), "v3_factory_owner": a(r[1]), "v4_protocol_fee_controller": a(r[2]), "v4_owner": a(r[3]), "block": block}


def ticks_window(pool, tick, spacing, words=3):
    """Initialised ticks of a v3 pool around the current tick, via TickLens. Returns [(tick, liquidityNet)]."""
    comp = tick // spacing
    word = comp >> 8
    calls = []
    for wi in range(word - words, word + words + 1):
        calls.append(_call(C.V3_TICKLENS, C.SEL["getPopulatedTicksInWord"] + _addr(pool) + hex(wi & ((1 << 256) - 1))[2:].rjust(64, "0"), "latest"))
    out = []
    for r in net.rpc_batch(calls):
        if not r or len(r) < 130:
            continue
        n = _u(r, 1)
        for k in range(n):
            base = 2 + 3 * k
            out.append((_s(r, base), _s(r, base + 1)))
    return sorted(out)
