import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

import radar
from app import store

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Start(unittest.TestCase):
    """Two Radars on the same data would undo each other's work."""

    def radar(self, *a):
        return [sys.executable, str(ROOT / "radar.py"), "--no-open", "--data", self.data, *a]

    def test_the_second_one_stops_and_a_scheduled_scan_goes_through_the_first(self):
        with tempfile.TemporaryDirectory() as d:
            self.data = d + "/data"
            first = subprocess.Popen(self.radar("--port", "4987"), stdout=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen("http://localhost:4987/")
                        break
                    except OSError:
                        time.sleep(0.05)
                r = subprocess.run(self.radar("--port", "4988"), capture_output=True, text=True, timeout=20)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("http://localhost:4987", r.stderr)
                r = subprocess.run(self.radar("scan"), capture_output=True, text=True, timeout=20)
                self.assertIn("Say what you build first", r.stderr)
            finally:
                first.terminate()
                first.wait()

    def test_a_fresh_demo_keeps_what_you_made_in_the_last_one(self):
        with tempfile.TemporaryDirectory() as d:
            self.addCleanup(setattr, store, "DATA", store.DATA)
            store.DATA = pathlib.Path(d) / "data-demo"
            for _ in range(2):  # the first time there's nothing to put away
                radar.fresh_demo()
                self.assertEqual(
                    [i["status"] for i in store.load()["ideas"]],
                    [i["status"] for i in json.loads((ROOT / "demo" / "radar.json").read_text("utf-8"))["ideas"]],
                )
                self.assertFalse((store.DATA / "practice").exists())
                (store.DATA / "practice").mkdir()
                (store.DATA / "practice" / "index.html").write_text("mine")
                (store.DATA / "radar.json").write_text('{"ideas": []}')
                (store.DATA / "tests" / "old").mkdir()
            radar.fresh_demo()
            self.assertEqual([f.read_text() for f in (store.DATA / "removed").rglob("index.html")], ["mine", "mine"])
            self.assertFalse((store.DATA / "tests" / "old").exists())


if __name__ == "__main__":
    unittest.main()
