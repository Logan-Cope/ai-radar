import collections
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

from app import feeds, net, pick, pictures, server, store

OLD, SAVED, NEW = ("0" * 19 + n + ".jpg" for n in "123")
JPG, PNG, WEBP = b"\xff\xd8\xff" + b"1" * 40, b"\x89PNG\r\n\x1a\n" + b"2" * 40, b"RIFF\x00\x00\x00\x00WEBP" + b"3" * 40
VIDEO, SHORT, ARTICLE = (
    "https://www.youtube.com/watch?v=aaaaaaaaaaa",
    "https://www.youtube.com/shorts/bbbbbbbbbbb",
    "https://acme.test/launch",
)


def story(*urls):
    return {"name": "n", "sources": [{"source": "s", "title": "t", "url": u} for u in urls]}


class Pictures(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = pathlib.Path(d.name) / "data"
        self.folder, self.asked = store.DATA / "pictures", []

    def add(self, web, *stories, **k):
        """The bytes each story's picture got on a pretend web, where an address that isn't in it can't be reached."""

        def load(url, most):
            self.asked.append(url)
            if callable(web.get(url)):
                web[url]()
            if url not in web:
                raise OSError("x")
            return web[url][: most + 1], url

        with mock.patch.object(pictures, "load", load):
            pictures.add(stories, self.folder, **k)
        return [s["picture"] and (self.folder / s["picture"]).read_bytes() for s in stories]

    def test_a_full_length_video_comes_first_then_a_short_then_the_article(self):
        video, short = "https://i.ytimg.com/vi/aaaaaaaaaaa/", "https://i.ytimg.com/vi/bbbbbbbbbbb/"
        web = {
            video + "maxresdefault.jpg": JPG + b"a",
            video + "hqdefault.jpg": JPG + b"b",
            short + "maxresdefault.jpg": JPG + b"c",
            ARTICLE: b'<meta property="og:image" content="/p.png">',
            "https://acme.test/p.png": PNG,
        }
        for gone, got in (
            (None, JPG + b"a"),
            (video + "maxresdefault.jpg", JPG + b"b"),
            (video + "hqdefault.jpg", JPG + b"c"),
            (short + "maxresdefault.jpg", PNG),
            (ARTICLE, None),
        ):
            web.pop(gone, None)
            self.assertEqual(self.add(web, story(ARTICLE, SHORT, VIDEO)), [got])

    def test_the_picture_an_article_names(self):
        for tag, url in (
            (
                '<META content="https://cdn.test/a.webp?x=1&amp;y=2" property="og:image">',
                "https://cdn.test/a.webp?x=1&y=2",
            ),
            ("<meta property=og:image content=b.webp />", "https://acme.test/b.webp"),
            ('<meta name="twitter:image" content="//cdn.test/c.webp">', "https://cdn.test/c.webp"),
        ):
            self.assertEqual(
                self.add(
                    {ARTICLE: b'<meta property="og:title" content="hi">' + tag.encode(), url: WEBP}, story(ARTICLE)
                ),
                [WEBP],
                tag,
            )
        self.assertEqual(
            self.add({ARTICLE: b"<p>no picture"}, story(ARTICLE, "https://news.ycombinator.com/item?id=1")), [None]
        )

    def test_githubs_automatic_cards_are_not_pictures(self):
        card = "https://opengraph.githubassets.com/1a2b/anthropics/claude-code/releases/tag/v2"
        self.assertEqual(
            self.add({ARTICLE: f'<meta property="og:image" content="{card}">'.encode(), card: PNG}, story(ARTICLE)),
            [None],
        )

    def test_only_a_real_picture_of_a_sensible_size_is_kept(self):
        page = b'<meta property="og:image" content="https://cdn.test/p">'
        for data in (b"<svg onload=x()>", b"GIF89a", b"<html>", b"RIFF1234WAVE", b"", JPG + b"0" * 4_000_000):
            self.assertEqual(self.add({ARTICLE: page, "https://cdn.test/p": data}, story(ARTICLE)), [None])
        self.assertFalse(self.folder.exists())

    def test_one_that_fails_or_hangs_holds_nobody_up(self):
        stuck = threading.Event()
        self.addCleanup(stuck.set)
        page = b'<meta property="og:image" content="https://cdn.test/p">'
        web = {"https://slow.test/": stuck.wait, "https://ok.test/": page, "https://cdn.test/p": PNG}
        began = time.monotonic()
        self.assertEqual(
            self.add(
                web,
                story("https://gone.test/"),
                story("https://slow.test/"),
                story("https://ok.test/"),
                {"sources": None},
                seconds=0.3,
            ),
            [None, None, PNG, None],
        )
        self.assertLess(time.monotonic() - began, 2)

    def test_pictures_are_only_asked_for_over_https(self):
        with mock.patch.object(net, "ask", side_effect=OSError) as ask:
            pictures.add([story(ARTICLE)], self.folder)
        ask.assert_called_once_with(ARTICLE, pictures.WAIT, secure=True)

    def test_a_scan_gives_its_news_pictures_and_clears_out_the_old_ones(self):
        self.folder.mkdir(parents=True)
        (self.folder / OLD).write_bytes(JPG)
        os.utime(self.folder / OLD, (0, 0))
        (self.folder / SAVED).write_bytes(JPG)  # by the page that's being opened at this moment
        items = [{"source": "F", "title": "t", "url": "u", "about": "", "repos": []}]

        def add(news, folder):
            (folder / NEW).write_bytes(JPG)
            for n in news:
                n["picture"] = NEW

        with (
            mock.patch.object(feeds, "collect", lambda *a, **k: (items, {}, {"F": None})),
            mock.patch.object(pick, "pick", lambda *a: ([], [story(VIDEO)], {"cost": 0}, [], [])),
            mock.patch.object(pictures, "add", add),
        ):
            server.scan()
        self.assertEqual(
            (
                store.load()["scan"]["status"],
                store.load()["news"][0]["picture"],
                sorted(f.name for f in self.folder.iterdir()),
            ),
            ("done", NEW, [SAVED, NEW]),
        )

    def test_tidying_never_touches_a_file_radar_did_not_make(self):
        self.folder.mkdir(parents=True)
        mine, old, used = (
            ("holiday.jpg", "scan.png", "taxes.pdf", "a1b2.webp"),
            "0123456789abcdef0123.jpg",
            "fedcba98765432100123.png",
        )
        for name in (*mine, old, used):
            (self.folder / name).write_bytes(JPG)
            os.utime(self.folder / name, (1, 1))
        pictures.tidy([{"picture": used}], self.folder)
        self.assertEqual({f.name for f in self.folder.iterdir()}, {*mine, used})

    def test_opening_the_app_fills_in_what_is_missing(self):
        self.folder.mkdir(parents=True)
        (self.folder / "have.jpg").write_bytes(JPG)
        with store.edit() as s:
            s["news"] = [
                {**story(VIDEO), "picture": "have.jpg"},
                story(SHORT),
                {**story(ARTICLE), "picture": "lost.jpg"},
            ]
        self.assertEqual(
            [n["picture"] for n in server.state(collections.defaultdict(str))["news"]], ["have.jpg", None, "lost.jpg"]
        )
        asked = []

        def add(news, folder):
            asked.extend(n["sources"][0]["url"] for n in news)
            for n in news:
                n["picture"] = "got.jpg"
            with store.edit() as s:  # a scan can finish while this runs
                s["news"].insert(0, {**story("https://new.test/"), "picture": None})

        with mock.patch.object(pictures, "add", add):
            server.fill_pictures().join(5)
        self.assertEqual(
            (asked, [n["picture"] for n in store.load()["news"]]),
            ([SHORT, ARTICLE], [None, "have.jpg", "got.jpg", "got.jpg"]),
        )

    def test_nothing_missing_starts_nothing(self):
        self.assertIsNone(server.fill_pictures())


if __name__ == "__main__":
    unittest.main()
