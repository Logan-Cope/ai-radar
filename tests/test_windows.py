"""Windows: the lines Try it yourself gives, pasted into Command Prompt and both PowerShells; Claude Code found where
Windows installs put it, and given exactly what Radar asks; and one Radar to a port."""

import base64
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from app import bench, claude, pick, safety, server, store, verdict

WINDOWS = os.name == "nt"
FOLDER = "Dad's & (big) ^ folder; caf\u00e9"  # where Radar might have been put
LONG = "make it blue " * 300
JOBS = {  # your own job, and what Claude Code is given on Windows
    'Say "hi" to $USER': "Say hi to USER",
    "run `pwd` and $(pwd)": "run pwd and (pwd)",
    "Dad's site": "Dad's site",
    "50% off!": "50 off",
    'Dad\'s "big" $9 sale!': "Dad's big 9 sale",
    "%PATH% & %USERNAME% | <b> ^ !": "PATH USERNAME b",
    r"C:\new\table": r"C:\new\table",
    "ends in a slash\\\\": "ends in a slash",  # it would escape the closing quote
    "; echo oops #": "; echo oops #",
    "\u201csmart\u201d and \u2018single\u2019 quotes": "smart and \u2018single\u2019 quotes",  # PowerShell ends a string at the first two
    "caf\u00e9 \u2615": "caf\u00e9 \u2615",
    "two\nlines\tand a tab": "two lines and a tab",
    "bell\x07 and \x1b[31mcolour": "bell and [31mcolour",
    LONG: LONG[:197] + "...",  # cut to 200 with the "/x ", as on a Mac
}
# A stand-in for Claude Code, installed the way npm installs it: a .cmd that hands its arguments to a program
STAND_IN = '@"%STAND_IN_PYTHON%" "%~dp0record.py" %*\r\n'
RECORD = """import json, os, pathlib, sys
got = {"folder": os.getcwd(), "args": sys.argv[1:]}
if "-p" in got["args"]:  # print mode reads the prompt from stdin
    got["input"] = sys.stdin.buffer.read().decode("utf-8")
pathlib.Path(__file__).with_name("got.json").write_text(json.dumps(got), "utf-8")
print(json.dumps({"type": "result", "result": "", "structured_output": {"ok": True}, "total_cost_usd": 0, "duration_ms": 0}))
"""


def lines(own=None, status="trying"):
    """What Radar gives for tool x, tested on the landing page or on your own job."""
    test = {"task": "own", "own": own} if own else {"task": "page"}
    return bench.use({"skill": "x", "job": "design a page", "status": status, "test": test})["command"]


def stand_in(folder):
    folder.mkdir(parents=True)
    (folder / "record.py").write_text(RECORD, "utf-8")
    (folder / "claude.cmd").write_text(STAND_IN, "utf-8")
    return folder / "claude.cmd"


class TempData(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = self.d / FOLDER / "data"


class Lines(TempData):
    """What Try it yourself shows on Windows, checked on any computer."""

    def setUp(self):
        super().setUp()
        on = mock.patch.object(bench, "WINDOWS", True)
        on.start()
        self.addCleanup(on.stop)

    def test_two_lines_one_to_go_to_the_practice_folder_and_one_to_start_claude_code(self):
        self.assertEqual(
            lines(),
            f'pushd "{store.DATA / "practice"}"\nclaude "/x Build a landing page for a small coffee roaster"',
        )

    def test_your_own_job_loses_what_one_of_the_shells_would_change(self):
        for own, given in JOBS.items():
            self.assertEqual(lines(own).split("\n")[1], f'claude "/x {given}"', own)

    def test_once_installed_it_is_what_you_type_in_claude_code(self):
        self.assertEqual(lines(status="kept"), "/x Build a landing page for a small coffee roaster")


@unittest.skipUnless(WINDOWS, "Command Prompt and PowerShell come with Windows")
class Paste(TempData):
    """The lines pasted into each shell, with a stand-in for Claude Code that writes down where it ran and what it got."""

    def setUp(self):
        super().setUp()
        bench.practice().mkdir(parents=True)
        self.bin = stand_in(self.d / "bin").parent

    def paste(self, shell, text):
        got = self.bin / "got.json"
        if got.exists():
            got.unlink()
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "STAND_IN_PYTHON": sys.executable}
        if shell == "cmd":  # Command Prompt runs each line as it comes, which & does too
            run = 'cmd.exe /d /s /c "' + " & ".join(text.split("\n")) + '"'
        else:  # PowerShell gets a paste of several lines as one script
            env.pop("PSMODULEPATH", None)  # the one this test runs under could be the other PowerShell's
            script = base64.b64encode(text.encode("utf-16-le")).decode()
            run = [shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", script]
        r = subprocess.run(run, cwd=self.d, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        said = (r.stdout + r.stderr).decode("utf-8", "replace")
        self.assertTrue(got.exists(), f"{shell} never started claude:\n{text}\n{said}")
        return json.loads(got.read_text("utf-8"))

    def check(self, shell):
        """Claude Code starts in the practice folder with the job, whatever the job and wherever Radar is."""
        for own, given in JOBS.items():
            with self.subTest(job=own[:30]):
                got = self.paste(shell, lines(own))
                self.assertTrue(os.path.samefile(got["folder"], bench.practice()), got["folder"])
                self.assertEqual(got["args"], [f"/x {given}"])

    def test_command_prompt(self):
        self.check("cmd")

    def test_windows_powershell(self):
        self.check("powershell")

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 isn't installed")
    def test_powershell_7(self):
        self.check("pwsh")


@unittest.skipUnless(WINDOWS, "Windows only")
class Find(unittest.TestCase):
    def test_claude_code_is_found_where_windows_installs_put_it(self):
        for where in (r"me\.local\bin\claude.exe", r"roaming\npm\claude.cmd"):  # its installer, and npm
            with self.subTest(where), tempfile.TemporaryDirectory() as d:
                f = pathlib.Path(d, where)
                f.parent.mkdir(parents=True)
                f.touch()
                env = {"USERPROFILE": str(pathlib.Path(d, "me")), "APPDATA": str(pathlib.Path(d, "roaming")), "PATH": d}
                with mock.patch.dict(os.environ, env):
                    self.assertTrue(os.path.samefile(claude.exe(), f))


@unittest.skipUnless(WINDOWS, "Windows only")
class Call(unittest.TestCase):
    def test_what_radar_asks_reaches_claude_code_intact(self):
        """npm installs Claude Code as a .cmd, so what Radar sends goes through Command Prompt on the way."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        cmd, folder = stand_in(pathlib.Path(d.name, "npm folder")), pathlib.Path(d.name, "a test folder")
        folder.mkdir()
        prompt = 'Judge "these" & <b>50%</b> ^ | ! $HOME `x` caf\u00e9 \u2615\nand this line'
        real, sent = subprocess.Popen, []

        def spy(args, **k):
            sent.append(list(args))
            return real(args, **k)

        for schema in (pick.SCHEMA, safety.SCHEMA, safety.FIRST, verdict.SCHEMA, verdict.STUCK):
            for tools in ("", bench.TOOLS):
                with (
                    self.subTest(schema=list(schema["properties"]), tools=tools),
                    mock.patch.object(claude, "exe", lambda: str(cmd)),
                    mock.patch.object(subprocess, "Popen", spy),
                    mock.patch.dict(os.environ, STAND_IN_PYTHON=sys.executable),
                ):
                    answer = claude.run(prompt, folder, tools=tools, schema=schema)
                    got = json.loads(cmd.with_name("got.json").read_text("utf-8"))
                    self.assertEqual(got["args"], sent[-1][1:])
                    self.assertEqual(json.loads(got["args"][got["args"].index("--json-schema") + 1]), schema)
                    self.assertEqual(got["input"].splitlines(), prompt.splitlines())  # Windows makes \n into \r\n
                    self.assertTrue(os.path.samefile(got["folder"], folder))
                    self.assertEqual(answer["data"], {"ok": True})


class OnePort(unittest.TestCase):
    """Python's web server lets its port be reused, and Windows then lets a second program listen on it as well."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(setattr, store, "DATA", store.DATA)
        store.DATA = pathlib.Path(d.name) / "data"
        self.skills = pathlib.Path(d.name) / "skills"

    def open(self, port=0):
        web = server.serve(port, self.skills)
        self.addCleanup(web.server_close)
        return web

    def test_a_second_radar_on_the_same_port_does_not_start(self):
        port = self.open().server_address[1]
        with self.assertRaises(OSError):
            self.open(port)

    def test_it_starts_again_right_after_it_was_used(self):
        web = self.open()
        port = web.server_address[1]
        threading.Thread(target=web.serve_forever, daemon=True).start()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall(f"GET / HTTP/1.0\r\nHost: localhost:{port}\r\n\r\n".encode())
            while c.recv(65536):  # Radar closes it first, as it does for a browser
                pass
        web.shutdown()
        web.server_close()
        self.open(port)


if __name__ == "__main__":
    unittest.main()
