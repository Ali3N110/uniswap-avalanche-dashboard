"""Check on chain that the configured addresses are the Uniswap deployment they are meant to be.

Every contract must have code, and the periphery contracts must point at the configured core contracts:
the v3 position manager, SwapRouter02 and QuoterV2 at the v3 factory, the v2 router at the v2 factory, the
v4 position manager and StateView at the PoolManager. A sample of registry pools must name the Uniswap v3
factory as their own factory.

Usage: python scripts/check_contracts.py     writes state/check_contracts.json
"""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uni import config as C  # noqa: E402
from uni import net  # noqa: E402
from uni.keccak import selector  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def addr(word):
    return "0x" + word[-40:].lower() if word and len(word) >= 66 else None


def main():
    checks = []

    def add(name, ok, detail):
        checks.append({"group": "contracts", "name": name, "ok": bool(ok), "hard": True, "detail": detail})

    code = {
        "v2 factory": C.V2_FACTORY, "v2 router": C.V2_ROUTER02, "v3 factory": C.V3_FACTORY, "v3 position manager": C.V3_NFPM,
        "v3 SwapRouter02": C.V3_SWAPROUTER02, "v3 TickLens": C.V3_TICKLENS, "v3 QuoterV2": C.V3_QUOTERV2,
        "v4 PoolManager": C.V4_POOLMANAGER, "v4 position manager": C.V4_POSM, "v4 StateView": C.V4_STATEVIEW,
    }
    code.update({name: a for a, name in C.UNIVERSAL_ROUTERS.items()})
    res = net.rpc_batch([("eth_getCode", [a, "latest"]) for a in code.values()])
    empty = [n for n, r in zip(code, res) if not r or len(r) <= 2]
    add("every configured contract has code", not empty, f"{len(code)} contracts checked" if not empty else f"no code at: {empty}")

    links = [
        ("v3 position manager", C.V3_NFPM, "factory()", C.V3_FACTORY), ("v3 SwapRouter02", C.V3_SWAPROUTER02, "factory()", C.V3_FACTORY),
        ("v3 QuoterV2", C.V3_QUOTERV2, "factory()", C.V3_FACTORY), ("v2 router", C.V2_ROUTER02, "factory()", C.V2_FACTORY),
        ("v4 position manager", C.V4_POSM, "poolManager()", C.V4_POOLMANAGER), ("v4 StateView", C.V4_STATEVIEW, "poolManager()", C.V4_POOLMANAGER),
        ("v3 position manager", C.V3_NFPM, "WETH9()", C.WAVAX), ("v2 router", C.V2_ROUTER02, "WETH()", C.WAVAX),
    ]
    res = net.rpc_batch([("eth_call", [{"to": a, "data": selector(fn)}, "latest"]) for _, a, fn, _ in links])
    for (name, a, fn, want), r in zip(links, res):
        add(f"{name}.{fn} is the configured address", addr(r) == want, f"{a} returns {addr(r)}, expected {want}")

    # the factory rule: a pool of the Uniswap v3 factory says so itself, and the registry holds only such pools
    reg = json.load(open(os.path.join(ROOT, "state", "v3_pools.json"), encoding="utf-8"))
    sample = sorted(reg)[:: max(1, len(reg) // 40)][:40]
    res = net.rpc_batch([("eth_call", [{"to": p, "data": selector("factory()")}, "latest"]) for p in sample])
    bad = [p for p, r in zip(sample, res) if addr(r) != C.V3_FACTORY]
    add("sampled registry pools report the Uniswap v3 factory", not bad, f"{len(sample)} pools asked for factory()" if not bad else f"other factory: {bad[:5]}")

    out = {"as_of": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "checks": checks}
    with open(os.path.join(ROOT, "state", "check_contracts.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=1)
    for c in checks:
        print("PASS" if c["ok"] else "FAIL", "|", c["name"], "|", c["detail"])
    return 0 if all(c["ok"] for c in checks) else 2


if __name__ == "__main__":
    sys.exit(main())
