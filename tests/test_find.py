import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

from app import feeds, find, net


def ago(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def feed(title, *links, days=1):
    return (
        f"<rss><channel><title>{title}</title>"
        + "".join(
            f"<item><title>A post</title><link>{link}</link><pubDate>{ago(days):%a, %d %b %Y %H:%M:%S GMT}</pubDate></item>"
            for link in links
        )
        + "</channel></rss>"
    )


def releases(*tags, kind="releases/tag", days=1):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><id>tag:github.com,2008:https://github.com/Acme/Kit/x</id><title>Release notes from Kit</title>'
        + "".join(
            f'<entry><title>{t}</title><link rel="alternate" href="https://github.com/Acme/Kit/{kind}/{t}"/><updated>{ago(days).isoformat()}</updated></entry>'
            for t in tags
        )
        + "</feed>"
    )


def posts(path, n):
    return "".join(f'<a href="{path}/{k}"><h3>The story of number {k}</h3></a>' for k in range(1, n + 1))


def refused(code=403):
    return urllib.error.HTTPError("u", code, "x", {}, None)


class Find(unittest.TestCase):
    def found(self, text, web):
        """What `text` becomes on a pretend web. An address that isn't in it is a 404."""

        def get(url, timeout=0):
            self.asked.append(url)
            page = web.get(url.rstrip("/"), refused(404))
            if isinstance(page, Exception):
                raise page
            return page if isinstance(page, tuple) else (page, url)

        self.asked = []
        with mock.patch.object(feeds, "get", get):
            return find.find(text)

    def feed_for(self, text, web):
        where, source, old = self.found(text, web)
        self.assertEqual((where, old, "watch" in source), ("feeds", [], False))
        return source["url"]

    def says(self, text, web=None):
        with self.assertRaises(ValueError) as e:
            self.found(text, web or {})
        return str(e.exception)

    def test_an_address_that_is_a_feed(self):
        web = {"https://acme.test/all.xml": feed("Acme Blog", "https://acme.test/a")}
        for text in (
            "acme.test/all.xml",
            " https://acme.test/all.xml ",
            "Acme https://acme.test/all.xml",
            "<https://acme.test/all.xml>",
        ):
            where, source, old = self.found(text, web)
            self.assertEqual(
                (where, source["name"], source["url"], source["last"], old),
                ("feeds", "Acme Blog", "https://acme.test/all.xml", ago(1).date().isoformat(), []),
            )

    def test_the_feed_a_page_names_nearest_to_that_page_and_not_the_comments(self):
        head = '<link rel=alternate type=application/rss+xml href="/ai/comments/feed"><link rel="alternate" type="application/rss+xml" href="/feed"><link href=/ai/feed type="application/rss+xml" rel="alternate">'
        web = {
            "https://acme.test/ai": head,
            "https://acme.test/ai/comments/feed": feed("Newest comments", "c"),
            "https://acme.test/feed": feed("All", "a"),
            "https://acme.test/ai/feed": feed("AI", "b"),
        }
        self.assertEqual(self.feed_for("acme.test/ai", web), "https://acme.test/ai/feed")

    def test_the_usual_places_are_tried_even_when_the_page_is_closed(self):
        self.assertEqual(
            self.feed_for("acme.test", {"https://acme.test": refused(), "https://acme.test/feed": feed("Acme", "a")}),
            "https://acme.test/feed",
        )
        self.assertEqual(
            self.feed_for(
                "acme.test/blog",
                {
                    "https://acme.test/blog": "<p>hi",
                    "https://acme.test/blog/rss.xml": (feed("Acme", "a"), "https://acme.test/atom"),
                },
            ),
            "https://acme.test/atom",
        )
        self.assertEqual(
            self.feed_for(
                "acme.test/blog", {"https://acme.test/blog": refused(), "https://acme.test/feed.xml": feed("Acme", "a")}
            ),
            "https://acme.test/feed.xml",
        )

    def test_a_feed_for_the_whole_site_has_to_fit_the_page(self):
        page = posts("/ai", 4)
        fits, other = (
            feed("Acme", "https://www.acme.test/ai/1/", "https://acme.test/ai/2"),
            feed("Acme", "https://acme.test/food/1", "https://acme.test/food/2"),
        )
        self.assertEqual(
            self.feed_for("acme.test/ai", {"https://acme.test/ai": page, "https://acme.test/rss": fits}),
            "https://acme.test/rss",
        )
        self.assertEqual(
            self.found("acme.test/ai", {"https://acme.test/ai": page, "https://acme.test/rss": other})[1]["url"],
            "https://acme.test/ai",
        )
        latest = '<nav><a href="/food/1">Soup of the day</a><a href="/food/2">Bread of the day</a></nav>'
        self.assertEqual(
            self.found("acme.test/ai", {"https://acme.test/ai": latest + page, "https://acme.test/rss": other})[1][
                "url"
            ],
            "https://acme.test/ai",
        )

    def test_a_topic_page_that_only_names_the_whole_sites_feed(self):
        head, everything = (
            '<link rel="alternate" type="application/rss+xml" href="/feed/rss">',
            feed("Acme", "https://acme.test/films/1", "https://acme.test/food/2"),
        )
        web = {
            "https://acme.test/tag/ai": head + posts("/story/a-long-story", 4).replace("story/", "story-"),
            "https://acme.test/feed/rss": everything,
        }
        self.assertEqual(self.found("acme.test/tag/ai", web)[1]["url"], "https://acme.test/tag/ai")
        # better than nothing
        self.assertEqual(
            self.feed_for("acme.test/tag/ai", {**web, "https://acme.test/tag/ai": head}), "https://acme.test/feed/rss"
        )
        self.assertEqual(
            self.found(
                "acme.test/tag/ai", {**web, "https://acme.test/tag/ai/rss": (everything, "https://acme.test/rss/all")}
            )[1]["url"],
            "https://acme.test/tag/ai",
        )
        self.assertEqual(
            self.feed_for("acme.test/blog", {**web, "https://acme.test/blog": head + posts("/blog", 4)}),
            "https://acme.test/feed/rss",
        )

    def test_a_page_without_a_feed_is_watched_and_only_its_first_8_posts_are_new(self):
        where, source, old = self.found(
            "www.acme.test/news", {"https://www.acme.test/news": "<title>Newsroom \\ Acme</title>" + posts("/news", 10)}
        )
        self.assertEqual(
            (where, source, old),
            (
                "feeds",
                {
                    "name": "Acme",
                    "title": "Newsroom \\ Acme",
                    "url": "https://www.acme.test/news",
                    "last": None,
                    "watch": True,
                },
                ["https://www.acme.test/news/9", "https://www.acme.test/news/10"],
            ),
        )

    def test_a_landing_page_leads_to_its_news_or_its_archive(self):
        web = {
            "https://acme.test": '<nav><a href="https://blog.acme.test">Blog</a><a href="/news">News</a></nav>'
            + posts("/why-acme-is-great", 5),
            "https://acme.test/news": posts("/news", 3),
        }
        self.assertEqual(self.found("acme.test", web)[1]["url"], "https://acme.test/news")
        self.assertEqual(
            self.feed_for(
                "acme.test", {**web, "https://acme.test/news": refused(), "https://blog.acme.test": feed("Acme", "a")}
            ),
            "https://blog.acme.test",
        )
        web = {
            "https://acme.test/ai": '<a href="https://blog.acme.test">Blog</a><a href="/news">News</a><a href="/ai/archives">one daily email</a>',
            "https://blog.acme.test": feed("Other", "a"),
            "https://acme.test/news": feed("Company", "a"),
            "https://acme.test/ai/archives": posts("/ai", 3).replace("/ai/", "/ai/2026-12-1"),
        }
        self.assertEqual(self.found("acme.test/ai", web)[1]["url"], "https://acme.test/ai/archives")
        web = {
            "https://acme.test/news": '<a href="/news/archive">Archive</a>' + posts("/news", 3),
            "https://acme.test/news/archive": posts("/news/archive", 9),
        }
        for read in ("https://acme.test/news", "https://acme.test/news/archive"):  # a page that is a list stays itself
            self.assertEqual(self.found(read, web)[1]["url"], read)
        web = {
            "https://acme.test": ('<a href="/news">News</a><a href="http://[broken">x</a>', "https://other.test/"),
            "https://other.test/news": "<title>News | Acme of the North</title>" + posts("/news", 3),
        }
        self.assertEqual(self.found("acme.test", web)[1]["name"], "Acme of the North")  # by the address that was typed
        products = "".join(f'<a href="/en/product/{n}"><p>The product number {n}</p></a>' for n in range(9))
        web = {
            "https://acme.test": ('<a href="/news">News</a>' + products, "https://acme.test/en/home"),
            "https://acme.test/news": posts("/news", 3),
        }
        self.assertEqual(self.found("acme.test", web)[1]["url"], "https://acme.test/news")
        self.assertEqual(
            self.says("acme.test", {"https://acme.test": (products, "https://acme.test/en")}),
            "Found no posts there, try its blog or news page",
        )

    def test_an_article_leads_to_the_list_it_is_from(self):
        more = posts("/news/read-this-too", 3).replace("too/", "too-")
        web = {
            "https://acme.test/news/ipo-close": more,
            "https://acme.test/research/how-we-test-models": more,
            "https://acme.test/p/the-year-we-shipped": "<p>hi",
            "https://acme.test/research/2612.28817": "<p>hi",
            "https://acme.test/news": posts("/news", 5),
            "https://acme.test/research": posts("/research", 5),
            "https://acme.test": posts("/p/a-long-story", 4).replace("story/", "story-"),
            "https://acme.test/news/announcements": posts("/news/a-long-story", 12).replace("story/", "story-"),
            "https://acme.test/news/topic/product": posts("/news/a-long-story", 5).replace("story/", "story-"),
        }
        for typed, read in (
            ("news/ipo-close", "/news"),
            ("research/how-we-test-models", "/research"),
            ("p/the-year-we-shipped", ""),
            ("research/2612.28817", "/research"),
            ("news/announcements", "/news/announcements"),
            ("news/topic/product", "/news/topic/product"),
        ):
            self.assertEqual(self.found("acme.test/" + typed, web)[1]["url"].rstrip("/"), "https://acme.test" + read)
        self.assertEqual(
            self.says("acme.test/news/ipo-close", {"https://acme.test/news/ipo-close": more}),
            "Found no posts on that page",
        )
        # an old feed nobody uses, or one with this article's comments, doesn't get in the way
        web = {
            **web,
            "https://acme.test/atom.xml": feed("Old", "a", days=500),
            "https://acme.test/news/ipo-close/feed": feed("Comments on: IPO", "c"),
        }
        self.assertEqual(self.found("acme.test/news/ipo-close", web)[1]["url"], "https://acme.test/news")
        self.assertNotIn("https://acme.test/news/ipo-close/feed", self.asked)
        self.assertIsNone(
            self.found("acme.test/all.xml", {"https://acme.test/all.xml": feed("Acme", "a")})[1].get("watch")
        )
        self.assertEqual(
            self.says("acme.test/c.xml", {"https://acme.test/c.xml": feed("Comments on: IPO", "c")}),
            "Found no posts there, try its blog or news page",
        )

    def test_a_feed_nobody_has_used_for_a_year_is_not_worth_adding(self):
        old = feed("Acme", "a", days=500)
        self.assertEqual(
            self.says("acme.test/feed", {"https://acme.test/feed": old}),
            f"Nothing new from Acme since {ago(500):%B %Y}",
        )
        self.assertEqual(
            self.found(
                "acme.test/news", {"https://acme.test/news": posts("/news", 3), "https://acme.test/news/feed": old}
            )[1]["url"],
            "https://acme.test/news",
        )
        self.assertEqual(
            self.says("acme.test/@me", {"https://acme.test/@me": refused(), "https://acme.test/feed/@me": old}),
            f"Nothing new from Acme since {ago(500):%B %Y}",
        )
        self.assertEqual(
            self.says(
                "acme.test/@me",
                {
                    "https://acme.test/@me": "<p>hi",
                    "https://acme.test/feed/@me": old,
                    "https://acme.test": posts("/p/a-long-story", 4).replace("story/", "story-"),
                },
            ),
            f"Nothing new from Acme since {ago(500):%B %Y}",
        )

    def test_places_that_cannot_be_read_are_named(self):
        for text, name in (
            ("x.com/AnthropicAI", "X"),
            ("https://twitter.com/a", "X"),
            ("https://www.linkedin.com/company/anthropic", "LinkedIn"),
            ("instagram.com/a", "Instagram"),
            ("https://www.tiktok.com/@a", "TikTok"),
            ("discord.gg/abc", "Discord"),
            ("r/ClaudeAI", "Reddit"),
            ("https://old.reddit.com/r/LocalLLaMA/", "Reddit"),
        ):
            self.assertEqual(self.says(text), f"{name} doesn't let other apps read it")
            self.assertEqual(self.asked, [])

    def test_what_cannot_be_added_gets_one_plain_sentence(self):
        page = "https://acme.test/x"
        self.assertEqual(self.says("acme.test/x"), "There's no page at that address")
        self.assertEqual(
            self.says("acme.test/x", {page: OSError("getaddrinfo failed")}), "acme.test couldn't be reached"
        )
        self.assertEqual(self.says("acme.test/x", {page: ValueError("'ascii' codec")}), "acme.test couldn't be reached")
        self.assertEqual(self.says("acme.test/x", {page: refused()}), "acme.test won't let Radar read it")
        self.assertEqual(
            self.says(
                "acme.test/x",
                {page: refused(), "https://acme.test": posts("/p/a-long-story", 4).replace("story/", "story-")},
            ),
            "acme.test won't let Radar read it",
        )
        deep = ["https://acme.test" + "/a" * n + "/how-we-built-it" for n in range(1, 20)] + [
            "https://acme.test" + "/a-long-address" * n for n in range(1, 20)
        ]
        self.says(deep[-1][8:], dict.fromkeys(deep, "<p>hi"))
        self.assertLess(len(set(self.asked) & set(deep)), 7)  # it gives up instead of climbing for minutes
        menu = '<a href="/terms-of-our-service">Terms of our service</a>'
        self.assertEqual(
            self.says("acme.test", {"https://acme.test": menu}), "Found no posts there, try its blog or news page"
        )
        for name in ("x", "pricing", "list/cs.AI"):  # not swapped for something nobody asked for
            self.assertEqual(
                self.says(
                    "acme.test/" + name,
                    {
                        "https://acme.test/" + name: menu,
                        "https://acme.test": posts("/p/a-long-story", 4).replace("story/", "story-"),
                    },
                ),
                "Found no posts there, try its blog or news page",
            )
        self.assertEqual(
            self.says("acme.test/en/news", {"https://acme.test/en/news": menu}), "Found no posts on that page"
        )
        self.assertEqual(
            self.says("acme.test/x", {page: "<![weird[ <a href='/x/1'>"}),
            "Found no posts there, try its blog or news page",
        )
        with mock.patch.object(feeds, "Page", side_effect=AssertionError("odd markup")):
            self.assertEqual(self.says("acme.test/x", {page: "<p>hi"}), "That couldn't be read")
        for text in ("http://[acme", "https://"):
            self.assertEqual(self.says(text), "That doesn't look like an address")
        self.assertEqual(self.says(" "), "Type a name or an address")

    def test_an_address_on_your_own_network_gets_one_plain_sentence(self):
        for text, host in (
            ("http://localhost:3000/feed", "localhost:3000"),
            ("localhost:3000/feed", "localhost:3000"),
            ("192.168.1.10/feed", "192.168.1.10"),
            ("https://10.0.0.1", "10.0.0.1"),
            ("nas.local/rss", "nas.local"),
        ):
            with (
                mock.patch.object(feeds, "get", side_effect=urllib.error.URLError(net.Private(host))),
                self.assertRaises(ValueError) as e,
            ):
                find.find(text)
            self.assertEqual(str(e.exception), f"{host} is on your own network, which Radar doesn't read")

    def test_a_repo_is_followed_by_its_releases_or_else_its_changes(self):
        for text in (
            "github.com/acme/kit",
            "https://www.github.com/acme/kit/blob/main/README.md",
            "https://github.com/acme/kit.git",
            "acme/kit",
        ):
            web = {"https://github.com/acme/kit/releases.atom": releases("v1")}
            self.assertEqual(
                self.found(text, web),
                (
                    "feeds",
                    {
                        "name": "Acme/Kit",
                        "url": "https://github.com/Acme/Kit/releases.atom",
                        "last": ago(1).date().isoformat(),
                    },
                    [],
                ),
            )
        changes = releases("abc", kind="commit")
        for none in (releases(), releases("v0", days=500)):
            self.assertEqual(
                self.feed_for(
                    "acme/kit",
                    {
                        "https://github.com/acme/kit/releases.atom": none,
                        "https://github.com/acme/kit/commits.atom": changes,
                    },
                ),
                "https://github.com/Acme/Kit/commits.atom",
            )
        for gone in ({}, {"https://github.com/acme/none/releases.atom": refused(410)}):
            self.assertEqual(self.says("github.com/acme/none", gone), "There's no public repo called acme/none")
        self.assertEqual(self.says("github.com/acme"), "Add one repo, like github.com/openai/codex")

    def test_the_two_searches_come_back_by_name(self):
        for text in ("Hacker News", "hn", "news.ycombinator.com", "https://news.ycombinator.com/newest"):
            self.assertEqual(self.found(text, {}), ("hacker_news", None, []))
        for text in ("GitHub", "github.com", "https://github.com/"):
            self.assertEqual(self.found(text, {}), ("github", None, []))

    def test_everything_else_is_a_youtube_channel(self):
        with mock.patch.object(feeds, "channel", lambda text: {"name": text, "last": None}):
            for text in (
                "Nick Saraev",
                "@Fireship",
                "https://www.youtube.com/@Fireship/videos",
                "https://youtu.be/uFvj6YJ5myQ",
                "m.youtube.com/@Fireship",
                "UC" + "a" * 22,
                "Theo t3.gg",
            ):
                self.assertEqual(self.found(text, {})[0], "youtube")

    def test_a_channel_that_stopped_or_cannot_be_reached(self):
        with mock.patch.object(feeds, "channel", lambda text: {"name": "Asdf", "id": "UC1", "last": "2019-05-18"}):
            self.assertEqual(self.says("asdf"), "Nothing new from Asdf since May 2019")
        with mock.patch.object(feeds, "channel", side_effect=OSError("x")):
            self.assertEqual(self.says("Nick Saraev"), "YouTube couldn't be reached")

    def test_names_are_short(self):
        for title, host, name in (
            ("AI News &amp; Artificial Intelligence | TechCrunch", "techcrunch.com", "TechCrunch"),
            ("Newsroom \\ Anthropic", "www.anthropic.com", "Anthropic"),
            ("Product Hunt — The best new products, every day", "www.producthunt.com", "Product Hunt"),
            ("DEV Community: ai", "dev.to", "DEV Community"),
            ("AI - Ars Technica", "arstechnica.com", "Ars Technica"),
            ("OpenAI News", "openai.com", "OpenAI News"),
            ("LangChain Blog", "www.langchain.com", "LangChain Blog"),
            ("BBC News - Tech", "www.bbc.co.uk", "BBC News"),
            ("Lil'Log", "lilianweng.github.io", "Lil'Log"),
            ("News: Research, Product &amp; Company Updates | Something Else Entirely", "a1.test", "a1.test"),
            ("", "acme.test", "acme.test"),
            ("blog", "www.t3.gg", "t3.gg"),
            ("AI", "blog.google", "blog.google"),
            ('Hacker News - Newest: "claude code"', "hnrss.org", 'Hacker News - Newest: "claude code"'),
        ):
            self.assertEqual(find.short(title, host), name)


if __name__ == "__main__":
    unittest.main()
