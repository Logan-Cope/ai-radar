"""One JSON file in data/. Every change goes through edit(), so the page and a running test can't overwrite each other."""

import contextlib
import json
import os
import pathlib
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
_lock = threading.RLock()
EMPTY = {
    "profile": None,
    "ideas": [],
    "news": [],
    "scan": {"status": "never"},
    "read": {},
    "seen": {},
    "model": "sonnet",
}


class Open(Exception):
    """Another Radar is using this data. args[0] is its port."""


def claim(port):
    """One Radar per data folder. The lock goes away with the process, so a crash can't leave it stuck."""
    path = DATA.with_name(DATA.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")  # noqa: SIM115  held open for the life of the process; that is the lock
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(1000)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        port = os.read(f.fileno(), 5)  # not a buffered read: Windows refuses one that reaches the locked byte
        raise Open(port.decode().strip()) from None
    f.seek(0)
    f.truncate()
    f.write(str(port))
    f.flush()
    return f


def now(at=None):
    """The time the way it's saved: now, or at a given second."""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(at))


def load():
    with _lock:
        f = DATA / "radar.json"
        return {**json.loads(json.dumps(EMPTY)), **(json.loads(f.read_text("utf-8")) if f.exists() else {})}


@contextlib.contextmanager
def edit():
    with _lock:
        s = load()
        yield s
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = DATA / "radar.json.tmp"
        tmp.write_text(json.dumps(s, indent=1, ensure_ascii=False), "utf-8")
        os.replace(tmp, DATA / "radar.json")


def idea(s, i):
    return next((x for x in s["ideas"] if x["id"] == i), None)
