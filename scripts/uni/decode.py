"""Event log decoders. Input: one log as Routescan or the RPC returns it. Output: a flat row.

Sign convention for every version: amount0 and amount1 are the POOL's balance change.
Positive = the pool received the token, negative = the pool paid it out.
v3 and v2 already report it that way (v2 as in minus out). v4 reports the swapper's delta, so it is negated.
"""
from .config import TOPIC

M256 = 1 << 256


def _words(data):
    h = data[2:] if data.startswith("0x") else data
    return [h[i:i + 64] for i in range(0, len(h), 64)]


def u(w):
    return int(w, 16)


def s(w, bits=256):
    """Signed integer from a 32-byte word holding a sign-extended intN."""
    v = int(w, 16)
    return v - M256 if v >> 255 else v


def addr(w):
    return "0x" + w[-40:].lower()


def _n(x):
    if isinstance(x, str):
        return 0 if x in ("0x", "") else int(x, 16)  # Etherscan-style APIs write zero as "0x"
    return int(x)


def base(l):
    return {"block": _n(l["blockNumber"]), "ts": _n(l["timeStamp"]) if l.get("timeStamp") is not None else None,
            "tx": l["transactionHash"].lower(), "li": _n(l["logIndex"]), "addr": l["address"].lower()}


def decode(l):
    """Returns (kind, row) or (None, None) for topics this project does not use."""
    t = l["topics"]
    t0 = t[0]
    w = _words(l["data"])
    b = base(l)
    if t0 == TOPIC["v3_swap"] and len(t) == 3 and len(w) == 5:
        b.update(sender=addr(t[1]), recipient=addr(t[2]), a0=s(w[0]), a1=s(w[1]), sqrtp=u(w[2]), liq=u(w[3]), tick=s(w[4]))
        return "v3_swap", b
    if t0 == TOPIC["v3_mint"] and len(t) == 4 and len(w) == 4:
        b.update(owner=addr(t[1]), tl=s(t[2][2:]), tu=s(t[3][2:]), sender=addr(w[0]), liq=u(w[1]), a0=u(w[2]), a1=u(w[3]))
        return "v3_mint", b
    if t0 == TOPIC["v3_burn"] and len(t) == 4 and len(w) == 3:
        b.update(owner=addr(t[1]), tl=s(t[2][2:]), tu=s(t[3][2:]), liq=u(w[0]), a0=u(w[1]), a1=u(w[2]))
        return "v3_burn", b
    if t0 == TOPIC["v3_collect"] and len(t) == 4 and len(w) == 3:
        b.update(owner=addr(t[1]), tl=s(t[2][2:]), tu=s(t[3][2:]), recipient=addr(w[0]), a0=u(w[1]), a1=u(w[2]))
        return "v3_collect", b
    if t0 == TOPIC["v3_flash"] and len(t) == 3 and len(w) == 4:
        b.update(sender=addr(t[1]), recipient=addr(t[2]), a0=u(w[0]), a1=u(w[1]), paid0=u(w[2]), paid1=u(w[3]))
        return "v3_flash", b
    if t0 == TOPIC["v3_collect_protocol"] and len(t) == 3 and len(w) == 2:
        b.update(sender=addr(t[1]), recipient=addr(t[2]), a0=u(w[0]), a1=u(w[1]))
        return "v3_collect_protocol", b
    if t0 == TOPIC["v3_set_fee_protocol"] and len(w) == 4:
        b.update(old0=u(w[0]), old1=u(w[1]), new0=u(w[2]), new1=u(w[3]))
        return "v3_set_fee_protocol", b
    if t0 == TOPIC["v3_init"] and len(t) == 1 and len(w) == 2:
        b.update(sqrtp=u(w[0]), tick=s(w[1]))
        return "v3_init", b
    if t0 == TOPIC["v3_created"] and len(t) == 4 and len(w) == 2:
        b.update(token0=addr(t[1]), token1=addr(t[2]), fee=u(t[3][2:]), spacing=s(w[0]), pool=addr(w[1]))
        return "v3_created", b
    if t0 == TOPIC["nfpm_inc"] and len(t) == 2 and len(w) == 3:
        b.update(token_id=u(t[1][2:]), liq=u(w[0]), a0=u(w[1]), a1=u(w[2]))
        return "nfpm_inc", b
    if t0 == TOPIC["nfpm_dec"] and len(t) == 2 and len(w) == 3:
        b.update(token_id=u(t[1][2:]), liq=u(w[0]), a0=u(w[1]), a1=u(w[2]))
        return "nfpm_dec", b
    if t0 == TOPIC["nfpm_collect"] and len(t) == 2 and len(w) == 3:
        b.update(token_id=u(t[1][2:]), recipient=addr(w[0]), a0=u(w[1]), a1=u(w[2]))
        return "nfpm_collect", b
    if t0 == TOPIC["erc721_transfer"] and len(t) == 4:
        b.update(frm=addr(t[1]), to=addr(t[2]), token_id=u(t[3][2:]))
        return "nft_transfer", b
    if t0 == TOPIC["v2_created"] and len(t) == 3 and len(w) == 2:
        b.update(token0=addr(t[1]), token1=addr(t[2]), pool=addr(w[0]), index=u(w[1]))
        return "v2_created", b
    if t0 == TOPIC["v2_swap"] and len(t) == 3 and len(w) == 4:
        b.update(sender=addr(t[1]), recipient=addr(t[2]), a0=u(w[0]) - u(w[2]), a1=u(w[1]) - u(w[3]),
                 in0=u(w[0]), in1=u(w[1]), out0=u(w[2]), out1=u(w[3]))
        return "v2_swap", b
    if t0 == TOPIC["v2_mint"] and len(t) == 2 and len(w) == 2:
        b.update(sender=addr(t[1]), a0=u(w[0]), a1=u(w[1]))
        return "v2_mint", b
    if t0 == TOPIC["v2_burn"] and len(t) == 3 and len(w) == 2:
        b.update(sender=addr(t[1]), recipient=addr(t[2]), a0=u(w[0]), a1=u(w[1]))
        return "v2_burn", b
    if t0 == TOPIC["v2_sync"] and len(w) == 2:
        b.update(r0=u(w[0]), r1=u(w[1]))
        return "v2_sync", b
    if t0 == TOPIC["v4_init"] and len(t) == 4 and len(w) == 5:
        b.update(pool=t[1].lower(), token0=addr(t[2]), token1=addr(t[3]), fee=u(w[0]), spacing=s(w[1]), hooks=addr(w[2]),
                 sqrtp=u(w[3]), tick=s(w[4]))
        return "v4_init", b
    if t0 == TOPIC["v4_swap"] and len(t) == 3 and len(w) == 6:
        b.update(pool=t[1].lower(), sender=addr(t[2]), a0=-s(w[0]), a1=-s(w[1]), sqrtp=u(w[2]), liq=u(w[3]), tick=s(w[4]), fee=u(w[5]))
        return "v4_swap", b
    if t0 == TOPIC["v4_modify"] and len(t) == 3 and len(w) == 4:
        b.update(pool=t[1].lower(), sender=addr(t[2]), tl=s(w[0]), tu=s(w[1]), dliq=s(w[2]), salt="0x" + w[3])
        return "v4_modify", b
    if t0 == TOPIC["v4_donate"] and len(t) == 3 and len(w) == 2:
        b.update(pool=t[1].lower(), sender=addr(t[2]), a0=u(w[0]), a1=u(w[1]))
        return "v4_donate", b
    if t0 == TOPIC["v4_protocol_fee"] and len(t) == 2 and len(w) == 1:
        b.update(pool=t[1].lower(), protocol_fee=u(w[0]))
        return "v4_protocol_fee", b
    return None, None
