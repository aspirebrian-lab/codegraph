"""`codegraph tokens`: what is counted, what is kept, and that counting never gets in the way."""
import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from codegraph import tokens

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
ROOT = Path(__file__).resolve().parent.parent
TODAY = datetime.date.today().toordinal()


class Commands(unittest.TestCase):
    """Real commands on a small repository, as Claude Code runs them."""

    @classmethod
    def setUpClass(cls):
        cls.made = tempfile.TemporaryDirectory()
        cls.repo, cls.cache = Path(cls.made.name) / "secretshop", Path(cls.made.name) / "cache"
        (cls.repo / "app").mkdir(parents=True)
        # 4000 characters in all: whole, this file is 1000 tokens
        code = "def price(n):\n    return n * 2\n\n\ndef total(n):\n    return price(n)\n\n\n"
        cls.big = code + "#" * (4000 - len(code) - 1) + "\n"
        cls.small = "def tiny():\n    pass\n"  # 21 characters: 6 tokens
        (cls.repo / "app" / "core.py").write_bytes(cls.big.encode())
        (cls.repo / "app" / "small.py").write_bytes(cls.small.encode())
        for args in (["init", "-q", "-b", "main"], ["config", "core.autocrlf", "false"], ["add", "-A"],
                     ["commit", "-q", "-m", "base"]):
            subprocess.run([*GIT, *args], cwd=cls.repo, check=True, capture_output=True)
        with tempfile.TemporaryDirectory() as config:
            cls.start(Path(config), None, str(cls.repo), "--no-lsp")

    @classmethod
    def tearDownClass(cls):
        cls.made.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name)
        self.log = self.config / "tokens.jsonl"

    @classmethod
    def start(cls, config, session, *args, **more):
        env = dict(os.environ, CODEGRAPH_CACHE=str(cls.cache), CODEGRAPH_HOME=str(config / "home"),
                   CODEGRAPH_CONFIG=str(config / "repos.json"), PYTHONPATH=str(ROOT))
        if session is not None:
            env["CLAUDECODE"] = "1"
        if session:
            env["CLAUDE_CODE_SESSION_ID"] = session
        return subprocess.run([sys.executable, "-m", "codegraph", *args], cwd=more.get("cwd", cls.repo), env=env,
                              capture_output=True, stdin=subprocess.DEVNULL)

    def run_cli(self, session, *args, code=0, **more):
        """The tokens of what the command printed, worked out here from its bytes."""
        done = self.start(self.config, session, *args, **more)
        self.assertEqual(done.returncode, code, done.stderr)
        self.out = (done.stdout + done.stderr).decode("utf-8").replace("\r\n", "\n")
        return (len(self.out) + 3) // 4

    def totals(self, root=None):
        with mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(self.config / "repos.json")}):
            return tokens.totals(root)

    def test_the_numbers_of_a_known_set_of_commands(self):
        given = self.run_cli("one", "find", "price")
        given += self.run_cli("one", "node", "price", "--body")      # core.py: 1000
        given += self.run_cli("one", "node", "total", "tiny", "--body")  # core.py again: 0, small.py: 6
        given += self.run_cli("one", "node", "total")                # no body: 0
        given += self.run_cli("one", "impact", "price")
        want = {"given": given, "whole": 1006, "saved": 1006 - given}
        self.assertEqual(self.totals(), {"today": want, "last 7 days": want, "in total": want})
        self.assertEqual(self.totals(self.repo), self.totals())
        self.assertEqual(self.totals(self.config)["in total"], {"given": 0, "whole": 0, "saved": 0})
        self.run_cli(None, "tokens", str(self.repo))  # the command prints the same
        self.assertRegex(self.out, rf"Given +{given} +{given} +{given}\n")
        self.assertRegex(self.out, r"Whole files +1,006 +1,006 +1,006\n")
        self.assertIn(tokens.NOTE, self.out)

    def test_a_file_counts_once_per_session(self):
        for session, whole in (("one", 1000), ("one", 1000), ("two", 2000), ("", 3000), ("", 4000)):
            self.run_cli(session, "node", "price", "--body")  # "": no session id, each on its own
            self.assertEqual(self.totals()["in total"]["whole"], whole)

    def test_lists_never_raise_saved_and_a_negative_result_is_shown(self):
        saved = 0
        for args in (["find", "price"], ["impact", "price"], ["node", "price"], ["overview"], ["prime"]):
            given = self.run_cli("one", *args)
            self.assertGreater(given, 0)
            saved -= given
            self.assertEqual(self.totals()["in total"]["saved"], saved)
        self.run_cli(None, "tokens")
        self.assertIn(f"{saved:,}", self.out)

    def test_the_stored_file_holds_no_code_names_or_paths(self):
        for args in (["node", "price", "tiny", "--body"], ["find", "price"], ["impact", "total"]):
            self.run_cli("session-of-claude", *args)
        self.run_cli("session-of-claude", "find", "a question of mine")
        text = self.log.read_text(encoding="utf-8")
        for line in filter(None, text.split("\n")):
            r = json.loads(line)
            self.assertEqual(set(r), {"day", "repo", "given", "files"})
            self.assertEqual([type(r["day"]), type(r["given"])], [int, int])
            for name in (r["repo"], *r["files"]):
                self.assertRegex(name, r"^[0-9a-f]{16}$")
            self.assertTrue(all(type(size) is int for size in r["files"].values()))
        for word in ("price", "total", "tiny", "core", "small", "app", "secretshop", "return", "question",
                     "session", "/", "\\"):
            self.assertNotIn(word, text)

    def test_a_broken_file_leaves_the_commands_working(self):
        self.log.write_bytes(b'\xff\x00{"day": 1}\n[]\n{"day":1,"repo":"","given":-5,"files":{}}\n'
                             b'{"day":1,"repo":"","given":5,"files":{"a":"b"}}\n{"day": 73')  # and cut off
        given = self.run_cli("one", "find", "price")
        self.assertIn("app/core.py:1", self.out)
        self.assertEqual(self.totals()["in total"]["given"], given)
        self.run_cli(None, "tokens")

    def test_a_file_that_cannot_be_written_leaves_the_commands_working(self):
        self.log.mkdir()
        self.run_cli("one", "node", "price", "--body")
        self.assertIn("return n * 2", self.out)
        self.assertNotIn("Traceback", self.out)
        self.run_cli(None, "tokens")
        self.assertIn("nothing counted yet", self.out)

    def test_only_inside_claude_code(self):
        self.run_cli(None, "node", "price", "--body")
        self.assertFalse(self.log.exists())

    def test_off_on_and_reset(self):
        self.run_cli("one", "tokens", "--off")
        self.run_cli("one", "find", "price")
        self.assertFalse(self.log.exists())
        self.run_cli("one", "tokens")
        self.assertIn("counting is off", self.out)
        self.run_cli("one", "tokens", "--on")
        given = self.run_cli("one", "find", "price")
        self.assertEqual(self.totals()["in total"]["given"], given)
        self.run_cli("one", "tokens", "--reset")
        self.assertEqual(self.totals()["in total"]["given"], 0)

    def test_an_error_counts_too(self):
        given = self.run_cli("one", "find", "price", "--repo", "nowhere", code=1)
        self.assertIn("no registered repository", self.out)
        self.assertEqual(self.totals()["in total"], {"given": given, "whole": 0, "saved": -given})

    def test_a_worktree_counts_for_its_repository(self):
        tree = self.config / "tree"
        subprocess.run([*GIT, "worktree", "add", "-q", "--detach", str(tree)], cwd=self.repo, check=True)
        self.addCleanup(subprocess.run, ["git", "worktree", "remove", "--force", str(tree)], cwd=self.repo)
        self.assertEqual(tokens.repo_key(tree), tokens.repo_key(self.repo))

    def test_commands_at_the_same_time_lose_nothing(self):
        with ThreadPoolExecutor(8) as pool:
            done = list(pool.map(lambda i: self.start(self.config, f"s{i}", "node", "price", "--body"), range(24)))
        self.assertTrue(all(d.returncode == 0 for d in done))
        self.assertEqual(self.totals()["in total"]["whole"], 24 * 1000)


class Days(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(Path(tmp.name) / "repos.json")})
        env.start()
        self.addCleanup(env.stop)

    def test_periods(self):
        for ago, given, files in ((30, 1, {"a": 100}), (7, 10, {}), (6, 100, {"a": 100, "b": 500}), (0, 1000, {"b": 500})):
            tokens._append({"day": TODAY - ago, "repo": "r", "given": given, "files": files})
        self.assertEqual(tokens.totals(), {
            "today": {"given": 1000, "whole": 0, "saved": -1000},  # b was shown before, in that session
            "last 7 days": {"given": 1100, "whole": 500, "saved": -600},
            "in total": {"given": 1111, "whole": 600, "saved": -511}})

    def test_card(self):
        self.assertIsNone(tokens.card()["rows"])
        tokens._append({"day": TODAY, "repo": "r", "given": 7, "files": {}})
        self.assertEqual([r["numbers"] for r in tokens.card()["rows"]], [[7] * 3, [0] * 3, [-7] * 3])

    def test_a_failure_while_counting_stays_silent(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), contextlib.redirect_stdout(out), \
                mock.patch.object(tokens, "_append", side_effect=RuntimeError("broken")) as append:
            with tokens.counting(["find"]):
                print("answer")
        append.assert_called_once()
        self.assertEqual(out.getvalue(), "answer\n")


if __name__ == "__main__":
    unittest.main()
