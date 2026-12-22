"""Stopping Radar stops what it started: Ctrl+C, closing the terminal, being told to stop, or a run that just ended.
Claude Code runs in a process group of its own, so the terminal's Ctrl+C never reaches it: Radar has to end it."""

import contextlib
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

import radar
from app import bench, claude

ROOT = pathlib.Path(__file__).resolve().parent.parent
POSIX_ONLY = "process groups and these signals are for a Mac and Linux"
NEVER_ANSWERS = '#!/bin/sh\necho "$$" >> "$STANDIN_DIR/pids"\nsleep 300 &\necho "$!" >> "$STANDIN_DIR/pids"\nwait\n'
ANSWERS = (
    '#!/bin/sh\necho "$$" >> "$STANDIN_DIR/pids"\nnohup sleep 300 >/dev/null 2>&1 &\necho "$!" >> "$STANDIN_DIR/pids"\n'
    'echo \'{"type": "result", "result": "done"}\'\n'
)
# like a test in Radar: a daemon thread whose sides run in a pool the interpreter waits for on its way out
HARNESS = """
import concurrent.futures, sys, threading, time
sys.path.insert(0, sys.argv[1])
import radar
from app import bench, claude
radar.stop_on_signals()
def test():
    with concurrent.futures.ThreadPoolExecutor(2) as p:
        p.submit(claude.run, "hi", sys.argv[2], timeout=300).result()
threading.Thread(target=test, daemon=True).start()
while True:
    time.sleep(0.1)
"""


class Never(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows has no process groups to signal; there Radar stops a run with kill()")
    def test_it_never_signals_radars_own_group(self):
        with unittest.mock.patch.object(claude.os, "killpg") as kill:
            claude.stop(types.SimpleNamespace(pid=0))  # killpg(0) means the caller's own group
        kill.assert_not_called()


@unittest.skipIf(os.name == "nt", POSIX_ONLY)
class Stop(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        self.addCleanup(claude.stopping.clear)
        self.addCleanup(self.kill_all)
        patch = unittest.mock.patch.dict(os.environ, STANDIN_DIR=str(self.d))
        patch.start()
        self.addCleanup(patch.stop)

    def stand_in(self, script):
        exe = self.d / "bin" / "claude"
        exe.parent.mkdir(exist_ok=True)
        exe.write_text(script)
        exe.chmod(0o755)
        return exe

    def pids(self, n=2):
        for _ in range(100):
            if (self.d / "pids").exists() and len((self.d / "pids").read_text().split()) >= n:
                return [int(x) for x in (self.d / "pids").read_text().split()]
            time.sleep(0.05)
        return [int(x) for x in (self.d / "pids").read_text().split()] if (self.d / "pids").exists() else []

    def gone(self, pids):
        for _ in range(60):
            alive = []
            for p in pids:
                try:
                    os.kill(p, 0)
                    alive.append(p)
                except ProcessLookupError:
                    pass
            if not alive:
                return True
            time.sleep(0.05)
        return False

    def kill_all(self):
        for p in self.pids(0):
            with contextlib.suppress(ProcessLookupError):
                os.kill(p, signal.SIGKILL)

    def run_with(self, script, **k):
        exe = self.stand_in(script)
        with unittest.mock.patch.object(claude, "exe", lambda: str(exe)):
            return claude.run("hi", self.d, **k)

    def test_a_run_that_finished_leaves_nothing_running(self):
        self.assertEqual(self.run_with(ANSWERS)["text"], "done")
        self.assertTrue(self.gone(self.pids()))  # its nohup'd command too

    def test_ctrl_c_during_a_run_on_the_main_thread_stops_it(self):
        def interrupt():
            self.pids()
            os.kill(os.getpid(), signal.SIGINT)  # what Ctrl+C sends: it wakes the wait, as interrupt_main() wouldn't

        threading.Thread(target=interrupt, daemon=True).start()
        with self.assertRaises(KeyboardInterrupt):
            self.run_with(NEVER_ANSWERS)
        self.assertTrue(self.gone(self.pids()))

    def test_once_radar_is_stopping_no_run_starts(self):
        claude.stop_all()
        with self.assertRaisesRegex(claude.ClaudeError, "closed"):
            self.run_with(NEVER_ANSWERS)
        self.assertFalse((self.d / "pids").exists())

    def test_ctrl_c_closing_the_terminal_or_being_told_to_stop_ends_radar_and_its_tests(self):
        exe = self.stand_in(NEVER_ANSWERS)
        env = {**os.environ, "PATH": f"{exe.parent}:{os.environ['PATH']}"}
        for name, to_group in (("SIGINT", True), ("SIGHUP", True), ("SIGTERM", False)):
            with self.subTest(name):
                (self.d / "pids").unlink(missing_ok=True)
                p = subprocess.Popen(
                    [sys.executable, "-c", HARNESS, str(ROOT), str(self.d)],
                    env=env,
                    start_new_session=True,  # a job in a terminal
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                pids = self.pids()
                self.assertEqual(len(pids), 2)
                began = time.time()
                if to_group:  # the terminal sends these to the whole job
                    os.killpg(p.pid, getattr(signal, name))
                else:
                    p.send_signal(getattr(signal, name))
                try:
                    p.wait(10)
                finally:
                    if p.poll() is None:
                        p.kill()
                self.assertLess(time.time() - began, 3.5)
                self.assertTrue(self.gone(pids))


if __name__ == "__main__":
    unittest.main()


class Review(unittest.TestCase):
    """From the last review: a stop that can't hang, nohup still working, and no saved logins in reach."""

    def tearDown(self):
        claude.stopping.clear()

    def test_a_stop_that_arrives_while_a_run_is_starting_doesnt_hang(self):
        done = threading.Event()

        def handler_during_start():
            with claude.starting:  # the main thread was starting a run when the signal came
                claude.stop_all()
            done.set()

        t = threading.Thread(target=handler_during_start, daemon=True)
        t.start()
        self.assertTrue(done.wait(2), "stop_all() waited on a lock its own thread held")

    @unittest.skipIf(not hasattr(signal, "SIGHUP"), "Windows has no SIGHUP")
    def test_a_signal_you_told_it_to_ignore_stays_ignored(self):
        set_ = []
        ignored = (signal.SIGHUP,)  # what nohup does
        with (
            unittest.mock.patch.object(radar.signal, "getsignal", lambda s: signal.SIG_IGN if s in ignored else None),
            unittest.mock.patch.object(radar.signal, "signal", lambda s, h: set_.append(s)),
        ):
            radar.stop_on_signals()
        self.assertNotIn(signal.SIGHUP, set_)
        self.assertIn(signal.SIGTERM, set_)


class Logins(unittest.TestCase):
    def test_uvs_saved_logins_stay_out_of_reach(self):
        self.assertNotIn("~/.local/share/uv", bench.TOOLCHAIN)  # uv keeps `uv auth login` credentials there
        self.assertIn("~/.local/share/uv/python", bench.TOOLCHAIN)  # the Pythons it installs
