import json
import pathlib
import tempfile
import unittest
from unittest import mock

from app import feeds, find, pick, server, store

SITE = {"name": "Acme", "title": "Newsroom | Acme", "url": "https://acme.test/feed", "last": "2026-12-17"}
NICK = {"name": "Nick", "id": "UC1", "last": "2026-12-18"}


class Sources(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = pathlib.Path(d.name) / "data"
        server.removed.clear()

    def write(self, **lists):
        store.DATA.mkdir(parents=True, exist_ok=True)
        (store.DATA / "sources.json").write_text(json.dumps(lists))

    def add(self, where, source, old=()):
        with mock.patch.object(find, "find", lambda text: (where, dict(source) if source else None, list(old))):
            server.add_source("typed")

    def reads(self, name=None):
        got = server.reads(store.load(), server.sources())
        return next(r for r in got if r["name"] == name) if name else got

    def names(self):
        return [r["name"] for r in self.reads()]

    def scan(self, *found, **result):
        """A scan where each source gives what `found` says: (name, new posts, date of the latest, problem)."""
        items = [
            {"source": n, "title": "t", "url": f"{n}{k}", "about": "", "repos": []}
            for n, posts, _, _ in found
            for k in range(posts)
        ]
        problems, latest = {n: p for n, _, _, p in found if p}, {n: d for n, _, d, p in found if d or not p}
        picker = mock.Mock(return_value=([], [], {"cost": 0}, [], []), **result)
        with (
            mock.patch.object(feeds, "collect", lambda *a, **k: (items, problems, latest)),
            mock.patch.object(pick, "pick", picker),
        ):
            server.scan()

    def test_a_source_is_added_shown_as_new_and_then_counted(self):
        self.write(feeds=[], youtube=[NICK])
        self.add("feeds", SITE)
        self.assertEqual(
            self.reads(),
            [
                {
                    "key": "UC1",
                    "name": "Nick",
                    "kind": "youtube",
                    "count": None,
                    "last": "2026-12-18",
                    "new": False,
                    "problem": None,
                },
                {
                    "key": "https://acme.test/feed",
                    "name": "Acme",
                    "kind": "site",
                    "count": None,
                    "last": "2026-12-17",
                    "new": True,
                    "problem": None,
                },
            ],
        )
        self.scan(("Nick", 0, "2026-12-18", None), ("Acme", 2, "2026-12-19", None))
        self.assertEqual(
            self.reads("Acme"),
            {
                "key": "https://acme.test/feed",
                "name": "Acme",
                "kind": "site",
                "count": 2,
                "last": "2026-12-19",
                "new": False,
                "problem": None,
            },
        )
        self.assertEqual(self.reads("Nick")["count"], 0)

    def test_the_same_source_is_not_added_twice(self):
        self.write(
            feeds=[{"name": "Mine", "url": "http://www.acme.test/feed/"}], youtube=[NICK], hacker_news=["x"], github=[]
        )
        for where, source, name in (
            ("feeds", SITE, "Mine"),
            ("youtube", NICK, "Nick"),
            ("hacker_news", None, "Hacker News"),
        ):
            with self.assertRaisesRegex(ValueError, f"^{name} is already on the list$"):
                self.add(where, source)

    def test_two_searches_at_one_address_are_two_sources(self):
        self.write(feeds=[], youtube=[])
        self.add("feeds", {**SITE, "url": "https://acme.test/new?q=claude"})
        self.add("feeds", {**SITE, "url": "https://acme.test/new?q=codex"})
        self.assertEqual(len(self.reads()), 2)

    def test_two_sources_never_share_a_name(self):
        self.write(feeds=[{"name": "acme", "url": "https://a.test"}], youtube=[])
        for source in (SITE, {**SITE, "url": "https://acme.test/2"}, {**SITE, "url": "https://acme.test/3"}):
            self.add("feeds", source)
        self.add("youtube", {**NICK, "name": "Acme"})
        self.add("youtube", {"name": "GitHub", "id": "UC2", "last": None})
        self.assertEqual(
            self.names(),
            ["Acme (YouTube)", "GitHub (YouTube)", "acme", "Newsroom | Acme", "Acme (acme.test)", "Acme 2"],
        )
        self.assertNotIn("title", (store.DATA / "sources.json").read_text())

    def test_old_posts_on_a_watched_page_count_as_seen(self):
        self.write(feeds=[], youtube=[])
        self.add("feeds", {**SITE, "watch": True}, ["https://acme.test/9", "https://acme.test/10"])
        self.assertEqual(list(store.load()["seen"]), ["https://acme.test/9", "https://acme.test/10"])
        self.assertTrue(server.sources()["feeds"][0]["watch"])
        asked = []

        def collect(src, seen, days):
            asked.append((days, "https://acme.test/9" in seen))
            return [{"source": "Acme", "title": "t", "url": "u", "about": "", "repos": []}], {}, {"Acme": None}

        with (
            mock.patch.object(feeds, "collect", collect),
            mock.patch.object(pick, "pick", lambda *a: ([], [], {"cost": 0}, [], [])),
        ):
            server.scan()
            server.scan()
        # adding a page isn't a scan, so the first one still goes back one week
        self.assertEqual(asked, [(7, True), (7, True)])

    def test_a_wrong_entry_in_the_file_is_named(self):
        store.DATA.mkdir(parents=True, exist_ok=True)
        for wrong in (
            {"youtube": ["https://youtube.com/@x"]},
            {"feeds": "https://acme.test/feed"},
            {"feeds": [{"name": "A"}]},
            ["https://acme.test"],
            {"hacker_news": "ai"},
        ):
            (store.DATA / "sources.json").write_text(json.dumps(wrong))
            with self.assertRaisesRegex(ValueError, "sources.json"):
                server.sources()

    def test_anything_can_be_removed_and_put_back_in_its_place(self):
        self.write(
            feeds=[{"name": n, "url": n} for n in "abc"], youtube=[NICK], hacker_news=["my search"], github=["q"]
        )
        before = self.reads()
        for r in before:
            server.remove_source(r["key"])
            self.assertEqual(self.names(), [x["name"] for x in before if x != r])
            server.undo_remove()
            self.assertEqual(self.reads(), before)
        self.assertEqual(server.sources()["hacker_news"], ["my search"])
        for say, do in (
            ("Nothing to put back", server.undo_remove),
            ("That isn't on the list any more", lambda: server.remove_source("z")),
        ):
            with self.assertRaisesRegex(ValueError, say):
                do()

    def test_undo_takes_back_the_last_one_first_and_never_doubles(self):
        self.write(feeds=[{"name": n, "url": n} for n in "abcd"], youtube=[])
        server.remove_source("b"), server.remove_source("c")
        server.undo_remove(), server.undo_remove()
        self.assertEqual(self.names(), ["a", "b", "c", "d"])
        server.remove_source("b")
        self.add("feeds", {"name": "b", "url": "b", "last": None})
        server.undo_remove()
        self.assertEqual(self.names(), ["a", "c", "d", "b"])

    def test_an_undo_that_fails_can_be_tried_again(self):
        self.write(feeds=[SITE], youtube=[])
        server.remove_source(SITE["url"])
        with mock.patch.object(server, "save_sources", side_effect=OSError("disk full")), self.assertRaises(OSError):
            server.undo_remove()
        server.undo_remove()
        self.assertEqual(self.names(), ["Acme"])

    def test_the_two_searches_can_go_and_come_back_as_they_were_at_first(self):
        self.write(feeds=[], youtube=[NICK], hacker_news=["mine"], github=["q"])
        server.remove_source("hacker_news")
        self.add("hacker_news", None)
        self.assertEqual(
            server.sources()["hacker_news"], json.loads((store.ROOT / "sources.json").read_text())["hacker_news"]
        )
        self.assertEqual(
            (self.reads("Hacker News")["new"], self.reads("Hacker News")["kind"], self.reads("GitHub")["kind"]),
            (True, "community", "community"),
        )
        self.scan(("Hacker News", 1, "2026-12-19", None))
        self.assertEqual((self.reads("Hacker News")["new"], self.reads("Hacker News")["count"]), (False, 1))

    def test_a_source_that_fails_stays_new_and_keeps_its_last_date(self):
        self.write(feeds=[{**SITE, "new": True}, {"name": "Never", "url": "n"}], youtube=[NICK])
        self.scan(
            ("Nick", 3, "2026-12-19", None),
            ("Acme", 0, None, "Couldn't be reached"),
            ("Never", 0, None, "Couldn't be reached"),
        )
        self.assertEqual([self.reads("Never")[k] for k in ("new", "count", "last")], [False, None, None])
        self.assertEqual(
            [self.reads("Acme")[k] for k in ("new", "count", "last", "problem")],
            [True, None, "2026-12-17", "Couldn't be reached"],
        )
        self.scan(("Nick", 0, None, "Is busy, try again later"), ("Acme", 1, "2026-12-19", None))
        self.assertEqual(
            [self.reads("Nick")[k] for k in ("new", "count", "last", "problem")],
            [False, 0, "2026-12-19", "Is busy, try again later"],
        )
        self.assertEqual(
            [self.reads("Acme")[k] for k in ("new", "count", "last", "problem")], [False, 1, "2026-12-19", None]
        )

    def test_a_scan_that_fails_later_leaves_it_new(self):
        self.write(feeds=[{**SITE, "new": True}], youtube=[])
        self.scan(("Acme", 1, "2026-12-19", None), side_effect=OSError("x"))
        self.assertEqual((self.reads("Acme")["new"], self.reads("Acme")["count"]), (True, None))

    def test_counts_stay_while_the_next_scan_runs(self):
        self.write(feeds=[SITE], youtube=[])
        with store.edit() as s:  # what a scan from before this version left behind, which is also what the demo has
            s.update(profile="x" * 30, scan={"status": "done", "counts": {"Acme": 4}, "latest": {"Acme": "2026-12-18"}})
        self.assertEqual((self.reads("Acme")["count"], self.reads("Acme")["last"]), (4, "2026-12-18"))
        with mock.patch.object(server.threading, "Thread"):
            server.start_scan()
        self.assertEqual((self.reads("Acme")["count"], self.reads("Acme")["last"]), (4, "2026-12-18"))

    def test_one_added_again_starts_over(self):
        self.write(feeds=[SITE], youtube=[NICK])
        self.scan(("Acme", 4, None, "Empty, it may have moved"), ("Nick", 1, None, None))
        server.remove_source(SITE["url"])
        self.add("feeds", SITE)
        self.assertEqual(
            self.reads("Acme"),
            {
                "key": SITE["url"],
                "name": "Acme",
                "kind": "site",
                "count": None,
                "last": "2026-12-17",
                "new": True,
                "problem": None,
            },
        )

    def test_sources_that_went_quiet_are_not_a_broken_connection(self):
        self.write(feeds=[SITE], youtube=[])
        self.scan(("Acme", 0, "2026-10-03", "Nothing since Oct 3"))
        self.assertEqual(
            (store.load()["scan"]["status"], self.reads("Acme")["problem"]), ("done", "Nothing since Oct 3")
        )
        self.scan(("Acme", 0, None, "Couldn't be reached"))
        self.assertIn("Couldn't reach any source", store.load()["scan"]["error"])

    def test_a_search_added_while_a_scan_runs_stays_new(self):
        self.write(feeds=[SITE], youtube=[])

        def collect(*a, **k):
            self.add("hacker_news", None)
            return [], {}, {"Acme": None}

        with mock.patch.object(feeds, "collect", collect):
            server.scan()
        self.assertTrue(self.reads("Hacker News")["new"])

    def test_nothing_to_read_is_said_plainly(self):
        self.write(feeds=[], youtube=[])
        server.scan()
        self.assertEqual(store.load()["scan"]["error"], "There's nothing to read, add something under Setup")


if __name__ == "__main__":
    unittest.main()
