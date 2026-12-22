#!/usr/bin/env python3
"""Radar: finds new Claude Code skills for what you build, and tests them against how you work now.

Run it:
  python3 radar.py            open the app
  python3 radar.py scan       scan once without the app (for a daily schedule)
  python3 radar.py --demo     open it with example ideas and results, fresh every time; you can try a tool there, but not install it

On Windows, type py instead of python3.
"""

import argparse
import json
import os
import pathlib
import shutil
import signal
import sys
import threading
import urllib.error
import urllib.request
import webbrowser

if sys.version_info < (3, 9):  # noqa: UP036  people run this with whatever Python they have
    sys.exit("Radar needs Python 3.9 or newer")

from app import bench, claude, server, store, usage  # noqa: E402


def scan_in_open_app(port):
    r = urllib.request.Request(
        f"http://localhost:{port}/api/scan", data=b"{}", headers={"X-Radar": "1", "Content-Type": "application/json"}
    )
    try:
        urllib.request.urlopen(r, timeout=20)
    except urllib.error.HTTPError as e:
        sys.exit(json.load(e)["error"])
    print(f"Scanning in the Radar that's open at http://localhost:{port}")


def fresh_demo():
    """The examples as they came. What you made in the practice folder goes to data-demo/removed, which stays."""
    bench.put_away(bench.practice())
    for p in store.DATA.glob("*"):
        if p.is_file():
            p.unlink()
        elif p.name != "removed":
            shutil.rmtree(p, ignore_errors=True)
    shutil.copytree(store.ROOT / "demo", store.DATA, dirs_exist_ok=True)


def stop(signum, frame):
    """Ctrl+C, closing the terminal, or being told to stop. Tests run on in process groups of their own, so they're
    ended first. Then Radar goes, within seconds even if a download is still waiting."""
    claude.stop_all()
    late = threading.Timer(3, os._exit, (1,))
    late.daemon = True
    late.start()
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    sys.exit(0)


def stop_on_signals():
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):  # Windows has no SIGHUP
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) is not signal.SIG_IGN:  # nohup's ignore stays as it is
            signal.signal(sig, stop)


def main():
    stop_on_signals()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["scan"])
    p.add_argument("--demo", action="store_true")
    p.add_argument("--port", type=int, default=4848)
    p.add_argument("--data", help="keep everything in this folder instead of data/")
    p.add_argument("--no-open", action="store_true")
    a = p.parse_args()

    home = usage.home() / "skills"
    if a.data:
        store.DATA = pathlib.Path(a.data).resolve()
    if a.demo:
        store.DATA = store.ROOT / "data-demo"
        home = store.DATA / "skills"

    # before anything is reset or scanned: a Radar that is already open keeps its data
    try:
        lock = store.claim(a.port)  # noqa: F841  held until this process ends
    except store.Open as e:
        if a.command == "scan":
            return scan_in_open_app(e.args[0])
        sys.exit(f"Radar is already open at http://localhost:{e.args[0]}")
    if a.demo:
        fresh_demo()

    if a.command == "scan":
        with store.edit() as s:
            if not s["profile"]:
                sys.exit("Open the app once first and say what you build")
            s["scan"] = {"status": "running", "step": "reading", "started": store.now()}
        server.scan()
        s = store.load()
        if s["scan"]["status"] == "error":
            sys.exit(s["scan"]["error"])
        print(
            f"{s['scan']['items']} read. "
            + (", ".join(i["name"] for i in s["ideas"] if i["id"] in s["scan"]["picked"]) or "Nothing new worth trying")
        )
        return

    try:
        web = server.serve(a.port, home, a.demo, usage.home() / "skills")
    except OSError:
        sys.exit(f"Port {a.port} is taken by another program. Try --port {a.port + 1}")
    url = f"http://localhost:{a.port}"
    print(f"Radar is at {url}  (Ctrl+C to stop)")
    if not a.no_open:
        webbrowser.open(url)
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
