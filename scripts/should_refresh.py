"""Decides whether a tick of the Refresh workflow (hourly schedule or refresh timer) starts a full refresh.

GitHub starts scheduled runs late and drops some of them, so four slots a day left gaps of up to 15 hours.
Each refresh therefore arms a timer for the next one (refresh-timer.yml), with an hourly schedule as the backup,
and a tick does the full work only when the published data is old enough. A run started by hand always refreshes.

Writes run=true or run=false to $GITHUB_OUTPUT. If the age of the data cannot be read, it refreshes.
"""
import calendar
import json
import os
import time
import urllib.request

SITE = os.environ.get("SITE_URL", "https://ali3n110.github.io/uniswap-avalanche-dashboard/")
MIN_AGE_H = 5.0       # generated_at is set about half an hour into a run, so runs start about 6 hours apart
TICKS = ("schedule", "timer")
FAILED_WAIT_H = 3.0   # after a failed run, wait this long before the next try


def ts(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def decide(event, now, last_success, runs, own_id=None):
    """runs: runs of this workflow as the GitHub API lists them. Returns (run?, reason)."""
    if event not in TICKS:
        return True, "started by hand"
    others = [r for r in runs if str(r.get("id")) != str(own_id)]
    # another tick that is only deciding also counts as active for a few seconds; the next tick makes up for it
    if any(r.get("status") != "completed" for r in others):
        return False, "another run is active"
    failed = [ts(r["updated_at"]) for r in others if r.get("conclusion") in ("failure", "timed_out")]
    if failed and (now - max(failed)) / 3600 < FAILED_WAIT_H:
        return False, "the last run failed less than %g hours ago" % FAILED_WAIT_H
    if last_success is None:
        return True, "the age of the published data is unknown"
    age = (now - last_success) / 3600
    return age >= MIN_AGE_H, "published data is %.1f hours old (refresh from %g)" % (age, MIN_AGE_H)


def get(url, headers=None):
    req = urllib.request.Request(url, headers=dict({"User-Agent": "refresh-gate"}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    event = os.environ.get("TRIGGER") or os.environ.get("GITHUB_EVENT_NAME", "schedule")
    now, last, runs = time.time(), None, []
    if event in TICKS:
        try:
            last = ts(get(SITE + "data/health.json?t=%d" % now)["last_success"])
        except Exception as e:  # noqa: BLE001
            print("published health.json not readable:", e)
        try:
            runs = get("https://api.github.com/repos/%s/actions/workflows/refresh.yml/runs?per_page=30"
                       % os.environ["GITHUB_REPOSITORY"],
                       {"Authorization": "Bearer " + os.environ["GH_TOKEN"]})["workflow_runs"]
        except Exception as e:  # noqa: BLE001
            print("run list not readable:", e)
    run, why = decide(event, now, last, runs, os.environ.get("GITHUB_RUN_ID"))
    print("refresh" if run else "skip", "|", why)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("run=%s\n" % ("true" if run else "false"))


if __name__ == "__main__":
    main()
