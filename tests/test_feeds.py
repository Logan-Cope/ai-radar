import gzip
import io
import json
import ssl
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

from app import feeds, net

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def rss(*ages, body="see https://github.com/a/b.git now"):
    return (
        "<rss><channel>"
        + "".join(
            f"<item><title>t{a}</title><link>https://x.test/{a}</link><description>{body}</description>"
            f"<pubDate>{(NOW - timedelta(days=a)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>"
            for a in ages
        )
        + "</channel></rss>"
    )


class Feeds(unittest.TestCase):
    def collect(self, xml, **k):
        real = feeds.fetch
        self.addCleanup(setattr, feeds, "fetch", real)

        def f(url, timeout=0):
            if isinstance(xml, Exception):
                raise xml
            return xml

        feeds.fetch = f
        return feeds.collect({"feeds": [{"name": "F", "url": "u"}]}, now=NOW, **k)

    def test_a_busy_source_gives_its_newest_first_and_the_rest_next_time(self):
        ages = [n / 100 for n in range(100, 0, -1)]
        items, _, _ = self.collect(rss(*ages))
        self.assertEqual(
            (len(items), {i["title"] for i in items}), (feeds.MOST, {f"t{a}" for a in sorted(ages)[: feeds.MOST]})
        )
        more, _, _ = self.collect(rss(*ages), seen={i["url"] for i in items})
        self.assertEqual(len({i["url"] for i in items + more}), 2 * feeds.MOST)

    def test_recent_unseen_items_with_their_repos(self):
        items, bad, _ = self.collect(rss(1, 3, 20), seen={"https://x.test/3"})
        self.assertEqual([(i["title"], i["repos"], i["about"]) for i in items], [("t1", ["a/b"], "see now")])
        self.assertEqual(bad, {})

    def test_what_went_wrong_is_said_in_plain_words(self):
        def said(reply):
            return self.collect(reply)[1]

        self.assertEqual(said(rss(90)), {"F": "Nothing since Sep 20"})
        self.assertEqual(said(rss(400)), {"F": "Nothing since Nov 14, 2025"})
        self.assertEqual(said(rss()), {"F": "Empty, it may have moved"})
        self.assertEqual(said(OSError("x")), {"F": "Couldn't be reached"})
        self.assertEqual(said("<html><p>hi"), {"F": "Can't be read any more"})
        self.assertEqual(
            said(urllib.error.URLError(ssl.SSLCertVerificationError(1, "x"))),
            {"F": "Has a certificate Python can't check"},
        )
        for code, words in (
            (404, "That page is gone"),
            (403, "Won't let Radar read it"),
            (429, "Is busy, try again later"),
            (500, "Couldn't be reached"),
        ):
            self.assertEqual(said(urllib.error.HTTPError("u", code, "x", {}, None)), {"F": words})
        self.assertEqual(
            said(urllib.error.URLError(net.Private("x"))), {"F": "Is on your own network, which Radar doesn't read"}
        )
        self.assertEqual(
            said(urllib.error.HTTPError("https://api.github.com/search", 403, "x", {}, None)),
            {"F": "GitHub's hourly limit, try later"},
        )

    def test_a_new_source_looks_back_a_month_and_quiet_ones_are_still_named(self):
        real = feeds.fetch
        self.addCleanup(setattr, feeds, "fetch", real)
        feeds.fetch = lambda url, timeout=0: rss(20)
        for kind, where in (("youtube", {"id": "UC1"}), ("feeds", {"url": "u"})):

            def src(kind=kind, where=where, **k):
                return {kind: [{"name": "Nick", **where, **k}]}

            items, _, latest = feeds.collect(src(new=True), now=NOW)
            self.assertEqual(len(items), 1, kind)
            items, _, latest = feeds.collect(src(), now=NOW)
            self.assertEqual((items, latest), ([], {"Nick": "2026-11-29"}), kind)

    def test_a_reply_that_comes_zipped_is_opened(self):
        reply = io.BytesIO(gzip.compress("<rss>h\u00e9</rss>".encode()))
        reply.geturl = lambda: "https://x.test/after"
        with mock.patch.object(net, "ask", lambda *a, **k: reply):
            self.assertEqual(feeds.get("https://x.test/before"), ("<rss>h\u00e9</rss>", "https://x.test/after"))

    def test_a_server_that_never_finishes_is_given_up_on(self):
        class Drip(io.BytesIO):
            def read1(self, n=-1):
                return b"x"

            read = None  # waits for all of it

        with mock.patch.object(net, "ask", lambda *a, **k: Drip()), self.assertRaises(OSError):
            feeds.get("https://x.test/", timeout=0.05)

    def test_dates_are_read_the_same_on_every_python(self):
        for text in (
            "2026-12-18T10:00:00.1234567Z",
            "2026-12-18T10:00:00.12Z",
            "2026-12-18T10:00:00+0000",
            " 2026-12-18T10:00:00Z\n",
            "Fri, 18 Dec 2026 10:00:00 GMT",
            "2026-12-18T12:00:00+02:00",
        ):
            self.assertEqual(feeds.when(text), datetime(2026, 12, 18, 10, tzinfo=timezone.utc), text)
        self.assertIsNone(feeds.when("last week"))

    def test_a_repo_gives_its_full_releases_and_links_to_itself(self):
        def release(*tags):
            return (
                '<feed xmlns="http://www.w3.org/2005/Atom">'
                + "".join(
                    f'<entry><title>{t}</title><link href="https://github.com/acme/kit/releases/tag/{t}"/><content>see github.com/a/b</content></entry>'
                    for t in tags
                )
                + "</feed>"
            )

        source = {"name": "acme/kit", "url": "https://github.com/acme/kit/releases.atom"}
        with mock.patch.object(
            feeds,
            "get",
            lambda url, timeout=0: (
                release("v2.0.0-beta.1", "rust-v2.0.0-alpha", "v2.0-canary.4", "v1.10.0rc1", "v1.9.0"),
                url,
            ),
        ):
            self.assertEqual([(i["title"], i["repos"]) for i in feeds.read(source)], [("v1.9.0", ["acme/kit", "a/b"])])
        with mock.patch.object(feeds, "get", lambda url, timeout=0: (release("v0.2-beta", "v0.1-beta"), url)):
            self.assertEqual([i["title"] for i in feeds.read(source)], ["v0.2-beta", "v0.1-beta"])

    def test_markup_in_a_feed_becomes_plain_text(self):
        i = self.collect(rss(1, body="&lt;script&gt;x()&lt;/script&gt;&lt;b&gt;hi&lt;/b&gt;"))[0][0]
        self.assertEqual(i["about"], "hi")

    def test_a_post_without_a_title_goes_by_its_first_words(self):
        i = self.collect(rss(1, body="Just shipped a new version").replace("<title>t1</title>", ""))[0][0]
        self.assertEqual(i["title"], "Just shipped a new version")


class Channels(unittest.TestCase):
    """YouTube, pretended: its search gives the channels in this order, and every other page belongs to the first one."""

    def channel(self, text, *found):
        ids = {"UC" + chr(97 + n) * 22: c for n, c in enumerate(found)}

        def get(url, timeout=0):
            self.asked.append(url)
            if "feeds/" in url:
                return (
                    f'<feed xmlns="http://www.w3.org/2005/Atom"><title>{ids[url[-24:]][0]}</title><entry><published>{NOW.isoformat()}</published></entry></feed>',
                    url,
                )
            rows = "".join(
                f'"channelRenderer":{{"channelId":"{uc}","title":{{"simpleText":{json.dumps(name)}}},"more":1,"canonicalBaseUrl":"/{handle}"}}'
                for uc, (name, handle) in ids.items()
            )
            return rows + f'"externalId":"{next(iter(ids), "")}" "channelId":"{next(iter(ids), "")}"', url

        self.asked = []
        with mock.patch.object(feeds, "get", get):
            return feeds.channel(text)

    def test_by_name_handle_link_or_video(self):
        for text, where in (
            ("Nick Saraev", "results?search_query=Nick+Saraev"),
            ("@nicksaraev", "/@nicksaraev"),
            ("https://www.youtube.com/@nicksaraev/videos?x=1", "/@nicksaraev"),
            ("https://youtube.com/c/Nick", "/c/Nick"),
            ("https://youtube.com/shorts/jBY5zEU2osg", "watch?v=jBY5zEU2osg"),
            ("https://www.youtube.com/live/jBY5zEU2osg?si=x", "watch?v=jBY5zEU2osg"),
            ("https://youtu.be/jBY5zEU2osg", "watch?v=jBY5zEU2osg"),
            ("UC" + "a" * 22, "channel_id=UCaaa"),
        ):
            self.assertEqual(
                self.channel(text, ("Nick Saraev", "@nicksaraev")),
                {"name": "Nick Saraev", "id": "UC" + "a" * 22, "last": "2026-12-19"},
            )
            self.assertIn(where, self.asked[0])

    def test_a_name_finds_a_channel_that_is_called_that(self):
        other = ("Kurzgesagt – In a Nutshell", "@kurzgesagt")
        for text, name, handle in (
            ("Theo t3.gg", "Theo - t3\u2024gg", "@theo"),
            ("andrey karpaty", "Andrej Karpathy", "@karpathy"),
            ("lex fridman podcast", "Lex Fridman", "@lexfridman"),
            ("the primeagen", "The PrimeTime", "@ThePrimeTimeagen"),
            ("matt wolfe future tools", "Matt Wolfe", "@mreflow"),
        ):
            self.assertEqual(self.channel(text, other, (name, handle))["name"], name)
        self.assertEqual(self.channel("mkbhd", ("Marques Brownlee", "@mkbhd"))["name"], "Marques Brownlee")
        self.assertEqual(self.channel("3b1b", ("3Blue1Brown", "@3blue1brown"))["name"], "3Blue1Brown")

    def test_anything_else_is_not_guessed_at(self):
        for text in ("not a url at all", "reddit claudeai", "!!!"):
            with self.assertRaisesRegex(ValueError, "No YouTube channel by that name, try its link"):
                self.channel(text, ("not Otzdarva", "@notOtzdarva"), ("Nick Saraev", "@nicksaraev"))
        with (
            mock.patch.object(feeds, "get", side_effect=urllib.error.HTTPError("u", 404, "x", {}, None)),
            self.assertRaisesRegex(ValueError, "There's no YouTube channel there"),
        ):
            feeds.channel("https://www.youtube.com/playlist?list=PL1")


NEWS = """<title>Newsroom \\ Acme</title><nav><a href="/news/agents-for-your-whole-team">Agents for your whole team</a></nav><p>Latest news, December 19, 2026</p>
<h1><a href="/news">All of our news</a></h1>
<a href="/news/launch"><img></a><a href="/news/launch"><h3>Our <span>N</span>ew model is here</h3></a><a href="/news/launch"><p>Better at long jobs, see github.com/acme/kit</p></a>
<a href="/news/announcements">Announcements</a><time>Dec 17, 2026</time>
<a href="https://www.acme.test/news/agents?utm_source=x#top"><time datetime="2026-12-10T09:00Z">Dec 10</time><span>\u00b7</span><svg><title>Arrow to the right</title></svg><p>Agents that finish the job</p><p>Team Acme, 5 min</p></a>
<a href="/research/how-we-test-models"><p>Notes from the lab</p><h3>How we test models</h3></a> 2 December 2026
<a href="/news/page/2">Older posts from us</a><a href="/news/launch"><script>track("x y z")</script>Read more</a>
<a href="/careers-at-our-company">Careers at our company</a><a href="https://other.test/news/their-own-big-story"><h3>Their own big story</h3></a>
<footer><a href="/news/terms-of-use">Terms of use here</a></footer>"""


class Pages(unittest.TestCase):
    """A page without a feed is watched for new links."""

    def titles(self, html, url="https://acme.test/news", at=None):
        return [i["title"] for i in feeds.posts(feeds.Page(html, at or url), url, "Acme")]

    def test_only_links_that_look_like_posts_in_page_order(self):
        got = feeds.posts(feeds.Page(NEWS, "https://acme.test/news"), "https://acme.test/news", "Acme")
        self.assertEqual(
            [(i["title"], i["url"]) for i in got],
            [
                ("Our New model is here", "https://acme.test/news/launch"),
                ("Agents that finish the job", "https://www.acme.test/news/agents"),
                ("How we test models", "https://acme.test/research/how-we-test-models"),
            ],
        )
        self.assertEqual(
            (got[0]["about"], got[0]["repos"], got[0]["source"]),
            ("Better at long jobs, see github.com/acme/kit", ["acme/kit"], "Acme"),
        )

    def test_posts_without_headings_count_when_there_is_nothing_better(self):
        issues = "".join(
            f'<a href="/ai/2026-12-{d}"><div>Dec {d}, 2026</div><div>Models, agents and prices</div></a>'
            for d in (18, 17, 16)
        )
        self.assertEqual(
            self.titles(issues + '<a href="/refer">Refer a friend, get swag</a>', "https://acme.test/ai/archives"),
            ["Models, agents and prices"] * 3,
        )
        menu = "".join(f'<a href="/{w}-for-your-team">{w} for your team</a>' for w in ("chat", "agents", "search"))
        self.assertEqual(self.titles(menu, "https://acme.test/"), [])  # on a front page they're more likely products
        self.assertEqual(len(self.titles(menu.replace('m">', 'm"><h2>'), "https://acme.test")), 3)

    def test_a_short_title_counts_in_a_heading_or_next_to_a_date(self):
        self.assertEqual(
            self.titles(
                '<a href="/news/a"><h3>Voxtral 3</h3></a><a href="/news/b"><p>Next.js 16.5</p></a><a href="/news/c"><h3>Learn the basics of agents</h3></a><a href="/news/d"><h3>Read more</h3></a>'
            ),
            ["Voxtral 3", "Learn the basics of agents"],
        )
        card = '<a href="/news/a"><time datetime="2026-11-10">Nov 10</time><span>product</span><p>Introducing Projects</p><p>Al &amp; Fred</p></a><a href="/news/policy">Policy</a><time>Nov 9, 2026</time>'
        self.assertEqual(self.titles(card), ["Introducing Projects"])
        self.assertEqual(
            self.titles(
                '<a href="/news/a"><p>Product</p><p>Grok 4</p><time datetime="2025-07-09">Jul 2025</time></a><a href="/news/b">Read the announcement</a><a href="/news/c"><h3>Read the full article</h3></a>'
            ),
            ["Grok 4"],
        )

    def test_dates_and_labels_are_not_part_of_a_title(self):
        self.assertEqual(
            self.titles(
                '<a href="/news/a">What is a harness? Oct 22, 2026</a><a href="/news/b"><span>Read post: Grok four is out</span></a>'
            ),
            ["What is a harness?", "Grok four is out"],
        )
        self.assertEqual(
            self.titles('<a href="/news/a">Old models deprecated on December 18, 2026</a>'),
            ["Old models deprecated on December 18, 2026"],
        )

    def test_a_label_for_screen_readers_counts_only_when_the_link_has_no_text(self):
        html = '<a href="/news/a" aria-label="Read full article: One small step"><img></a><a href="/news/a">One small step</a><a href="/news/b" aria-label="Read Two giant leaps ahead"><img></a><a href="/news/c" aria-label="Next page"><img></a>'
        got = feeds.posts(feeds.Page(html, "https://acme.test/news"), "https://acme.test/news", "Acme")
        self.assertEqual(
            [(i["title"], i["about"]) for i in got], [("One small step", ""), ("Two giant leaps ahead", "")]
        )

    def test_a_page_that_moves_every_day_is_still_read_by_its_own_address(self):
        self.assertEqual(
            self.titles(
                '<a href="/papers/2612.1"><h3>Agents in a lab</h3></a>',
                "https://acme.test/papers",
                "https://acme.test/papers/date/2026-12-18",
            ),
            ["Agents in a lab"],
        )

    def test_the_latest_date_needs_a_few_dates_and_none_from_the_future(self):
        def newest(*dates):
            html = "".join(
                f'<a href="/news/{n}"><h3>The story of {n}</h3></a><time>{d}</time>' for n, d in enumerate(dates)
            )
            last = feeds.newest(
                feeds.posts(feeds.Page(html, "https://acme.test/news"), "https://acme.test/news", "Acme")
            )
            return last and last.date().isoformat()

        self.assertEqual(newest("Dec 1, 2099", "3 November 2026", "Oct. 2, 2026", "2026-09-01"), "2026-11-03")
        self.assertIsNone(newest("Jan 5, 2021", "", ""))  # more likely when the company began

    def test_a_watched_page_gives_what_is_new_on_it(self):
        with mock.patch.object(feeds, "get", lambda url, timeout=0: (NEWS, url)):
            items, bad, latest = feeds.collect(
                {"feeds": [{"name": "Acme", "url": "https://acme.test/news", "watch": True}]},
                {"https://acme.test/news/launch"},
                now=NOW,
            )
        self.assertEqual(
            ([i["title"] for i in items], bad, latest),
            (["Agents that finish the job", "How we test models"], {}, {"Acme": "2026-12-17"}),
        )


if __name__ == "__main__":
    unittest.main()
