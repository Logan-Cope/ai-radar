import http.client
import json
import pathlib
import tempfile
import threading
import unittest
from datetime import date, timedelta
from unittest import mock

from app import feeds, find, pick, pictures, server, store


class Server(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = pathlib.Path(d.name) / "data"
        self.web = server.serve(0, d.name + "/skills")
        self.port = self.web.server_address[1]
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def ask(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(
            method, path, json.dumps(body) if body is not None else None, {"Host": f"localhost:{self.port}", **headers}
        )
        r = c.getresponse()
        return r.status, r.read().decode(), dict(r.getheaders())

    def test_other_sites_cannot_use_it(self):
        me = {"X-Radar": "1"}
        self.assertEqual(self.ask("POST", "/api/profile", {"text": "x" * 30}, **me)[0], 200)
        self.assertEqual(self.ask("POST", "/api/profile", {"text": "y" * 30})[0], 403)
        self.assertEqual(self.ask("POST", "/api/profile", {"text": "y" * 30}, Origin="https://evil.test", **me)[0], 403)
        self.assertEqual(self.ask("GET", "/api/state", Host="evil.test")[0], 403)
        self.assertEqual(store.load()["profile"], "x" * 30)

    def test_only_files_meant_for_the_page_are_served(self):
        self.assertEqual(self.ask("GET", "/")[0], 200)
        for p in ("/../radar.py", "/%2e%2e/radar.py", "/..%2fdata/radar.json", "/FONT-LICENSE.txt"):
            self.assertEqual(self.ask("GET", p)[0], 404, p)

    def test_results_are_locked_down(self):
        f = store.DATA / "tests" / "t" / "new"
        f.mkdir(parents=True)
        (f / "answer.md").write_text("# Hi\n<script>alert(1)</script>\n- **a**\n```\n<b>\n```")
        with store.edit() as s:
            s["ideas"].append(
                {"id": "x", "status": "result", "test": {"folder": "t", "results": {"new": {"out": "answer.md"}}}}
            )
        code, body, head = self.ask("GET", "/result/x/new")
        self.assertEqual(code, 200)
        self.assertTrue(head["Content-Security-Policy"].startswith("sandbox; default-src 'none'"))
        self.assertNotIn("<script>", body)
        self.assertIn("<strong>a</strong>", body)
        self.assertEqual(self.ask("GET", "/result/x/now")[0], 404)

    def test_a_result_cannot_open_connections(self):
        f = store.DATA / "tests" / "t" / "new"
        f.mkdir(parents=True)
        (f / "index.html").write_text(
            '<LINK rel="preconnect" href="http://secret.evil.test"><link\nrel=dns-prefetch href=//x.test><h1>Hi</h1>'
        )
        with store.edit() as s:
            s["ideas"].append(
                {"id": "x", "status": "result", "test": {"folder": "t", "results": {"new": {"out": "index.html"}}}}
            )
        _, body, head = self.ask("GET", "/result/x/new")
        self.assertEqual(body, "<h1>Hi</h1>")
        self.assertEqual(head["X-DNS-Prefetch-Control"], "off")

    def test_a_typo_in_the_sources_file_is_named(self):
        store.DATA.mkdir(parents=True, exist_ok=True)
        (store.DATA / "sources.json").write_text('{"feeds": [],}')
        code, body, _ = self.ask("GET", "/api/state")
        self.assertEqual(code, 200)
        self.assertIn("sources.json, line 1", json.loads(body)["problem"])
        (store.DATA / "sources.json").write_text('{"feeds": [{"url": "https://acme.test/feed"}]}')
        code, body, _ = self.ask("GET", "/api/state")
        self.assertEqual(
            (code, json.loads(body)["problem"], json.loads(body)["reads"]),
            (200, "Something in sources.json has no name, url or id", []),
        )

    def test_only_saved_pictures_are_served(self):
        (store.DATA / "pictures").mkdir(parents=True)
        (store.DATA / "pictures" / "abc1.webp").write_bytes(b"RIFF")
        (store.DATA / "pictures" / "notes.txt").write_bytes(b"x")
        code, body, head = self.ask("GET", "/picture/abc1.webp")
        self.assertEqual(
            (code, body, head["Content-Type"], head["X-Content-Type-Options"]), (200, "RIFF", "image/webp", "nosniff")
        )
        for p in (
            "/picture/none.jpg",
            "/picture/notes.txt",
            "/picture/../radar.json",
            "/picture/..%2fradar.json",
            "/picture/",
        ):
            self.assertEqual(self.ask("GET", p)[0], 404, p)

    def test_opening_the_page_fills_in_pictures_and_only_once_at_a_time(self):
        with store.edit() as s:
            s["news"] = [{"name": "n", "sources": []}]
        go, calls = threading.Event(), []

        def add(news, folder):
            calls.append(len(news))
            go.wait(5)
            news[0]["picture"] = "p.jpg"

        with mock.patch.object(pictures, "add", add):
            self.assertEqual([self.ask("GET", "/")[0] for _ in range(3)], [200] * 3)
            go.set()
            self.assertTrue(server.filling.acquire(timeout=5))
            server.filling.release()
        self.assertEqual((calls, store.load()["news"][0]["picture"]), ([1], "p.jpg"))

    def test_sources_change_through_the_page(self):
        def send(name, **d):
            return (lambda code, body, _: (code, json.loads(body)))(
                *self.ask("POST", "/api/" + name, d, **{"X-Radar": "1"})
            )

        count = len(json.loads(self.ask("GET", "/api/state")[1])["reads"])
        with mock.patch.object(
            find, "find", lambda text: ("feeds", {"name": text, "url": "https://acme.test/feed", "last": None}, [])
        ):
            code, s = send("add-source", text="Acme")
        self.assertEqual((code, len(s["reads"])), (200, count + 1))
        key = next(r["key"] for r in s["reads"] if r["name"] == "Acme")
        self.assertNotIn(key, [r["key"] for r in send("remove-source", key=key)[1]["reads"]])
        self.assertIn(key, [r["key"] for r in send("undo-remove")[1]["reads"]])
        self.assertEqual(send("undo-remove"), (400, {"error": "Nothing to put back"}))
        self.assertEqual(send("add-source", text="x.com/a"), (400, {"error": "X doesn't let other apps read it"}))

    def scan(self, items, problems, picker=None):
        old = feeds.collect, pick.pick
        self.addCleanup(lambda: (setattr(feeds, "collect", old[0]), setattr(pick, "pick", old[1])))
        feeds.collect = lambda *a, **k: (items, problems, {"F": None} if items else {})
        pick.pick = picker
        with store.edit() as s:
            s["profile"] = "x" * 30
        server.scan()
        return store.load()

    def test_no_network_is_an_error_not_a_quiet_week(self):
        n = len(server.sources()["feeds"]) + len(server.sources()["youtube"]) + 2
        s = self.scan([], {str(k): "Couldn't be reached" for k in range(n)})
        self.assertEqual(s["scan"]["status"], "error")
        self.assertIn("any source", s["scan"]["error"])
        s = self.scan([], {str(k): "Has a certificate Python can't check" for k in range(n)})
        self.assertIn("Install Certificates", s["scan"]["error"])

    def test_a_channel_added_during_a_scan_keeps_its_month(self):
        a, b = [{"name": n, "id": "UC" + n * 22, "new": True} for n in "ab"]
        server.save_sources({"feeds": [], "youtube": [a]})

        def collect(*x, **k):
            server.save_sources({"feeds": [], "youtube": [a, b]})
            return [], {}, {"a": None}

        old = feeds.collect
        self.addCleanup(setattr, feeds, "collect", old)
        feeds.collect = collect
        server.scan()
        self.assertEqual([y.get("new") for y in server.sources()["youtube"]], [None, True])

    def test_unchecked_ideas_are_not_marked_as_seen(self):
        items = [{"source": "GitHub", "title": "t", "url": u, "about": "", "repos": []} for u in ("u1", "u2")]
        s = self.scan(
            items,
            {"F": "Couldn't be reached"},
            lambda i, st: ([], [], {"cost": 0}, ["A: GitHub's hourly limit"], ["u1"]),
        )
        self.assertEqual(
            (list(s["seen"]), s["scan"]["skipped"], s["scan"]["problems"]),
            (["u2"], ["A: GitHub's hourly limit"], ["F: Couldn't be reached"]),
        )

    def test_a_later_scan_never_reaches_further_back_than_the_first_one_did(self):
        real, asked = feeds.collect, []
        self.addCleanup(setattr, feeds, "collect", real)
        feeds.collect = lambda src, seen, days: asked.append(days) or ([], {}, {"F": None})
        for ago in (None, 0, 3, 30):
            with store.edit() as s:
                s["seen"] = (
                    {}
                    if ago is None
                    else {
                        "old": (date.today() - timedelta(days=ago)).isoformat(),
                        "newer": date.today().isoformat(),
                        "unread": "",
                    }
                )
            server.scan()
        self.assertEqual(asked, [7, 7, 10, 14])

    def test_your_own_job_survives_a_failed_test(self):
        with store.edit() as s:
            s["ideas"] = [
                {
                    "id": i,
                    "name": i,
                    "repo": "o/" + i,
                    "sha": "1",
                    "skills": {i: i},
                    "skill": i,
                    "job": "j" + i,
                    "task": "page",
                    "status": "new",
                }
                for i in "ab"
            ]
        started = []
        with mock.patch.object(server.bench, "run", lambda i, task, own, full=False: started.append((i, task, own))):
            self.assertEqual(
                self.ask("POST", "/api/test", {"id": "a", "task": "own", "own": "Draw a map"}, **{"X-Radar": "1"})[0],
                200,
            )
            server.bench.recover()  # the test never finished
            a = json.loads(self.ask("GET", "/api/state")[1])["ideas"][0]
            self.assertEqual((a["status"], a["task"], a["own"]), ("new", "own", "Draw a map"))
        self.assertEqual(started, [("a", "own", "Draw a map")])

    def test_trying_looks_at_the_skills_you_really_have(self):
        seen = []
        with mock.patch.object(server.bench, "try_it", lambda i, home: seen.append(str(home))):
            server.Handler.cfg = {**server.Handler.cfg, "yours": "/mine/skills"}
            self.ask("POST", "/api/try", {"id": "x"}, **{"X-Radar": "1"})
        self.assertEqual(seen, ["/mine/skills"])

    def test_scan_asks_for_the_profile_first(self):
        code, body, _ = self.ask("POST", "/api/scan", {}, **{"X-Radar": "1"})
        self.assertEqual((code, json.loads(body)["error"]), (400, "Say what you build first"))


if __name__ == "__main__":
    unittest.main()
