"""Works out what was typed in Setup: a YouTube channel, a website, a GitHub repo or one of the two searches.

Whatever can't be added gets one plain sentence that says why.
"""

import concurrent.futures
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

from . import feeds

WAIT = 10  # seconds to give one address while somebody waits
FRESH = 8  # posts on a watched page that count as new when it's added
CLOSED = {
    "x.com": "X",
    "twitter.com": "X",
    "reddit.com": "Reddit",
    "redd.it": "Reddit",
    "linkedin.com": "LinkedIn",
    "instagram.com": "Instagram",
    "tiktok.com": "TikTok",
    "discord.com": "Discord",
    "discord.gg": "Discord",
    "facebook.com": "Facebook",
    "threads.com": "Threads",
    "threads.net": "Threads",
}
PLACES = ("feed", "rss.xml", "feed.xml", "atom.xml", "rss", "index.xml")
LISTS = ("news", "blog", "newsroom", "changelog", "archive", "archives", "articles", "posts")


def find(text):
    """-> the list it belongs in, the source to add, and the addresses in it that aren't news"""
    try:
        return work_out(text.strip().rstrip(".,;"))
    except ValueError:
        raise
    except Exception:
        raise ValueError("That couldn't be read") from None


def work_out(text):
    if not text:
        raise ValueError("Type a name or an address")
    link = address(text)
    if not link:
        return "youtube", channel(text), []
    try:
        u = urlsplit(link)
        host = (u.hostname or "").removeprefix("www.")
    except ValueError:
        host = ""
    if not host:
        raise ValueError("That doesn't look like an address")
    for place, name in CLOSED.items():
        if host == place or host.endswith("." + place):
            raise ValueError(f"{name} doesn't let other apps read it")
    if host == "news.ycombinator.com":
        return "hacker_news", None, []
    if host == "github.com":
        return ("feeds", repo(u.path.strip("/").split("/")), []) if u.path.strip("/") else ("github", None, [])
    if host in ("youtu.be", "youtube.com") or host.endswith(".youtube.com"):
        return "youtube", channel(link), []
    return ("feeds", *site(link))


def address(text):
    """The web address in what was typed, or nothing if it's a name."""
    said = text.lower()
    if said in ("hacker news", "hackernews", "hn"):
        return "https://news.ycombinator.com"
    if re.fullmatch(r"/?r/\w+/?", said):
        return "https://reddit.com/" + text
    if said == "github" or re.fullmatch(r"[a-z\d-]+/[\w.-]+", said):
        return "https://github.com/" + text[len("github") if said == "github" else 0 :]
    inside = re.search(r"https?://[^\s<>\"]*", text, re.I)
    if inside:
        return inside[0]
    return (
        "https://" + text
        if re.fullmatch(r"(([\w-]+\.)+[a-z][\w-]+|localhost|\d+(\.\d+){3})([:/?#]\S*)?", text, re.I)
        else ""
    )


def because(host, e):
    why = feeds.trouble(e) if isinstance(e, OSError) else "Couldn't be reached"
    return ValueError(f"{host} {why[0].lower()}{why[1:]}")


def dead(source):
    return (
        bool(source["last"]) and source["last"] < (datetime.now(timezone.utc) - timedelta(days=365)).date().isoformat()
    )


def since(source):
    return ValueError(f"Nothing new from {source['name']} since {datetime.fromisoformat(source['last']):%B %Y}")


def dated(source, items):
    last = feeds.newest(items)
    return {**source, "last": last and last.date().isoformat()}


def channel(text):
    try:
        source = feeds.channel(text)
    except ValueError:
        raise
    except Exception:
        raise ValueError("YouTube couldn't be reached") from None
    if dead(source):
        raise since(source)
    return source


def repo(parts):
    """A GitHub repo's releases, or its changes when it hasn't released anything in a year."""
    if len(parts) < 2:
        raise ValueError("Add one repo, like github.com/openai/codex")
    name, source = f"{parts[0]}/{parts[1].removesuffix('.git')}", None
    for kind in ("releases", "commits"):
        try:
            items = feeds.read({"name": name, "url": f"https://github.com/{name}/{kind}.atom"})
        except Exception as e:
            raise (
                ValueError(f"There's no public repo called {name}")
                if getattr(e, "code", None) in (404, 410)
                else because("github.com", e)
            ) from e
        if items:
            own = items[0]["repos"][0]  # the way its owner writes it
            source = dated({"name": own, "url": f"https://github.com/{own}/{kind}.atom"}, items)
            if not dead(source):
                return source
    raise since(source) if source else ValueError(f"{name} is empty")


def short(title, host):
    """The site's own name out of a title: "AI News & Artificial Intelligence | TechCrunch" is TechCrunch."""

    def squash(t):
        return re.sub(r"[\W_]+", "", t.lower())

    title, labels = feeds.plain(title, 200), ["", "", *host.split(".")]
    own = squash(labels[-3] if labels[-2] in ("co", "com", "org", "ac") and labels[-3] else labels[-2])
    pieces = [p for p in re.split(r"\s+[|\\/»·•:–—-]+\s+|: ", title) if p]
    same = [p for p in pieces if own and own in squash(p)]
    if same:
        return min(same, key=len)[:60]
    return title if 4 < len(title) <= 40 and title.lower() not in LISTS else host.replace("www.", "", 1)


def feed_at(url, host, text=None):
    """(source, its posts) if there's a feed at this address with something in it."""
    at = url
    try:
        if text is None:
            text, at = feeds.get(url, WAIT)
        items = feeds.parse(text, "")
    except Exception:  # most of the usual places don't exist
        return None
    title = re.search(r"<title[^>]*(?<!/)>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>\s*)?</title>", text, re.S)
    title = feeds.plain(title[1] if title else "", 60)
    if not items or re.match(r"comments\b", title, re.I):
        return None
    return dated({"name": short(title, host), "title": title, "url": at}, items), items


def bare(url):
    return re.split(r"[?#]", url.split("://")[-1])[0].rstrip("/").removeprefix("www.")


def site(url, host="", tried=None):
    """A web address -> the feed that goes with it, or the page itself to watch for new links, and the posts there that aren't news.

    A front page or a sign-up page leads down to its news or archive. An article leads up to the list it's from.
    """
    host = host or urlsplit(url).netloc.lower().removeprefix("www.")
    tried, shut = tried or set(), None
    tried.add(bare(url))
    try:
        text, at = feeds.get(url, WAIT)
    except Exception as e:
        if getattr(e, "code", None) in (404, 410):
            raise ValueError("There's no page at that address") from e
        if not hasattr(e, "code"):
            raise because(host, e) from e
        text, at, shut = "", url, e  # closed to programs, but its feed often isn't
    got = feed_at(at, host, text)
    if got and dead(got[0]):
        raise since(got[0])
    if got:
        return got[0], []
    page = feeds.Page(text, at)
    posts = feeds.posts(page, url, "")
    path = urlsplit(at).path.rstrip("/") if urlsplit(url).path.strip("/") else ""
    one = article(path, posts)
    feed, old = feed_for(page, path, posts, host, one, shut)
    if feed:
        return feed, []
    listing = len(posts) > 2 and not one
    others, up = [] if path and listing else lists(page, path), path
    while up and one and not old:
        up = up.rpartition("/")[0]
        others.append(urljoin(at, up or "/"))
    for link in others:
        if bare(link) not in tried and len(tried) < 6:
            try:
                return site(link, host, tried)
            except ValueError:
                pass
    if listing:
        source = {"name": short(page.title, host), "title": feeds.plain(page.title, 60), "url": url}
        return {**dated(source, posts), "watch": True}, [i["url"] for i in posts[FRESH:]]
    if old or shut:
        raise since(old[0]) if old else because(host, shut)
    raise ValueError(
        "Found no posts on that page"
        if one or path.split("/")[-1] in LISTS
        else "Found no posts there, try its blog or news page"
    )


def feed_for(page, path, posts, host, one, shut):
    """The feed that goes with a page, if there is one, and those it found that nobody uses any more."""
    root, old = urljoin(page.at, "/").rstrip("/"), []
    words, here = set(path.split("/")) - {""}, {bare(p["url"]) for p in posts}

    def near(link):
        return len(words & set(urlsplit(link).path.split("/")))

    def pick(links, fits):
        """The first of these that's a feed still in use. They're asked all at once, since most won't exist. One that has to fit
        is about this page, not about the whole site."""
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            for source, items in filter(None, pool.map(lambda link: feed_at(link, host), dict.fromkeys(links))):
                ours = not fits or near(source["url"])
                if dead(source):
                    old.extend([source] if ours else [])
                elif ours or 2 * sum(bare(i["url"]) in here for i in items[:10]) >= len(items[:10]):
                    return source

    named = sorted(
        (link for link, title in page.named if link and "comment" not in (link + title).lower()), key=near, reverse=True
    )
    topic = words & feeds.INDEXES and len(posts) > 2  # a topic page often leads to the feed of everything
    below = [] if one else [f"{root}/feed{path}", *(f"{root}{path}/{p}" for p in PLACES)]
    return pick(named[:5], topic) or pick(below, topic) or path and pick(
        [f"{root}/{p}" for p in PLACES], not shut
    ) or None, old


def article(path, posts):
    """One post instead of a list of them, going by its address and the few others it links to."""
    parts = path.lower().split("/")[1:]
    return (
        len(parts) > 1
        and len(posts) < 12
        and parts[-1] not in LISTS
        and not feeds.INDEXES & set(parts)
        and bool(feeds.slug(parts[-1]) or re.search(r"\d{4}", parts[-1]) or set(LISTS) & set(parts[:-1]))
    )


def lists(page, path):
    """The pages below this one that are its news, blog or archive, the most likely two first."""
    home, found = feeds.site(urlsplit(page.at)), {}
    for anchor in page.links:
        u = urlsplit(anchor["url"])
        word = (u.path.rstrip("/").split("/")[-1] or u.netloc.split(".")[0]).lower()
        if word in LISTS and (
            feeds.site(u) == home and u.path.startswith(path + "/") or u.netloc.endswith("." + home) and not path
        ):
            found.setdefault(LISTS.index(word), anchor["url"])
    return [found[k] for k in sorted(found)][:2]
