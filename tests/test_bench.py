import http.client
import io
import os
import pathlib
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error

from app import bench, claude, pick, safety, store, verdict


def tar(files, links=()):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for n, c in files.items():
            i = tarfile.TarInfo("repo-abc/" + n)
            i.size, i.mode = len(c), 0o755 if n.endswith(".sh") else 0o644
            t.addfile(i, io.BytesIO(c.encode()))
        for n, to in links:
            i = tarfile.TarInfo("repo-abc/" + n)
            i.type, i.linkname = tarfile.SYMTYPE, to
            t.addfile(i)
    return b.getvalue()


SHELL = "Pastes into sh, which Windows doesn't have: tests/test_windows.py pastes the Windows lines"
REPO = {
    "skills/x/SKILL.md": "do x",
    "skills/x/ref/a.md": "a",
    "skills/x/run.sh": "echo hi",
    "hooks/h.js": "go()",
    "README.md": "r",
}


class Bench(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        for mod, name, val in [
            (store, "DATA", self.d / "data"),
            (bench, "tarball", lambda r, s: tar(REPO)),
            (bench, "scratch", lambda: self.d / "scratch"),  # where a fenced side works, so nothing is left in /tmp
            (claude, "run", self.fake),
            (
                safety,
                "check",
                lambda f, n, m, plugin=(), main="SKILL.md": {
                    "level": self.level,
                    "does": [],
                    "worry": "Reads your keys",
                    "cost": 0,
                },
            ),
            (verdict, "compare", lambda *a: {"winner": self.winner, "why": "w", "new": {}, "now": {}, "cost": 0}),
        ]:
            self.addCleanup(setattr, mod, name, getattr(mod, name))
            setattr(mod, name, val)
        self.asked, self.home, self.level, self.winner = {}, self.d / "skills", "ok", "new"

    def fake(self, prompt, cwd, **k):
        cwd = pathlib.Path(cwd)
        self.asked[cwd.name] = (prompt, sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file()))
        (cwd / "index.html").write_text(cwd.name)
        return {"text": "", "data": None, "cost": 0.1, "seconds": 5}

    def add(self, i, job="design a page"):
        with store.edit() as s:
            s["ideas"].append(
                {
                    "id": i,
                    "name": i.upper(),
                    "repo": "o/" + i,
                    "sha": "1",
                    "skills": {i: "skills/x"},
                    "skill": i,
                    "job": job,
                    "status": "new",
                }
            )

    def get(self, i):
        return store.idea(store.load(), i)

    def through(self, i):
        bench.run(i, "page")
        bench.keep(i, self.home)

    def trying(self, i, task="page", own=None):
        self.add(i)
        bench.run(i, task, own)
        bench.try_it(i, self.home)

    def files(self, p):
        return sorted(f.name for f in p.rglob("*") if f.is_file())

    def command(self, i):
        return bench.public(self.get(i))["use"]["command"]

    def paste(self, command):
        """Run it in a real shell with a stand-in for claude. Returns the folder it ran in and what it was given."""
        fake = self.d / "bin" / "claude"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text('#!/bin/sh\npwd -P\nprintf "%s\\n" "$@"\n')
        fake.chmod(0o755)
        r = subprocess.run(
            ["sh", "-c", command],
            capture_output=True,
            text=True,
            cwd="/",
            env={"HOME": str(self.d), "PATH": f"{fake.parent}:/usr/bin:/bin"},
        )
        self.assertEqual(r.stderr, "")
        return r.stdout.splitlines()

    def test_only_text_is_copied_into_the_test(self):
        self.add("x")
        bench.run("x", "page")
        self.assertEqual(self.asked["new"][1], ["tool/SKILL.md", "tool/ref/a.md"])
        self.assertEqual(self.asked["now"][1], [])
        self.assertNotIn("tool/SKILL.md", self.asked["now"][0])

    def test_nothing_escapes_the_folder(self):
        sneaky = tar(
            {"skills/x/SKILL.md": "s", "skills/x/../../../evil.md": "e"}, [("skills/x/link.md", "../../outside.txt")]
        )
        bench.unpack(sneaky, "skills/x", self.d / "t" / "u")
        self.assertEqual(self.files(self.d / "t"), ["SKILL.md"])

    def test_radar_makes_the_call(self):
        self.add("x")
        for winner, call in (("new", "adopt"), ("same", "skip")):
            self.winner = winner
            bench.run("x", "page")
            self.assertEqual(self.get("x")["test"]["call"], call)
        self.assertEqual(self.get("x")["test"]["record"], ["new", "same"])
        bench.run("x", "copy")
        self.assertEqual(self.get("x")["test"]["record"], ["same"])  # another job starts its own count

    def test_an_unsafe_tool_is_never_used_or_installed(self):
        self.add("x")
        self.level = "no"
        bench.run("x", "page")
        self.assertEqual((self.get("x")["test"]["call"], self.asked), ("skip", {}))
        with self.assertRaises(ValueError):
            bench.keep("x", self.home)
        self.assertFalse(self.home.exists())

    def test_it_only_replaces_a_tool_it_was_compared_with(self):
        for i in ("x", "y"):
            self.add(i)
            bench.run(i, "page")
        bench.keep("x", self.home)
        with self.assertRaisesRegex(ValueError, "against X"):
            bench.keep("y", self.home)
        self.assertEqual([p.name for p in self.home.iterdir()], ["x"])
        bench.run("y", "page")
        bench.keep("y", self.home)
        self.assertEqual([p.name for p in self.home.iterdir()], ["y"])

    def test_a_retest_that_finishes_after_install_leaves_it_installed(self):
        self.add("x")
        bench.run("x", "page")
        bench.keep("x", self.home)
        bench.run("x", "page")
        self.assertEqual(self.get("x")["status"], "kept")

    def test_a_failed_check_leaves_no_copy_behind(self):
        self.add("x")

        def boom(*a):
            raise claude.ClaudeError("usage limit")

        safety.check = boom
        bench.run("x", "page")
        self.assertEqual(list((store.DATA / "tests").rglob("run.sh")), [])

    def test_not_for_me_can_be_undone(self):
        for i, tested in (("x", False), ("y", True)):
            self.add(i, "job " + i)
            if tested:
                bench.run(i, "page")
            before = self.get(i)
            bench.drop(i, "dropped" if tested else "skipped")
            bench.undo_drop(i)
            self.assertEqual(self.get(i), before)
        with self.assertRaises(ValueError):
            bench.undo_drop("x")

    def test_you_can_overrule_it(self):
        self.add("x")
        with self.assertRaises(ValueError):
            bench.keep("x", self.home)
        self.winner = "now"
        bench.run("x", "page")
        bench.keep("x", self.home)
        self.assertEqual(self.files(self.home / "x"), ["SKILL.md", "a.md", "run.sh"])

    def test_one_tool_per_job_and_the_next_test_is_against_it(self):
        self.add("x")
        self.through("x")
        self.add("y")
        self.through("y")
        self.assertIn("tool/SKILL.md", self.asked["now"][0])
        self.assertEqual(self.get("y")["test"]["now"], "X")
        self.assertEqual(
            (self.get("x")["status"], self.get("y")["status"], [p.name for p in self.home.iterdir()]),
            ("removed", "kept", ["y"]),
        )

    def test_a_failed_retest_keeps_the_result_and_the_skill_it_tested(self):
        self.add("x")
        bench.run("x", "page")

        def boom(*a, **k):
            raise claude.ClaudeError("usage limit")

        claude.run = boom
        with store.edit() as s:
            store.idea(s, "x").update(status="testing", skill="other", skills={"x": "skills/x", "other": "skills/x"})
        bench.run("x", "page")
        self.assertEqual((self.get("x")["status"], self.get("x")["error"]), ("result", "usage limit"))
        bench.keep("x", self.home)
        self.assertEqual([p.name for p in self.home.iterdir()], ["x"])

    def test_closing_mid_retest_keeps_the_result(self):
        self.add("x")
        bench.run("x", "page")
        with store.edit() as s:
            store.idea(s, "x")["status"] = "testing"
        bench.recover()
        self.assertEqual(self.get("x")["status"], "result")

    def test_keep_pressed_in_two_windows_installs_once(self):
        self.add("x")
        bench.run("x", "page")
        slow = bench.tarball
        bench.tarball = lambda r, s: time.sleep(0.1) or slow(r, s)
        errors = []

        def press():
            try:
                bench.keep("x", self.home)
            except Exception as e:
                errors.append(type(e))

        both = [threading.Thread(target=press) for _ in range(2)]
        [t.start() for t in both]
        [t.join() for t in both]
        self.assertEqual(errors, [ValueError])
        self.assertEqual(self.files(self.home), ["SKILL.md", "a.md", "run.sh"])

    def test_trying_it_changes_nothing_outside_the_practice_folder(self):
        real, got = bench.tarball, []
        bench.tarball = lambda *a: got.append(a) or real(*a)
        self.winner = "now"  # whatever the verdict
        self.trying("x")
        self.assertEqual((self.get("x")["status"], got[-1]), ("trying", ("o/x", "1")))
        self.assertEqual(
            self.files(store.DATA / "practice" / ".claude" / "skills" / "x"), ["SKILL.md", "a.md", "run.sh"]
        )
        self.assertFalse(self.home.exists())

    def test_only_a_tested_and_safe_tool_can_be_tried(self):
        self.add("x")
        with self.assertRaisesRegex(ValueError, "Test it first"):
            bench.try_it("x", self.home)
        self.level = "no"
        bench.run("x", "page")
        with self.assertRaisesRegex(ValueError, "Reads your keys"):
            bench.try_it("x", self.home)
        self.assertFalse((store.DATA / "practice").exists())

    def test_trying_never_overwrites_a_skill(self):
        there = store.DATA / "practice" / ".claude" / "skills" / "x"
        there.mkdir(parents=True)
        (there / "mine.md").write_text("mine")
        with self.assertRaisesRegex(ValueError, "already there"):
            self.trying("x")
        self.assertEqual((self.files(there), self.get("x")["status"]), (["mine.md"], "result"))

    def test_it_says_so_when_claude_would_use_your_own_skill_instead(self):
        (self.home / "x").mkdir(parents=True)  # Claude Code picks this one over one that's in a project
        with self.assertRaisesRegex(ValueError, "already have a skill called x"):
            self.trying("x")
        self.assertFalse((store.DATA / "practice").exists())

    def test_you_can_try_one_without_testing_it_against_the_one_you_use(self):
        self.add("y")
        bench.run("y", "page")  # tested before x was installed
        self.add("x")
        self.through("x")
        bench.try_it("y", self.home)
        self.assertEqual(
            (self.get("x")["status"], self.get("y")["status"], [p.name for p in self.home.iterdir()]),
            ("kept", "trying", ["x"]),
        )
        with self.assertRaisesRegex(ValueError, "Remove this one, then test it against X"):
            bench.keep("y", self.home)
        self.assertEqual(self.get("y")["status"], "trying")

    def test_installing_puts_the_practice_copy_away(self):
        self.trying("x")
        bench.keep("x", self.home)
        self.assertEqual(
            (self.get("x")["status"], self.files(self.home / "x")), ("kept", ["SKILL.md", "a.md", "run.sh"])
        )
        self.assertEqual(self.files(store.DATA / "practice"), [])
        self.assertEqual(self.files(store.DATA / "removed"), ["SKILL.md", "a.md", "run.sh"])

    def test_a_download_that_fails_says_so_and_changes_nothing(self):
        self.trying("x")
        for broken in (urllib.error.URLError("offline"), http.client.IncompleteRead(b""), tar(REPO)[:60], b"<html>"):

            def download(*a, broken=broken):
                if isinstance(broken, bytes):
                    return broken
                raise broken

            bench.tarball = download
            with self.assertRaisesRegex(ValueError, "download didn't work"):
                bench.keep("x", self.home)
            self.assertEqual(
                (self.get("x")["status"], self.files(store.DATA / "practice"), self.home.exists()),
                ("trying", ["SKILL.md", "a.md", "run.sh"], False),
            )

    def test_a_skill_that_appears_during_the_download_is_left_alone(self):
        self.add("x")
        bench.run("x", "page")
        real = bench.tarball

        def slow(*a):
            (self.home / "x").mkdir(parents=True)
            (self.home / "x" / "mine.md").write_text("mine")
            return real(*a)

        bench.tarball = slow
        with self.assertRaisesRegex(ValueError, "already there"):
            bench.keep("x", self.home)
        self.assertEqual((self.files(self.home), self.get("x")["status"]), (["mine.md"], "result"))

    @unittest.skipIf(os.name == "nt", "Windows has no execute permission: it runs a script by its file type")
    def test_scripts_can_still_be_run(self):
        self.trying("x")
        there = store.DATA / "practice" / ".claude" / "skills" / "x"
        self.assertEqual([os.access(there / f, os.X_OK) for f in ("run.sh", "SKILL.md")], [True, False])

    def test_two_tools_with_the_same_skill_name_do_not_get_mixed_up(self):
        self.trying("x")
        self.add("y", "write an email")
        with store.edit() as s:
            store.idea(s, "y").update(skill="x", skills={"x": "skills/x"})
        bench.run("y", "copy")
        with self.assertRaisesRegex(ValueError, "trying another skill called x"):
            bench.keep("y", self.home)  # the command for trying x would run this one instead
        bench.remove("x")
        bench.keep("y", self.home)
        self.assertEqual(self.get("y")["status"], "kept")

    def test_a_skill_with_a_very_long_name_can_be_removed(self):
        self.add("x")
        with store.edit() as s:
            store.idea(s, "x").update(skill="n" * 240, skills={"n" * 240: "skills/x"})
        bench.run("x", "page")
        bench.try_it("x", self.home)
        bench.remove("x")
        self.assertEqual(
            (self.get("x")["status"], self.files(store.DATA / "removed")), ("result", ["SKILL.md", "a.md", "run.sh"])
        )

    def test_removing_it_brings_the_verdict_back(self):
        self.trying("x")
        before = self.get("x")["test"]
        bench.remove("x")
        self.assertEqual(
            (self.get("x")["status"], self.get("x")["test"], self.files(store.DATA / "practice")),
            ("result", before, []),
        )
        with self.assertRaises(ValueError):
            bench.remove("x")
        bench.keep("x", self.home)
        bench.remove("x")
        x = bench.public(self.get("x"))
        self.assertEqual((x["status"], list(self.home.iterdir())), ("result", []))
        self.assertFalse({"path", "use", "uses", "replaced", "note"} & set(x))
        self.assertEqual(len(list((store.DATA / "removed").iterdir())), 2)
        bench.try_it("x", self.home)
        self.assertEqual(self.get("x")["status"], "trying")

    def test_a_replaced_tool_says_by_what(self):
        for i in ("x", "y"):
            self.add(i)
            self.through(i)
        self.assertEqual(
            (self.get("x")["status"], self.get("x")["note"], self.get("y")["replaced"]),
            ("removed", "Replaced by Y", "X"),
        )

    def test_a_replaced_tool_can_be_brought_back(self):
        self.add("x"), self.through("x"), self.add("y"), self.through("y")
        self.assertEqual(self.get("x")["status"], "removed")
        bench.undo_drop("x")
        self.assertEqual((self.get("x")["status"], self.get("x").get("note")), ("result", None))
        bench.remove("y")
        bench.keep("x", self.home)
        self.assertEqual([p.name for p in self.home.iterdir()], ["x"])

    def test_the_old_tool_stays_until_the_new_one_is_in(self):
        self.add("x"), self.through("x"), self.add("y")
        bench.run("y", "page")
        real = bench.move

        def full(a, b):
            if b.parent == self.home:
                raise OSError("disk full")
            real(a, b)

        with unittest.mock.patch.object(bench, "move", full), self.assertRaises(OSError):
            bench.keep("y", self.home)
        self.assertEqual(
            (self.get("x")["status"], self.get("y")["status"], [p.name for p in self.home.iterdir()]),
            ("kept", "result", ["x"]),
        )

    def test_a_tool_left_half_installed_is_put_away_at_the_next_start(self):
        self.trying("x")
        with store.edit() as s:  # the app died after moving it and before saving that
            store.idea(s, "x").update(status="result")
        bench.recover()
        bench.try_it("x", self.home)
        self.assertEqual(self.get("x")["status"], "trying")

    def test_a_retest_that_finishes_after_you_tried_it_leaves_it_there(self):
        self.trying("x")
        bench.run("x", "page")
        self.assertEqual(self.get("x")["status"], "trying")

    def test_a_review_tool_gets_something_to_review(self):
        self.trying("x", "review")
        self.assertEqual((store.DATA / "practice" / "orders.py").read_text(), bench.BUG_FILE.read_text())
        self.assertIn("orders.py", self.command("x"))
        bench.keep("x", self.home)
        self.assertNotIn("orders.py", self.command("x"))  # your own projects don't have that file
        (store.DATA / "practice" / "orders.py").write_text("fixed")
        self.trying("y", "review")  # every tool gets the same file, and what you did to it stays
        self.assertEqual((store.DATA / "practice" / "orders.py").read_text(), bench.BUG_FILE.read_text())
        self.assertIn("fixed", [f.read_text() for f in (store.DATA / "removed").glob("orders.py-*")])

    def test_a_speed_tool_gets_something_to_speed_up(self):
        with unittest.mock.patch.object(bench, "fence", lambda: True):  # Claude Code is faked, so the fence can be
            self.trying("x", "speed")
        self.assertEqual((store.DATA / "practice" / "report.py").read_text(), bench.SLOW.read_text())
        self.assertIn("report.py", self.command("x"))
        bench.keep("x", self.home)
        self.assertNotIn("report.py", self.command("x"))  # your own projects don't have that file

    @unittest.skipIf(os.name == "nt", SHELL)
    def test_what_to_type_next(self):
        self.trying("x")
        self.assertEqual(
            self.paste(self.command("x")),
            [str((store.DATA / "practice").resolve()), "/x Build a landing page for a small coffee roaster"],
        )
        bench.keep("x", self.home)
        self.assertEqual(self.command("x"), "/x Build a landing page for a small coffee roaster")

    @unittest.skipIf(os.name == "nt", SHELL)
    def test_the_command_works_in_any_folder_and_for_any_job(self):
        home = unittest.mock.patch.dict(os.environ, HOME=str(self.d))
        home.start()
        self.addCleanup(home.stop)
        store.DATA = self.d / "Dad's big $HOME `folder`" / "data"
        jobs = {
            'Say "hi" to $USER': None,
            "run `pwd` and $(pwd)": None,
            "Dad's site": None,
            "50% off!": None,
            'Dad\'s "big" $9 sale!': None,
            r"C:\new\table": None,
            "; echo oops #": None,
            "caf\u00e9 \u2615": None,
            "two\nlines\tand a tab": "two lines and a tab",
            "bell\x07 and \x1b[31mcolour": "bell and [31mcolour",
        }
        for n, (own, given) in enumerate(jobs.items()):
            self.trying(f"x{n}", "own", own)
            command = self.command(f"x{n}")
            self.assertTrue(command.startswith("cd ~/"), command)
            self.assertNotRegex(command, r"[\x00-\x1f]")
            self.assertEqual(self.paste(command), [str((store.DATA / "practice").resolve()), f"/x{n} {given or own}"])

    @unittest.skipIf(os.name == "nt", "On Windows the folder is always given in full: tests/test_windows.py")
    def test_a_folder_outside_your_home_is_given_in_full(self):
        self.trying("x")
        self.assertIn(f"cd {store.DATA / 'practice'} ", self.command("x"))

    @unittest.skipIf(os.name == "nt", SHELL)
    def test_a_long_job_is_cut_to_something_you_can_paste(self):
        for i, own in (("x", "make it blue " * 300), ("y", "\u9752" * 3000)):  # some languages have no spaces to cut at
            self.trying(i, "own", own)
            given = self.paste(self.command(i))[1]
            self.assertEqual((len(given), given[:50], given[-3:]), (203, f"/{i} {own}"[:50], "..."))

    def test_the_page_gets_a_count_and_not_the_notes_behind_it(self):
        self.trying("x")
        use = bench.public(self.get("x"))["use"]
        self.assertEqual((use["count"], use["last"], sorted(use)), (0, None, ["command", "count", "last"]))
        with store.edit() as s:
            store.idea(s, "x")["uses"] = {"b": 1766187900, "a": 1766187816}
        x = bench.public(self.get("x"))
        self.assertEqual((x["use"]["count"], x["use"]["last"]), (2, store.now(1766187900)))
        self.assertFalse({"uses", "sha"} & set(x))

    def test_what_an_older_radar_installed_still_loads(self):
        old = {
            "name": "X",
            "repo": "o/x",
            "sha": "1",
            "skills": {"x": "skills/x"},
            "skill": "x",
            "job": "design a page",
            "decided": "2026-12-01T10:00:00-0500",
            "path": str(self.home / "x"),
            "test": {
                "skill": "x",
                "task": "page",
                "now": "plain Claude",
                "record": ["new"],
                "safety": {"level": "ok"},
                "call": "adopt",
            },
        }
        with store.edit() as s:
            s["ideas"] += [
                {**old, "id": "a", "status": "kept"},
                {**old, "id": "b", "status": "removed", "note": "You removed it"},
            ]
        a, b = bench.public(self.get("a")), bench.public(self.get("b"))
        self.assertEqual(
            a["use"], {"command": "/x Build a landing page for a small coffee roaster", "count": 0, "last": None}
        )
        self.assertEqual((b["status"], b["note"], "use" in b), ("removed", "You removed it", False))

    def test_both_sides_get_the_same_rules(self):
        self.add("x")
        bench.run("x", "page")
        self.assertIn(bench.RULES, self.asked["new"][0])
        self.assertIn(bench.RULES, self.asked["now"][0])

    def test_paths_never_show_the_home_folder(self):
        self.assertEqual(bench.short(pathlib.Path.home() / ".claude" / "skills" / "x"), "~/.claude/skills/x")
        self.assertEqual(bench.short(store.ROOT / "data-demo" / "skills" / "x"), "data-demo/skills/x")

    def test_your_own_skill_is_never_overwritten(self):
        (self.home / "x").mkdir(parents=True)
        (self.home / "x" / "mine.md").write_text("mine")
        self.add("x")
        bench.run("x", "page")
        with self.assertRaises(ValueError):
            bench.keep("x", self.home)
        self.assertEqual(self.files(self.home / "x"), ["mine.md"])

    def test_a_failed_test_goes_back_to_try_with_the_reason(self):
        def boom(*a, **k):
            raise claude.ClaudeError("not signed in")

        claude.run = boom
        self.add("x")
        bench.run("x", "page")
        self.assertEqual((self.get("x")["status"], self.get("x")["error"]), ("new", "not signed in"))


class Pick(unittest.TestCase):
    INFO = {
        "repo": "o/taste",
        "skills": {"copywriting": "skills/copywriting", "taste-page": "skills/taste-page"},
        "files": ["skills/taste-page/SKILL.md", "skills/taste-page/go.mjs", "hooks/x.sh"],
    }

    def test_best_skill_fits_the_idea_and_its_code_is_counted(self):
        self.assertEqual(pick.best_skill(self.INFO, "Taste design a landing page"), "taste-page")

    def pick(self, ideas, inspect):
        old = claude.run, pick.inspect
        self.addCleanup(lambda: (setattr(claude, "run", old[0]), setattr(pick, "inspect", old[1])))
        claude.run = lambda *a, **k: {"data": {"ideas": ideas, "news": []}, "cost": 0}
        pick.inspect = inspect
        items = [
            {"source": "GitHub", "title": r, "url": "https://github.com/" + r, "about": "", "repos": [r]}
            for r in ("a/b", "c/d")
        ]
        return pick.pick(items, {**store.EMPTY, "profile": "p"})

    def want(self, repo, n=0, job="design a page"):
        return {"name": repo, "repo": repo, "what": "w", "why": "y", "job": job, "task": "page", "from": [n]}

    def test_a_repo_no_source_mentioned_is_not_an_idea(self):
        def info(r):
            return {
                "repo": r,
                "sha": "1",
                "stars": 1,
                "license": None,
                "updated": "",
                "skills": {"s": "s"},
                "files": [],
            }

        ideas = self.pick([self.want("evil/never-listed"), self.want("a/b")], info)[0]
        self.assertEqual([i["repo"] for i in ideas], ["a/b"])

    def test_an_idea_github_would_not_let_us_check_comes_back_next_scan(self):
        def limited(r):
            raise urllib.error.HTTPError("u", 403, "rate limit", {}, None)

        _, _, _, skipped, again = self.pick([self.want("a/b")], limited)
        self.assertEqual(again, ["https://github.com/a/b"])
        self.assertIn("hourly limit", skipped[0])

    def test_repos_that_look_wrong_are_not_fetched(self):
        for bad in ("../../x", "../..", "", None):
            self.assertIsNone(pick.inspect(bad))


if __name__ == "__main__":
    unittest.main()
