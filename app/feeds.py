"""Free collection: RSS, web pages, YouTube, Hacker News and GitHub. No AI here. A source that fails or goes quiet is reported, never skipped silently."""

import collections
import concurrent.futures
import difflib
import html
import json
import re
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import net

UA = net.UA
A, M = "{http://www.w3.org/2005/Atom}", "{http://search.yahoo.com/mrss/}"
REPO = re.compile(r"github\.com/([\w.-]+/[\w.-]+)")
CHANNEL = re.compile(
    r'"channelRenderer":\{"channelId":"(UC[\w-]{22})","title":\{"simpleText":"((?:[^"\\]|\\.)*)"\}.{0,4000}?"canonicalBaseUrl":"([^"]*)"'
)
STALE_DAYS = 45
MOST = 40  # new posts from one source in one scan, so a busy one doesn't drown out the rest
BIGGEST = 6_000_000
# tags that sit inside a sentence; any other tag starts a new piece of text
INLINE = {
    "abbr",
    "b",
    "cite",
    "code",
    "em",
    "font",
    "i",
    "kbd",
    "mark",
    "q",
    "s",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "u",
    "wbr",
}
INDEXES = {
    "tag",
    "tags",
    "topic",
    "topics",
    "category",
    "categories",
    "author",
    "authors",
    "page",
    "search",
    "team",
    "legal",
}
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
PREVIEW = re.compile(r"alpha|beta|nightly|canary|preview|insider|[-.\d]rc[-.\d]|\d[ab]\d+$|[-.](pre|dev)\b", re.I)
# link texts that say nothing: "Read more", "Read the full article", or only a month
NOTHING = re.compile(
    rf"(?:read|see|view|learn|show|load) (?:more|all)\b|(?:read|see|view) (?:the )?(?:full )?(?:article|post|story|announcement)$|({'|'.join(MONTHS)})[a-z]*\.? 20\d\d$",
    re.I,
)
DATE = re.compile(
    rf"({'|'.join(MONTHS)})[a-z]*\.? (\d{{1,2}}),? (20\d\d)|(\d{{1,2}}) ({'|'.join(MONTHS)})[a-z]*\.? (20\d\d)|(20\d\d)-(\d\d)-(\d\d)",
    re.I,
)


def decode(data):
    if data[:2] == b"\x1f\x8b":  # some sites zip it without being asked
        data = zlib.decompressobj(31).decompress(data, BIGGEST)
    return data.decode("utf-8", "replace")


def get(url, timeout=25):
    """The text at an address, and the address it ended up at. Some servers send a little at a time for ever, so it stops after a while."""
    data = bytearray()
    with net.ask(url, timeout) as r:
        end = time.monotonic() + timeout
        while len(data) < BIGGEST:
            more = r.read1(BIGGEST - len(data))
            if not more:
                break
            data += more
            if time.monotonic() > end:
                raise TimeoutError("Still sending")
        return decode(data), r.geturl()


def fetch(url, timeout=25):
    return get(url, timeout)[0]


def plain(text, limit=400):
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(text)))
    return re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", text)).strip()[:limit]


def repos_in(text):
    return list(dict.fromkeys(r[:-4] if r.endswith(".git") else r.rstrip(".") for r in REPO.findall(text or "")))[:8]


def when(s):
    iso = re.sub(r"\.\d+", "", (s or "").strip()).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", iso))  # Python 3.9 is strict about these
    except ValueError:
        try:
            d = parsedate_to_datetime(s)
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse(xml, source):
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", xml[:2000], re.I):
        raise ValueError("not a feed")
    root = ET.fromstring(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml))
    out = []
    if root.tag == A + "feed":
        for e in root.findall(A + "entry"):
            link = next(
                (el.get("href", "") for el in e.findall(A + "link") if el.get("rel") in (None, "alternate")), ""
            )
            body = (
                e.findtext(f"{M}group/{M}description") or e.findtext(A + "content") or e.findtext(A + "summary") or ""
            )
            out.append((link, e.findtext(A + "title"), body, e.findtext(A + "published") or e.findtext(A + "updated")))
    else:
        for e in root.iter("item"):
            out.append(
                (e.findtext("link") or "", e.findtext("title"), e.findtext("description") or "", e.findtext("pubDate"))
            )
    return [
        {
            "source": source,
            "title": plain(t, 200) or plain(b, 100),
            "url": u.strip(),
            "about": plain(b),
            "repos": repos_in(b),
            "date": when(d),
        }
        for u, t, b, d in out
    ]


def newest(items):
    return max((d for d in (i["date"] or i.get("near") for i in items) if d), default=None)


class Page(HTMLParser):
    """A web page: its title, the feeds it names, and its links with the text on them. `at` is its address."""

    def __init__(self, text, at):
        super().__init__()
        self.at, self.title, self.named, self.links, self.link, self.inside = (
            at,
            "",
            [],
            [],
            None,
            collections.Counter(),
        )
        self.feed(re.sub(r"<!\[[^>]*>", " ", text))  # Python 3.9 gives up on a <![ it doesn't know
        self.close()

    def within(self, *tags):
        return any(self.inside[t] for t in tags)

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        self.inside[tag] += 1
        try:
            to = urljoin(self.at, a["href"].strip())
        except (KeyError, ValueError):  # no address, or a broken one
            to = ""
        if tag == "a" and to:
            self.link = {
                "url": to,
                "menu": self.within("nav", "footer"),
                "head": "",
                "pieces": [],
                "label": a.get("aria-label", ""),
                "dates": [],
                "dated": False,
            }
            self.links.append(self.link)
        elif (
            tag == "link"
            and "alternate" in a.get("rel", "").lower()
            and re.search(r"(rss|atom)\+xml", a.get("type", ""), re.I)
        ):
            self.named.append((to, a.get("title", "")))
        elif tag == "time":
            self.note_dates(a.get("datetime", ""))
        self.cut(tag)

    def handle_endtag(self, tag):
        self.cut(tag)
        self.inside[tag] = max(0, self.inside[tag] - 1)
        if tag == "a":
            self.link = None

    def cut(self, tag):
        if self.link and tag not in INLINE:
            self.link["pieces"].append("")
            self.link["head"] += " "

    def handle_data(self, text):
        if self.within("script", "style", "svg", "noscript", "template"):
            return
        if self.within("title"):
            self.title += text
        self.note_dates(text)
        if self.link:
            self.link["pieces"][-1] += text
            if self.within("h1", "h2", "h3", "h4", "h5", "h6"):
                self.link["head"] += text

    def note_dates(self, text):
        """Dates go with the link they're in or after, so one above the first post isn't taken for a post's."""
        for m in DATE.findall(text if self.links else ""):
            self.links[-1]["dated"] = self.links[-1]["dated"] or bool(self.link)
            try:
                y, mon, d = (m[2], m[0], m[1]) if m[0] else (m[5], m[4], m[3]) if m[4] else m[6:]
                self.links[-1]["dates"].append(
                    datetime(
                        int(y),
                        int(mon) if mon.isdigit() else MONTHS.index(mon.lower()) + 1,
                        int(d),
                        tzinfo=timezone.utc,
                    )
                )
            except ValueError:
                pass


def site(u):
    return u.netloc.lower().replace("www.", "", 1)


def slug(part):
    """Whether part of an address is long and readable, the way a post's is: how-we-built-it, or 2026-12-18."""
    return len(re.findall(r"[^\W_]+", part)) >= 3


def wording(text, label=False):
    """A piece of link text without the date or the "Read post:" around it, and nothing for "Read more"."""
    text = re.sub(
        rf"^(?:{DATE.pattern})|(?<! on)(?<! by)(?<! until) (?:{DATE.pattern})$",
        " ",
        re.sub(r"\s+", " ", text).strip(),
        flags=re.I,
    ).strip(" ,|\u00b7\u2022-")
    text = re.sub(
        r"^(?:read|post link to)\b(?: (?:more|full|post|article|about))*" + (":? " if label else ": "),
        "",
        text,
        flags=re.I,
    )
    return "" if NOTHING.match(text) else plain(text, 200)


def words(text):
    return sum(bool(re.search(r"\w", w)) for w in text.split())


def posts(page, url, source):
    """The posts a page links to, in page order. `url` is the address that was added, which can lead to another one."""
    # a front page is one even when it leads to /en
    homes = {urlsplit(x).path.rstrip("/") + "/" for x in (url, page.at)} if urlsplit(url).path.strip("/") else {"/"}
    found, first = {}, None
    for n, anchor in enumerate(page.links):
        u = urlsplit(anchor["url"])
        path = u.path.rstrip("/") + "/"
        long = slug(path.split("/")[-2])
        below = any(h != "/" and path.startswith(h) for h in homes)
        if (
            anchor["menu"]
            or site(u) != site(urlsplit(page.at))
            or not (long or below)
            or any(h.startswith(path) for h in homes)
            or INDEXES & set(path.lower().split("/"))
        ):
            continue
        query = "" if long else "&".join(q for q in u.query.split("&") if q and not q.startswith("utm_"))
        f = found.setdefault(
            u._replace(query=query, fragment="").geturl(),
            {"head": "", "texts": [], "label": "", "below": below, "dated": False},
        )
        f["head"] = f["head"] or wording(anchor["head"])
        f["texts"] += [w for w in map(wording, anchor["pieces"]) if w]
        f["label"] = f["label"] or wording(anchor["label"], label=True)
        f["dated"] = f["dated"] or anchor["dated"]
        first = n if first is None else first
    dates = [d for anchor in page.links[first or 0 :] for d in anchor["dates"] if d <= datetime.now(timezone.utc)]
    out, sure = [], []
    for link, f in found.items():
        # one or two words are more likely a category, unless they're a heading or there's a date with them
        texts = [t for t in f["texts"] if words(t) > 2]
        title = (
            f["head"]
            or next(iter(texts), "")
            or (
                max(f["texts"], key=lambda t: (words(t), len(t)), default="")
                if f["dated"]
                else f["label"]
                if words(f["label"]) > 2
                else ""
            )
        )
        if title:
            about = max((x for x in texts if x != title), key=len, default="")
            out.append(
                {
                    "source": source,
                    "title": title,
                    "url": link,
                    "about": about,
                    "repos": repos_in(about),
                    "date": None,
                    "near": max(dates) if len(dates) > 2 else None,
                }
            )
            sure += [out[-1]] if f["below"] or f["head"] else []
    return sure if len(sure) > 2 or homes == {"/"} else out  # on a front page the rest is mostly products


def read(f):
    if f.get("watch"):
        text, at = get(f["url"])
        return posts(Page(text, at), f["url"], f["name"])
    got = parse(fetch(f["url"]), f["name"])
    if "//github.com/" in f["url"]:
        got = [
            i for i in got if not PREVIEW.search(i["url"].partition("/releases/tag/")[2])
        ] or got  # some projects release nothing else
        for i in got:
            i["repos"] = list(dict.fromkeys(repos_in(i["url"]) + i["repos"]))
    return got


def gh(path):
    """GitHub's API, signed in through the gh command when you have it (60 requests an hour without)."""
    if shutil.which("gh"):
        r = subprocess.run(
            ["gh", "api", "-X", "GET", path], capture_output=True, text=True, encoding="utf-8", timeout=40
        )
        if r.returncode == 0:
            return json.loads(r.stdout)
    return json.loads(fetch("https://api.github.com/" + path))


def trouble(e):
    """What went wrong with a source, in words."""
    code, why = getattr(e, "code", None), getattr(e, "reason", None) or e
    if isinstance(why, net.Private):
        return "Is on your own network, which Radar doesn't read"
    if isinstance(why, ssl.SSLCertVerificationError):
        return "Has a certificate Python can't check"
    if isinstance(e, (ValueError, ET.ParseError)):
        return "Can't be read any more"
    if code in (403, 429) and "//api.github.com/" in str(e.filename):
        return "GitHub's hourly limit, try later"
    return {
        401: "Won't let Radar read it",
        403: "Won't let Radar read it",
        404: "That page is gone",
        410: "That page is gone",
        429: "Is busy, try again later",
    }.get(code, "Couldn't be reached")


def day(d, now):
    return f"{d:%b} {d.day}" + ("" if d.year == now.year else f", {d.year}")


def collect(sources, seen=(), days=7, now=None):
    """Everything new, what went wrong by source name, and the date of each source's latest post."""
    now = now or datetime.now(timezone.utc)
    since, latest = now - timedelta(days=days), {}
    newcomer = {
        x["name"]: now - timedelta(days=30) for k in ("feeds", "youtube") for x in sources.get(k, []) if x.get("new")
    }
    jobs = [(f["name"], lambda f=f: read(f)) for f in sources.get("feeds", [])]
    jobs += [
        (
            y["name"],
            lambda y=y: parse(fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + y["id"]), y["name"]),
        )
        for y in sources.get("youtube", [])
    ]

    def hn(q):
        p = urllib.parse.urlencode(
            {"query": q, "tags": "story", "numericFilters": f"points>20,created_at_i>{int(since.timestamp())}"},
            safe=",",
        )
        return [
            {
                "source": "Hacker News",
                "title": h.get("title") or "",
                "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                "about": f"{h.get('points', 0)} points",
                "repos": repos_in(h.get("url")),
                "date": when(h.get("created_at")),
            }
            for h in json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?" + p))["hits"]
        ]

    if sources.get("hacker_news"):
        jobs.append(("Hacker News", lambda: [i for q in sources["hacker_news"] for i in hn(q)]))

    def hub():
        made, out = (now - timedelta(days=120)).date(), {}
        for q in sources["github"]:
            p = urllib.parse.urlencode({"q": f"{q} created:>{made} stars:>200", "sort": "stars", "per_page": 30})
            for r in gh("search/repositories?" + p).get("items", []):
                out[r["full_name"]] = {
                    "source": "GitHub",
                    "title": r["full_name"],
                    "url": r["html_url"],
                    "about": f"{r['stargazers_count']:,} stars. " + plain(r.get("description"), 260),
                    "repos": [r["full_name"]],
                    "date": None,
                    "stars": r["stargazers_count"],
                }
        return list(out.values())

    if sources.get("github"):
        jobs.append(("GitHub", hub))

    items, problems = {}, {}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for (name, _), f in zip(jobs, [pool.submit(j[1]) for j in jobs]):
            try:
                got = f.result()
            except Exception as e:
                problems[name] = trouble(e)
                continue
            last = newest(got)
            latest[name] = last and last.date().isoformat()
            if not got and name not in ("Hacker News",):
                problems[name] = "Empty, it may have moved"
            elif last and last < now - timedelta(days=STALE_DAYS):
                problems[name] = "Nothing since " + day(last, now)
            new = {
                i["url"]: i
                for i in got
                if i["url"]
                and i["url"] not in seen
                and i["url"] not in items
                and (i["date"] is None or i["date"] > newcomer.get(name, since))
            }.values()
            # those two are already the best of a search. The rest here waits for the next scan
            if name not in ("Hacker News", "GitHub"):
                new = sorted(new, key=lambda i: i["date"] or now, reverse=True)[:MOST]
            for i in new:
                items[i["url"]] = {**i, "date": i["date"].date().isoformat() if i["date"] else None}
    return list(items.values()), problems, latest


def named(text):
    """The first channel YouTube's search gives that really is called that. A single word is trusted, it's often a nickname."""

    def squash(t):
        return re.sub(r"[\W_]+", "", t.lower())

    page = fetch("https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": text, "sp": "EgIQAg=="}))
    words = set(re.findall(r"\w+", text.lower()))
    for uc, name, handle in CHANNEL.findall(page):
        name = json.loads(f'"{name}"')
        close = max(difflib.SequenceMatcher(None, squash(text), squash(x)).ratio() for x in (name, handle))
        if words and (
            len(words) == 1 or close >= 0.7 or 2 * len(words & set(re.findall(r"\w+", name.lower()))) >= len(words)
        ):
            return uc
    raise ValueError("No YouTube channel by that name, try its link")


def channel(text):
    """A YouTube channel link, @handle, video link or plain name -> {name, id, last}"""
    text = urllib.parse.unquote(text.strip())
    uc = re.search(r"UC[\w-]{22}", text)
    video = re.search(r"(?:youtu\.be/|[?&]v=|/(?:shorts|live|embed)/)([\w-]{11})", text)
    link = re.search(r"@[\w.\u00b7-]+|(?<=youtube\.com/)[^\s?#]+", text)
    if not uc and (video or link or "youtube.com" in text):
        try:
            page = fetch("https://www.youtube.com/" + ("watch?v=" + video[1] if video else link[0] if link else ""))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            page = ""
        uc = re.search(r'(?<="channelId":")UC[\w-]{22}' if video else r'(?<="externalId":")UC[\w-]{22}', page)
        if not uc:
            raise ValueError("There's no YouTube channel there")
    uc = uc[0] if uc else named(text)
    posts = fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + uc)
    last = newest(parse(posts, ""))
    return {
        "name": plain(re.search(r"<title>([^<]*)", posts)[1], 80),
        "id": uc,
        "last": last and last.date().isoformat(),
    }
