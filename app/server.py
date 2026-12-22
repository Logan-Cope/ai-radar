"""The local web app. Listens on this computer only, and refuses requests that come from any other page."""

import html
import json
import os
import pathlib
import re
import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import bench, claude, feeds, find, pick, pictures, store, usage, verdict

WEB = store.ROOT / "web"
TYPES = {".html": "text/html; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml"}
PAGE_CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; frame-ancestors 'none'"
# a result is a page an AI wrote with a stranger's instructions: no scripts, no network, no access to this app
RESULT_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; frame-ancestors 'self'"
)


KEYS = {"youtube": "id", "feeds": "url"}
SEARCHES = {"hacker_news": "Hacker News", "github": "GitHub"}
_changing = threading.RLock()  # one change to the sources at a time
removed = []  # taken off the list since the app opened, newest last
filling = threading.Lock()  # held while missing pictures are being fetched


def sources():
    f = store.DATA / "sources.json"
    f = f if f.exists() else store.ROOT / "sources.json"
    name = bench.short(f) if store.ROOT in f.parents else f.name
    try:
        read = json.loads(f.read_text("utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"There's a typo in {name}, line {e.lineno}") from e
    s = {**{k: [] for k in (*KEYS, *SEARCHES)}, **(read if isinstance(read, dict) else {"feeds": None})}
    for k in (*KEYS, *SEARCHES):
        if not isinstance(s[k], list):
            raise ValueError(f"{k} in {name} should be a list")
    if not all(isinstance(x, dict) and x.get("name") and x.get(key) for where, key in KEYS.items() for x in s[where]):
        raise ValueError(f"Something in {name} has no name, url or id")
    return s


def save_sources(s):
    store.DATA.mkdir(parents=True, exist_ok=True)
    tmp = store.DATA / "sources.json.tmp"
    tmp.write_text(json.dumps(s, indent=1, ensure_ascii=False), "utf-8")
    os.replace(tmp, store.DATA / "sources.json")


def listed(src):
    """(key, name, kind, the entry itself) of everything Radar reads."""
    return (
        [(y["id"], y["name"], "youtube", y) for y in src["youtube"]]
        + [(f["url"], f["name"], "site", f) for f in src["feeds"]]
        + [(k, n, "community", {}) for k, n in SEARCHES.items() if src[k]]
    )


def last_read(s):
    """What the last scan found in each source, by name. Older data only has it in the scan itself."""
    old = s["scan"]
    return s["read"] or {
        n: {"count": c, "last": (old.get("latest") or {}).get(n)} for n, c in (old.get("counts") or {}).items()
    }


def reads(s, src):
    out, read = [], last_read(s)
    for key, name, kind, x in listed(src):
        r = read.get(name, {})
        new = bool(x.get("new") or r.get("new"))
        out.append(
            {
                "key": key,
                "name": name,
                "kind": kind,
                "count": None if new else r.get("count"),
                "last": r.get("last") or x.get("last"),
                "new": new,
                "problem": r.get("problem"),
            }
        )
    return out


def same(key):
    return re.sub(r"^https?://(www\.)?", "", key).rstrip("/")


def free_name(x, where, src):
    """Counts are kept by name, so no two sources share one."""
    taken = {n.lower() for n in [*SEARCHES.values(), *(n for _, n, _, _ in listed(src))]}
    tries = [
        x["name"],
        x.get("title"),
        f"{x['name']} ({'YouTube' if where == 'youtube' else urlparse(x['url']).netloc.replace('www.', '')})",
        *(f"{x['name']} {n}" for n in range(2, 100)),
    ]
    return next(n for n in tries if n and n.lower() not in taken)


def add_source(text):
    where, x, old = find.find(text)
    with _changing:
        src = sources()
        key = x[KEYS[where]] if x else where
        for k, name, _, _ in listed(src):
            if same(k) == same(key):
                raise ValueError(f"{name} is already on the list")
        if x:
            name = free_name(x, where, src)
            src[where].append({**{k: v for k, v in x.items() if k != "title"}, "name": name, "new": True})
        else:
            name = SEARCHES[where]
            src[where] = json.loads((store.ROOT / "sources.json").read_text("utf-8"))[where]
        save_sources(src)
    with store.edit() as s:
        s["read"] = {**last_read(s), name: {"new": True}}
        s["seen"].update(dict.fromkeys(old, ""))  # no date: no scan has read them


def remove_source(key):
    with _changing:
        src = sources()
        for where, k in KEYS.items():
            for at, x in enumerate(src[where]):
                if x[k] == key:
                    removed.append((where, at, src[where].pop(at)))
                    return save_sources(src)
        if not src.get(key) or key not in SEARCHES:
            raise ValueError("That isn't on the list any more")
        removed.append((key, 0, src[key]))
        save_sources({**src, key: []})


def undo_remove():
    """Puts back the last source removed, in its place."""
    with _changing:
        if not removed:
            raise ValueError("Nothing to put back")
        where, at, x = removed[-1]
        src = sources()
        if where in SEARCHES:
            src[where] = src[where] or x
        elif not any(y[KEYS[where]] == x[KEYS[where]] for y in src[where]):
            src[where].insert(at, {**x, "name": free_name(x, where, src)})
        save_sources(src)
        removed.pop()


def scan():
    def step(**k):
        with store.edit() as s:
            s["scan"].update(k)

    try:
        src = sources()
        names = [n for _, n, _, _ in listed(src)]
        if not names:
            raise ValueError("There's nothing to read, add something under Setup")
        with store.edit() as s:
            scans, seen = list(filter(None, s["seen"].values())), set(s["seen"])
        # never further back than the first scan went
        ago = (date.today() - date.fromisoformat(min(scans))).days if scans else 0
        items, problems, latest = feeds.collect(src, seen, days=min(14, 7 + ago))
        if not latest:
            certs = any("certificate" in p for p in problems.values())
            raise OSError(
                "Python can't check web certificates. On a Mac, run Install Certificates.command from your Python folder."
                if certs
                else "Couldn't reach any source. Check your connection."
            )
        counts = dict.fromkeys(latest, 0)  # quiet sources stay on the list
        for i in items:
            counts[i["source"]] = counts.get(i["source"], 0) + 1
        with store.edit() as s:
            old = last_read(s)
            # one of these may have been added while this ran
            s["read"] = {n: r for n, r in old.items() if r.get("new")}
            for n in names:
                r = old.get(n, {})
                s["read"][n] = {
                    "count": counts.get(n, None if r.get("count") is None else 0),
                    "last": latest.get(n) or r.get("last"),
                    "problem": problems.get(n),
                    "new": bool(r.get("new")) and n not in latest,
                }
        problems = [f"{n}: {p}" for n, p in problems.items()]
        step(step="judging", items=len(items), counts=counts, problems=problems)
        ideas, news, cost, skipped, again = [], [], 0, [], set()
        if items:
            ideas, news, r, skipped, again = pick.pick(items, store.load())
            cost, again = round(r["cost"], 2), set(again)
            pictures.add(news, store.DATA / "pictures")
        with store.edit() as s:
            s["ideas"] = ideas + s["ideas"]
            s["news"] = news or s["news"]
            pictures.tidy(s["news"], store.DATA / "pictures")
            s["seen"].update({i["url"]: store.now()[:10] for i in items if i["url"] not in again})
            s["scan"] = {
                "status": "done",
                "latest": latest,
                "finished": store.now(),
                "items": len(items),
                "counts": counts,
                "problems": problems,
                "skipped": skipped,
                "cost": cost,
                "picked": [i["id"] for i in ideas],
            }
        with _changing:
            src = sources()  # one added while this ran still gets its first month
            done = [x for x in [*src["youtube"], *src["feeds"]] if x.get("new") and x["name"] in latest]
            for x in done:
                del x["new"]
            if done:
                save_sources(src)
    except Exception as e:
        with store.edit() as s:
            s["scan"] = {**s["scan"], "status": "error", "error": str(e)[:300] or type(e).__name__}


def fill_pictures():
    """News without its picture gets one in the background when the page is opened. The demo comes without any."""
    folder = store.DATA / "pictures"
    news = [n for n in store.load()["news"] if not n.get("picture") or not (folder / n["picture"]).is_file()]

    def fill():
        try:
            pictures.add(news, folder)
            got = {json.dumps(n["sources"]): n["picture"] for n in news}
            with store.edit() as s:
                for n in s["news"]:
                    n["picture"] = got.get(json.dumps(n["sources"]), n.get("picture"))
        finally:
            filling.release()

    if news and filling.acquire(blocking=False):
        t = threading.Thread(target=fill, daemon=True)
        t.start()
        return t


def start_scan():
    with store.edit() as s:
        if not s["profile"]:
            raise ValueError("Say what you build first")
        if s["scan"].get("status") == "running":
            raise ValueError("Already scanning")
        s["read"] = last_read(s)
        s["scan"] = {"status": "running", "step": "reading", "started": store.now()}
    threading.Thread(target=scan, daemon=True).start()


def start_test(d, full=False):
    """`full`: test it with what it needs, fenced in."""
    if d.get("task") not in (*bench.JOBS, "own"):
        raise ValueError("Pick a job")
    bench.job(d["task"], d.get("own"))  # refuses your own job when it's empty
    if (full or d["task"] == "speed") and not bench.fence():
        raise ValueError(bench.no_fence())
    with bench.installing, store.edit() as s:
        it = store.idea(s, d.get("id"))
        if not it or it["status"] not in ("new", "result"):
            raise ValueError("That can't be tested now")
        if sum(x["status"] == "testing" for x in s["ideas"]) >= 3:
            raise ValueError("Three tests are already running")
        if d.get("skill") in it["skills"]:
            it["skill"] = d["skill"]
        it.update(
            status="testing",
            step="checking",
            error=None,
            started=store.now(),
            task=d["task"],
            own=d.get("own") if d["task"] == "own" else None,
        )
    threading.Thread(target=bench.run, args=(d["id"], d["task"], d.get("own"), full), daemon=True).start()


def again(d):
    it = store.idea(store.load(), d["id"])
    if not it or not it.get("test"):
        raise ValueError("Nothing to repeat")
    start_test({"id": d["id"], "task": it["test"]["task"], "own": it["test"].get("own")}, bool(it["test"].get("full")))


def full_test(d):
    """The same job again, with what the tool said it needs."""
    it = store.idea(store.load(), d["id"])
    if not it or (it.get("test") or {}).get("call") != "more":
        raise ValueError("Only a tool Radar couldn't test needs this")
    start_test({"id": d["id"], "task": it["test"]["task"], "own": it["test"].get("own")}, True)


def set_profile(text):
    if len(text.strip()) < 20:
        raise ValueError("Add a little more, so it knows what fits")
    with store.edit() as s:
        s["profile"] = text.strip()[:4000]


def read_markdown(text):
    """Just enough to read an answer. Everything is escaped first."""
    out, code, items = [], False, []

    def inline(t):
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)

    def flush():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()

    for line in html.escape(text).splitlines():
        if line.startswith("```"):
            flush()
            out.append("</pre>" if code else "<pre>")
            code = not code
        elif code:
            out.append(line)
        elif re.match(r"\s*([-*]|\d+\.)\s+", line):
            items.append(inline(re.sub(r"^\s*([-*]|\d+\.)\s+", "", line)))
        else:
            flush()
            h = re.match(r"(#{1,4})\s+(.*)", line)
            if h:
                out.append(f"<h{len(h[1])}>{inline(h[2])}</h{len(h[1])}>")
            elif line.strip():
                out.append(f"<p>{inline(line)}</p>")
    flush()
    if code:
        out.append("</pre>")
    css = "body{font:17px/1.6 system-ui,sans-serif;color:#1b1d21;max-width:68ch;margin:0 auto;padding:40px 32px}pre,code{font:14px/1.5 ui-monospace,monospace;background:#f1f1ee}pre{padding:12px;overflow:auto}h1,h2,h3,h4{line-height:1.25}"
    return f"<!doctype html><meta charset=utf-8><style>{css}</style>" + "\n".join(out)


def preview(idea_id, who):
    it = store.idea(store.load(), idea_id)
    t = (it or {}).get("test")
    if not t or not t.get("results") or who not in t["results"]:
        return None
    f = store.DATA / "tests" / t["folder"] / who / t["results"][who]["out"]
    text = f.read_text("utf-8", "replace")
    if f.suffix == ".py":  # the speed job: what it reports, then the code
        text = f"{t['results'][who].get('timing') or 'Not timed'}\n\n```\n{text}\n```"
    return verdict.strip(text) if f.suffix == ".html" else read_markdown(text)


def keep(d, cfg):
    if cfg["demo"]:
        raise ValueError("Install is off in the demo, so your own setup stays as it is.")
    bench.keep(d["id"], cfg["skills_home"])


def state(cfg):
    s = store.load()
    if usage.installed(s):
        usage.refresh()
    try:
        claude.exe()
        problem = None
    except claude.ClaudeError as e:
        problem = str(e)
    try:
        src = sources()
    except ValueError as e:
        problem, src = str(e), {k: [] for k in (*KEYS, *SEARCHES)}
    fence = bench.fence()
    return {
        "profile": s["profile"],
        "ideas": [bench.public(i) for i in s["ideas"]],
        "news": [{"picture": None, **n} for n in s["news"]],
        "scan": s["scan"],
        "reads": reads(s, src),
        "jobs": {k: v["label"] for k, v in bench.JOBS.items() if fence or k != "speed"},
        "fence": fence,
        "no_fence": None if fence else bench.no_fence(),
        "problem": problem,
    }


ACTIONS = {
    "profile": lambda d, c: set_profile(d["text"]),
    "scan": lambda d, c: start_scan(),
    "test": lambda d, c: start_test(d),
    "again": lambda d, c: again(d),
    "full": lambda d, c: full_test(d),
    "try": lambda d, c: bench.try_it(d["id"], c["yours"]),
    "install": keep,
    "drop": lambda d, c: bench.drop(d["id"]),
    "skip": lambda d, c: bench.drop(d["id"], "skipped"),
    "undo-skip": lambda d, c: bench.undo_drop(d["id"]),
    "remove": lambda d, c: bench.remove(d["id"]),
    "add-source": lambda d, c: add_source(d["text"]),
    "remove-source": lambda d, c: remove_source(d["key"]),
    "undo-remove": lambda d, c: undo_remove(),
}


class Handler(BaseHTTPRequestHandler):
    cfg = {}

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", csp=None):
        body = (
            body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")
        )
        self.send_response(code)
        for k, v in {
            "Content-Type": ctype,
            "Content-Length": len(body),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-DNS-Prefetch-Control": "off",
        }.items():
            self.send_header(k, str(v))
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(body)

    def ours(self):
        port = self.server.server_address[1]
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or urlparse(origin).netloc in hosts)

    def do_GET(self):
        if not self.ours():
            return self.send(403, {"error": "Not from here"})
        path = unquote(urlparse(self.path).path)
        if path == "/api/state":
            return self.send(200, state(self.cfg))
        m = re.fullmatch(r"/result/([a-z0-9-]+)/(new|now)", path)
        if m:
            body = preview(m[1], m[2])
            return (
                self.send(200, body, TYPES[".html"], RESULT_CSP)
                if body is not None
                else self.send(404, {"error": "No result"})
            )
        m = re.fullmatch(r"/picture/(\w+(\.jpg|\.png|\.webp))", path)
        if m and (store.DATA / "pictures" / m[1]).is_file():
            return self.send(200, (store.DATA / "pictures" / m[1]).read_bytes(), pictures.TYPES[m[2]])
        f = WEB / ("index.html" if path == "/" else path.lstrip("/"))
        if WEB in f.resolve().parents and f.is_file() and f.suffix in TYPES:
            self.send(200, f.read_bytes(), TYPES[f.suffix], PAGE_CSP)
            return fill_pictures() if path == "/" else None
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        name = urlparse(self.path).path.removeprefix("/api/")
        if not self.ours() or self.headers.get("X-Radar") != "1" or name not in ACTIONS:
            return self.send(403, {"error": "Not allowed"})
        try:
            d = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 100_000)) or b"{}")
            ACTIONS[name](d, self.cfg)
        except (ValueError, KeyError, OSError) as e:
            return self.send(
                400, {"error": str(e)[:300] if isinstance(e, ValueError) else f"That didn't work ({type(e).__name__})"}
            )
        self.send(200, state(self.cfg))


class Server(ThreadingHTTPServer):
    """Python's server lets its port be reused, and on Windows that lets a second program listen on it too. There it
    takes the port for itself, so a second Radar on the same port stops instead of starting beside the first."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(port, skills_home, demo=False, yours=None):
    """`skills_home` is where Install puts things. `yours` is the folder Claude Code really reads, which the demo looks at and never changes."""
    bench.recover()
    Handler.cfg = {
        "skills_home": str(pathlib.Path(skills_home).expanduser()),
        "demo": demo,
        "yours": yours or skills_home,
    }
    return Server(("127.0.0.1", port), Handler)
