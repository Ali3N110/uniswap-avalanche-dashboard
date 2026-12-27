"""Render the social card (assets/og.png, 1200x630) from scripts/og.html and the current data files, with
headless Chrome or Edge. Run it by hand when the card should be refreshed; the figures on it are dated.

Usage: python scripts/make_og.py
"""
import functools
import http.server
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_render import ROOT, Quiet, browser  # noqa: E402


def main():
    exe = browser()
    if not exe:
        print("no Chrome or Edge found; set CHROME_PATH")
        return 1
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = os.path.join(ROOT, "assets", "og.png")
    try:
        subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", "--window-size=1200,630",
                        "--force-device-scale-factor=1", "--virtual-time-budget=8000", f"--screenshot={out}",
                        f"http://127.0.0.1:{srv.server_address[1]}/scripts/og.html"], capture_output=True, timeout=120)
    finally:
        srv.shutdown()
    ok = os.path.exists(out) and os.path.getsize(out) > 5000
    print("written" if ok else "no image written", out)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
