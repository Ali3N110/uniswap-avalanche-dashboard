"""Headless render check. Serves the repository on a local port, opens index.html?check in headless Chrome
or Edge, where the page mounts every tab and one pool page and draws every chart, and reads the report the
page leaves behind. Fails when a tab throws, a chart cannot be drawn or nothing was drawn.

Usage: python scripts/check_render.py
"""
import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def browser():
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "msedge", "chrome"]
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if os.path.exists(p):
            return p
    return os.environ.get("CHROME_PATH")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main():
    exe = browser()
    if not exe:
        print("no Chrome or Edge found; set CHROME_PATH")
        return 1
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/index.html?check=1"
    try:
        out = subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", "--window-size=1366,900",
                              "--virtual-time-budget=45000", "--dump-dom", url], capture_output=True, text=True, timeout=240, encoding="utf-8", errors="replace")
    finally:
        srv.shutdown()
    m = re.search(r'<pre id="check-result">(.*?)</pre>', out.stdout, re.S)
    if not m:
        print("the page left no report. First 600 characters of the DOM:\n", out.stdout[:600], "\nstderr:", out.stderr[-600:])
        return 2
    rep = json.loads(m.group(1).replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))
    print(json.dumps(rep, indent=1))
    empty = [t for t, n in rep["rows"].items() if n == 0 and t != "live"]
    if rep["status"] != "ok" or empty:
        print("RENDER CHECK FAILED", ("empty tabs: " + ", ".join(empty)) if empty else "")
        return 2
    print(f"render check passed: {len(rep['tabs'])} tabs, {rep['charts']['drawn']} charts drawn")
    return 0


if __name__ == "__main__":
    sys.exit(main())
