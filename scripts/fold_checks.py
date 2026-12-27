"""Fold the results of the separate verification scripts (state/check_*.json) into data/validation.json and
data/health.json. Run after build_data.py and the verify scripts. Exit code 2 when a hard check failed, so
the workflow does not publish that run."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, STATE = os.path.join(ROOT, "data"), os.path.join(ROOT, "state")
EXTRA = {"second_decode": "second decode", "completeness": "completeness", "continuity": "completeness", "v4_ticks": "completeness", "headlines": "headline recompute", "live": "live feed"}


def load(p):
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def dump(p, o):
    with open(p + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        json.dump(o, f, indent=1)
    os.replace(p + ".tmp", p)


def main():
    val, health = load(os.path.join(DATA, "validation.json")), load(os.path.join(DATA, "health.json"))
    checks = [c for c in val["checks"] if c["group"] not in EXTRA.values()]
    for name in EXTRA:
        p = os.path.join(STATE, f"check_{name}.json")
        if os.path.exists(p):
            x = load(p)
            checks += [dict(c, as_of=x.get("as_of")) for c in x.get("checks", [])]
    failed = [c for c in checks if c["hard"] and not c["ok"]]
    warn = [c for c in checks if not c["hard"] and not c["ok"]]
    val["checks"] = checks
    val["summary"] = {"checks": len(checks), "passed": sum(1 for c in checks if c["ok"]), "failed_hard": len(failed), "warnings": len(warn)}
    health.update(summary=val["summary"], failed_checks=[c["name"] for c in failed], warnings=[c["name"] for c in warn])
    if failed:
        health["status"] = "validation_failed"
    dump(os.path.join(DATA, "validation.json"), val)
    dump(os.path.join(DATA, "health.json"), health)
    print("checks:", val["summary"])
    for c in failed:
        print("FAILED:", c["group"], "|", c["name"], "|", c["detail"])
    for c in warn:
        print("note:", c["group"], "|", c["name"], "|", c["detail"])
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
