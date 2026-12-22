"""Has it been used? Counted from the session logs Claude Code keeps on this computer.

A use is the tool's command typed, or Claude calling the tool. Radar saves when each one was, and nothing that was said.
The logs can be many gigabytes, so only what was added since the last check is read, and never while the page waits.
"""

import json
import os
import pathlib
import re
import threading
import time
import unicodedata
from datetime import datetime

from . import bench, store

EVERY = 2  # seconds between checks, at least
SAVE = 600  # seconds between saving how far it got, when nothing was used
TYPED = re.compile(r"\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/([^<]+)</command-name>")
_checking = threading.Lock()
_ended = float("-inf")
_read = {}  # {log: (bytes read so far, the tool whose command was typed last)}


def home():
    return pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()


def seconds(stamp):
    """From 2026-12-19T23:43:36.123Z, as the logs have it, or 2026-12-19T18:43:36-0500, as Radar does."""
    return int(datetime.strptime(re.sub(r"\.\d+", "", stamp), "%Y-%m-%dT%H:%M:%S%z").timestamp())


def folder(project):
    """The logs of sessions started in a folder, if there are any. Claude Code names them after its full path, with - for all but letters and digits."""
    path = unicodedata.normalize("NFC", str(pathlib.Path(project).resolve()))
    # an emoji counts as two in JavaScript
    name = re.sub(r"[^A-Za-z0-9]", lambda m: "--" if m[0] > "\uffff" else "-", path)
    return next((home() / "projects").glob(name if len(name) <= 200 else name[:200] + "*"), None)


def names(tool):
    """A skill answers to its folder's name and to the name in its SKILL.md."""
    try:
        with open(bench.place(tool) / "SKILL.md", encoding="utf-8", errors="replace") as f:
            head = f.read(20_000).split("\n---")[0]
    except OSError:
        head = ""
    return {tool["skill"], *(n.strip().strip("'\"") for n in re.findall(r"^name:(.*)", head, re.M))}


def parse(line):
    """A line that could matter. Most can't."""
    if b'"Skill"' in line or (b'"user"' in line and b'"tool_result"' not in line):
        try:
            return json.loads(line)
        except ValueError:
            pass


def read(log, tools, at=0, typed=None):
    """What was used in a log from byte `at` on, {tool: {line id: second}}, and where to go on next time. `tools` is {name: tool}.

    When you type a tool's command and Claude then calls that tool for it, that's one use."""
    uses = {}
    with open(log, "rb") as lines:
        lines.seek(at)
        for line in lines:
            d = parse(line)
            if d is None and not line.endswith(b"\n"):  # still being written
                break
            at += len(line)
            try:
                content = d["message"]["content"]
                if d["type"] == "user" and not d.get("isMeta"):
                    m = TYPED.match(content if isinstance(content, str) else content[0].get("text", ""))
                    typed = m and tools.get(m[1])
                    used = [typed]
                elif d["type"] == "assistant":
                    used = [
                        tools.get(p["input"]["skill"].lstrip("/"))
                        for p in content
                        if p["type"] == "tool_use" and p["name"] == "Skill"
                    ]
                    used = [t for t in used if t != typed]
                else:
                    continue
                for t in filter(None, used):
                    uses.setdefault(t, {})[d["uuid"]] = seconds(d["timestamp"])
            except (LookupError, TypeError, AttributeError, ValueError):
                # not a line we know; the format is Claude Code's own
                continue
    return uses, (at, typed)


def installed(s):
    return [i for i in s["ideas"] if i["status"] in bench.INSTALLED]


def check():
    """Add what was used since the last check. A use is saved under its line's id, which a resumed or copied session keeps."""
    s, now = store.load(), int(time.time())
    tools = installed(s)
    if not tools:
        return
    kept, trying = (
        {n: i["id"] for i in tools if i["status"] == status for n in names(i)} for status in ("kept", "trying")
    )
    since = max(s.get("checked", 0), min(seconds(i["decided"]) for i in tools)) - 5  # some disks round the time
    practice, found, ends = folder(bench.practice()), {}, {}
    for project in (home() / "projects").glob("*") if kept else filter(None, [practice]):
        here = {**kept, **trying} if practice and project.exists() and project.samefile(practice) else kept
        for log in project.rglob("*.jsonl"):
            at, typed = _read.get(log, (0, None))
            try:
                info = log.stat()
                if info.st_mtime < since or info.st_size == at:
                    continue
                uses, ends[log] = read(log, here, at, typed) if info.st_size > at else read(log, here)
            except OSError:  # cleared away a moment ago, or not ours to read
                continue
            for tool, when in uses.items():
                found.setdefault(tool, {}).update(when)
    if [(i["id"], i["decided"]) for i in installed(store.load())] != [(i["id"], i["decided"]) for i in tools]:
        return  # one was installed while this ran, and its first use may have been passed over. The next check does it again
    if found or now - s.get("checked", 0) > SAVE:
        with store.edit() as s:
            for i in installed(s):
                i["uses"] = {
                    **i.get("uses", {}),
                    **{k: t for k, t in found.get(i["id"], {}).items() if t >= seconds(i["decided"])},
                }
            s["checked"] = now
    _read.update(ends)


def refresh():
    """Check in the background, unless one is running or only just ended."""
    if time.monotonic() - _ended > EVERY and _checking.acquire(blocking=False):
        threading.Thread(target=_run, daemon=True).start()


def _run():
    global _ended
    try:
        check()
    except OSError:  # a folder went away while it was being read. Nothing was saved, so the next check does it again
        pass
    finally:
        _ended = time.monotonic()
        _checking.release()
