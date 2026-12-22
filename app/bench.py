"""The test: check the tool is safe, do the same job with and without it, have both judged blind, then say adopt or skip.

Both runs get only file tools inside their own folder. The tool's instructions are copied in as text. Its scripts, hooks and
installers are left behind and never run. A tool that can't work that way gets no verdict: Radar says what it needs, and
can test it again with that, inside Claude Code's sandbox.
"""

import concurrent.futures
import hashlib
import http.client
import io
import json
import os
import pathlib
import posixpath
import re
import shlex
import shutil
import stat
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zlib

from . import claude, feeds, safety, store, verdict

TEXT = {".md", ".mdx", ".txt", ".json", ".yaml", ".yml", ".css", ".html", ".csv", ".svg"}
TOOLS = "Read,Write,Edit,Glob,Grep"
RULES = "You can't run commands or open a browser here, so skip any step that needs that. Nobody can answer questions, so choose for yourself."
FENCED = 'You can run commands here, but only inside this folder: nothing outside it can be changed, and the internet only reaches package registries. Install things into this folder, never globally. Your home folder can\'t be read or written here, so give a program that needs one a home of its own, like HOME="$TMPDIR/home". Temp files go in $TMPDIR: on a Mac, give mktemp a path there, like mktemp "$TMPDIR/x.XXXXXX". Nobody can answer questions, so choose for yourself.'
NO_FENCE = "Radar can only fence a test in on a Mac or Linux"
# where a fenced test can download from: package registries and release downloads, not GitHub's site or API
HOSTS = [
    "registry.npmjs.org",
    "pypi.org",
    "files.pythonhosted.org",
    "crates.io",
    "static.crates.io",
    "index.crates.io",
    "codeload.github.com",
    "objects.githubusercontent.com",
]
# the only places in your home folder a fenced test can read: where programs it may need are often installed
TOOLCHAIN = [
    "~/.nvm",
    "~/.volta",
    "~/.pyenv",
    "~/.local/bin",
    "~/.local/share/uv/python",  # the Pythons uv installs, never its saved logins beside them
    "~/.cargo/bin",
    "~/.rustup",
    "~/.bun",
    "~/.asdf",
    "~/.local/share/mise",
    "~/.fnm",
    "~/miniconda3",
    "~/anaconda3",
    "~/.conda",
]
# folders in your home folder that hold other programs' data: a fenced test never reads all of one
SHARED = ("~", "~/.local", "~/.local/share", "~/.local/state", "~/.cargo", "~/.config", "~/.cache", "~/Library")
SHARED_BIN = ("~/.local/bin", "~/.cargo/bin")  # many programs land here: never the folder above
# temp folders and other disks hold other programs' files, so a fenced test can't read them either, apart from its own
# folder. On a Mac, /tmp is a link to /private/tmp: closing the link itself would break every path written through it.
ELSEWHERE = {
    "darwin": ["/private/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders", "/Volumes", "/Users/Shared"],
    "linux": ["/tmp", "/var/tmp", "/dev/shm", "/mnt", "/media", "/run/user"],
}
LEFT_BEHIND = {"node_modules", ".venv", "venv", "__pycache__", "target", ".git", ".claude", ".cargo", ".tmp", "tool"}
HELPER_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "Bash", "Agent")
FILES_BACK = 2000  # the most files that come back from a fenced side, its results first
RESULTS = ("index.html", "answer.md", "report.py", "timing.json", "timing.py")
INPUTS = pathlib.Path(__file__).with_name("jobs")
SLOW = INPUTS / "slow_report.py.txt"
TIMING = INPUTS / "timing.py.txt"
SLOW_PRINTS = "903b78f3cd89e643f60ad52b6d3b85f551d9b2ffd6d82da9ea7a2c4d6ea6b612"  # the fingerprint of what SLOW prints
INSTALLED = ("trying", "kept")
WINDOWS = os.name == "nt"  # what to paste is for Command Prompt and PowerShell there
installing = threading.RLock()  # one install or removal at a time, whatever window it came from
BUG_FILE = INPUTS / "review_me.py.txt"
SHOP = "Fernhill Roasters, a small-batch coffee roaster that delivers fresh beans to offices every Monday"
ONE_FILE = "One self-contained file, index.html, with inline CSS. No JavaScript at all, and no external files or fonts. Everything has to be visible without scripts, at phone and desktop width."
JOBS = {
    "page": {
        "label": "Landing page",
        "out": "index.html",
        "say": "Build a landing page for a small coffee roaster",
        "ask": f"Build the landing page for {SHOP}. Sections: what they do, how delivery works, three plans ($89, $149 and $249 a month), and a way to book a free tasting. {ONE_FILE}",
    },
    "screen": {
        "label": "App screen",
        "out": "index.html",
        "say": "Design a deliveries screen for a coffee roaster's app",
        "ask": f"Design the Monday deliveries screen of the app the team at {SHOP} uses. It shows today's 14 office deliveries with their time, driver and status: 8 delivered, 1 on the way, 2 running late and 3 still to come. It also shows the bags left in stock for 5 coffees, with 2 of them running low. Use believable data. {ONE_FILE}",
    },
    "copy": {
        "label": "Launch email",
        "out": "answer.md",
        "say": "Write a launch email for a small coffee roaster",
        "ask": f"Write the launch email for {SHOP}. It goes to office managers who have never heard of them. The offer is a free tasting for the whole office. Give a subject line and the email, under 180 words. Write it to answer.md.",
    },
    "review": {
        "label": "Code review",
        "out": "answer.md",
        "say": "Review orders.py, worst problems first",
        "ask": "Review orders.py. List the real problems, worst first: the line, what goes wrong with a concrete example, and the fix. Write it to answer.md.",
        "files": {"orders.py": BUG_FILE},
    },
    "speed": {  # needs commands, so it always runs fenced in
        "label": "Speed-up",
        "out": "report.py",
        "say": "Make report.py faster without changing what it prints",
        "ask": "Make report.py faster without changing what it prints. Keep your version in report.py. When you're done, run python3 -I timing.py: it times your version against original/report.py and writes timing.json. Don't change timing.py or the original folder.",
        "files": {"report.py": SLOW, "original/report.py": SLOW, "timing.py": TIMING},
    },
}


def job(task, own):
    if task != "own":
        return JOBS[task]
    if not (own or "").strip():
        raise ValueError("Say what the job is")
    return {
        "label": "Your own job",
        "out": None,
        "ask": own.strip()[:4000]
        + "\n\nIf the result is something to look at, write it to index.html as one self-contained file that works without JavaScript. Otherwise write it to answer.md.",
    }


def tarball(repo, sha):
    with urllib.request.urlopen(
        urllib.request.Request(f"https://codeload.github.com/{repo}/tar.gz/{sha}", headers=feeds.UA), timeout=90
    ) as r:
        data = r.read(120_000_001)
    if len(data) > 120_000_000:
        raise ValueError("That repo is too big to test")
    return data


def unpack(data, folder, to, text_only=True):
    """Copy one folder out of a repo. Plain files only: no links, nothing outside `to`."""
    to, n, size = pathlib.Path(to), 0, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            rel = m.name.partition("/")[2]
            if not m.isfile() or (folder and not rel.startswith(folder + "/")):
                continue
            rel = rel[len(folder) + 1 :] if folder else rel
            path = pathlib.PurePosixPath(rel)
            if not path.parts or ".." in path.parts or rel.startswith("/") or "\\" in rel or ":" in rel:
                continue
            if text_only and (path.suffix.lower() not in TEXT or m.size > 400_000):
                continue
            n, size = n + 1, size + m.size
            if text_only and (n > 300 or size > 5_000_000) and path.name != "SKILL.md":
                continue
            if size > 200_000_000:
                raise ValueError("That skill is too big to install")
            dest = to.joinpath(*path.parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(m).read())
            if m.mode & 0o100:  # a script the skill runs by its name
                dest.chmod(0o755)
    if not (to / "SKILL.md").exists():
        raise ValueError("No SKILL.md came out of that repo")


def plugin(data, folder):
    """(the folder of the plugin a skill comes in, or None when it isn't in one; the plugin's other files, by path from there)"""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        names = {m.name.partition("/")[2] for m in tar if m.isfile()}
    parts, mine = folder.split("/") if folder else [], folder + "/" if folder else ""
    for n in range(len(parts), -1, -1):
        root = "/".join(parts[:n])
        if posixpath.join(root, ".claude-plugin", "plugin.json") in names:
            base = root + "/" if root else ""
            return root, sorted(p[len(base) :] for p in names if p.startswith(base) and not p.startswith(mine))
    return None, []


def unpack_plugin(data, root, folder, to):
    """The whole plugin, for a test that gives a tool what it needs: text and scripts, never links or programs, within the
    limits its instructions have. Its own skill first, then the plugin's settings and agents, then the rest, nearest first."""
    to, base, mine, found = pathlib.Path(to), root + "/" if root else "", folder + "/" if folder else "", []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            rel = m.name.partition("/")[2]
            if not m.isfile() or not rel.startswith(base) or m.size > 400_000:
                continue
            path = pathlib.PurePosixPath(rel[len(base) :])
            if not path.parts or ".." in path.parts or rel.startswith("/") or "\\" in rel or ":" in rel:
                continue
            raw = tar.extractfile(m).read()
            if raw.startswith(safety.MEDIA) or raw[4:8] == b"ftyp" or safety.text_of(raw) is None:
                continue
            rank = 0 if rel.startswith(mine) else 1 if path.parts[0] in (".claude-plugin", "agents") else 2
            found.append(((rank, len(path.parts), str(path)), path, raw, m.mode))
    size = 0
    for n, (_, path, raw, mode) in enumerate(sorted(found, key=lambda x: x[0])):
        size += len(raw)
        if n == 300 or size > 5_000_000:
            break
        dest = to.joinpath(*path.parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        if mode & 0o100:
            dest.chmod(0o755)


def front(text):
    """A markdown file's header, just enough of it: plain values, and the tools as a list."""
    m = re.match(r"---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)(.*)", text, re.S)
    if not m:
        return {}, text
    head, key = {}, None
    for line in m[1].splitlines():
        if key and line[:1] in (" ", "\t"):  # a list item or a long value that goes on
            item = re.match(r"\s+-\s*(.+)", line)
            if key == "tools" and item:
                head["tools"].append(item[1].strip().strip("'\""))
            elif key != "tools" and isinstance(head.get(key), str):
                head[key] = (head[key] + " " + line.strip()).strip()
            continue
        kv = re.match(r"([A-Za-z][\w-]*):\s*(.*)$", line)
        key = kv and kv[1]
        if not kv:
            continue
        value = kv[2].strip()
        if key == "tools":
            head["tools"] = [t.strip().strip("'\"") for t in value.strip("[]").split(",") if t.strip()]
        else:
            head[key] = "" if value in (">", ">-", "|", "|-") else value.strip("'\"")
    return head, m[2]


def helpers(tool, home):
    """A plugin's helper agents, for Claude Code's --agents: the files its plugin.json lists, or agents/*.md. Each keeps its
    name, what it's for and its instructions, with the tools the test allows. Never its own hooks, servers or permissions.
    `home` is where the plugin will be, for ${CLAUDE_PLUGIN_ROOT}."""
    tool = pathlib.Path(tool).resolve()
    try:
        listed = json.loads((tool / ".claude-plugin" / "plugin.json").read_text("utf-8")).get("agents")
    except (OSError, ValueError, AttributeError):
        listed = None
    listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, list) else ["agents"]
    files = []
    for p in (x for x in listed if isinstance(x, str)):
        f = (tool / p).resolve()
        if tool in f.parents:
            files += sorted(f.rglob("*.md")) if f.is_dir() else [f] if f.suffix == ".md" and f.is_file() else []
    out = {}
    for f in files:
        head, body = front(f.read_text("utf-8", "replace"))
        name = head.get("name") or f.stem
        if not re.fullmatch(r"[\w.-]{1,64}", name) or name in out:
            continue
        agent = {
            "description": head.get("description") or f"The {name} helper",
            "prompt": body.replace("${CLAUDE_PLUGIN_ROOT}", str(home)).strip(),
            "model": "haiku" if head.get("model") == "haiku" else "inherit",
        }
        if "tools" in head:
            names = (re.sub(r"\(.*", "", t).strip() for t in head["tools"])  # Bash(git *) is Bash, fenced in
            kept = [t for t in ("Agent" if t == "Task" else t for t in names) if t in HELPER_TOOLS]
            agent["tools"] = list(dict.fromkeys(kept)) or ["Read", "Glob", "Grep"]
        out[name] = agent
    return out


def toolchain():
    """Where in your home folder the programs a fenced test may need are: the usual places that are there, and the
    folder the python3, node and npm found here are really installed in. Only when that file is the program itself, not
    a shim's launcher, and never a folder that holds other programs' data."""

    def real(p):
        return os.path.realpath(os.path.expanduser(p))

    home, shared, bins = real("~"), {real(p) for p in SHARED}, {real(p) for p in SHARED_BIN}
    found = [p for p in TOOLCHAIN if os.path.isdir(os.path.expanduser(p))]
    for name in ("python3", "node", "npm"):
        exe = shutil.which(name)
        program = os.path.realpath(exe) if exe else ""
        if not os.path.basename(program).startswith(name.rstrip("3")):  # python3.12, node, npm-cli.js: not mise
            continue
        here = os.path.dirname(program)
        top = os.path.dirname(here) if os.path.basename(here) == "bin" and here not in bins else here
        top = here if top in shared else top
        if top.startswith(home + os.sep) and top not in shared:
            found.append(top)
    return list(dict.fromkeys(found))


def fence():
    """Can Claude Code's sandbox run here? macOS, and Linux or WSL2 with bubblewrap and socat. Not Windows itself."""
    if sys.platform == "darwin":
        return True
    return sys.platform.startswith("linux") and bool(shutil.which("bwrap") and shutil.which("socat"))


def no_fence():
    """What to say when there's no fence here, or None when there is one."""
    if fence():
        return None
    return "To fence a test in on Linux, install bubblewrap and socat" if sys.platform.startswith("linux") else NO_FENCE


def scratch():
    """Where fenced sides work: one folder for this data folder, under /tmp, with a short name. Claude Code keeps its own
    temp files in each side's folder only while that path is short, and outside it they'd be closed off."""
    base = tempfile.gettempdir() if WINDOWS else "/tmp"
    return pathlib.Path(base) / ("r" + hashlib.sha256(str(store.DATA).encode()).hexdigest()[:6])


def own(folder):
    """The folder, made if need be, only if it's a real folder of yours: /tmp is shared, so someone could have put a link
    or a folder of theirs there first."""
    folder.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(folder)
    uid = getattr(os, "getuid", None)  # Windows has no user ids, and never runs a fenced test
    if not stat.S_ISDIR(info.st_mode) or (uid and info.st_uid != uid()):
        raise ValueError(f"{folder} isn't a folder of yours. Remove it, then test again.")
    folder.chmod(0o700)
    return folder


def fenced(work, tmp, home=None):
    """Claude Code's sandbox for a run that can use commands, in a folder of its own outside your home folder. It writes only
    there (and in Claude Code's own temp folder), reads nothing in your home folder, Radar's data, temp folders or other
    disks but its folder and the programs it may need, downloads only from HOSTS, and never sees your sign-in. Without a
    sandbox, Claude Code won't start. Its temp files go in `tmp` beside its folder, package tools' caches in its folder,
    and no saved logins load."""
    mine = list(
        dict.fromkeys(str(p) for f in (work, tmp) for p in (f, os.path.realpath(f)))
    )  # both ways of writing them
    return {
        "sandbox": {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "failIfUnavailable": True,
            "filesystem": {
                "denyRead": ["~", str(store.DATA), *ELSEWHERE["darwin" if sys.platform == "darwin" else "linux"]],
                "allowRead": toolchain() + mine,
            },
            "network": {"allowedDomains": HOSTS},
            "credentials": {"envVars": [{"name": n, "mode": "deny"} for n in claude.SIGN_IN]},
        },
        "env": {
            "npm_config_userconfig": str(work / ".npmrc"),
            "npm_config_globalconfig": str(work / ".npmrc-global"),
            "npm_config_cache": str(work / ".npm-cache"),
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_CACHE_DIR": str(work / ".pip-cache"),
            "CARGO_HOME": str(work / ".cargo"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            **dict.fromkeys(("TMPDIR", "TMP", "TEMP", "XDG_CACHE_HOME"), str(tmp)),
            **({"CLAUDE_PLUGIN_ROOT": str(home)} if home else {}),
        },
    }


def bring_back(work, folder):
    """What a fenced side made, into its test folder: plain files only, never through a link (a hard link could be to a
    file it couldn't read itself), and not what it installed."""
    real, total, count = os.path.realpath(work), 0, 0
    for top, dirs, files in os.walk(work):
        dirs[:] = [d for d in dirs if d not in LEFT_BEHIND and not d.endswith("-cache")]
        for name in sorted(files, key=lambda n: (n not in RESULTS, n)):
            if count == FILES_BACK:
                return
            src = os.path.join(top, name)
            if not os.path.realpath(src).startswith(real + os.sep):
                continue
            try:
                fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue
            with os.fdopen(fd, "rb") as f:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > 5_000_000:
                    continue
                data = f.read(5_000_001)
            if total + len(data) > 50_000_000:
                continue
            total, count = total + len(data), count + 1
            dest = folder / os.path.relpath(src, work)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)


def arm(folder, j, tool, model, sandbox=False, full=False, start="tool/SKILL.md"):
    """One run, kept in `folder`. `tool` is the folder of instructions to follow, or None for plain Claude. With `sandbox` it
    can run commands, fenced in, in a folder of its own. A `full` test gives the tool its whole plugin and its helper agents,
    and both sides more time."""
    folder.mkdir(parents=True)
    work = pathlib.Path(tempfile.mkdtemp(prefix="s", dir=own(scratch()))) if sandbox else folder  # outside your home
    # its temp folder sits beside it: tools keep git copies in theirs, and inside its folder the sandbox refuses those
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="t", dir=scratch())) if sandbox else None
    try:
        for name, src in j.get("files", {}).items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, work / name)
        ask = j["ask"] + "\n\n" + (FENCED if sandbox else RULES)
        home, agents = (work / "tool" if tool and full else None), None
        if tool:
            shutil.copytree(tool, work / "tool")
            ask += f"\n\nDo this job by following the instructions in the tool folder. Start with {start} and read the files it points to when you need them. Don't change the tool folder."
        if home:
            agents = helpers(home, home)
            ask += " In its instructions, ${CLAUDE_PLUGIN_ROOT} means the tool folder. You may install what they need, inside this folder only."
            ask += f" Its helper agents are ready for the Agent tool: {', '.join(agents)}." if agents else ""
        if sandbox:
            for f in (".npmrc", ".npmrc-global"):  # so npm loads no saved login
                (work / f).write_text("")
        r = claude.run(
            ask,
            work,
            model=model,
            tools=TOOLS + ",Bash,Agent" if sandbox else TOOLS,
            budget=3.0 if full else 2.0,
            timeout=1200 if full else 900,
            sandbox=fenced(work, tmp, home) if sandbox else None,
            tmp=tmp,
            agents=agents or None,
            log=folder / "log.json" if sandbox else None,
        )
        if sandbox:
            bring_back(work, folder)
    finally:
        if sandbox:
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(tmp, ignore_errors=True)
    # its last words, even when it wrote a file: the only place it may say it couldn't follow the tool
    if tool:
        (folder / "said.md").write_text(r["text"], "utf-8")
    out = next(
        (f for f in ([j["out"]] if j["out"] else []) + ["index.html", "answer.md"] if (folder / f).exists()), None
    )
    if not out and r["text"].strip():
        out = "answer.md"
        (folder / out).write_text(r["text"], "utf-8")
    if not out:
        raise claude.ClaudeError("One side finished without a result")
    return {"out": out, "cost": round(r["cost"], 2), "seconds": r["seconds"]}


def seconds(x):
    return f"{x:.2f}" if x >= 0.01 else f"{x:.3f}"


def timed(folder):
    """What one side's timing script reports, in a line for the judges. It ran inside that side's own folder, so it's
    that side's report: Radar never runs what a side wrote. Its output fingerprints have to be the original's."""
    try:
        t = json.loads((folder / "timing.json").read_text("utf-8"))
        before, after = t["before"], t["after"]
        mine = (folder / "timing.py").read_bytes(), (folder / "original" / "report.py").read_bytes()
    except (OSError, ValueError, KeyError, TypeError):
        return "Not timed"
    if mine != (TIMING.read_bytes(), SLOW.read_bytes()):
        return "Its times don't count: it changed the timing script or the original"
    try:
        if "error" in after:
            return "Its version failed: " + " ".join(str(after["error"]).split())[-200:]
        b, a = float(before["seconds"]), float(after["seconds"])
        if before["output"] != SLOW_PRINTS:
            return "Its report doesn't count: what it says the original prints isn't what it prints"
        if after["output"] != SLOW_PRINTS:
            return f"Its version prints something different. It reports {seconds(b)} s before, {seconds(a)} s after"
    except (KeyError, TypeError, ValueError):
        return "Not timed"
    return f"It reports {seconds(b)} s before, {seconds(a)} s after, {b / max(a, 0.001):.1f} times as fast, same output"


def own_page(t):
    """Radar copies one skill folder. A tool that couldn't do its job without its program, its helper agents or the rest
    of its plugin is installed from its own page instead. One that only runs its own scripts keeps Try."""
    s = t["safety"]
    return s.get("locked") is False and bool({"program", "agents", "outside"} & set(s.get("needs") or []))


def same_job(a, b):
    return a["job"].lower() == b["job"].lower()


def short(path):
    """A path to show: from ~ or from the app's own folder, never your full home folder."""
    p = pathlib.Path(path)
    for base, name in ((store.ROOT, ""), (pathlib.Path.home(), "~/")):
        if base in p.parents:
            return name + p.relative_to(base).as_posix()
    return str(p)


def installed(idea):
    return store.DATA / "kept" / idea["id"]


def run(idea_id, task, own=None, full=False):
    """`full`: test it with what it needs, fenced in: its whole plugin, its helper agents, and commands for both sides."""
    s = store.load()
    it = store.idea(s, idea_id)
    folder = store.DATA / "tests" / f"{idea_id}-{time.time_ns()}"
    test, error = None, None

    def step(name):
        with store.edit() as s:
            store.idea(s, idea_id)["step"] = name

    try:
        j, skill, sandbox = job(task, own), it["skill"], full or task == "speed"
        if sandbox and not fence():
            raise ValueError(no_fence())
        path = it["skills"][skill]
        data = tarball(it["repo"], it["sha"])
        root, around = plugin(data, path)
        start = "tool/SKILL.md"
        if full:  # its scripts run too, inside the fence, so the check reads all the tool side gets
            base = root or ""
            unpack_plugin(data, base, path, folder / "new-tool")
            start = posixpath.join("tool", path[len(base) :].lstrip("/"), "SKILL.md")
            shutil.copytree(folder / "new-tool", folder / "whole")
            # and its skill as Try and Install copy it, programs included, since this verdict lets them
            unpack(data, path, folder.joinpath("whole", *start.split("/")[1:-1]), text_only=False)
            around = []
        else:
            unpack(data, path, folder / "whole", text_only=False)  # to read, never to run
            unpack(data, path, folder / "new-tool")
        rival = next(
            (
                x
                for x in s["ideas"]
                if x["status"] == "kept" and same_job(x, it) and x["id"] != it["id"] and installed(x).exists()
            ),
            None,
        )
        test = {
            "folder": folder.name,
            "sha": it["sha"],
            "skill": skill,
            "task": task,
            "label": j["label"],
            "ask": j["ask"],
            "own": own if task == "own" else None,
            "now": rival["name"] if rival else "plain Claude",
            "results": None,
            "verdict": None,
            "record": [],
            **({"full": True} if full else {}),
        }
        test["safety"] = safety.check(folder / "whole", skill, s["model"], plugin=around, main=start[len("tool/") :])
        more = None
        if test["safety"]["level"] == "no":
            pass  # no point making anything with a tool nobody should install
        elif test["safety"].get("locked") is False and not full:  # a folder of files can't show what it does
            more = test["safety"]["reason"]
        else:
            step("making")
            sides = {"new": folder / "new-tool", "now": installed(rival) if rival else None}
            with concurrent.futures.ThreadPoolExecutor(2) as p:
                fut = {
                    who: p.submit(
                        arm,
                        folder / who,
                        j,
                        tool,
                        s["model"],
                        sandbox,
                        full,
                        start if who == "new" else "tool/SKILL.md",
                    )
                    for who, tool in sides.items()
                }
                test["results"] = {who: f.result() for who, f in fut.items()}
            new = folder / "new"
            more = verdict.stuck(
                (new / "said.md").read_text("utf-8"),
                (new / test["results"]["new"]["out"]).read_text("utf-8", "replace"),
                j["ask"],
            )[0]
        if test["results"] and not more:
            step("judging")
            facts = {who: timed(folder / who) for who in ("new", "now")} if task == "speed" else None
            for who in facts or ():
                test["results"][who]["timing"] = facts[who]
            files = [folder / who / test["results"][who]["out"] for who in ("new", "now")]
            test["verdict"] = verdict.named(
                verdict.compare(*files, task, j["ask"], s["model"], facts), it["name"], test["now"]
            )
            last = it.get("test") or {}
            again = all(last.get(k) == test.get(k) for k in ("skill", "task", "now", "own", "full"))
            test["record"] = (last.get("record", []) if again else []) + [test["verdict"]["winner"]]
        if more:  # no verdict: what it needs, and why, in its own words when it said so itself
            test.update(call="more", needs=test["safety"].get("needs") or [], reason=more)
        else:
            test["call"] = verdict.decide(test["safety"]["level"], test["record"])
        test["done"] = store.now()
    except Exception as e:
        test, error = None, str(e)[:300] or type(e).__name__
    finally:
        shutil.rmtree(folder / "whole", ignore_errors=True)
    with store.edit() as s:
        x = store.idea(s, idea_id)
        if x["status"] in (*INSTALLED, "dropped", "skipped", "removed"):  # you decided while this was still running
            return
        x.update(status="result" if test or x.get("test") else "new", error=error, step=None)
        if test:
            x["test"] = test


def practice(*inside):
    """A folder of Radar's own to try tools in. Claude Code sees what's installed here only when it's started here."""
    return store.DATA.joinpath("practice", *inside)


def place(it):
    """Where it's installed. The practice folder moves along with Radar's own, so that one is worked out each time."""
    return practice(".claude", "skills", it["skill"]) if it["status"] == "trying" else pathlib.Path(it["path"])


def one_line(text):
    """Without line breaks, or characters that steer a terminal, and short enough to paste."""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", text).split())
    return text if len(text) <= 200 else text[:200] + "..."


def quoted(text):
    """One argument for a terminal. Double quotes read better, but $, `, \\, ! and \" still do something inside them.

    On Windows it has to work in Command Prompt and PowerShell alike. No one rule quotes these for both, so they go, and
    so does a backslash at the end, which would make the closing quote part of the text."""
    if WINDOWS:
        return '"' + " ".join(re.sub('["\u201c\u201d\u201e$%`^&|<>!]', "", text).split()).rstrip("\\ ") + '"'
    return shlex.quote(text) if re.search(r'["$`\\!]', text) else f'"{text}"'


def cd(folder):
    """~ only means your home folder outside the quotes. On Windows, pushd works in PowerShell, and in Command Prompt it
    changes the drive too."""
    if WINDOWS:
        return f'pushd "{folder}"'
    me = pathlib.Path.home()
    return "cd " + (
        "~/" + shlex.quote(folder.relative_to(me).as_posix()) if me in folder.parents else shlex.quote(str(folder))
    )


def use(it):
    """What to type to use it, and how often that has happened."""
    t, uses, trying = it.get("test") or {}, it.get("uses") or {}, it["status"] == "trying"
    say = t.get("own") or JOBS.get(t.get("task"), {}).get("say") or it["job"]
    if not trying:  # your own projects have no orders.py or report.py
        say = {
            "review": "Review my latest changes, worst problems first",
            "speed": "Find what's slowest here and make it faster",
        }.get(t.get("task"), say)
    command = one_line(f"/{it['skill']} {say}")
    then = "\n" if WINDOWS else " && "  # Windows PowerShell has no &&
    return {
        "command": f"{cd(practice())}{then}claude {quoted(command)}" if trying else command,
        "count": len(uses),
        "last": store.now(max(uses.values())) if uses else None,
    }


def public(idea):
    """What the page needs to know."""
    x = {k: v for k, v in idea.items() if k not in ("sha", "uses")}
    if x.get("path"):
        x["path"] = short(x["path"])
    if x["status"] in INSTALLED:
        x["use"] = use(idea)
    return x


def ready(s, idea_id, *statuses):
    """The idea and the skill to install: what was tested, even if a later test chose another one."""
    it = store.idea(s, idea_id)
    if not it or it["status"] not in statuses:
        raise ValueError("Test it first")
    t = it["test"]
    if t["safety"]["level"] == "no":
        raise ValueError("Radar won't install this one. " + t["safety"]["worry"])
    if t.get("call") == "more":
        raise ValueError("Radar couldn't test this one, so it won't install it. " + t.get("reason", ""))
    if own_page(t):
        raise ValueError("Get this one from its own page. Radar can only copy its skill folder, and it needs more.")
    return it, t["skill"]


def download(it, skill):
    """Exactly the version that was tested, unpacked next door first, so a download that fails changes nothing."""
    incoming = store.DATA / "incoming" / it["id"]
    shutil.rmtree(incoming, ignore_errors=True)
    try:
        data = tarball(it["repo"], it["sha"])
        unpack(data, it["skills"][skill], incoming, text_only=False)
    except (OSError, EOFError, http.client.HTTPException, tarfile.TarError, zlib.error) as e:
        raise ValueError(f"The download didn't work ({type(e).__name__}). Nothing was changed.") from e
    return data, incoming


def move(a, b):
    """Never over something that's already there, or into it."""
    if b.exists():
        raise ValueError(f"{short(b)} is already there. Nothing was changed.")
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(a), str(b))


def put_away(p):
    """Never deleted: it goes to data/removed."""
    if p.exists():
        move(p, store.DATA / "removed" / f"{p.name[:50]}-{time.time_ns()}")  # names have a limit


def try_it(idea_id, skills_home):
    """Install it in the practice folder only."""
    with installing:
        it, skill = ready(store.load(), idea_id, "result")
        if (pathlib.Path(skills_home) / skill).exists():
            raise ValueError(
                f"You already have a skill called {skill}, and Claude Code would use yours instead. Nothing was changed."
            )
        move(download(it, skill)[1], practice(".claude", "skills", skill))
        given = {"review": "orders.py", "speed": "report.py"}.get(it["test"]["task"])  # what the job works on
        if given:
            put_away(practice(given))
            shutil.copy(JOBS[it["test"]["task"]]["files"][given], practice(given))
        with store.edit() as s:
            store.idea(s, idea_id).update(status="trying", skill=skill, error=None, decided=store.now(), uses={})


def keep(idea_id, skills_home):
    """Install it for every project. One tool per job: it takes the place of the one you had."""
    with installing:
        _keep(idea_id, skills_home)


def _keep(idea_id, skills_home):
    s = store.load()
    it, skill = ready(s, idea_id, "result", "trying")
    home = pathlib.Path(skills_home) / skill
    old = next((x for x in s["ideas"] if x["status"] == "kept" and same_job(x, it) and x["id"] != it["id"]), None)
    if old and it["test"]["now"] != old["name"]:
        raise ValueError(
            f"You already use {old['name']} for this. "
            + (
                f"Remove this one, then test it against {old['name']}."
                if it["status"] == "trying"
                else f"Test it against {old['name']} first."
            )
        )
    # Claude Code would use this one there too
    if any(x["status"] == "trying" and x["skill"] == skill and x["id"] != it["id"] for x in s["ideas"]):
        raise ValueError(f"You're trying another skill called {skill}. Remove that one first.")
    if home.exists() and not (old and old.get("path") == str(home)):
        raise ValueError(f"You already have a skill called {skill}. Nothing was changed.")
    data, incoming = download(it, skill)
    shutil.rmtree(installed(it), ignore_errors=True)
    unpack(data, it["skills"][skill], installed(it))
    same = old and old.get("path") == str(home)
    if same:
        remove(old["id"], it["name"])
    move(incoming, home)
    if old and not same:  # only once the new one is in
        remove(old["id"], it["name"])
    if it["status"] == "trying":
        put_away(place(it))
    with store.edit() as s:
        store.idea(s, idea_id).update(
            status="kept",
            skill=skill,
            error=None,
            path=str(home),
            decided=store.now(),
            uses={},
            replaced=old["name"] if old else None,
        )


def drop(idea_id, status="dropped"):
    with installing, store.edit() as s:
        it = store.idea(s, idea_id)
        if not it or it["status"] not in ("new", "result"):
            raise ValueError("Nothing to drop")
        it.update(status=status, decided=store.now())


def undo_drop(idea_id):
    """Back to where it was: its verdict, or the ones to test. A tool that another one replaced can come back too."""
    with installing, store.edit() as s:
        it = store.idea(s, idea_id)
        if not it or it["status"] not in ("dropped", "skipped", "removed"):
            raise ValueError("Nothing to undo")
        it.pop("decided", None)
        it.pop("note", None)
        it["status"] = "result" if it.get("test") else "new"


def remove(idea_id, replaced_by=None):
    """Uninstall. The verdict stands, so it can be tried or installed again, unless another tool took its place."""
    with installing, store.edit() as s:
        it = store.idea(s, idea_id)
        if not it or it["status"] not in INSTALLED:
            raise ValueError("That isn't installed")
        put_away(place(it))
        for k in ("path", "uses", "replaced", "decided"):
            it.pop(k, None)
        if replaced_by:
            it.update(status="removed", decided=store.now(), note=f"Replaced by {replaced_by}")
        else:
            it.update(status="result" if it.get("test") else "new")


def recover():
    """The app was closed mid-test, mid-scan or while it was putting a tool in the practice folder."""
    shutil.rmtree(scratch(), ignore_errors=True)  # what fenced sides were working on, plugins and installs included
    with store.edit() as s:
        here = {x["skill"] for x in s["ideas"] if x["status"] == "trying"}
        for skill in {x["test"]["skill"] for x in s["ideas"] if x.get("test")} - here:
            put_away(practice(".claude", "skills", skill))
        for x in s["ideas"]:
            if x["status"] == "testing":
                x.update(status="result" if x.get("test") else "new", error="The app closed before the test finished")
        if s["scan"].get("status") == "running":
            s["scan"] = {"status": "error", "error": "The app closed before the scan finished"}
