"""One picture for each news story, saved in the data folder.

The addresses come from strangers' feeds, so only https is opened, and only a real JPEG, PNG or WebP is kept. No picture is
fine, and a failure here never stops anything else.
"""

import contextlib
import hashlib
import html
import re
import threading
import time
from urllib.parse import urljoin

from . import feeds, net

BIGGEST = 4_000_000
WAIT = 4  # seconds for one address to answer
TOGETHER = 8  # seconds for all the pictures of a scan
TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
STARTS = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png"}
VIDEO = re.compile(r"//(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:\S*&)?v=|live/|(shorts/))|youtu\.be/)([\w-]{11})")
NAMED = re.compile(
    r"""(?:property|name)\s*=\s*["']?(?:og:image(?::url|:secure_url)?|twitter:image(?::src)?)["'\s/>]""", re.I
)
CONTENT = re.compile(r"""content\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'>]+))""", re.I)


def load(url, most):
    """What's at an address, up to one byte more than `most`, and the address it ended up at."""
    with net.ask(url, WAIT, secure=True) as r:
        return r.read(most + 1), r.geturl()


def places(sources):
    """Where a story's picture can be, best first: a full-length video, a Short, then the picture an article names."""
    videos = [(bool(m[1]), m[2]) for m in (VIDEO.search(s["url"]) for s in sources) if m]
    for _, video in sorted(videos, key=lambda v: v[0]):
        yield f"https://i.ytimg.com/vi/{video}/maxresdefault.jpg"
        yield f"https://i.ytimg.com/vi/{video}/hqdefault.jpg"
    for s in sources:
        if VIDEO.search(s["url"]):
            continue
        try:
            page, at = load(s["url"], 1_000_000)
        except Exception:
            continue
        for tag in re.findall(r"<meta\b[^>]*>", feeds.decode(page), re.I):
            content = CONTENT.search(tag)
            # GitHub draws those itself, and they all look the same
            if content and NAMED.search(tag) and "//opengraph.githubassets.com/" not in tag:
                yield urljoin(at, html.unescape(content[1] or content[2] or content[3]))


def one(sources, folder):
    """The name of the saved file, or None."""
    for url in places(sources):
        try:
            data, _ = load(url, BIGGEST)
        except Exception:
            continue
        kind = next(
            (k for start, k in STARTS.items() if data.startswith(start)),
            ".webp" if data[:4] + data[8:12] == b"RIFFWEBP" else None,
        )
        if kind and len(data) <= BIGGEST:
            folder.mkdir(parents=True, exist_ok=True)
            name = hashlib.sha256(data).hexdigest()[:20] + kind
            (folder / name).write_bytes(data)
            return name


def add(news, folder, seconds=TOGETHER):
    """Gives every story a picture, or None. All at once, and done in time even if some never answer."""
    got = {}

    def get(n, sources):
        with contextlib.suppress(Exception):
            got[n] = one(sources, folder)

    threads = [threading.Thread(target=get, args=(n, story["sources"]), daemon=True) for n, story in enumerate(news)]
    for t in threads:
        t.start()
    end = time.monotonic() + seconds
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    for n, story in enumerate(news):
        story["picture"] = got.get(n)


OURS = re.compile(r"[0-9a-f]{20}\.(jpg|png|webp)")


def tidy(news, folder):
    """Throws out the pictures no story uses any more. One from the last minute may be for a story that's about to get it."""
    for f in folder.glob("*"):
        if not OURS.fullmatch(f.name):  # the data folder can be one you keep your own things in
            continue
        with contextlib.suppress(OSError):
            if f.name not in {story.get("picture") for story in news} and time.time() - f.stat().st_mtime > 60:
                f.unlink()
