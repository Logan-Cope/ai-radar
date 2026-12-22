import os
import unittest
import unittest.mock

from app import claude

STARTED_BY_CLAUDE_CODE = {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"}


class StartedByClaudeCode(unittest.TestCase):
    """Claude Code sets its own variables in everything it starts. Radar's own claude calls go without them."""

    def test_its_own_variables_are_left_out_and_the_rest_kept(self):
        with unittest.mock.patch.dict(os.environ, {**STARTED_BY_CLAUDE_CODE, "CLAUDE_CONFIG_DIR": "/elsewhere"}):
            e = claude.env()
        self.assertNotIn("CLAUDECODE", e)
        self.assertNotIn("CLAUDE_CODE_ENTRYPOINT", e)
        self.assertEqual(e["CLAUDE_CONFIG_DIR"], "/elsewhere")  # where you signed in
        self.assertEqual(e["PATH"], os.environ["PATH"])

    def test_every_call_goes_without_them(self):
        given = {}

        class Answered:
            pid, returncode = 0, 0

            def communicate(self, prompt=None, timeout=None):
                return '{"type": "result", "result": "ok"}', ""

            def wait(self, timeout=None):
                return 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        def fake(args, **k):
            given.update(k)
            return Answered()

        for patch in (
            unittest.mock.patch.dict(os.environ, STARTED_BY_CLAUDE_CODE),
            unittest.mock.patch.object(claude, "exe", lambda: "claude"),
            unittest.mock.patch.object(claude.subprocess, "Popen", fake),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(claude.run("hi", ".")["text"], "ok")
        self.assertNotIn("CLAUDECODE", given["env"])
        self.assertNotIn("CLAUDE_CODE_ENTRYPOINT", given["env"])
        self.assertEqual(given["env"]["PATH"], os.environ["PATH"])
        self.assertEqual(os.environ["CLAUDECODE"], "1")  # Radar's own environment stays as it was


if __name__ == "__main__":
    unittest.main()
