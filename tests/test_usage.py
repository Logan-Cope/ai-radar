import http.client
import json
import os
import pathlib
import re
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
from datetime import datetime, timezone

from app import bench, server, store, usage
from tests.test_bench import REPO, tar


def line(kind, content, ago=0, **more):
    """One line of a session log, the way Claude Code writes it."""
    at = datetime.fromtimestamp(time.time() - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123Z")
    return {
        "type": kind,
        "message": {"role": kind, "content": content},
        "uuid": str(uuid.uuid4()),
        "timestamp": at,
        "sessionId": "one",
        **more,
    }


def typed(name, ago=0):
    return line(
        "user",
        f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>\n<command-args>a page</command-args>",
        ago,
    )


def called(name, ago=0, **more):
    return line(
        "assistant",
        [{"type": "tool_use", "id": "toolu_1", "name": "Skill", "input": {"skill": name, "args": "a page"}}],
        ago,
        **more,
    )


def said(text, ago=0, **more):
    return line("user", [{"type": "text", "text": text}], ago, **more)


class Logs(unittest.TestCase):
    """Never the real ~/.claude: CLAUDE_CONFIG_DIR points at a temp folder."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name).resolve()
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = self.d / "data"
        env = unittest.mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.d / "claude"))
        env.start()
        self.addCleanup(env.stop)
        self.restart()
        self.addCleanup(self.settle)

    def settle(self):
        """Let a check in the background finish before its folder goes away."""
        with usage._checking:
            pass

    def restart(self):
        usage._read.clear()
        usage._ended = float("-inf")

    def have(self, i="x", status="kept", ago=60):
        with store.edit() as s:
            s["ideas"].append(
                {
                    "id": i,
                    "name": i.upper(),
                    "skill": i,
                    "job": "design a page",
                    "status": status,
                    "decided": store.now(time.time() - ago),
                    "path": str(self.d / "skills" / i),
                    "test": {"task": "page"},
                }
            )

    def log(self, *lines, project="/work/site", session="one"):
        f = self.d / "claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", project) / f"{session}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as h:
            h.write("".join(json.dumps(x, separators=(",", ":"), ensure_ascii=False) + "\n" for x in lines))
        return f

    def use(self, i="x"):
        usage.check()
        return bench.public(store.idea(store.load(), i))["use"]

    def opened(self):
        """Every log that is read from now on, and from which byte."""
        real, got = usage.read, []
        self.addCleanup(setattr, usage, "read", real)
        usage.read = lambda path, names, at, *a: got.append((path.name, at)) or real(path, names, at, *a)
        return got


class Count(Logs):
    def test_typing_its_command_and_claude_choosing_it_both_count(self):
        self.have()
        last = called("x", 10)
        self.log(typed("x", 30), said("Now make one for the bakery", 20), last)
        use = self.use()
        self.assertEqual(use["count"], 2)
        self.assertEqual(use["last"], store.now(usage.seconds(last["timestamp"])))

    def test_a_name_that_is_only_mentioned_is_not_a_use(self):
        self.have()
        command = "<command-name>/x</command-name>"
        self.log(
            {
                "type": "attachment",
                "attachment": {"type": "skill_listing", "content": "- x: makes pages", "tools": ["Skill"]},
                "uuid": "a",
                "timestamp": called("x")["timestamp"],
            },
            {"type": "api-request-blob", "message": called("x")["message"]},
            {"type": "api-request-blob", "message": typed("x")["message"]},
            called("other"),
            called("plugin:x"),
            typed("x-ray"),
            typed("clear"),
            said(f"What does {command} mean?"),
            line("user", "x"),
            line("user", "<command-name>x</command-name>"),
            line("user", [{"type": "tool_result", "tool_use_id": "t", "content": command}]),
            said("Base directory for this skill: /skills/x", isMeta=True),
        )
        self.assertEqual(
            self.use(), {"command": "/x Build a landing page for a small coffee roaster", "count": 0, "last": None}
        )

    def test_what_happened_before_it_was_installed_does_not_count(self):
        self.have(ago=60)
        self.log(typed("x", 3600), said("Again", 3500), called("x", 3400))
        self.assertEqual(self.use()["count"], 0)

    def test_typing_it_and_claude_then_calling_it_is_one_use(self):
        self.have()
        self.log(typed("x", 50), said("Base directory for this skill: /skills/x", 50, isMeta=True))
        self.assertEqual(self.use()["count"], 1)
        self.log(
            line("assistant", [{"type": "text", "text": "On it"}], 49),
            line("user", [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}], 48),
            called("x", 47),
        )
        self.assertEqual(self.use()["count"], 1)  # also when a check came between the two
        self.log(said("Another one, in blue", 40), called("x", 39))
        self.assertEqual(self.use()["count"], 2)

    def test_a_resumed_or_copied_session_counts_once(self):
        self.have()
        lines = [typed("x", 30), said("Again", 20), called("x", 10)]
        self.log(*lines)
        self.assertEqual(self.use()["count"], 2)
        self.log(*[{**x, "sessionId": "two"} for x in lines], project="/work/other", session="two")
        self.assertEqual(self.use()["count"], 2)

    def test_a_tool_you_are_trying_is_counted_in_the_practice_folder_only(self):
        self.have("x", "trying")
        got = self.opened()
        self.assertEqual(self.use()["count"], 0)  # no logs yet
        self.log(called("x"), session="elsewhere")
        self.log(typed("x"), project=str(bench.practice()), session="practice")
        self.assertEqual((self.use()["count"], got), (1, [("practice.jsonl", 0)]))
        self.have("y", "kept")
        self.log(called("y"), session="elsewhere")
        self.log(called("y"), project=str(bench.practice()), session="practice")
        self.assertEqual((self.use("x")["count"], self.use("y")["count"]), (1, 2))

    def test_what_a_helper_agent_does_counts(self):
        self.have()
        self.log(called("x", isSidechain=True), session="one/subagents/agent-1")
        self.assertEqual(self.use()["count"], 1)

    def test_a_skill_that_calls_itself_something_else(self):
        self.have()
        f = self.d / "skills" / "x" / "SKILL.md"
        f.parent.mkdir(parents=True)
        f.write_text('---\nname: "fancy"\ndescription: name: no\n---\nname: neither\n')
        self.log(
            typed("x", 9),
            called("fancy", 8),
            said("Again", 7),
            called("fancy", 6),
            said("And again", 5),
            called("neither", 4),
        )
        self.assertEqual(self.use()["count"], 2)

    def test_a_name_made_to_waste_time_does_not(self):
        self.have()
        f = self.d / "skills" / "x" / "SKILL.md"
        f.parent.mkdir(parents=True)
        f.write_text("---\nname: a" + " " * 100_000 + "b\n---\n")
        began = time.time()
        usage.check()
        self.assertLess(time.time() - began, 0.5)

    def test_lines_it_does_not_understand_are_passed_over(self):
        self.have()
        f = self.log(
            line("user", None),
            line("assistant", "Skill"),
            {"type": "user", "message": "user"},
            {"type": "user"},
            called(None),
        )
        with open(f, "a") as h:
            h.write('{"type":"user" broken\n[1, "user"]\n"user"\n\n')
        self.log(called("x"))
        self.assertEqual(self.use()["count"], 1)


class Reading(Logs):
    def test_a_log_is_read_on_from_where_it_stopped(self):
        self.have()
        size = self.log(called("x", 20)).stat().st_size
        got = self.opened()
        self.use()
        self.use()
        self.log(said("Again", 10), called("x", 5))
        self.assertEqual((self.use()["count"], got), (2, [("one.jsonl", 0), ("one.jsonl", size)]))

    def test_a_tool_installed_during_a_check_is_counted_by_the_next(self):
        self.have("x")
        self.log(said("Hello", 20))
        real = usage.read
        self.addCleanup(setattr, usage, "read", real)

        def slow(*a):
            usage.read = real
            self.have("y", ago=0)
            self.log(called("y"), called("x"))
            return real(*a)

        usage.read = slow
        usage.check()
        self.assertEqual((self.use("y")["count"], self.use("x")["count"]), (1, 1))

    def test_a_broken_link_among_the_logs_stops_nothing(self):
        self.have("x")
        self.have("y", "trying")
        self.log(called("x"))
        self.log(called("y"), project=str(bench.practice()))
        (self.d / "claude" / "projects" / "-gone").symlink_to(self.d / "nowhere")
        self.assertEqual((self.use("x")["count"], self.use("y")["count"]), (1, 1))

    def test_half_a_line_waits_for_the_rest(self):
        self.have()
        f, text = self.log(called("x", 20)), json.dumps(called("x"))
        with open(f, "a") as h:
            h.write(json.dumps(said("Again", 10)) + "\n" + text[:90])
        self.assertEqual(self.use()["count"], 1)
        with open(f, "a") as h:
            h.write(text[90:])
        self.assertEqual(self.use()["count"], 2)

    def test_the_count_outlives_the_logs(self):
        self.have()
        f = self.log(called("x"))
        self.assertEqual(self.use()["count"], 1)
        f.unlink()  # Claude Code clears them after 30 days
        self.restart()
        self.assertEqual(self.use()["count"], 1)

    def test_after_a_restart_only_logs_that_changed_are_read(self):
        self.have(ago=7200)
        old = self.log(called("x", 4000), session="old")
        self.assertEqual(self.use()["count"], 1)
        os.utime(old, (time.time() - 3600,) * 2)
        self.restart()
        got = self.opened()
        self.log(called("x"), session="new")
        self.assertEqual((self.use()["count"], got), (2, [("new.jsonl", 0)]))

    def test_nothing_is_written_when_nothing_was_used(self):
        self.have()
        self.use()
        before = (store.DATA / "radar.json").stat().st_mtime_ns
        self.log(said("Hello"))
        self.use()
        self.assertEqual((store.DATA / "radar.json").stat().st_mtime_ns, before)

    def test_it_finds_the_logs_of_a_folder(self):
        logs = self.d / "claude" / "projects"
        for path, name in (
            ("/tmp/My work/a.b_c", "-tmp-My-work-a-b-c"),
            ("/tmp/Vide\u0301os", "-tmp-Vid-os"),
            ("/tmp/\U0001f4c1 Work", "-tmp----Work"),
            ("/" + "a" * 250, "-" + "a" * 199 + "-k3j9x"),
        ):
            with unittest.mock.patch.object(pathlib.Path, "resolve", lambda p: p):  # /tmp is a link on a Mac
                self.assertIsNone(usage.folder(path))
                (logs / name).mkdir(parents=True)
                (logs / (name + "-next-door")).mkdir()
                self.assertEqual(usage.folder(path).name[:200], name[:200])
        self.assertEqual(usage.folder(self.d / "nowhere"), None)


class Page(Logs):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, bench, "tarball", bench.tarball)
        bench.tarball = lambda repo, sha: tar(REPO)

    def open(self, demo=False):
        web = server.serve(0, self.d / "skills", demo)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.port = web.server_address[1]
        with store.edit() as s:
            s["ideas"].append(
                {
                    "id": "x",
                    "name": "X",
                    "repo": "o/x",
                    "sha": "1",
                    "skills": {"x": "skills/x"},
                    "skill": "x",
                    "job": "design a page",
                    "status": "result",
                    "test": {
                        "skill": "x",
                        "task": "page",
                        "now": "plain Claude",
                        "safety": {"level": "ok", "worry": ""},
                    },
                }
            )

    def ask(self, name=None, **body):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(
            "POST" if name else "GET",
            f"/api/{name or 'state'}",
            json.dumps(body) if name else None,
            {"Host": f"localhost:{self.port}", "X-Radar": "1"},
        )
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def test_from_the_button_to_used_just_now(self):
        self.open()
        code, s = self.ask("try", id="x")
        self.assertEqual((code, s["ideas"][0]["status"], s["ideas"][0]["use"]["count"]), (200, "trying", 0))
        self.log(typed("x"), project=str(bench.practice()))
        until = time.time() + 10
        while self.ask()[1]["ideas"][0]["use"]["count"] != 1:
            self.assertLess(time.time(), until)
            time.sleep(0.05)
        _, s = self.ask("install", id="x")
        self.assertEqual(
            (s["ideas"][0]["status"], s["ideas"][0]["use"]),
            ("kept", {"command": "/x Build a landing page for a small coffee roaster", "count": 0, "last": None}),
        )
        _, s = self.ask("remove", id="x")
        self.assertEqual(s["ideas"][0]["status"], "result")

    def test_nothing_else_happens_to_a_tool_while_it_is_being_installed(self):
        self.open()
        self.addCleanup(setattr, bench, "run", bench.run)
        bench.run = lambda *a: None
        real, downloading = bench.tarball, threading.Event()
        bench.tarball = lambda *a: downloading.set() or time.sleep(0.3) or real(*a)
        for name in ("drop", "again"):
            downloading.clear()
            press = threading.Thread(target=self.ask, args=("try",), kwargs={"id": "x"})
            press.start()
            downloading.wait(5)
            self.assertEqual(self.ask(name, id="x")[0], 400, name)
            press.join()
            self.assertEqual(self.ask("remove", id="x")[1]["ideas"][0]["status"], "result", name)

    def test_the_demo_never_installs(self):
        self.open(demo=True)
        self.assertEqual(self.ask("try", id="x")[0], 200)
        code, s = self.ask("install", id="x")
        self.assertEqual((code, "demo" in s["error"], (self.d / "skills").exists()), (400, True, False))
        self.assertEqual(self.ask()[1]["ideas"][0]["status"], "trying")

    def test_the_page_never_waits_for_a_check(self):
        self.open()
        self.ask("try", id="x")
        self.settle()
        self.restart()
        started, go = [], threading.Event()
        self.addCleanup(setattr, usage, "check", usage.check)
        usage.check = lambda: started.append(1) or go.wait(10)
        self.addCleanup(go.set)
        began = time.time()
        for _ in range(5):
            self.ask()
        self.assertLess(time.time() - began, 2)
        self.assertEqual(len(started), 1)  # one at a time

    def test_a_folder_that_vanishes_during_a_check_only_delays_it(self):
        self.open()
        self.ask("try", id="x")
        self.settle()
        self.restart()
        self.addCleanup(setattr, usage, "check", usage.check)
        self.addCleanup(setattr, threading, "excepthook", threading.excepthook)
        started, printed = [], []
        threading.excepthook = printed.append

        def check():
            started.append(1)
            raise FileNotFoundError("gone")

        usage.check = check
        for _ in range(2):
            self.ask()
            self.settle()
            usage._ended = float("-inf")
        self.assertEqual((len(started), printed), (2, []))

    def test_nothing_is_read_when_nothing_is_installed(self):
        self.open()
        self.addCleanup(setattr, usage, "check", usage.check)
        started = []
        usage.check = lambda: started.append(1)
        self.ask()
        self.settle()
        self.assertEqual(started, [])


if __name__ == "__main__":
    unittest.main()
